"""Infografía del sitio: un HTML autocontenido con los equipos, su estado y el esquema de capas.

Fase 1: solo lo automático (site.yaml y el Prometheus del sitio). Las PromQL son fijas: nada del sitio
entra en una consulta; se pide todo y se cruza en Python por la etiqueta `nombre` (nombre visible del host).
Si una consulta falla, se sigue sin ese dato (el medidor o la línea se omite) y se anota en `fallos`.
"""

from __future__ import annotations

import base64
import dataclasses
import datetime as dt
import functools
import ipaddress
import re
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import jinja2
import yaml

from vigia import __version__
from vigia.bot.fuentes import FuenteError, Prometheus
from vigia.model import DeviceType, Host, InfoHost, Site, Vip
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


# --- catálogo de categorías -------------------------------------------------------------------------


@dataclass(frozen=True)
class Catalogo:
    categorias: dict[str, str]
    """id → nombre visible, en el orden de los grupos de chips."""
    servicios: dict[str, tuple[str, str | None]]
    """clave → (categoría, nombre visible)."""


@functools.cache
def catalogo() -> Catalogo:
    data = yaml.safe_load(files("vigia").joinpath("categorias.yaml").read_text(encoding="utf-8"))
    return Catalogo(
        dict(data["categorias"]),
        {str(k): (v["categoria"], v.get("nombre")) for k, v in data["servicios"].items()},
    )


def clave_imagen(imagen: str) -> str:
    """`registro/ruta/nombre:etiqueta@sha256:…` → `nombre`."""
    sin_digest = imagen.split("@", 1)[0]
    ultimo = sin_digest.rsplit("/", 1)[-1]
    return ultimo.split(":", 1)[0].lower()


def _en_catalogo(nombre: str, imagen: str | None) -> tuple[str, tuple[str, str | None]] | None:
    """(clave, entrada) por imagen, nombre entero o una palabra del nombre."""
    cat = catalogo().servicios
    bajo = nombre.lower()
    candidatos = [clave_imagen(imagen)] if imagen else []
    candidatos += [bajo, re.sub(r"[^a-z0-9]", "", bajo), *re.split(r"[^a-z0-9-]+", bajo)]
    for c in candidatos:
        if c in cat:
            return c, cat[c]
    return None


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
PALETA = ("#e8590c", "#0ca678", "#f08c00", "#ae3ec9", "#1098ad", "#5c940d")
"""Colores de las capas declaradas con un id que no es de los fijos."""


def capa_de(s: Site, h: Host) -> str:
    """Capa de un host: la declarada en `infografia.capas` o, si no, la por defecto: equipos de red; core si
    comparte grupo con una VIP; almacén los NAS; servicios los servidores; el resto, puntual."""
    for c in s.infografia.capas:
        if h.id in c.hosts:
            return c.id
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


def _capa_vip(s: Site, vip_id: str) -> str:
    for c in s.infografia.capas:
        if vip_id in c.hosts:
            return c.id
    return "core"


def capas(s: Site) -> list[Capa]:
    """Las declaradas, en su orden, y detrás las por defecto que no se han declarado."""
    out = []
    extra = iter(PALETA * 10)
    for c in s.infografia.capas:
        fija = _CAPA.get(c.id)
        out.append(Capa(c.id, c.nombre, c.color or (fija.color if fija else next(extra))))
    declaradas = {c.id for c in out}
    return out + [c for c in CAPAS if c.id not in declaradas]


def _orden(s: Site, x_id: str, por_defecto: int) -> int:
    """Posición dentro de su capa: la de `infografia.capas[].hosts` o, si no, la de `hosts:`."""
    for c in s.infografia.capas:
        if x_id in c.hosts:
            return c.hosts.index(x_id)
    return 1000 + por_defecto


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


def _pct(usado: float, total: float) -> float:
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
    categoria: str = "otros"
    origen_url: str | None = None
    """declarada, web, ip o None (sin enlace): para `huecos`."""
    clave: str = ""
    """Clave para `infografia.servicios` (nombre del servicio o del contenedor)."""


