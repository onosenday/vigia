"""Infografía del sitio: un HTML autocontenido con los equipos, su estado y el esquema de capas.

Fase 1: solo lo automático (site.yaml y el Prometheus del sitio). Las PromQL son fijas: nada del sitio
entra en una consulta; se pide todo y se cruza en Python por la etiqueta `nombre` (nombre visible del host).
Si una consulta falla, se sigue sin ese dato (el medidor o la línea se omite) y se anota en `fallos`.
"""

from __future__ import annotations

import base64
import datetime as dt
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import jinja2

from vigia import __version__
from vigia.bot.fuentes import FuenteError, Prometheus
from vigia.model import DeviceType, Host, Site
from vigia.render import _load_template

FS_LOCAL = 'fstype=~"ext[234]|xfs|btrfs|zfs|f2fs"'
"""Sistemas de ficheros de disco (sin tmpfs, overlay, red…), para el almacenamiento total."""

Q_UP = 'max by (nombre) (up{job=~"node|windows"})'
Q_PING = 'max by (nombre) (probe_success{job="ping"})'
Q_SERVICIOS = 'max by (nombre) (probe_success{job="servicio"})'
Q_WEBS = 'max by (instance) (probe_success{job="web"})'
Q_DMI = 'max by (nombre, sys_vendor, product_name, board_vendor, board_name) (node_dmi_info{job="node"})'
Q_CPU = 'count by (nombre, model_name) (node_cpu_info{job="node"})'
Q_NUCLEOS = 'count by (nombre) (node_cpu_seconds_total{job="node", mode="idle"})'
Q_OS = 'max by (nombre, pretty_name) (node_os_info{job="node"})'
Q_KERNEL = 'max by (nombre, release) (node_uname_info{job="node"})'
Q_RAM_TOTAL = (
    'max by (nombre) (node_memory_MemTotal_bytes{job="node"}) or '
    'max by (nombre) (windows_memory_physical_total_bytes{job="windows"}) or '
    'max by (nombre) (windows_cs_physical_memory_bytes{job="windows"})'
)
Q_RAM_LIBRE = (
    'max by (nombre) (node_memory_MemAvailable_bytes{job="node"}) or '
    'max by (nombre) (windows_memory_physical_free_bytes{job="windows"}) or '
    'max by (nombre) (windows_os_physical_memory_free_bytes{job="windows"})'
)
Q_RAIZ_TOTAL = (
    'max by (nombre) (node_filesystem_size_bytes{job="node", mountpoint="/"}) or '
    'max by (nombre) (windows_logical_disk_size_bytes{job="windows", volume="C:"})'
)
Q_RAIZ_LIBRE = (
    'max by (nombre) (node_filesystem_avail_bytes{job="node", mountpoint="/"}) or '
    'max by (nombre) (windows_logical_disk_free_bytes{job="windows", volume="C:"})'
)
Q_ALMACEN_TOTAL = (
    f'sum by (nombre) (max by (nombre, device) (node_filesystem_size_bytes{{job="node", {FS_LOCAL}}})) or '
    'sum by (nombre) (windows_logical_disk_size_bytes{job="windows", volume=~"[A-Z]:"})'
)
Q_ALMACEN_LIBRE = (
    f'sum by (nombre) (max by (nombre, device) (node_filesystem_avail_bytes{{job="node", {FS_LOCAL}}})) or '
    'sum by (nombre) (windows_logical_disk_free_bytes{job="windows", volume=~"[A-Z]:"})'
)
Q_TEMP = (
    'max by (nombre) (node_hwmon_temp_celsius{job="node"}) or '
    'max by (nombre) (node_thermal_zone_temp{job="node"})'
)
Q_CARGA = 'max by (nombre) (node_load5{job="node"})'
Q_WIN_OS = 'max by (nombre, product) (windows_os_info{job="windows"})'
Q_CONTENEDORES = 'count by (nombre, name, image) (container_last_seen{job="cadvisor", name!=""})'

UMBRAL_PCT = 85.0
"""RAM, disco y carga por encima de este % salen en color de aviso."""
UMBRAL_TEMP = 75.0

PROPIOS = {
    "node-exporter",
    "cadvisor",
    "wud",
    "wud-socket",
    "prometheus",
    "grafana",
    "blackbox",
    "snmp-exporter",
    "pihole-exporter",
    "netinv",
    "bot",
    "updates-exporter",
}
"""Contenedores de vigia (sin prefijo): se agrupan aparte, en «monitorización»."""


