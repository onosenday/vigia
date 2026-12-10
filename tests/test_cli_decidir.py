"""vigia decidir contra un Prometheus falso (datos sintéticos)."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from vigia import cli
from vigia.bot import consultas as c

from .bot_fakes import fake_http
from .conftest import EXAMPLE

CABECERA = (
    "# cabecera\n"
    "- {seccion: imagenes, host: Nodo 1, objeto: prometheus, ofrecido: v3.15.1, motivo: LTS}\n"
    "- {seccion: imagenes, host: Nodo 1, objeto: grafana, ofrecido: 13.3.0, motivo: vieja}\n"
)


@pytest.fixture
def sitio(tmp_path: Path) -> Path:
    shutil.copytree(EXAMPLE, tmp_path / "s")
    (tmp_path / "s" / "decisiones.yaml").write_text(CABECERA, encoding="utf-8")
    return tmp_path / "s" / "site.yaml"


def _img(contenedor: str, tipo: str, local: str = "", remota: str = "") -> tuple[dict[str, str], float]:
    m = {"nombre": "Nodo 1", "contenedor": contenedor, "tipo": tipo, "imagen": f"ejemplo/{contenedor}"}
    return ({**m, "local": local, "remota": remota} if tipo == "tag" else m), 1.0


DATOS: dict[str, Any] = {
    c.IMAGENES: [
        _img("prometheus", "tag", "v3.13.5", "v3.15.1"),  # ya decidida
        _img("grafana", "tag", "13.2.0", "13.4.0"),  # la decisión es para la 13.3.0: no la cubre
        _img("web", "digest"),
    ],
    c.VERSIONES: [
        (
            {
                "nombre": "nodo2",
                "producto": "debian",
                "producto_nombre": "Debian",
                "ciclo": "12",
                "ultimo": "13",
            },
            1.0,
        )
    ],
}


def _prom(monkeypatch: pytest.MonkeyPatch, datos: dict[str, Any] | None = None, caido: bool = False) -> None:
    http = fake_http(DATOS if datos is None else datos, prom_caido=caido)

    def falso(url: str, **kw: Any) -> Any:
        assert url.startswith("http://10.99.0.10:9390/")  # monitor del ejemplo
        return http(url.replace("http://10.99.0.10:9390/", "http://prometheus:9090/"), **kw)

    monkeypatch.setattr(cli, "http_json", falso)


def _decidir(sitio: Path, entrada: str, *extra: str) -> Any:
    return CliRunner().invoke(cli.app, ["decidir", "-s", str(sitio), *extra], input=entrada)


def _nuevas(sitio: Path) -> list[dict[str, Any]]:
    texto = (sitio.parent / "decisiones.yaml").read_text(encoding="utf-8")
    assert texto.startswith(CABECERA)  # lo que había, intacto
    nuevas: list[dict[str, Any]] = yaml.safe_load(texto)[2:]
    return nuevas


def test_lista_lo_pendiente_sin_decidir(sitio: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _prom(monkeypatch)
    r = _decidir(sitio, "3\nlicencia de la aplicación\n\n\n", "--sin-desplegar")
    assert r.exit_code == 0, r.output
    assert "  1. [imagenes] Nodo 1 · grafana 13.2.0 → 13.4.0" in r.output
    assert "  2. [digest] Nodo 1 · web: imagen nueva sin cambiar de etiqueta" in r.output
    assert "  3. [versiones] nodo2 · Debian 12 → 13" in r.output
    assert "prometheus" not in r.output.split("¿Cuál?")[0]
    assert _nuevas(sitio) == [
        {
            "seccion": "versiones",
            "host": "nodo2",
            "objeto": "debian",
            "motivo": "licencia de la aplicación",
            "ofrecido": "13",
        }
    ]
    texto = (sitio.parent / "decisiones.yaml").read_text(encoding="utf-8")
    assert "ofrecido: '13'" in texto  # entre comillas: sin ellas YAML lo leería como número


def test_digest_exige_fecha_futura(sitio: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _prom(monkeypatch)
    r = _decidir(sitio, "9\n2\nimagen propia\n\n01-01-2020\n31-12-2099\nEJ-7\n", "--sin-desplegar")
    assert r.exit_code == 0, r.output
    assert "elige un número del 1 al 3" in r.output
    assert "fecha no válida" in r.output and "posterior a hoy" in r.output
    assert _nuevas(sitio) == [
        {
            "seccion": "digest",
            "host": "Nodo 1",
            "objeto": "web",
            "motivo": "imagen propia",
            "revisar": "2099-12-31",
            "ref": "EJ-7",
        }
    ]


def test_ofrece_desplegar(sitio: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _prom(monkeypatch)
    llamadas: list[tuple[str, bool]] = []
    monkeypatch.setattr(cli, "_deploy", lambda unit, site, env, yes, pista=True: llamadas.append((unit, yes)))
    r = _decidir(sitio, "1\nseguimos en la 13.2\n2099-06-30\n\nn\n")
    assert r.exit_code == 0, r.output
    assert llamadas == [("monitor", False)]  # solo el diff
    assert "sin desplegar: vigia deploy monitor" in r.output
    assert _nuevas(sitio)[0]["revisar"] == "2099-06-30"
    llamadas.clear()
    r = _decidir(sitio, "2\notra\n\n\ny\n")  # grafana ya está decidida: la 2 es ahora la de nodo2
    assert "grafana" not in r.output
    assert r.exit_code == 0, r.output
    assert llamadas == [("monitor", False), ("monitor", True)]


def test_nada_pendiente(sitio: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _prom(monkeypatch, {c.IMAGENES: [DATOS[c.IMAGENES][0]]})
    r = _decidir(sitio, "")
    assert r.exit_code == 0 and "nada pendiente sin decidir" in r.output
    assert (sitio.parent / "decisiones.yaml").read_text(encoding="utf-8") == CABECERA


def test_prometheus_caido(sitio: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _prom(monkeypatch, caido=True)
    r = _decidir(sitio, "")
    assert r.exit_code == 1 and "no responde" in r.output
    assert (sitio.parent / "decisiones.yaml").read_text(encoding="utf-8") == CABECERA