def _medidores(hm: HostMedido) -> list[Medidor]:
    out = []
    if hm.ram_total and hm.ram_libre is not None:
        p = _pct(hm.ram_total - hm.ram_libre, hm.ram_total)
        out.append(Medidor("RAM", p, f"{p:.0f} % de {_bytes(hm.ram_total)}", p >= UMBRAL_PCT))
    if hm.raiz_total and hm.raiz_libre is not None:
        p = _pct(hm.raiz_total - hm.raiz_libre, hm.raiz_total)
        out.append(Medidor("Disco", p, f"{p:.0f} % de {_bytes(hm.raiz_total)}", p >= UMBRAL_PCT))
    if hm.temp is not None:
        p = max(0.0, min(100.0, hm.temp))
        out.append(Medidor("Temp.", p, f"{hm.temp:.0f} °C", hm.temp >= UMBRAL_TEMP))
    if hm.carga5 is not None and hm.nucleos:
        p = 100 * hm.carga5 / hm.nucleos
        out.append(Medidor("Carga", min(p, 100.0), f"{hm.carga5:.2f} / {hm.nucleos}", p >= UMBRAL_PCT))
    return out


def _es_propio(s: Site, nombre: str) -> bool:
    pref = s.monitor.prefijo_contenedores
    if pref and nombre.startswith(pref):
        return True
    return nombre in PROPIOS


def _webs_por_nombre(s: Site) -> dict[str, str]:
    return {w.nombre.lower(): w.url for w in s.web.objetivos}


def _chip_servicio(s: Site, m: Medidas, nombre: str, url: str) -> tuple[Chip, str | None] | None:
    """Chip de un servicio de `servicios:` y su clave de catálogo (para cruzarlo con los contenedores)."""
    inf = s.infografia.servicios.get(nombre)
    if inf and inf.ocultar:
        return None
    en_cat = _en_catalogo(nombre, None)
    webs = _webs_por_nombre(s)
    visible = inf.nombre if inf and inf.nombre else nombre
    enlace: str | None
    origen: str | None
    if inf and inf.url:
        enlace, origen = inf.url, "declarada"
    elif nombre.lower() in webs or visible.lower() in webs:
        enlace, origen = webs.get(nombre.lower()) or webs[visible.lower()], "web"
    elif url.startswith(("http://", "https://")):
        enlace, origen = url, "ip"
    else:
        enlace, origen = None, None
    categoria = (inf.categoria if inf else None) or (en_cat[1][0] if en_cat else "otros")
    chip = Chip(visible, _estado(m.servicios.get(nombre)), enlace, url, categoria, origen, nombre)
    return chip, (en_cat[0] if en_cat else None)


def _chip_contenedor(s: Site, nombre: str, imagen: str) -> tuple[Chip, str | None] | None:
    inf = s.infografia.servicios.get(nombre)
    if inf and inf.ocultar:
        return None
    en_cat = _en_catalogo(nombre, imagen)
    if inf and inf.categoria:
        categoria = inf.categoria
    elif _es_propio(s, nombre):
        categoria = "monitorizacion"
    else:
        categoria = en_cat[1][0] if en_cat else "otros"
    visible = (inf.nombre if inf else None) or (en_cat[1][1] if en_cat else None) or nombre
    enlace: str | None
    origen: str | None
    if inf and inf.url:
        enlace, origen = inf.url, "declarada"
    else:
        enlace = _webs_por_nombre(s).get(visible.lower()) or _webs_por_nombre(s).get(nombre.lower())
        origen = "web" if enlace else None
    chip = Chip(visible, "sin", enlace, imagen, categoria, origen, nombre)
    return chip, (en_cat[0] if en_cat else nombre.lower())