# --- datos medidos ----------------------------------------------------------------------------------


@dataclass
class HostMedido:
    up: float | None = None
    """`up` de node_exporter o windows_exporter."""
    ping: float | None = None
    equipo: str | None = None
    cpu: str | None = None
    nucleos: int | None = None
    sistema: str | None = None
    kernel: str | None = None
    ram_total: float | None = None
    ram_libre: float | None = None
    raiz_total: float | None = None
    raiz_libre: float | None = None
    almacen_total: float | None = None
    almacen_libre: float | None = None
    temp: float | None = None
    carga5: float | None = None
    contenedores: list[tuple[str, str]] = field(default_factory=list)
    """(nombre, imagen) de cada contenedor que ve cAdvisor."""


@dataclass
class Medidas:
    instante: dt.datetime
    hosts: dict[str, HostMedido] = field(default_factory=dict)
    """Por nombre visible del host (etiqueta `nombre`)."""
    servicios: dict[str, float] = field(default_factory=dict)
    """probe_success por nombre del servicio."""
    webs: dict[str, float] = field(default_factory=dict)
    """probe_success por URL."""
    fallos: list[str] = field(default_factory=list)
    """Consultas que no respondieron (sin el detalle del error)."""

    def host(self, nombre: str) -> HostMedido:
        return self.hosts.setdefault(nombre, HostMedido())


_DMI_VACIO = {"", "to be filled by o.e.m.", "default string", "system manufacturer", "system product name"}


def _dmi(lab: dict[str, str]) -> str | None:
    """Fabricante y modelo; si la placa base no rellena los del sistema, los de la placa."""

    def limpio(*claves: str) -> str:
        for k in claves:
            v = lab.get(k, "").strip()
            if v.lower() not in _DMI_VACIO:
                return v
        return ""

    texto = " ".join(
        x for x in (limpio("sys_vendor", "board_vendor"), limpio("product_name", "board_name")) if x
    )
    return texto or None


def recoger(prom: Prometheus | None, ahora: dt.datetime) -> Medidas:
    """Lee el Prometheus del sitio. Sin Prometheus (`None`), solo la fecha: todo saldrá «sin dato»."""
    m = Medidas(instante=ahora)
    if prom is None:
        return m

    def q(expr: str) -> list[tuple[dict[str, str], float]]:
        try:
            return prom.query(expr)
        except FuenteError:
            m.fallos.append(expr)
            return []

    def por_host(expr: str, campo: str) -> None:
        for lab, v in q(expr):
            if "nombre" in lab:
                setattr(m.host(lab["nombre"]), campo, v)

    por_host(Q_UP, "up")
    por_host(Q_PING, "ping")
    for campo, expr in (
        ("ram_total", Q_RAM_TOTAL),
        ("ram_libre", Q_RAM_LIBRE),
        ("raiz_total", Q_RAIZ_TOTAL),
        ("raiz_libre", Q_RAIZ_LIBRE),
        ("almacen_total", Q_ALMACEN_TOTAL),
        ("almacen_libre", Q_ALMACEN_LIBRE),
        ("temp", Q_TEMP),
        ("carga5", Q_CARGA),
    ):
        por_host(expr, campo)
    for lab, v in q(Q_NUCLEOS):
        if "nombre" in lab:
            m.host(lab["nombre"]).nucleos = int(v)
    for lab, _ in q(Q_DMI):
        if "nombre" in lab:
            m.host(lab["nombre"]).equipo = _dmi(lab)
    for lab, v in q(Q_CPU):
        if "nombre" in lab and lab.get("model_name"):
            h = m.host(lab["nombre"])
            h.cpu = lab["model_name"]
            h.nucleos = h.nucleos or int(v)
    for lab, _ in q(Q_OS):
        if "nombre" in lab and lab.get("pretty_name"):
            m.host(lab["nombre"]).sistema = lab["pretty_name"]
    for lab, _ in q(Q_WIN_OS):
        if "nombre" in lab and lab.get("product"):
            m.host(lab["nombre"]).sistema = lab["product"]
    for lab, _ in q(Q_KERNEL):
        if "nombre" in lab and lab.get("release"):
            m.host(lab["nombre"]).kernel = lab["release"]
    for lab, _ in q(Q_CONTENEDORES):
        if "nombre" in lab and lab.get("name"):
            m.host(lab["nombre"]).contenedores.append((lab["name"].lstrip("/"), lab.get("image", "")))
    for h in m.hosts.values():
        h.contenedores.sort()
    m.servicios = {lab["nombre"]: v for lab, v in q(Q_SERVICIOS) if "nombre" in lab}
    m.webs = {lab["instance"]: v for lab, v in q(Q_WEBS) if "instance" in lab}
    return m


