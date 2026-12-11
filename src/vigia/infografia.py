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


def _norm(texto: str) -> str:
    """Solo letras y dígitos: «Open WebUI», «open-webui» y «openwebui» son la misma clave."""
    return re.sub(r"[^a-z0-9]", "", texto.lower())


@functools.cache
def _catalogo_norm() -> dict[str, tuple[str, tuple[str, str | None]]]:
    return {_norm(k): (k, v) for k, v in catalogo().servicios.items()}


def _en_catalogo(nombre: str, imagen: str | None) -> tuple[str, tuple[str, str | None]] | None:
    """(clave, entrada) por imagen, nombre entero o una palabra del nombre, sin mirar guiones ni espacios."""
    cat = _catalogo_norm()
    candidatos = [clave_imagen(imagen)] if imagen else []
    candidatos += [nombre, *re.split(r"[\s_./()]+", nombre)]
    for c in candidatos:
        if (n := _norm(c)) in cat:
            return cat[n]
    return None


# --- capas ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Capa:
    id: str
    nombre: str
    color: str


CAPAS = (
    Capa("red", "Red", "#4b5563"),
    Capa("core", "Core", "#0e7c86"),
    Capa("servicios", "Servicios", "#c2551a"),
    Capa("almacen", "Almacén", "#7a4fc9"),
    Capa("puntual", "Puntual y periféricos", "#3b6fd1"),
)
_CAPA = {c.id: c for c in CAPAS}
PALETA = ("#b7791f", "#2f855a", "#b83280", "#2b6cb0", "#9c4221", "#4a5568")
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


def _num(v: float) -> str:
    """Una cifra decimal por debajo de 10 (salvo enteros) y ninguna por encima, con coma decimal."""
    return (f"{v:.1f}" if v < 10 and v != int(v) else f"{v:.0f}").replace(".", ",")


_UNIDADES = ("B", "KB", "MB", "GB", "TB", "PB")


def _unidad(v: float) -> tuple[float, str]:
    """(divisor, unidad) para mostrar `v` bytes."""
    div = 1.0
    for u in _UNIDADES:
        if v < 1024 * div or u == "PB":
            return div, u
        div *= 1024
    return div, "PB"  # pragma: no cover


def _bytes(v: float | None) -> str:
    if v is None:
        return ""
    div, u = _unidad(v)
    return f"{_num(v / div)} {u}"


def _usado(usado: float, total: float) -> str:
    """«1,5 / 7,6 GB»: las dos cifras en la unidad del total."""
    div, u = _unidad(total)
    return f"{_num(usado / div)} / {_num(total / div)} {u}"


def _almacen(total: float | None, libre: float | None) -> str | None:
    if not total or libre is None:
        return None
    return f"{_bytes(total)} ({100 * (total - libre) / total:.0f} %)"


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
        usado = hm.ram_total - hm.ram_libre
        p = _pct(usado, hm.ram_total)
        out.append(Medidor("RAM", p, _usado(usado, hm.ram_total), p >= UMBRAL_PCT))
    if hm.raiz_total and hm.raiz_libre is not None:
        usado = hm.raiz_total - hm.raiz_libre
        p = _pct(usado, hm.raiz_total)
        out.append(Medidor("Disco", p, _usado(usado, hm.raiz_total), p >= UMBRAL_PCT))
    if hm.temp is not None:
        p = max(0.0, min(100.0, hm.temp))
        out.append(Medidor("Temp.", p, f"{hm.temp:.0f} °C", hm.temp >= UMBRAL_TEMP))
    if hm.carga5 is not None and hm.nucleos:
        p = 100 * hm.carga5 / hm.nucleos
        out.append(Medidor("Carga", min(p, 100.0), f"{p:.0f} %", p >= UMBRAL_PCT))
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
        for k in (r[1], sv.nombre):
            if k:
                claves.setdefault(_norm(k), len(chips) - 1)
    for nombre, imagen in hm.contenedores:
        r = _chip_contenedor(s, nombre, imagen)
        if r is None:
            continue
        chip, clave = r
        i = claves.get(_norm(clave or ""), claves.get(_norm(nombre)))
        if i is not None:
            c = chips[i]
            chips[i] = dataclasses.replace(c, detalle=f"{c.detalle} · {imagen}" if c.detalle else imagen)
            continue
        chips.append(chip)
    unicos: dict[tuple[str, str], int] = {}
    fusion: list[Chip] = []
    for c in chips:
        igual = (_norm(c.nombre), c.categoria)
        if igual in unicos:
            p = fusion[unicos[igual]]
            detalle = " · ".join(x for x in (p.detalle, c.detalle) if x)
            estado = p.estado if p.estado != "sin" else c.estado
            fusion[unicos[igual]] = dataclasses.replace(p, detalle=detalle, estado=estado, url=p.url or c.url)
        else:
            unicos[igual] = len(fusion)
            fusion.append(c)
    chips = fusion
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
    nota: str | None = None
    orden: int = 0