def _grupos(s: Site, m: Medidas, x_id: str, hm: HostMedido) -> list[tuple[str, list[Chip]]]:
    """Chips por categoría. Un contenedor que es el mismo producto que un servicio con sonda del host
    (misma clave de catálogo o mismo nombre) no se repite: su imagen va al tooltip del servicio."""
    chips: list[Chip] = []
    claves: dict[str, int] = {}
    for sv in s.servicios:
        if sv.host != x_id:
            continue
        r = _chip_servicio(s, m, sv.nombre, sv.url)
        if r is None:
            continue
        chips.append(r[0])
        for k in (r[1], sv.nombre.lower()):
            if k:
                claves.setdefault(k, len(chips) - 1)
    for nombre, imagen in hm.contenedores:
        r = _chip_contenedor(s, nombre, imagen)
        if r is None:
            continue
        chip, clave = r
        i = claves.get(clave or "", claves.get(nombre.lower()))
        if i is not None:
            c = chips[i]
            chips[i] = dataclasses.replace(c, detalle=f"{c.detalle} · {imagen}" if c.detalle else imagen)
            continue
        chips.append(chip)
    nombres = catalogo().categorias
    orden = {c: i for i, c in enumerate(nombres)}
    cats = sorted({c.categoria for c in chips}, key=lambda c: (orden.get(c, len(orden)), c))
    return [(nombres.get(c, c.capitalize()), [x for x in chips if x.categoria == c]) for c in cats]


@dataclass
class Tarjeta:
    id: str
    nombre: str
    tipo: str
    icono: str
    capa: Capa
    estado: str
    ips: list[str]
    rol: str | None
    hardware: list[tuple[str, str]]
    medidores: list[Medidor]
    grupos: list[tuple[str, list[Chip]]]
    pie: list[str]
    orden: int = 0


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


def _tarjeta(s: Site, m: Medidas, h: Host, capas_: dict[str, Capa] | None = None, i: int = 0) -> Tarjeta:
    hm = m.hosts.get(h.display_name, HostMedido())
    ih = s.infografia.hosts.get(h.id) or InfoHost()
    cpu = hm.cpu or ih.cpu
    hw = [
        (k, v)
        for k, v in (
            ("Equipo", hm.equipo or ih.equipo),
            ("CPU", f"{cpu} · {hm.nucleos} núcleos" if cpu and hm.nucleos else cpu),
            ("Discos", " · ".join(ih.discos) or None),
            ("GPU", ih.gpu),
            ("Sistema", " · ".join(x for x in (hm.sistema, hm.kernel) if x) or None),
            ("Almacén", _almacen(hm.almacen_total, hm.almacen_libre)),
        )
        if v
    ]
    pie = []
    if hm.contenedores:
        pie.append(f"{len(hm.contenedores)} contenedores")
    if ih.consumo_w is not None:
        pie.append(f"≈ {ih.consumo_w:g} W")
    if ih.nota:
        pie.append(ih.nota)
    capa = (capas_ or {c.id: c for c in capas(s)})[capa_de(s, h)]
    return Tarjeta(
        id=h.id,
        nombre=h.display_name,
        tipo=str(h.tipo),
        icono=ICONOS.get(h.tipo, "servidor"),
        capa=capa,
        estado=_estado(hm.up, hm.ping),
        ips=h.ips,
        rol=ih.rol,
        hardware=hw,
        medidores=_medidores(hm),
        grupos=_grupos(s, m, h.id, hm),
        pie=pie,
        orden=_orden(s, h.id, i),
    )


def _tarjeta_vip(s: Site, m: Medidas, vip: Vip, capas_: dict[str, Capa], i: int) -> Tarjeta:
    return Tarjeta(
        id=vip.id,
        nombre=vip.nombre,
        tipo="vip",
        icono="vip",
        capa=capas_[_capa_vip(s, vip.id)],
        estado=_estado(m.hosts.get(vip.nombre, HostMedido()).ping),
        ips=[vip.ip],
        rol=None,
        hardware=[],
        medidores=[],
        grupos=_grupos(s, m, vip.id, HostMedido()),
        pie=["IP virtual"],
        orden=_orden(s, vip.id, i),
    )


# --- esquema ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Caja:
    id: str
    x: float
    y: float
    w: float
    h: float
    nombre: str
    ip: str
    estado: str
    color: str


@dataclass(frozen=True)
class Enlace:
    d: str
    """Trazo SVG (`path`)."""
    tx: float
    ty: float
    texto: str


@dataclass(frozen=True)
class Esquema:
    ancho: int
    alto: int
    cajas: list[Caja]
    flechas: list[tuple[float, float, float, float]]
    etiquetas: list[tuple[float, str, str]]
    """(y, texto, color) de cada fila."""
    enlaces: list[Enlace]