# --- capas ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Capa:
    id: str
    nombre: str
    color: str


CAPAS = (
    Capa("red", "Red", "#7048e8"),
    Capa("core", "Core", "#d6336c"),
    Capa("servicios", "Servicios", "#1c7ed6"),
    Capa("almacen", "Almacén", "#2b8a3e"),
    Capa("puntual", "Puntual y periféricos", "#868e96"),
)
_CAPA = {c.id: c for c in CAPAS}


def capa_de(s: Site, h: Host) -> str:
    """Capa por defecto: equipos de red; core si comparte grupo con una VIP; almacén los NAS; servicios
    los servidores; el resto, puntual."""
    if h.tipo in (DeviceType.router, DeviceType.switch, DeviceType.ap):
        return "red"
    if h.grupo and h.grupo in {v.grupo for v in s.vips}:
        return "core"
    grupo = h.ping_group
    if grupo == "nas":
        return "almacen"
    if grupo == "servidor":
        return "servicios"
    return "puntual"


# --- presentación -----------------------------------------------------------------------------------


def _estado(*vals: float | None) -> str:
    """ok, caido o sin (sin sonda ni exporter)."""
    medidos = [v for v in vals if v is not None]
    if not medidos:
        return "sin"
    return "ok" if max(medidos) >= 1 else "caido"


def _bytes(v: float | None) -> str:
    if v is None:
        return ""
    for unidad in ("B", "KB", "MB", "GB", "TB", "PB"):
        if v < 1024 or unidad == "PB":
            return f"{v:.0f} {unidad}" if unidad in ("B", "KB") or v >= 100 else f"{v:.1f} {unidad}"
        v /= 1024
    return ""  # pragma: no cover


def _almacen(total: float | None, libre: float | None) -> str | None:
    if not total or libre is None:
        return None
    return f"{_bytes(total)} · {100 * (total - libre) / total:.0f} % usado"


def _pct(usado: float | None, total: float | None) -> float | None:
    if usado is None or not total:
        return None
    return max(0.0, min(100.0, 100 * usado / total))


@dataclass(frozen=True)
class Medidor:
    nombre: str
    pct: float
    texto: str
    aviso: bool


@dataclass(frozen=True)
class Chip:
    nombre: str
    estado: str
    url: str | None = None
    detalle: str = ""


def _medidores(hm: HostMedido) -> list[Medidor]:
    out = []
    if hm.ram_total and hm.ram_libre is not None:
        p = _pct(hm.ram_total - hm.ram_libre, hm.ram_total)
        assert p is not None
        out.append(Medidor("RAM", p, f"{p:.0f} % de {_bytes(hm.ram_total)}", p >= UMBRAL_PCT))
    if hm.raiz_total and hm.raiz_libre is not None:
        p = _pct(hm.raiz_total - hm.raiz_libre, hm.raiz_total)
        assert p is not None
        out.append(Medidor("Disco", p, f"{p:.0f} % de {_bytes(hm.raiz_total)}", p >= UMBRAL_PCT))
    if hm.temp is not None:
        p = max(0.0, min(100.0, hm.temp))
        out.append(Medidor("Temp.", p, f"{hm.temp:.0f} °C", hm.temp >= UMBRAL_TEMP))
    if hm.carga5 is not None and hm.nucleos:
        p = 100 * hm.carga5 / hm.nucleos
        out.append(Medidor("Carga", min(p, 100.0), f"{hm.carga5:.2f} / {hm.nucleos}", p >= UMBRAL_PCT))
    return out


def _url_servicio(url: str) -> str | None:
    """Solo las URL http(s) son enlace; host:puerto (TCP) no."""
    return url if url.startswith(("http://", "https://")) else None


def _es_propio(s: Site, nombre: str) -> bool:
    pref = s.monitor.prefijo_contenedores
    if pref and nombre.startswith(pref):
        return True
    return nombre in PROPIOS


