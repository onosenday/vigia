"""Arranque del bot (`python -m vigia_bot` en su contenedor): /metrics, comandos de Telegram y bucle."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import comandos
from .comandos import AYUDA, Contexto
from .config import Config, load
from .decisiones import Decision, metricas
from .fuentes import FuenteError, Grafana, Prometheus, http_json
from .pendientes import estado_decisiones
from .telegram import Limitador, Mensajeria, Telegram, clasificar

CONFIG = Path("/etc/vigia-bot/config.json")
ANTIGUEDAD = 120
"""Al arrancar se ignoran los mensajes de más de 2 min: no se contesta a destiempo."""
ESPERA_MAX = 60.0
DECISIONES_TTL = 300
"""Segundos entre cálculos del estado de las decisiones para /metrics (cada cálculo consulta Prometheus)."""
ERROR_INTERNO = "⚠ Error interno; mira el log del bot"
AVISO_LIMITE = "⚠ Demasiadas consultas: espera un minuto"


def log(*partes: object) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *partes, flush=True)


class Salud:
    RESULTADOS = ("atendido", "descartado", "ignorado", "sin_respuesta", "limitado", "error", "fallo_envio")
    """atendido: contestado; descartado: de otro chat; ignorado: sin texto o antiguo; sin_respuesta: texto que
    no es un comando; limitado: callado por el límite; error: un comando falló; fallo_envio: Telegram no
    aceptó la respuesta."""

    def __init__(self, inicio: float) -> None:
        self._n = dict.fromkeys(self.RESULTADOS, 0)
        self._ultimo_ok = inicio  # al arrancar cuenta como contacto: si nunca conecta, avisa pasado el margen
        self._lock = threading.Lock()

    def contar(self, resultado: str) -> None:
        with self._lock:
            self._n[resultado] += 1

    def contacto(self, cuando: float) -> None:
        """Telegram respondió a getUpdates."""
        with self._lock:
            self._ultimo_ok = cuando

    def texto(self) -> str:
        with self._lock:
            n, ultimo = dict(self._n), self._ultimo_ok
        lineas = [
            "# HELP vigia_bot_up El bot está en marcha.",
            "# TYPE vigia_bot_up gauge",
            "vigia_bot_up 1",
            "# HELP vigia_bot_telegram_ultimo_ok_timestamp_seconds Última respuesta correcta de Telegram.",
            "# TYPE vigia_bot_telegram_ultimo_ok_timestamp_seconds gauge",
            f"vigia_bot_telegram_ultimo_ok_timestamp_seconds {ultimo:.0f}",
            "# HELP vigia_bot_mensajes_total Mensajes recibidos por resultado.",
            "# TYPE vigia_bot_mensajes_total counter",
        ]
        lineas += [f'vigia_bot_mensajes_total{{resultado="{r}"}} {v}' for r, v in n.items()]
        return "\n".join(lineas) + "\n"


class EstadoDecisiones:
    """Líneas de /metrics con el estado de las decisiones, recalculadas como mucho cada DECISIONES_TTL s.
    Si un cálculo falla (Prometheus sin datos), se quedan las del último que salió bien."""

    def __init__(
        self, calcular: Callable[[], list[tuple[Decision, str]]], reloj: Callable[[], float] = time.time
    ) -> None:
        self._calcular, self._reloj = calcular, reloj
        self._lineas: list[str] = []
        self._cuando: float | None = None
        self._lock = threading.Lock()

    def lineas(self) -> list[str]:
        with self._lock:
            ahora = self._reloj()
            if self._cuando is None or ahora - self._cuando >= DECISIONES_TTL:
                self._cuando = ahora  # también si falla: no se reintenta en cada lectura de Prometheus
                try:
                    self._lineas = metricas(self._calcular())
                except FuenteError as e:
                    log("decisiones:", e)
                except Exception as e:  # /metrics no puede caerse por esto
                    log("decisiones:", type(e).__name__)
            return self._lineas


def servir_salud(
    salud: Salud, puerto: int, extra: Callable[[], list[str]] = lambda: []
) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # nombre fijado por http.server
            if self.path != "/metrics":
                self.send_response(404)
                self.end_headers()
                return
            lineas = extra()
            body = (salud.texto() + "".join(f"{x}\n" for x in lineas)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    # todas las interfaces del contenedor: solo la red interna del stack, sin puerto publicado
    srv = ThreadingHTTPServer(("", puerto), Handler)  # noqa: S104
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class Bucle:
    def __init__(
        self,
        cfg: Config,
        tg: Mensajeria,
        ctx: Contexto,
        salud: Salud,
        limitador: Limitador,
        responder: Callable[[str, Contexto], str | None] = comandos.responder,
        reloj: Callable[[], float] = time.time,
        dormir: Callable[[float], None] = time.sleep,
    ) -> None:
        self.cfg, self.tg, self.ctx, self.salud, self.limitador = cfg, tg, ctx, salud, limitador
        self.responder, self.reloj, self.dormir = responder, reloj, dormir
        self.offset: int | None = None
        self.desde = reloj() - ANTIGUEDAD
        self.espera = 1.0
        self.limitado = False
        """Ya se avisó del límite: no se repite hasta que vuelva a contestar."""

    def _fallo(self, e: Exception) -> None:
        detalle = e if isinstance(e, FuenteError) else type(e).__name__
        log("telegram:", detalle, f"(reintento en {self.espera:.0f} s)")
        self.dormir(self.espera)
        self.espera = min(self.espera * 2, ESPERA_MAX)

    def paso(self) -> None:
        try:
            updates = self.tg.actualizaciones(self.offset)
        except Exception as e:  # nada debe tumbar el bucle
            self._fallo(e)
            return
        self.espera = 1.0
        self.salud.contacto(self.reloj())
        for u in updates:
            uid = u.get("update_id")
            if not isinstance(uid, int) or isinstance(uid, bool):
                continue
            self.offset = max(self.offset or 0, uid + 1)  # consumido aunque falle el procesado
            try:
                tipo, valor = clasificar(u, self.cfg.chat_id, self.desde)
                if tipo == "otro_chat":
                    self.salud.contar("descartado")
                    log("descartado un mensaje del chat", valor)
                elif tipo == "atender":
                    self._atender(valor)
                else:
                    self.salud.contar("ignorado")
            except Exception as e:  # un update raro no puede parar el bot
                self._fallo(e)

    def _atender(self, texto: str) -> None:
        try:
            respuesta = self.responder(texto, self.ctx)
        except Exception as e:  # un comando roto no puede parar el bot
            log("error en el comando:", type(e).__name__)
            self.salud.contar("error")
            respuesta = ERROR_INTERNO
        if respuesta is None:
            self.salud.contar("sin_respuesta")
            return
        if not self.limitador.permitir():
            self.salud.contar("limitado")
            if not self.limitado:  # un solo aviso por racha, fuera del límite
                self.limitado = True
                self._enviar(AVISO_LIMITE)
            return
        self.limitado = False
        if self._enviar(respuesta) and respuesta != ERROR_INTERNO:
            self.salud.contar("atendido")

    def _enviar(self, texto: str) -> bool:
        try:
            self.tg.enviar(self.cfg.chat_id, texto)
        except FuenteError as e:
            log("telegram:", e)
            self.salud.contar("fallo_envio")
            return False
        return True


def main() -> None:
    cfg = load(CONFIG, os.environ)
    tg = Telegram(cfg.telegram_token, http_json)
    prom = Prometheus(cfg.prometheus, http_json)
    ctx = Contexto(cfg, prom, Grafana(cfg.grafana, cfg.grafana_token, http_json))
    salud = Salud(time.time())
    decisiones = EstadoDecisiones(lambda: estado_decisiones(cfg, prom, time.time()) if cfg.decisiones else [])
    servir_salud(salud, cfg.puerto, decisiones.lineas)
    try:
        tg.registrar_comandos(cfg.chat_id, [(c, d) for c, _, d in AYUDA])
    except FuenteError as e:
        log("setMyCommands:", e)
    log("bot en marcha:", cfg.sitio, "·", len(cfg.hosts), "hosts")
    bucle = Bucle(cfg, tg, ctx, salud, Limitador())
    while True:
        bucle.paso()


if __name__ == "__main__":
    main()