def _filas(secciones: list[tuple[Capa, list[Tarjeta]]]) -> list[tuple[str, str, list[Tarjeta]]]:
    """Una fila por capa; servicios y almacén seguidas comparten fila."""
    filas: list[tuple[str, str, list[Tarjeta]]] = []
    previa = ""
    for capa, ts in secciones:
        if filas and {previa, capa.id} == {"servicios", "almacen"}:
            texto, color, elems = filas[-1]
            filas[-1] = (f"{texto} · {capa.nombre}", color, elems + ts)
        else:
            filas.append((capa.nombre, capa.color, list(ts)))
        previa = capa.id
    return filas


def _esquema(s: Site, secciones: list[tuple[Capa, list[Tarjeta]]]) -> Esquema:
    """Internet arriba y una fila por capa, con cajas de igual ancho y centradas; aparte, los enlaces."""
    ancho, margen, alto_caja, paso = 1000, 150, 34, 60
    internet = Tarjeta("", "Internet", "", "", Capa("", "", "#495057"), "sin", [], None, [], [], [], [])
    filas = [("Internet", "#495057", [internet]), *_filas(secciones)]
    cajas: list[Caja] = []
    flechas: list[tuple[float, float, float, float]] = []
    etiquetas: list[tuple[float, str, str]] = []
    util = ancho - margen - 10
    centro = margen + util / 2
    for i, (texto, color, elems) in enumerate(filas):
        y = 10 + i * paso
        n = len(elems)
        w = min(150.0, (util - 8 * (n - 1)) / n)
        x0 = margen + (util - (n * w + 8 * (n - 1))) / 2
        etiquetas.append((y + alto_caja / 2, texto, color))
        for j, t in enumerate(elems):
            ip = t.ips[0] if t.ips else ""
            cajas.append(Caja(t.id, x0 + j * (w + 8), y, w, alto_caja, t.nombre, ip, t.estado, t.capa.color))
        if i:
            flechas.append((centro, y - paso + alto_caja + 2, centro, y - 2))
    por_id = {c.id: c for c in cajas if c.id}
    enlaces = []
    for e in s.infografia.enlaces:
        a, b = por_id.get(e.de), por_id.get(e.a)
        if a is None or b is None:
            continue
        if a.y == b.y:  # misma fila: arco por debajo de las cajas, que no tapa las de en medio
            izq, der = (a, b) if a.x < b.x else (b, a)
            x1, x2, yb = izq.x + izq.w / 2, der.x + der.w / 2, a.y + a.h
            d = f"M{x1:.1f} {yb:.1f} Q{(x1 + x2) / 2:.1f} {yb + 24:.1f} {x2:.1f} {yb:.1f}"
            enlaces.append(Enlace(d, x1 + (x2 - x1) * 0.18, yb + 13, e.texto))  # el centro es de la flecha
        else:
            arr, aba = (a, b) if a.y < b.y else (b, a)
            x1, y1, x2, y2 = arr.x + arr.w / 2, arr.y + arr.h, aba.x + aba.w / 2, aba.y
            d = f"M{x1:.1f} {y1:.1f} L{x2:.1f} {y2:.1f}"
            enlaces.append(Enlace(d, (x1 + x2) / 2 + 4, (y1 + y2) / 2, e.texto))
    alto = 10 + len(filas) * paso - (paso - alto_caja) + 10
    return Esquema(ancho, alto, cajas, flechas, etiquetas, enlaces)


# --- modo compartir ---------------------------------------------------------------------------------

OCULTO = "•••"
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
_IPV6 = re.compile(r"(?<![\w:])(?:[0-9a-fA-F]{1,4}:){2,7}[0-9a-fA-F]{0,4}(?![\w:])")
_MAC = re.compile(r"(?<![\w:-])(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}(?![\w:-])")


def _nombres_privados(s: Site) -> list[str]:
    """Dominio interno, nombres de host de las URLs del sitio y literales de `compartir.ocultar`."""
    urls = [w.url for w in s.web.objetivos] + [sv.url for sv in s.servicios if "://" in sv.url]
    urls += [o.url for o in s.externos.objetivos if o.url] + [s.monitor.grafana_url]
    urls += [i.url for i in s.infografia.servicios.values() if i.url]
    nombres = {urlsplit(u).hostname or "" for u in urls}
    nombres |= {o.host for o in s.externos.objetivos if o.host}
    nombres |= {s.red.dominio, *s.infografia.compartir.ocultar}
    out = set()
    for n in nombres:
        try:
            ipaddress.ip_address(n)
        except ValueError:
            out.add(n)
    return sorted(
        out, key=lambda n: (-len(n), n)
    )  # los largos antes: «a.ejemplo.lan» antes que «ejemplo.lan»