@dataclass
class Tarjeta:
    id: str
    nombre: str
    tipo: str
    icono: str
    capa: Capa
    estado: str
    ips: list[str]
    hardware: list[tuple[str, str]]
    medidores: list[Medidor]
    grupos: list[tuple[str, list[Chip]]]
    pie: list[str]


ICONOS = {
    DeviceType.router: "router",
    DeviceType.switch: "router",
    DeviceType.ap: "ap",
    DeviceType.impresora: "impresora",
    DeviceType.synology: "nas",
    DeviceType.qnap: "nas",
    DeviceType.truenas: "nas",
    DeviceType.raspbian: "placa",
    DeviceType.windows: "windows",
    DeviceType.sai: "sai",
}


def _servicios_de(s: Site, m: Medidas, host_id: str) -> list[Chip]:
    return [
        Chip(sv.nombre, _estado(m.servicios.get(sv.nombre)), _url_servicio(sv.url), sv.url)
        for sv in s.servicios
        if sv.host == host_id
    ]


def _tarjeta(s: Site, m: Medidas, h: Host) -> Tarjeta:
    hm = m.hosts.get(h.display_name, HostMedido())
    hw = [
        (k, v)
        for k, v in (
            ("Equipo", hm.equipo),
            ("CPU", f"{hm.cpu} · {hm.nucleos} núcleos" if hm.cpu and hm.nucleos else hm.cpu),
            ("Sistema", " · ".join(x for x in (hm.sistema, hm.kernel) if x) or None),
            ("Almacén", _almacen(hm.almacen_total, hm.almacen_libre)),
        )
        if v
    ]
    grupos: list[tuple[str, list[Chip]]] = []
    if serv := _servicios_de(s, m, h.id):
        grupos.append(("Servicios", serv))
    propios = [Chip(n, "sin", None, img) for n, img in hm.contenedores if _es_propio(s, n)]
    otros = [Chip(n, "sin", None, img) for n, img in hm.contenedores if not _es_propio(s, n)]
    if otros:
        grupos.append(("Contenedores", otros))
    if propios:
        grupos.append(("Monitorización", propios))
    pie = []
    if hm.contenedores:
        pie.append(f"{len(hm.contenedores)} contenedores")
    capa = _CAPA[capa_de(s, h)]
    return Tarjeta(
        id=h.id,
        nombre=h.display_name,
        tipo=str(h.tipo),
        icono=ICONOS.get(h.tipo, "servidor"),
        capa=capa,
        estado=_estado(hm.up, hm.ping),
        ips=h.ips,
        hardware=hw,
        medidores=_medidores(hm),
        grupos=grupos,
        pie=pie,
    )


def _tarjeta_vip(s: Site, m: Medidas, vip_id: str) -> Tarjeta:
    v = next(x for x in s.vips if x.id == vip_id)
    serv = _servicios_de(s, m, v.id)
    return Tarjeta(
        id=v.id,
        nombre=v.nombre,
        tipo="vip",
        icono="vip",
        capa=_CAPA["core"],
        estado=_estado(m.hosts.get(v.nombre, HostMedido()).ping),
        ips=[v.ip],
        hardware=[],
        medidores=[],
        grupos=[("Servicios", serv)] if serv else [],
        pie=["IP virtual"],
    )


@dataclass(frozen=True)
class Caja:
    x: float
    y: float
    w: float
    h: float
    nombre: str
    ip: str
    estado: str
    color: str


@dataclass(frozen=True)
class Esquema:
    ancho: int
    alto: int
    cajas: list[Caja]
    flechas: list[tuple[float, float, float, float]]
    etiquetas: list[tuple[float, str, str]]
    """(y, texto, color) de cada fila."""