ICONOS = {
    DeviceType.router: "router",
    DeviceType.switch: "switch",
    DeviceType.ap: "ap",
    DeviceType.impresora: "impresora",
    DeviceType.synology: "nas",
    DeviceType.qnap: "nas",
    DeviceType.truenas: "nas",
    DeviceType.raspbian: "pi",
    DeviceType.windows: "pc",
    DeviceType.sai: "sai",
    DeviceType.otro: "otro",
}
"""Icono por tipo; el resto (linux, omv, proxmox), mini-PC, y cualquiera con `gpu` declarada, GPU."""


def _tarjeta(s: Site, m: Medidas, h: Host, capas_: dict[str, Capa] | None = None, i: int = 0) -> Tarjeta:
    hm = m.hosts.get(h.display_name, HostMedido())
    ih = s.infografia.hosts.get(h.id) or InfoHost()
    # lo declarado gana: si alguien lo escribe es porque lo quiere así (DMI y cpu.info dan nombres crudos)
    cpu = ih.cpu or (f"{hm.cpu} · {hm.nucleos} núcleos" if hm.cpu and hm.nucleos else hm.cpu)
    hw = [
        (k, v)
        for k, v in (
            ("Equipo", ih.equipo or hm.equipo),
            ("CPU", cpu),
            ("Discos", " · ".join(ih.discos) or None),
            ("GPU", ih.gpu),
            (
                "Sistema",
                " · ".join(x for x in (hm.sistema, hm.kernel and f"kernel {hm.kernel}") if x) or None,
            ),
            ("Almacén", _almacen(hm.almacen_total, hm.almacen_libre)),
        )
        if v
    ]
    pie = []
    if hm.contenedores:
        pie.append(f"{len(hm.contenedores)} contenedores")
    if ih.consumo_w is not None:
        pie.append(f"≈ {_num(ih.consumo_w)} W")
    capa = (capas_ or {c.id: c for c in capas(s)})[capa_de(s, h)]
    return Tarjeta(
        id=h.id,
        nombre=h.display_name,
        tipo=str(h.tipo),
        icono="gpu" if ih.gpu else ICONOS.get(h.tipo, "minipc"),
        capa=capa,
        estado=_estado(hm.up, hm.ping),
        ips=h.ips,
        rol=ih.rol,
        hardware=hw,
        medidores=_medidores(hm),
        grupos=_grupos(s, m, h.id, hm),
        pie=pie,
        nota=ih.nota,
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
# De izquierda a derecha: Internet, y una columna por capa, cada capa un grupo con su color; servicios y
# almacén seguidas comparten columna, una encima de la otra. Las VIPs, como pastilla arriba de su grupo.

CAJA_W, CAJA_H, HUECO, MARGEN_GRUPO, TITULO_GRUPO, PASTILLA_H, ENTRE_COLUMNAS = 190, 58, 10, 12, 26, 40, 54
FILAS_MAX = 3
"""Cajas por columna dentro de un grupo antes de abrir otra columna."""


@dataclass(frozen=True)
class Caja:
    id: str
    x: float
    y: float
    w: float
    h: float
    nombre: str
    sub: str
    ip: str
    estado: str
    color: str
    neutra: bool = False
    """Equipos de red e Internet: gris."""
    punteada: bool = False
    """Capa puntual: se apaga a propósito."""
    pastilla: bool = False
    """VIP."""


@dataclass(frozen=True)
class Grupo:
    x: float
    y: float
    w: float
    h: float
    titulo: str
    color: str
    neutro: bool
    punteado: bool


@dataclass(frozen=True)
class Trazo:
    d: str
    """Trazo SVG (`path`)."""
    punteado: bool = False
    texto: str = ""
    tx: float = 0
    ty: float = 0


@dataclass(frozen=True)
class Esquema:
    ancho: int
    alto: int
    grupos: list[Grupo]
    cajas: list[Caja]
    flechas: list[Trazo]
    enlaces: list[Trazo]
    leyenda: list[tuple[str, str]]
    """(color, nombre) de cada capa."""


def _corta(texto: str, n: int) -> str:
    return texto if len(texto) <= n else texto[: n - 1].rstrip() + "…"


def _subtitulo(t: Tarjeta) -> str:
    if t.rol:
        return t.rol
    if t.grupos:
        return " · ".join(g for g, _ in t.grupos[:3])
    return t.tipo


def _columnas(secciones: list[tuple[Capa, list[Tarjeta]]]) -> list[list[tuple[Capa, list[Tarjeta]]]]:
    cols: list[list[tuple[Capa, list[Tarjeta]]]] = []
    for capa, ts in secciones:
        if cols and {cols[-1][-1][0].id, capa.id} == {"servicios", "almacen"}:
            cols[-1].append((capa, ts))
        else:
            cols.append([(capa, ts)])
    return cols


def _medida_grupo(ts: list[Tarjeta]) -> tuple[float, float, int]:
    """(ancho, alto, columnas de cajas) del grupo de una capa."""
    hosts = [t for t in ts if t.tipo != "vip"]
    vips = len(ts) - len(hosts)
    ncol = max(1, -(-len(hosts) // FILAS_MAX))
    nfil = -(-len(hosts) // ncol) if hosts else 0
    w = ncol * CAJA_W + (ncol - 1) * HUECO + 2 * MARGEN_GRUPO
    h = TITULO_GRUPO + vips * (PASTILLA_H + HUECO) + nfil * CAJA_H + max(0, nfil - 1) * HUECO + MARGEN_GRUPO
    return w, h, ncol


def _esquema(s: Site, secciones: list[tuple[Capa, list[Tarjeta]]]) -> Esquema:
    cols = _columnas(secciones)
    medidas = [[_medida_grupo(ts) for _, ts in col] for col in cols]
    altos = [sum(h for _, h, _ in col) + HUECO * (len(col) - 1) for col in medidas]
    alto = int(max([*altos, CAJA_H]) + 20)
    grupos: list[Grupo] = []
    cajas: list[Caja] = []
    flechas: list[Trazo] = []
    internet = Caja(
        "", 10, (alto - CAJA_H) / 2, 120, CAJA_H, "Internet", "", "", "sin", "#9aa1ad", neutra=True
    )
    cajas.append(internet)
    anteriores = [(internet.x + internet.w, internet.y + internet.h / 2)]
    x = internet.x + internet.w + ENTRE_COLUMNAS
    for col, med, alto_col in zip(cols, medidas, altos, strict=True):
        ancho_col = max(w for w, _, _ in med)
        y = (alto - alto_col) / 2
        entradas = []
        for (capa, ts), (w, h, ncol) in zip(col, med, strict=True):
            neutro, punteado = capa.id == "red", capa.id == "puntual"
            gx = x + (ancho_col - w) / 2
            grupos.append(Grupo(gx, y, w, h, capa.nombre.upper(), capa.color, neutro, punteado))
            entradas.append((gx, y + h / 2, punteado))
            cy = y + TITULO_GRUPO
            for v in (t for t in ts if t.tipo == "vip"):
                servicios = " · ".join(c.nombre for _, cs in v.grupos for c in cs)
                pw = w - 2 * MARGEN_GRUPO
                ip = v.ips[0] if v.ips else ""
                cajas.append(
                    Caja(
                        v.id,
                        gx + MARGEN_GRUPO,
                        cy,
                        pw,
                        PASTILLA_H,
                        v.nombre,
                        _corta(servicios, int(pw / 6.4)),
                        ip,
                        v.estado,
                        capa.color,
                        pastilla=True,
                    )
                )
                cy += PASTILLA_H + HUECO
            hosts = [t for t in ts if t.tipo != "vip"]
            nfil = -(-len(hosts) // ncol) if hosts else 0
            for i, t in enumerate(hosts):
                c, f = divmod(i, nfil)
                bx = gx + MARGEN_GRUPO + c * (CAJA_W + HUECO)
                by = cy + f * (CAJA_H + HUECO)
                ip = t.ips[0] if t.ips else ""
                cajas.append(
                    Caja(
                        t.id,
                        bx,
                        by,
                        CAJA_W,
                        CAJA_H,
                        _corta(t.nombre, 24),
                        _corta(_subtitulo(t), 32),
                        ip,
                        t.estado,
                        capa.color,
                        neutra=neutro,
                        punteada=punteado,
                    )
                )
            y += h + HUECO
        for ax, ay in anteriores:
            for ex, ey, punteado in entradas:
                flechas.append(Trazo(f"M{ax + 2:.1f} {ay:.1f} L{ex - 2:.1f} {ey:.1f}", punteado))
            if len(anteriores) > 1:
                break  # de una columna de varias capas sale una sola flecha, desde la primera
        anteriores = [(gx_ + w_, gy_ + h_ / 2) for gx_, gy_, w_, h_ in _rects(grupos[-len(col) :])][:1]
        x += ancho_col + ENTRE_COLUMNAS
    por_id = {c.id: c for c in cajas if c.id}
    enlaces = []
    for e in s.infografia.enlaces:
        a, b = por_id.get(e.de), por_id.get(e.a)
        if a is None or b is None:
            continue
        if abs(a.x - b.x) < 1:  # misma columna: corchete por la derecha, sin cruzar las cajas de en medio
            arr, aba = (a, b) if a.y < b.y else (b, a)
            x1, y1, y2 = arr.x + arr.w, arr.y + arr.h / 2, aba.y + aba.h / 2
            d = f"M{x1 + 2:.1f} {y1:.1f} h8 V{y2:.1f} h-8"
            enlaces.append(Trazo(d, True, e.texto, x1 + 14, (y1 + y2) / 2 + 4))
        else:
            izq, der = (a, b) if a.x < b.x else (b, a)
            x1, y1, x2, y2 = izq.x + izq.w, izq.y + izq.h / 2, der.x, der.y + der.h / 2
            d = f"M{x1 + 2:.1f} {y1:.1f} L{x2 - 2:.1f} {y2:.1f}"
            enlaces.append(Trazo(d, True, e.texto, (x1 + x2) / 2, (y1 + y2) / 2 - 5))
    leyenda = [(c.color, c.nombre) for c, _ in secciones]
    return Esquema(int(x - ENTRE_COLUMNAS + 10), alto, grupos, cajas, flechas, enlaces, leyenda)


def _rects(gs: list[Grupo]) -> list[tuple[float, float, float, float]]:
    return [(g.x, g.y, g.w, g.h) for g in gs]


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


def _vip_con_su_capa(vip: Tarjeta, miembros: list[Tarjeta]) -> Tarjeta:
    """La VIP muestra los servicios de red (proxy, DNS, DHCP, VPN) de los equipos de su capa, que son los que
    se alcanzan por ella, uno por producto, y en qué equipos está."""
    red: dict[str, Chip] = {}
    for m in miembros:
        for c in (c for _, cs in m.grupos for c in cs if c.categoria == "red"):
            en_cat = _en_catalogo(c.clave or c.nombre, c.detalle)
            clave = en_cat[0] if en_cat else _norm(c.nombre)
            nombre = (en_cat[1][1] if en_cat else None) or c.nombre
            previo = red.get(clave)
            if previo is None:
                red[clave] = Chip(nombre, c.estado, c.url, m.nombre, "red", c.origen_url, c.clave)
            else:
                estado = "ok" if "ok" in (previo.estado, c.estado) else previo.estado
                red[clave] = dataclasses.replace(
                    previo, estado=estado, detalle=f"{previo.detalle} · {m.nombre}", url=previo.url or c.url
                )
    grupos = list(vip.grupos)
    if red:
        propios = dict(grupos).get(catalogo().categorias["red"], [])
        grupos = [(catalogo().categorias["red"], [*red.values(), *propios])] + [
            g for g in grupos if g[0] != catalogo().categorias["red"]
        ]
    pie = ["IP virtual" + (" de " + ", ".join(m.nombre for m in miembros) if miembros else "")]
    return dataclasses.replace(vip, grupos=grupos, pie=pie)


def _secciones(s: Site, m: Medidas) -> list[tuple[Capa, list[Tarjeta]]]:
    por_id = {c.id: c for c in capas(s)}
    todas = [_tarjeta(s, m, h, por_id, i) for i, h in enumerate(s.hosts)]
    todas += [_tarjeta_vip(s, m, v, por_id, len(s.hosts) + i) for i, v in enumerate(s.vips)]
    for i, t in enumerate(todas):
        if t.tipo == "vip":
            todas[i] = _vip_con_su_capa(t, [x for x in todas if x.capa.id == t.capa.id and x.tipo != "vip"])
    out = []
    for c in por_id.values():
        ts = sorted((t for t in todas if t.capa.id == c.id), key=lambda t: t.orden)
        if ts:
            out.append((c, ts))
    return out


def _indicadores(s: Site, m: Medidas) -> list[tuple[str, str, str]]:
    """(valor, etiqueta, clase): la clase `ok`/`mal` colorea los de estado; vacía, los demás."""
    hm = list(m.hosts.values())
    almacen_total = sum(h.almacen_total or 0 for h in hm)
    almacen_libre = sum(h.almacen_libre or 0 for h in hm if h.almacen_total)
    con_exporter = [h.display_name for h in s.hosts if h.node_exporter or h.windows_exporter]
    en_marcha = sum(1 for n in con_exporter if (m.hosts.get(n) or HostMedido()).up == 1)
    sondas = [*m.servicios.values(), *m.webs.values()]
    total_sondas = len(s.servicios) + len(s.web.objetivos)
    ok_sondas = sum(1 for v in sondas if v >= 1)

    def estado(bien: int, total: int) -> str:
        return "" if not hm else ("ok" if bien == total else "mal")

    out = [
        (
            f"● {en_marcha} / {len(con_exporter)}",
            "servidores en marcha",
            estado(en_marcha, len(con_exporter)),
        ),
        (
            f"● {ok_sondas} / {total_sondas}",
            "sondas de servicios y webs responden",
            estado(ok_sondas, total_sondas),
        ),
    ]
    if hm:
        out += [
            (str(sum(len(h.contenedores) for h in hm)), "contenedores (cAdvisor)", ""),
            (_bytes(sum(h.ram_total or 0 for h in hm)), "RAM", ""),
        ]
        if almacen_total:
            pct = 100 * (almacen_total - almacen_libre) / almacen_total
            out.append((_bytes(almacen_total), f"almacén ({pct:.0f} %)", ""))
    consumos = [i.consumo_w for i in s.infografia.hosts.values() if i.consumo_w is not None]
    if consumos:
        out.append((f"≈ {_num(sum(consumos))} W", "consumo declarado", ""))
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
            propios = {sv.nombre for sv in s.servicios if sv.host == t.id}
            for _, chips in t.grupos:
                for c in chips:
                    if t.tipo == "vip" and c.clave not in propios:
                        continue  # servicio de un equipo de la capa: su hueco ya sale en ese equipo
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