def _limpiar(v: Any, privados: list[str]) -> Any:
    """Quita IPs, MAC y nombres privados de todo texto del contexto (recorre dataclasses, listas y dicts)."""
    if isinstance(v, str):
        for n in privados:
            v = re.sub(re.escape(n), OCULTO, v, flags=re.IGNORECASE)
        return _MAC.sub(OCULTO, _IPV6.sub(OCULTO, _IPV4.sub(OCULTO, v)))
    if dataclasses.is_dataclass(v) and not isinstance(v, type):
        return dataclasses.replace(
            v, **{f.name: _limpiar(getattr(v, f.name), privados) for f in dataclasses.fields(v)}
        )
    if isinstance(v, list):
        return [_limpiar(x, privados) for x in v]
    if isinstance(v, tuple):
        return tuple(_limpiar(x, privados) for x in v)
    return v


def _sin_enlaces(t: Tarjeta) -> Tarjeta:
    grupos = [(g, [dataclasses.replace(c, url=None, detalle="") for c in cs]) for g, cs in t.grupos]
    return dataclasses.replace(t, ips=[], grupos=grupos)


def fugas(html: str, s: Site, secretos: dict[str, str], nombres_secretos: set[str]) -> list[str]:
    """Qué dato privado queda en la versión para compartir (debe ser nada). Nunca devuelve un secreto."""
    from vigia.deploy import check_no_secrets  # noqa: PLC0415

    texto = re.sub(r"data:image/[a-z+]+;base64,[A-Za-z0-9+/=]+", "", html)  # el logo
    out = [f"IP {x}" for x in sorted(set(_IPV4.findall(texto)))]
    out += [f"IPv6 {x}" for x in sorted(set(_IPV6.findall(texto)))]
    out += [f"MAC {x}" for x in sorted(set(_MAC.findall(texto)))]
    out += [f"«{n}»" for n in _nombres_privados(s) if n.lower() in texto.lower()]
    if check_no_secrets({"html": texto.encode()}, secretos, nombres_secretos):
        out.append("el valor de un secreto del fichero de entorno")
    return out


# --- generación -------------------------------------------------------------------------------------


def _logo(site_root: Path, s: Site) -> str | None:
    if not s.branding.logo:
        return None
    ruta = site_root / s.branding.logo
    mime = "image/svg+xml" if ruta.suffix.lower() == ".svg" else "image/png"
    return f"data:{mime};base64," + base64.b64encode(ruta.read_bytes()).decode()


def _env() -> jinja2.Environment:
    return jinja2.Environment(
        loader=jinja2.FunctionLoader(_load_template),
        undefined=jinja2.StrictUndefined,
        autoescape=True,  # HTML: todo valor del sitio o de Prometheus sale escapado
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )


def _secciones(s: Site, m: Medidas) -> list[tuple[Capa, list[Tarjeta]]]:
    por_id = {c.id: c for c in capas(s)}
    todas = [_tarjeta(s, m, h, por_id, i) for i, h in enumerate(s.hosts)]
    todas += [_tarjeta_vip(s, m, v, por_id, len(s.hosts) + i) for i, v in enumerate(s.vips)]
    out = []
    for c in por_id.values():
        ts = sorted((t for t in todas if t.capa.id == c.id), key=lambda t: t.orden)
        if ts:
            out.append((c, ts))
    return out