def _esquema(s: Site, tarjetas: list[Tarjeta]) -> Esquema:
    """Filas: Internet → red → core → servicios y almacén → puntual. Cajas de igual ancho, centradas."""
    ancho, margen, alto_caja, paso = 1000, 130, 34, 60
    filas: list[tuple[str, str, list[Tarjeta | None]]] = [("Internet", "#495057", [None])]
    por_capa = {c.id: [t for t in tarjetas if t.capa.id == c.id] for c in CAPAS}
    filas.append(("Red", _CAPA["red"].color, list(por_capa["red"])))
    filas.append(("Core", _CAPA["core"].color, list(por_capa["core"])))
    medio = por_capa["servicios"] + por_capa["almacen"]
    filas.append(("Servicios · Almacén", _CAPA["servicios"].color, list(medio)))
    filas.append(("Puntual", _CAPA["puntual"].color, list(por_capa["puntual"])))
    filas = [f for f in filas if f[2]]
    cajas: list[Caja] = []
    flechas: list[tuple[float, float, float, float]] = []
    etiquetas: list[tuple[float, str, str]] = []
    centro_anterior: tuple[float, float] | None = None
    util = ancho - margen - 10
    for i, (texto, color, elems) in enumerate(filas):
        y = 10 + i * paso
        n = len(elems)
        w = min(150.0, (util - 8 * (n - 1)) / n)
        total = n * w + 8 * (n - 1)
        x0 = margen + (util - total) / 2
        etiquetas.append((y + alto_caja / 2, texto, color))
        for j, t in enumerate(elems):
            x = x0 + j * (w + 8)
            if t is None:
                cajas.append(Caja(x, y, w, alto_caja, "Internet", "", "sin", "#495057"))
            else:
                cajas.append(Caja(x, y, w, alto_caja, t.nombre, t.ips[0], t.estado, t.capa.color))
        if centro_anterior is not None:
            flechas.append((centro_anterior[0], centro_anterior[1], ancho / 2 + margen / 2 - 5, y - 2))
        centro_anterior = (ancho / 2 + margen / 2 - 5, y + alto_caja + 2)
    return Esquema(ancho, 10 + len(filas) * paso - (paso - alto_caja) + 10, cajas, flechas, etiquetas)


def _logo(site_root: Path, s: Site) -> str | None:
    if not s.branding.logo:
        return None
    ruta = site_root / s.branding.logo
    mime = "image/svg+xml" if ruta.suffix.lower() == ".svg" else "image/png"
    return f"data:{mime};base64," + base64.b64encode(ruta.read_bytes()).decode()


def _env() -> jinja2.Environment:
    env = jinja2.Environment(
        loader=jinja2.FunctionLoader(_load_template),
        undefined=jinja2.StrictUndefined,
        autoescape=True,  # HTML: todo valor del sitio o de Prometheus sale escapado
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )
    env.filters["bytes"] = _bytes
    return env


def contexto(s: Site, m: Medidas, site_root: Path) -> dict[str, Any]:
    tarjetas = [_tarjeta(s, m, h) for h in s.hosts]
    vips = [_tarjeta_vip(s, m, v.id) for v in s.vips]
    todas = tarjetas + vips
    secciones = [(c, [t for t in todas if t.capa.id == c.id]) for c in CAPAS]
    secciones = [(c, ts) for c, ts in secciones if ts]
    sondas = [*m.servicios.values(), *m.webs.values()]
    hm = list(m.hosts.values())
    almacen_total = sum(h.almacen_total or 0 for h in hm)
    almacen_libre = sum(h.almacen_libre or 0 for h in hm if h.almacen_total)
    con_exporter = [h.display_name for h in s.hosts if h.node_exporter or h.windows_exporter]
    en_marcha = sum(1 for n in con_exporter if (m.hosts.get(n) or HostMedido()).up == 1)
    indicadores = [
        ("Servidores en marcha", f"{en_marcha} / {len(con_exporter)}"),
        (
            "Sondas que responden",
            f"{sum(1 for v in sondas if v >= 1)} / {len(s.servicios) + len(s.web.objetivos)}",
        ),
        ("Contenedores", str(sum(len(h.contenedores) for h in hm))),
        ("RAM total", _bytes(sum(h.ram_total or 0 for h in hm)) or "—"),
        ("Almacenamiento", _almacen(almacen_total, almacen_libre) or "—"),
    ]
    webs = [Chip(w.nombre, _estado(m.webs.get(w.url)), w.url, w.url) for w in s.web.objetivos]
    return {
        "s": s,
        "titulo": s.sitio.nombre,
        "marca": s.branding.nombre,
        "colores": s.branding.colores,
        "tema": s.branding.tema,
        "logo": _logo(site_root, s),
        "fecha": m.instante.strftime("%d-%m-%Y %H:%M"),
        "indicadores": indicadores,
        "esquema": _esquema(s, tarjetas + vips),
        "secciones": secciones,
        "webs": webs,
        "fallos": len(m.fallos),
        "version": __version__,
    }


def generar(s: Site, m: Medidas, site_root: Path) -> str:
    """HTML autocontenido de la infografía."""
    return _env().get_template("infografia/infografia.html.j2").render(**contexto(s, m, site_root))