def _indicadores(s: Site, m: Medidas) -> list[tuple[str, str]]:
    hm = list(m.hosts.values())
    almacen_total = sum(h.almacen_total or 0 for h in hm)
    almacen_libre = sum(h.almacen_libre or 0 for h in hm if h.almacen_total)
    con_exporter = [h.display_name for h in s.hosts if h.node_exporter or h.windows_exporter]
    en_marcha = sum(1 for n in con_exporter if (m.hosts.get(n) or HostMedido()).up == 1)
    sondas = [*m.servicios.values(), *m.webs.values()]
    out = [
        ("Servidores en marcha", f"{en_marcha} / {len(con_exporter)}"),
        (
            "Sondas que responden",
            f"{sum(1 for v in sondas if v >= 1)} / {len(s.servicios) + len(s.web.objetivos)}",
        ),
        ("Contenedores", str(sum(len(h.contenedores) for h in hm))),
        ("RAM total", _bytes(sum(h.ram_total or 0 for h in hm)) or "—"),
        ("Almacenamiento", _almacen(almacen_total, almacen_libre) or "—"),
    ]
    consumos = [i.consumo_w for i in s.infografia.hosts.values() if i.consumo_w is not None]
    if consumos:
        out.append(("Consumo declarado", f"≈ {sum(consumos):g} W"))
    return out


def contexto(s: Site, m: Medidas, site_root: Path, compartir: bool = False) -> dict[str, Any]:
    secciones = _secciones(s, m)
    webs = [
        Chip(w.nombre, _estado(m.webs.get(w.url)), w.url, w.url, origen_url="web", clave=w.nombre)
        for w in s.web.objetivos
        if not ((i := s.infografia.servicios.get(w.nombre)) and i.ocultar)
    ]
    if compartir:
        secciones = [(c, [_sin_enlaces(t) for t in ts]) for c, ts in secciones]
        webs = [dataclasses.replace(c, url=None, detalle="") for c in webs]
    ctx: dict[str, Any] = {
        "titulo": s.infografia.titulo or s.sitio.nombre,
        "marca": s.branding.nombre,
        "fecha": m.instante.strftime("%d-%m-%Y %H:%M"),
        "indicadores": _indicadores(s, m),
        "esquema": _esquema(s, secciones),
        "secciones": secciones,
        "webs": webs,
        "notas": list(s.infografia.notas),
        "fallos": len(m.fallos),
    }
    if compartir:
        ctx = {k: _limpiar(v, _nombres_privados(s)) for k, v in ctx.items()}
    return ctx | {
        "colores": s.branding.colores,
        "tema": s.branding.tema,
        "logo": _logo(site_root, s),
        "compartir": compartir,
        "version": __version__,
    }


def generar(s: Site, m: Medidas, site_root: Path, compartir: bool = False) -> str:
    """HTML autocontenido de la infografía; con `compartir`, sin IPs, MAC, URLs ni nombres privados."""
    return _env().get_template("infografia/infografia.html.j2").render(**contexto(s, m, site_root, compartir))


# --- huecos -----------------------------------------------------------------------------------------


def huecos(s: Site, m: Medidas) -> list[str]:
    """Lo que falta y se puede declarar en `infografia:` (para la skill vigia-infografia)."""
    out = []
    if not s.infografia.capas:
        out.append("capas: por defecto (declara `infografia.capas` para nombrarlas y ordenarlas)")
    for h in s.hosts:
        if not (h.node_exporter or h.windows_exporter):
            continue
        hm = m.hosts.get(h.display_name, HostMedido())
        ih = s.infografia.hosts.get(h.id) or InfoHost()
        if not (hm.equipo or ih.equipo):
            out.append(f"host {h.id}: sin fabricante ni modelo (infografia.hosts.{h.id}.equipo)")
        if not (hm.cpu or ih.cpu):
            out.append(f"host {h.id}: sin CPU (infografia.hosts.{h.id}.cpu o --collector.cpu.info)")
        if not ih.rol:
            out.append(f"host {h.id}: sin rol (infografia.hosts.{h.id}.rol)")
    servicios = {sv.nombre for sv in s.servicios}
    for _, ts in _secciones(s, m):
        for t in ts:
            for _, chips in t.grupos:
                for c in chips:
                    if c.categoria == "monitorizacion" and _es_propio(s, c.clave):
                        continue
                    if c.origen_url == "ip":
                        out.append(f"{t.id} · {c.clave}: enlace por IP; ¿tiene URL por nombre?")
                    elif c.url is None and c.clave in servicios:
                        out.append(f"{t.id} · {c.clave}: sin enlace")
                    if c.categoria == "otros":
                        out.append(
                            f"{t.id} · {c.clave}: en «otros» (infografia.servicios.<nombre>.categoria)"
                        )
    return out
