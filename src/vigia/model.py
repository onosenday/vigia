"""Modelo de un sitio (site.yaml), validado con pydantic.

Todo lo que se genera sale de aquí: si un dato no pasa la validación, no llega a ninguna plantilla.
Los secretos nunca están en el modelo: solo el nombre de la variable de entorno que los contiene.
"""

from __future__ import annotations

import ipaddress
import posixpath
import re
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import Version
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from vigia import __version__
from vigia.ciclos import FechaAviso
from vigia.ciclos import catalogo as catalogo_ciclos

# --- tipos básicos -----------------------------------------------------------------------------------

Id = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,39}$")]
"""Identificador: minúsculas, dígitos y guiones. Va a nombres de contenedor, uid y etiquetas."""

Text = Annotated[str, StringConstraints(min_length=1, max_length=80, pattern=r"^[^\x00-\x1f`$\\{}<>]*$")]
"""Texto visible (nombres, títulos): sin caracteres de control, `$`, llaves, `<>` ni barras invertidas,
para que no pueda interpretarse en compose (`${…}`), Jinja, Grafana (`${var}`) ni HTML."""

OptionalText = Annotated[str, StringConstraints(max_length=80, pattern=r"^[^\x00-\x1f`$\\{}<>]*$")]

EnvVarName = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]{1,63}$")]
"""Nombre de una variable del fichero de entorno del sitio (nunca su valor)."""

Duration = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{0,5}(ms|s|m|h|d|w|y)$")]
Port = Annotated[int, Field(ge=1, le=65535)]
Color = Annotated[str, StringConstraints(pattern=r"^#[0-9a-fA-F]{6}$")]
_FORBIDDEN_DIRS = {
    "/bin",
    "/boot",
    "/dev",
    "/etc",
    "/home",
    "/lib",
    "/lib64",
    "/opt",
    "/proc",
    "/root",
    "/run",
    "/sbin",
    "/srv",
    "/sys",
    "/tmp",  # noqa: S108 - lista de rutas prohibidas
    "/usr",
    "/var",
    "/volume1",
    "/mnt",
    "/media",
}


def _remote_path(v: str) -> str:
    """Ruta absoluta normalizada y con al menos dos niveles: sobre ella se borra y se copia como root."""
    if posixpath.normpath(v) != v or "//" in v or v.endswith("/"):
        raise ValueError(f"ruta remota no normalizada: {v!r}")
    parts = [p for p in v.split("/") if p]
    if len(parts) < 2 or any(p in (".", "..") for p in parts) or v in _FORBIDDEN_DIRS:
        raise ValueError(f"ruta remota demasiado general o peligrosa: {v!r}")
    return v


RemotePath = Annotated[
    str,
    StringConstraints(pattern=r"^/[A-Za-z0-9._/@+-]*$", max_length=255),
    AfterValidator(_remote_path),
]
Iface = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,15}$")]
_IMAGE_RE = r"^[a-z0-9][a-z0-9._/-]*(:[A-Za-z0-9._-]+)?(@sha256:[0-9a-f]{64})?$"
ImageRef = Annotated[str, StringConstraints(pattern=_IMAGE_RE)]
_UUID_RE = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
FQDN_RE = r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$"


def _ip(v: str) -> str:
    return str(ipaddress.ip_address(v))


IP = Annotated[str, AfterValidator(_ip)]


def _url(v: str) -> str:
    p = urlsplit(v)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ValueError(f"URL no válida (http/https con host): {v!r}")
    if p.username or p.password:
        raise ValueError("la URL no puede llevar usuario ni contraseña: usa una variable de entorno")
    if re.search(r"[\s\"'`$\\{}<>]", v):
        raise ValueError(f"la URL contiene caracteres no permitidos: {v!r}")
    return v


URL = Annotated[str, AfterValidator(_url)]


def _site_path(v: Path) -> Path:
    if v.is_absolute() or ".." in v.parts:
        raise ValueError(f"ruta fuera del sitio: {v} (debe ser relativa y sin '..')")
    return v


SitePath = Annotated[Path, AfterValidator(_site_path)]
"""Fichero dentro de la carpeta del sitio (assets/, devices.yaml)."""


def _host_port(v: str) -> str:
    m = re.fullmatch(r"([0-9.]+|[A-Za-z0-9.-]+):([0-9]{1,5})", v)
    if not m or not 0 < int(m.group(2)) < 65536:
        raise ValueError(f"se espera host:puerto: {v!r}")
    return v


HostPort = Annotated[str, AfterValidator(_host_port)]


class Base(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=False)


# --- perfiles por tipo de equipo -------------------------------------------------------------------


class DeviceType(StrEnum):
    linux = "linux"
    omv = "omv"
    raspbian = "raspbian"
    proxmox = "proxmox"
    synology = "synology"
    qnap = "qnap"
    truenas = "truenas"
    windows = "windows"
    router = "router"
    switch = "switch"
    ap = "ap"
    impresora = "impresora"
    sai = "sai"
    otro = "otro"


class Profile(Base):
    """Qué sabe hacer vigia con un tipo de equipo."""

    metrics: Literal["node", "windows", "snmp", "ninguna"]
    """Exporter natural del tipo: node_exporter, windows_exporter, SNMP o solo ping/HTTP."""
    snmp_module: str | None = None
    """Módulo de snmp_exporter (de su snmp.yml por defecto) si se mide por SNMP."""
    updates: Literal["apt", "syno", "ninguna"] = "ninguna"
    docker: bool = False
    """Puede alojar contenedores (y por tanto cAdvisor o la propia monitorización)."""
    ping_group: str = "servidor"


PROFILES: dict[DeviceType, Profile] = {
    DeviceType.linux: Profile(metrics="node", updates="apt", docker=True),
    DeviceType.omv: Profile(metrics="node", updates="apt", docker=True),
    DeviceType.raspbian: Profile(metrics="node", updates="apt", docker=True),
    DeviceType.proxmox: Profile(metrics="node", updates="apt"),
    DeviceType.synology: Profile(
        metrics="snmp", snmp_module="synology", updates="syno", docker=True, ping_group="nas"
    ),
    DeviceType.qnap: Profile(metrics="snmp", snmp_module="if_mib", ping_group="nas"),
    DeviceType.truenas: Profile(metrics="node", ping_group="nas"),
    DeviceType.windows: Profile(metrics="windows"),
    DeviceType.router: Profile(metrics="ninguna", ping_group="red"),
    DeviceType.switch: Profile(metrics="snmp", snmp_module="if_mib", ping_group="red"),
    DeviceType.ap: Profile(metrics="ninguna", ping_group="red"),
    DeviceType.impresora: Profile(
        metrics="snmp", snmp_module="printer_mib,hrDevice,vigia_impresora", ping_group="perifericos"
    ),
    DeviceType.sai: Profile(metrics="snmp", snmp_module="ups_mib", ping_group="perifericos"),
    DeviceType.otro: Profile(metrics="ninguna", ping_group="otros"),
}


# --- branding ---------------------------------------------------------------------------------------


class Colors(Base):
    primario: Color = "#1f6feb"
    acento: Color = "#f59e0b"


class Branding(Base):
    nombre: Text
    """Nombre corto del sitio en asuntos de alertas, portada e informes (Oficina, Sede…)."""
    prefijo_titulo: OptionalText = ""
    """Se antepone al título de cada panel ("Oficina · ")."""
    carpeta: Text
    """Carpeta de Grafana donde se provisionan los paneles."""
    uid_prefijo: Id
    """Prefijo de los uid de los paneles (`<prefijo>-servidores`); cambiarlo rompe los enlaces guardados."""
    tag: Text
    """Tag de los paneles y nombre del proveedor de provisioning."""
    colores: Colors = Colors()
    logo: SitePath | None = None
    favicon: SitePath | None = None
    tema: Literal["dark", "light"] = "dark"
    portada: bool = True
    """Genera el panel «Inicio» con el logo y lo pone como página de inicio de Grafana."""
    grafana: bool = True
    """Aplica el branding a Grafana: nombre de instancia, tema, logo y favicon."""


# --- hosts ------------------------------------------------------------------------------------------


class Exporter(Base):
    puerto: Port
    gestion: Literal["vigia", "externo"] = "vigia"
    """`vigia` lo despliega; `externo` ya está instalado por otro medio y solo se consulta."""


class NodeExporter(Exporter):
    textfile: bool = False
    """Lee los `.prom` de la carpeta de tareas (vigia.tareas.TEXTFILE_DIR). En `gestion: externo`, el
    administrador ya ha añadido `--collector.textfile.directory` a ese exporter."""


class SecurityEvents(Base):
    """Recuentos de eventos de seguridad de un controlador de dominio, que escribe en el textfile el script
    de docs/eventos-seguridad.md. Se avisa si en `ventana_min` hay más de los máximos."""

    bloqueos_max: int = Field(default=3, ge=0)
    """Bloqueos de cuenta (4740)."""
    fallos_max: int = Field(default=50, ge=0)
    """Fallos de credenciales (4625, 4771 y los 4776 fallidos)."""
    ventana_min: int = Field(default=15, ge=10, le=1440)
    """Ventana en minutos; al menos 10 para que entren dos lecturas del script (cada 5 min)."""


class WindowsExporter(Exporter):
    textfile: bool = False
    """Lee los `.prom` de su carpeta de textfile (por defecto, `textfile_inputs` junto al exporter); las
    tareas los escriben con el envoltorio de PowerShell de docs/tareas.md."""
    eventos_seguridad: SecurityEvents | None = None
    """Solo en controladores de dominio y con `textfile: true` (docs/eventos-seguridad.md)."""

    @model_validator(mode="after")
    def _check_events(self) -> WindowsExporter:
        if self.eventos_seguridad and not self.textfile:
            raise ValueError("eventos_seguridad necesita textfile: true en el windows_exporter")
        return self


class Snmp(Base):
    auth: Id = "por-defecto"
    """Nombre de la autenticación en `snmp.auths` del sitio."""
    modulo: str | None = None
    """Módulo de snmp_exporter; por defecto, el del perfil del tipo."""


class Updates(Base):
    usuario: Annotated[str, StringConstraints(pattern=r"^[a-z_][a-z0-9_-]{0,31}$")] = "updexp"
    intervalo_min: int | None = Field(default=None, ge=600, le=7 * 86400)
    """Segundos mínimos entre consultas (para equipos cuyos discos hibernan)."""


UserName = Annotated[str, StringConstraints(pattern=r"^[a-z_][a-z0-9_-]{0,31}$")]
StackName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,39}$")]


class SshAccess(Base):
    """Cómo entra vigia en el host para desplegar. Solo nombres de variables, nunca valores."""

    usuario: UserName
    clave: bool = True
    """Autenticación por clave SSH (BatchMode). Si es `false`, contraseña de `secreto` con sshpass."""
    secreto: EnvVarName | None = None
    sudo_secreto: list[EnvVarName] = []
    """Variables con la contraseña de sudo (se usa la primera que tenga valor); vacía = sin sudo."""

    @model_validator(mode="after")
    def _password_needs_secret(self) -> SshAccess:
        if not self.clave and not self.secreto:
            raise ValueError("ssh sin clave necesita `secreto` (variable con la contraseña)")
        return self


class DeployOMV(Base):
    adaptador: Literal["omv"]
    stack: StackName
    uuid: Annotated[str, StringConstraints(pattern=_UUID_RE)]
    dir: RemotePath | None = None
    """Carpeta del stack (la de los ficheros que monta el compose); no hace falta si solo hay body."""


class DeployCompose(Base):
    adaptador: Literal["compose"]
    dir: RemotePath
    proyecto: StackName | None = None
    """Proyecto de compose; por defecto, el de la unidad (monitor.proyecto, `<host>-agentes`…)."""


class DeploySynology(Base):
    """Container Manager de DSM: docker en /usr/local/bin y siempre con sudo."""

    adaptador: Literal["synology"]
    dir: RemotePath
    proyecto: StackName | None = None


Deploy = Annotated[DeployOMV | DeployCompose | DeploySynology, Field(discriminator="adaptador")]


class ExtraIp(Base):
    ip: IP
    nombre: Text


class PiholeHost(Base):
    url: URL
    primaria: bool = False


class Host(Base):
    id: Id
    nombre: Text | None = None
    """Nombre visible; por defecto, el id."""
    tipo: DeviceType
    ip: IP
    ips_extra: list[ExtraIp] = []
    grupo: Id | None = None
    """Grupo en el panel de ping; por defecto, el del perfil del tipo."""
    ssh_puerto: Port = 22
    ssh: SshAccess | None = None
    node_exporter: NodeExporter | None = None
    windows_exporter: WindowsExporter | None = None
    cadvisor: Exporter | None = None
    imagenes: Exporter | None = None
    """What's Up Docker: avisa de imágenes nuevas de sus contenedores (docs/imagenes.md)."""
    snmp: Snmp | None = None
    docker_root: RemotePath = "/var/lib/docker"
    discos_hibernan: bool = False
    """Sus discos duermen: solo se le sondean URLs que den 200 y con el intervalo mínimo."""
    actualizaciones: Updates | None = None
    pihole: PiholeHost | None = None
    deploy: Deploy | None = None
    """Cómo se despliegan los agentes (node_exporter, cAdvisor…) en este host."""

    @property
    def display_name(self) -> str:
        return self.nombre or self.id

    @property
    def profile(self) -> Profile:
        return PROFILES[self.tipo]

    @property
    def is_printer_snmp(self) -> bool:
        return self.tipo is DeviceType.impresora and self.snmp is not None

    @property
    def ping_group(self) -> str:
        return self.grupo or self.profile.ping_group

    @property
    def ips(self) -> list[str]:
        return [self.ip, *(e.ip for e in self.ips_extra)]

    @model_validator(mode="after")
    def _check_consistency(self) -> Host:
        p = self.profile
        if self.cadvisor and not p.docker:
            raise ValueError(f"host {self.id}: el tipo {self.tipo} no ejecuta Docker (cAdvisor)")
        if self.imagenes and not p.docker:
            raise ValueError(f"host {self.id}: el tipo {self.tipo} no ejecuta Docker (imagenes)")
        if self.windows_exporter and self.tipo is not DeviceType.windows:
            raise ValueError(f"host {self.id}: windows_exporter solo en tipo windows")
        if self.actualizaciones and p.updates == "ninguna":
            raise ValueError(f"host {self.id}: el tipo {self.tipo} no admite comprobar actualizaciones")
        return self


class Vip(Base):
    """IP virtual (keepalived, balanceador) compartida por varios hosts."""

    id: Id
    ip: IP
    nombre: Text
    grupo: Id = "core"


# --- objetivos --------------------------------------------------------------------------------------


class Ping(Base):
    """Equipo vigilado por ping. Con `host`, la IP, el nombre y el grupo salen de su ficha."""

    host: Id | None = None
    ip: IP | None = None
    nombre: Text | None = None
    grupo: Id | None = None
    alerta: bool = True
    """`false` para equipos que se apagan a propósito: se vigilan en los paneles, pero no avisan."""

    @model_validator(mode="after")
    def _check_target(self) -> Ping:
        if not self.host and not (self.ip and self.nombre):
            raise ValueError("un ping necesita `host` o bien `ip` y `nombre`")
        return self


BLACKBOX_MODULES = ("http_any", "https_interno", "minecraft", "tcp")


class Service(Base):
    """Servicio por IP:puerto (paneles de administración, APIs)."""

    url: URL | HostPort
    nombre: Text
    host: Id
    """Host (o VIP) donde corre: agrupa el servicio en los paneles."""
    modulo: Literal["http_any", "https_interno", "minecraft", "tcp"] | None = None
    """Sonda de blackbox si no es la normal (`http_any`). `tcp`: solo conecta y cierra (host:puerto)."""
    espera_200: bool = False
    """Confirmado que responde 200: obligatorio en hosts cuyos discos hibernan."""
    alerta: bool = True

    @model_validator(mode="after")
    def _check_module(self) -> Service:
        is_url = "://" in self.url
        if not is_url and self.modulo in (None, "http_any", "https_interno"):
            raise ValueError(f"servicio {self.nombre}: host:puerto necesita un módulo TCP (tcp o minecraft)")
        if is_url and self.modulo in ("minecraft", "tcp"):
            raise ValueError(f"servicio {self.nombre}: el módulo {self.modulo} va con host:puerto, no URL")
        return self


class Web(Base):
    url: URL
    nombre: Text
    alerta: bool = True


# --- objetivos externos (fuera de la red del sitio) ----------------------------------------------

SENSITIVE_PORTS: dict[int, str] = {
    21: "FTP",
    22: "SSH",
    23: "Telnet",
    135: "RPC de Windows",
    139: "NetBIOS",
    445: "SMB",
    1433: "SQL Server",
    1521: "Oracle",
    2375: "Docker",
    2376: "Docker (TLS)",
    3306: "MySQL/MariaDB",
    3389: "RDP",
    5432: "PostgreSQL",
    5900: "VNC",
    5985: "WinRM",
    5986: "WinRM (TLS)",
    6379: "Redis",
    9200: "Elasticsearch",
    11211: "Memcached",
    27017: "MongoDB",
}
"""Puertos de administración y bases de datos: un sondeo externo solo con `puertos_sensibles: true`."""
_CGNAT = ipaddress.ip_network("100.64.0.0/10")
MAX_EXTERNALS = 50
MAX_CLOSED_PORTS = 20


def _public_host(v: str) -> str:
    """IP pública o nombre DNS. Nunca IPs privadas, loopback, link-local (metadatos), CGNAT ni reservadas."""
    try:
        ip = ipaddress.ip_address(v)
    except ValueError:
        ip = None
    if ip is not None:
        if not ip.is_global or ip in _CGNAT:
            raise ValueError(f"{v}: no es una IP pública (privada, loopback, link-local, CGNAT o reservada)")
        return str(ip)
    if v == "localhost" or v.endswith((".local", ".lan", ".internal", ".home.arpa", ".localhost")):
        raise ValueError(f"{v}: es un nombre interno; los equipos de la red van en `ping`/`servicios`")
    if not re.fullmatch(FQDN_RE, v):
        raise ValueError(f"se espera una IP pública o un nombre DNS: {v!r}")
    return v


PublicHost = Annotated[str, AfterValidator(_public_host)]


def _seconds(d: str) -> float:
    m = re.fullmatch(r"([0-9]+)(ms|s|m|h|d|w|y)", d)
    assert m, d
    mult = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800, "y": 31536000}
    return int(m.group(1)) * mult[m.group(2)]


class External(Base):
    """Equipo o web fuera de la red del sitio, sondeado solo desde el monitor y hacia fuera."""

    nombre: Text
    url: URL | None = None
    """Web: código HTTP, latencia y, en https, validez y caducidad del certificado (verificación estricta)."""
    host: PublicHost | None = None
    """Equipo: ping y, si se indican, conexión TCP a `puertos` (sin enviar datos)."""
    ping: bool = True
    """`false` para equipos que filtran ICMP: se vigila solo por `puertos` (la caída, por ellos)."""
    puertos: list[Port] = []
    puertos_cerrados: list[Port] = []
    """Puertos que deben estar cerrados desde internet: «Puerto expuesto» si alguno acepta la conexión."""
    puertos_sensibles: bool = False
    """Permite sondear puertos de administración o de bases de datos (SSH, RDP, MySQL…) desde fuera."""
    alerta: bool = True

    @model_validator(mode="after")
    def _check(self) -> External:
        if (self.url is None) == (self.host is None):
            raise ValueError(f"externo {self.nombre}: indica `url` o `host` (uno de los dos)")
        if self.url is not None:
            if not self.ping:
                raise ValueError(f"externo {self.nombre}: `ping` va con `host`, no con `url`")
            for field in ("puertos", "puertos_cerrados"):
                if getattr(self, field):
                    raise ValueError(f"externo {self.nombre}: `{field}` va con `host`, no con `url`")
            _public_host(urlsplit(self.url).hostname or "")
        elif not self.ping and not self.puertos:
            raise ValueError(
                f"externo {self.nombre}: sin ping hace falta algún puerto en `puertos` para saber si cae"
            )
        if len(self.puertos_cerrados) > MAX_CLOSED_PORTS:
            raise ValueError(f"externo {self.nombre}: como mucho {MAX_CLOSED_PORTS} `puertos_cerrados`")
        both = sorted(set(self.puertos) & set(self.puertos_cerrados))
        if both:
            raise ValueError(f"externo {self.nombre}: {both} en los dos, `puertos` y `puertos_cerrados`")
        sensitive = sorted({p for p in self.puertos + self.puertos_cerrados if p in SENSITIVE_PORTS})
        if sensitive and not self.puertos_sensibles:
            names = ", ".join(f"{p} ({SENSITIVE_PORTS[p]})" for p in sensitive)
            raise ValueError(
                f"externo {self.nombre}: {names} son de administración o bases de datos; si de verdad hay "
                "que comprobarlos desde fuera, `puertos_sensibles: true` "
                "(mejor que no estén abiertos a internet)"
            )
        if len(set(self.puertos)) != len(self.puertos) or len(set(self.puertos_cerrados)) != len(
            self.puertos_cerrados
        ):
            raise ValueError(f"externo {self.nombre}: puertos repetidos")
        return self


class Externals(Base):
    intervalo: Duration = "60s"
    """Cada cuánto se sondean (mínimo 60 s: son equipos ajenos a la red)."""
    objetivos: list[External] = []

    @model_validator(mode="after")
    def _check(self) -> Externals:
        if _seconds(self.intervalo) < 60:
            raise ValueError("externos.intervalo: mínimo 60s")
        if len(self.objetivos) > MAX_EXTERNALS:
            raise ValueError(f"externos: como mucho {MAX_EXTERNALS} objetivos")
        names = [o.nombre for o in self.objetivos]
        if len(set(names)) != len(names):
            raise ValueError("externos: nombres repetidos")
        return self


class WebConfig(Base):
    ca: SitePath | None = None
    """CA interna (en assets/) para validar los certificados y medir su caducidad."""
    objetivos: list[Web] = []


class DnsServer(Base):
    ip: IP


class Dns(Base):
    consulta: Annotated[str, StringConstraints(pattern=FQDN_RE)]
    espera: IP
    servidores: list[IP]
    etiqueta_servidor: Id = "dns"


# --- módulos ----------------------------------------------------------------------------------------


class Authorization(Base):
    """Constancia de que el responsable de la red autoriza el descubrimiento activo (arp-scan, nmap)."""

    responsable: Text
    fecha: date
    referencia: Text


class Netinv(Base):
    activo: bool = False
    nmap: bool = False
    intervalo: int = Field(default=900, ge=300, le=86400)
    puerto: Port = 9877
    iface: Iface | None = None
    dispositivos: SitePath | None = None
    """devices.yaml del sitio (clasificación manual). Nunca entra en el paquete."""
    autorizacion: Authorization | None = None
    nombres_anunciados: bool = True
    """false: no recoge ni exporta los nombres que anuncian los aparatos (pueden ser de personas)."""
    escucha: IP | None = None
    """IP del host en la que sirve /metrics y /devices.json; por defecto, la del monitor."""

    @model_validator(mode="after")
    def _check_authorized(self) -> Netinv:
        if self.activo and self.autorizacion is None:
            raise ValueError("netinv activo exige `autorizacion` (responsable, fecha y referencia)")
        return self

    @field_validator("escucha")
    @classmethod
    def _check_listen(cls, v: str | None) -> str | None:
        if v is not None:
            ip = ipaddress.ip_address(v)
            if ip.is_loopback or ip.is_unspecified:
                raise ValueError(
                    f"escucha {v}: Prometheus (red de Docker) no llegaría; usa una IP del host del monitor"
                )
        return v


class PiholeExporter(Base):
    activo: bool = False
    puerto: Port = 9617
    secreto: EnvVarName | None = None
    """Variable con las contraseñas de aplicación de las Pi-hole, separadas por comas, en su orden."""


class UpdatesExporter(Base):
    activo: bool = False
    host: Id | None = None
    puerto: Port = 8099
    intervalo: int = Field(default=3600, ge=600, le=86400)
    claves: RemotePath | None = None
    """Carpeta del host con la clave SSH dedicada (montada :ro, nunca en git)."""
    deploy: Deploy | None = None


class SnmpAuth(Base):
    nombre: Id
    version: Literal["v3", "v2c"] = "v3"
    usuario: EnvVarName | None = None
    clave_auth: EnvVarName | None = None
    clave_priv: EnvVarName | None = None
    comunidad: EnvVarName | None = None
    """Todos son nombres de variables de entorno: los valores no pasan nunca por el modelo."""
    protocolo_auth: Literal["MD5", "SHA", "SHA224", "SHA256", "SHA384", "SHA512"] | None = None
    """Solo v3; por defecto SHA256. Muchos equipos (DSM, routers) solo admiten SHA (SHA-1)."""
    protocolo_priv: Literal["DES", "AES", "AES192", "AES256"] | None = None
    """Solo v3; por defecto AES."""
    contexto: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,32}$")] | None = None
    """Solo v3: contexto SNMP (context_name); sin él, hay equipos que no devuelven nada (HP: Jetdirect)."""

    @model_validator(mode="after")
    def _check_complete(self) -> SnmpAuth:
        if self.version == "v3" and not (self.usuario and self.clave_auth and self.clave_priv):
            raise ValueError(f"snmp {self.nombre}: v3 necesita usuario, clave_auth y clave_priv (authPriv)")
        if self.version == "v2c" and not self.comunidad:
            raise ValueError(f"snmp {self.nombre}: v2c necesita comunidad")
        if self.version == "v2c" and (self.protocolo_auth or self.protocolo_priv or self.contexto):
            raise ValueError(f"snmp {self.nombre}: protocolo_auth, protocolo_priv y contexto solo van en v3")
        return self


class SnmpModule(Base):
    activo: bool = False
    puerto: Port = 9116
    auths: list[SnmpAuth] = []


def _zona(v: str) -> str:
    try:
        ZoneInfo(v)
    except (ZoneInfoNotFoundError, ValueError, OSError) as e:
        raise ValueError(f"zona horaria desconocida: {v!r}") from e
    return v


Zona = Annotated[
    str,
    StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+){0,2}$"),
    AfterValidator(_zona),
]
"""Zona horaria IANA (Europe/Madrid, UTC)."""


class Proximo(Base):
    """Márgenes de `/pendientes` para lo que aún no avisa pero está cerca (más amplios que los umbrales)."""

    certificado_dias: int = Field(default=45, ge=1, le=365)
    consumible_pct: int = Field(default=30, ge=1, le=99)
    disco_pct: int = Field(default=80, ge=10, le=99)
    soporte_dias: int = Field(default=180, ge=1, le=1095)


class Bot(Base):
    """Bot de consultas por Telegram en el chat de las alertas (solo lectura)."""

    activo: bool = False
    grafana_token: EnvVarName | None = None
    """Variable con un token de cuenta de servicio de Grafana con rol Viewer (alertas activas)."""
    zona: Zona = "Europe/Madrid"
    """Zona horaria de las horas que muestra."""
    puerto: Port = 9466
    """/metrics del bot, solo en la red interna del stack."""
    proximo: Proximo = Proximo()
    decisiones: SitePath | None = None
    """decisiones.yaml del sitio: lo ya decidido sobre /pendientes (vigia.decisiones, docs/bot.md)."""


Cron = Annotated[str, StringConstraints(pattern=r"^[0-9*/,-]+( [0-9*/,-]+){4}$")]


class Imagenes(Base):
    """What's Up Docker en los hosts con `imagenes` (docs/imagenes.md)."""

    cron: Cron = "17 */6 * * *"
    """Cada cuánto consulta los registros (cada 6 h: los límites de Docker Hub sin cuenta son bajos)."""
    clave: EnvVarName | None = None
    """Variable con la contraseña del administrador (`vigia`) de su interfaz web: obligatoria desde
    What's Up Docker 9.6. Las métricas no la piden. Sin `$` en el valor (compose lo interpolaría)."""


class Modules(Base):
    blackbox: bool = True
    imagenes: Imagenes = Imagenes()
    netinv: Netinv = Netinv()
    pihole_exporter: PiholeExporter = PiholeExporter()
    updates_exporter: UpdatesExporter = UpdatesExporter()
    snmp: SnmpModule = SnmpModule()
    bot: Bot = Bot()


# --- alertas ---------------------------------------------------------------------------------------


class Telegram(Base):
    token: EnvVarName
    """Variable con el token del bot (de BotFather): un bot solo para las alertas del sitio."""
    chat_id: Annotated[str, StringConstraints(pattern=r"^-?[0-9]{1,20}$")]
    """Id numérico del chat, literal: Grafana re-tipa los `$VAR` y un número no le vale como chat id. No es
    secreto (sin el token no sirve); mejor un grupo que el chat de una persona."""


class Mail(Base):
    smtp: HostPort
    """Servidor SMTP con puerto (smtp.gmail.com:587)."""
    usuario: EnvVarName
    clave: EnvVarName
    remitente: EnvVarName
    destinatarios: EnvVarName
    """Direcciones separadas por `;`. Son datos personales: van en el fichero de entorno, no en site.yaml."""


class Thresholds(Base):
    caido: Duration = "5m"
    """Tiempo sin responder (ping, servicio, web, DNS) antes de avisar."""
    exporter_caido: Duration = "5m"
    certificado_dias: int = Field(default=15, ge=1, le=90)
    disco_pct: int = Field(default=90, ge=50, le=99)
    disco_durante: Duration = "15m"
    consumible_pct: int = Field(default=15, ge=1, le=90)
    """Consumible de impresora (tóner, tinta, tambor…) por debajo de este % → aviso."""
    soporte_dias: int = Field(default=90, ge=1, le=730)
    """Días antes del fin de soporte de un sistema en que se avisa (docs/ciclos.md)."""
    imagen_durante: Duration = "168h"
    """Tiempo con una imagen nueva (mismo tag, otro digest) sin aplicar antes de avisar: watchtower la habría
    aplicado ya; si no, el contenedor está fuera de watchtower."""
    seguridad_durante: Duration = "72h"
    """Tiempo con actualizaciones de seguridad sin aplicar antes de avisar."""
    catalogo_dias: int = Field(default=180, ge=30, le=730)
    """Antigüedad del catálogo de ciclos (de esta versión de vigia) a partir de la que se avisa."""


class Alerts(Base):
    """Alertas de Grafana con la marca del sitio. Solo infraestructura: nunca dispositivos de netinv."""

    activo: bool = False
    telegram: Telegram | None = None
    correo: Mail | None = None
    umbrales: Thresholds = Thresholds()
    repetir: Duration = "12h"
    """Cada cuánto se repite el aviso de algo que sigue fallando."""
    repetir_info: Duration = "168h"
    """Lo mismo para los avisos informativos (versión mayor nueva, catálogo viejo…)."""

    @model_validator(mode="after")
    def _check_channel(self) -> Alerts:
        if self.activo and not (self.telegram or self.correo):
            raise ValueError("alertas activas sin canal: configura `telegram` o `correo`")
        return self

    @property
    def env_vars(self) -> list[str]:
        """Variables que necesita Grafana (secretos y datos personales), en orden estable."""
        out: list[str] = []
        if self.telegram:
            out.append(self.telegram.token)
        if self.correo:
            c = self.correo
            out += [c.usuario, c.clave, c.remitente, c.destinatarios]
        return list(dict.fromkeys(out))

    @property
    def provisioning_vars(self) -> list[str]:
        """Las que Grafana interpola (`$VAR`) en el fichero de alertas; el SMTP va por GF_SMTP_*."""
        out = [self.telegram.token] if self.telegram else []
        return out + ([self.correo.destinatarios] if self.correo else [])

    @property
    def secret_vars(self) -> list[str]:
        out = [self.telegram.token] if self.telegram else []
        return out + ([self.correo.clave] if self.correo else [])


# --- monitor y sitio --------------------------------------------------------------------------------

DEFAULT_IMAGES: dict[str, str] = {
    "grafana": "grafana/grafana",  # grafana-oss no se publica desde la 13.0.2
    "prometheus": "prom/prometheus",
    "blackbox": "prom/blackbox-exporter",
    "node_exporter": "quay.io/prometheus/node-exporter",
    "cadvisor": "ghcr.io/google/cadvisor",
    "pihole_exporter": "ekofr/pihole-exporter",
    "snmp_exporter": "prom/snmp-exporter",
    "wud": "getwud/wud",
    "socket_proxy": "tecnativa/docker-socket-proxy",
}


class Ports(Base):
    grafana: Port = 3300
    prometheus: Port = 9390


class Monitor(Base):
    host: Id
    """Host que ejecuta Prometheus, Grafana y las sondas."""
    proyecto: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,39}$")]
    """Proyecto de compose (en OMV, nombre del stack)."""
    prefijo_contenedores: Annotated[str, StringConstraints(pattern=r"^([a-z][a-z0-9-]{0,19}-)?$")] = ""
    puertos: Ports = Ports()
    retencion: Duration = "90d"
    intervalo: Duration = "30s"
    timeout: Duration = "10s"
    grafana_url: URL
    grafana_plugins: list[Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]{1,60}$")]] = []
    dns: list[IP] = []
    """Servidores DNS del contenedor de sondas (si el de Docker no resuelve los nombres internos)."""
    imagenes: dict[str, ImageRef] = {}
    watchtower: bool = False
    """Etiqueta los contenedores para que watchtower los actualice."""
    etiqueta_sitio: bool = True
    """Añade `site: <id>` a las external_labels de Prometheus (federación, alertas)."""
    deploy: Deploy | None = None
    """Cómo se despliega el stack del monitor en su host."""
    grafana_token: EnvVarName | None = None
    """Variable con un token de cuenta de servicio de Grafana (Admin) para `vigia grafana-brand`."""

    @field_validator("imagenes")
    @classmethod
    def _check_images(cls, v: dict[str, str]) -> dict[str, str]:
        unknown = set(v) - set(DEFAULT_IMAGES)
        if unknown:
            raise ValueError(f"imágenes desconocidas: {sorted(unknown)}")
        return v

    def image(self, name: str) -> str:
        return self.imagenes.get(name, DEFAULT_IMAGES[name])


Cidr = Annotated[str, AfterValidator(lambda v: str(ipaddress.ip_network(v)))]


class ExtraSubnet(Base):
    red: Cidr
    nombre: Text


class Network(Base):
    subred: Cidr
    """Subred principal: la del host del monitor (netinv la recorre por ARP y mDNS)."""
    subredes_extra: list[ExtraSubnet] = []
    """Otras subredes alcanzables desde el monitor (rutas, VLAN, VPN): sus equipos se vigilan igual."""
    dominio: Annotated[str, StringConstraints(pattern=r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9-]+)*$")]

    @property
    def networks(self) -> list[tuple[str, str]]:
        """(cidr, nombre) de todas las subredes, la principal primero."""
        return [(self.subred, "principal"), *((e.red, e.nombre) for e in self.subredes_extra)]

    def network_of(self, ip: str) -> str | None:
        a = ipaddress.ip_address(ip)
        return next((c for c, _ in self.networks if a in ipaddress.ip_network(c)), None)

    @model_validator(mode="after")
    def _check_subnets(self) -> Network:
        nets = [ipaddress.ip_network(c) for c, _ in self.networks]
        for i, a in enumerate(nets):
            for b in nets[i + 1 :]:
                if a.overlaps(b):
                    raise ValueError(f"subredes solapadas: {a} y {b}")
        return self


class SiteInfo(Base):
    id: Id
    nombre: Text


class Bridge(Base):
    host: Id
    id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{12}$")]
    nombre: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")]


class Tarea(Base):
    """Tarea programada que deja su estado en el textfile del node_exporter o windows_exporter de su host."""

    nombre: Id
    host: Id
    max_horas: int = Field(ge=1, le=744)
    """Horas máximas sin una ejecución correcta antes de avisar."""


class Ciclos(Base):
    """Ajustes del catálogo de ciclos de vida (docs/ciclos.md)."""

    fecha_aviso: dict[Id, FechaAviso] = {}
    """Por producto: qué fin de soporte cuenta (`normal` o `extendido`) en vez del del catálogo."""
    politica: dict[Id, Literal["todas"]] = {}
    """Por producto: `todas` ofrece todas las ramas aunque el catálogo siga solo la LTS."""


# --- infografía del sitio (docs/infografia.md) -------------------------------------------------------

LongText = Annotated[str, StringConstraints(min_length=1, max_length=300, pattern=r"^[^\x00-\x1f`$\\{}<>]*$")]
"""Como `Text`, pero para notas y roles de varias frases."""


class InfoCapa(Base):
    id: Id
    nombre: Text
    hosts: list[Id] = []
    """Hosts y VIPs de la capa, en este orden."""
    color: Color | None = None
    """Por defecto, el fijo de su id (red, core, servicios, almacen, puntual) o uno de la paleta."""


class InfoHost(Base):
    rol: LongText | None = None
    equipo: Text | None = None
    """Fabricante y modelo, si DMI no lo da (lo medido gana)."""
    cpu: Text | None = None
    """Si node_cpu_info no lo da (lo medido gana)."""
    discos: list[Text] = []
    gpu: Text | None = None
    consumo_w: float | None = Field(default=None, ge=0, le=100_000)
    nota: LongText | None = None


class InfoServicio(Base):
    url: URL | None = None
    """Enlace del chip: gana siempre a la URL de `web:` y a la de `servicios:`."""
    categoria: Id | None = None
    nombre: Text | None = None
    """Nombre visible en el chip."""
    ocultar: bool = False


class InfoEnlace(Base):
    de: Id
    a: Id
    texto: OptionalText = ""


class InfoCompartir(Base):
    ocultar: list[Annotated[str, StringConstraints(min_length=3, max_length=80)]] = []
    """Literales que no deben salir en la versión para compartir (nombres de equipos, de personas)."""


class Infografia(Base):
    titulo: Text | None = None
    """Por defecto, `sitio.nombre`."""
    capas: list[InfoCapa] = []
    """Por defecto: red, core (grupo de una VIP), servicios, almacén y puntual según el tipo."""
    hosts: dict[Id, InfoHost] = {}
    servicios: dict[Text, InfoServicio] = {}
    """Por nombre de servicio (`servicios:`/`web:`) o de contenedor."""
    enlaces: list[InfoEnlace] = []
    """Flechas del esquema entre hosts o VIPs."""
    notas: list[LongText] = []
    compartir: InfoCompartir = InfoCompartir()

    @model_validator(mode="after")
    def _check_capas(self) -> Infografia:
        ids = [c.id for c in self.capas]
        if len(ids) != len(set(ids)):
            raise ValueError("infografia.capas: ids repetidos")
        en = [h for c in self.capas for h in c.hosts]
        rep = sorted({h for h in en if en.count(h) > 1})
        if rep:
            raise ValueError(f"infografia.capas: hosts en más de una capa: {rep}")
        return self


class Site(Base):
    vigia: Annotated[str, StringConstraints(pattern=r"^[0-9<>=!~,. ]+$")]
    """Rango de versiones de vigia con el que se probó el sitio; con otra versión, el sitio no carga."""
    sitio: SiteInfo
    branding: Branding
    red: Network
    monitor: Monitor
    hosts: list[Host]
    """El orden de la lista es el orden de los servidores en los paneles."""
    vips: list[Vip] = []
    ping: list[Ping] = []
    servicios: list[Service] = []
    web: WebConfig = WebConfig()
    dns: Dns | None = None
    modulos: Modules = Modules()
    alertas: Alerts = Alerts()
    externos: Externals = Externals()
    """Equipos y webs fuera de la red del sitio (internet): solo sondas salientes desde el monitor."""
    bridges: list[Bridge] = []
    """Redes Docker por host (salida de `vigia bridges`), para nombrar las interfaces br-<id>."""
    tareas: list[Tarea] = []
    """Tareas programadas (copias…) vigiladas por el textfile de node_exporter o windows_exporter
    (docs/tareas.md)."""
    ciclos: Ciclos = Ciclos()
    infografia: Infografia = Infografia()
    """Datos de la infografía del sitio que no se pueden medir (docs/infografia.md)."""

    @field_validator("vigia")
    @classmethod
    def _check_version(cls, v: str) -> str:
        try:
            spec = SpecifierSet(v)
        except InvalidSpecifier:
            raise ValueError(f"rango de versiones no válido: {v!r} (p. ej. '>=0.2,<0.3')") from None
        if not spec.contains(Version(__version__), prereleases=True):
            raise ValueError(
                f"este sitio pide vigia {v} y está instalada la {__version__}: actualiza el sitio "
                "(pruébalo y sube el rango) o instala una versión compatible"
            )
        return v

    # -- consultas ------------------------------------------------------------------------------------

    def get_host(self, id_: str) -> Host:
        for h in self.hosts:
            if h.id == id_:
                return h
        raise KeyError(id_)

    @property
    def monitor_host(self) -> Host:
        return self.get_host(self.monitor.host)

    @property
    def piholes(self) -> list[Host]:
        return [h for h in self.hosts if h.pihole]

    @property
    def printers_snmp(self) -> list[Host]:
        return [h for h in self.hosts if h.is_printer_snmp and self.modulos.snmp.activo]

    def quiet_hosts(self) -> set[str]:
        """Hosts con algún ping `alerta: false` (se apagan o duermen): tampoco avisan si su exporter calla."""
        return {p.host for p in self.ping if p.host and not p.alerta}

    def resolved_pings(self) -> list[tuple[str, str, str]]:
        """(ip, nombre, grupo) de cada objetivo de ping, en el orden de `ping` (zip con él es válido)."""
        vips = {v.id: v for v in self.vips}
        out = []
        for p in self.ping:
            if p.host in vips:
                v = vips[p.host]
                out.append((v.ip, p.nombre or v.nombre, p.grupo or v.grupo))
            elif p.host:
                h = self.get_host(p.host)
                out.append((p.ip or h.ip, p.nombre or h.display_name, p.grupo or h.ping_group))
            else:
                out.append((str(p.ip), str(p.nombre), p.grupo or "otros"))
        return out

    def warnings(self) -> list[str]:
        """Riesgos que no impiden generar, pero conviene revisar."""
        out = []
        for a in self.modulos.snmp.auths:
            if a.version == "v2c":
                out.append(f"snmp {a.nombre}: v2c va en claro por la red; usa v3 si el equipo lo admite")
        p = self.monitor.puertos
        if p.grafana == 3000 or p.prometheus == 9090:
            out.append("monitor.puertos: Grafana/Prometheus en su puerto por defecto")
        for o in self.externos.objetivos:
            if o.url and o.url.startswith("http://"):
                out.append(f"externo {o.nombre}: http sin TLS; si la web tiene https, mejor esa URL")
        if self.modulos.netinv.activo and self.modulos.netinv.nmap:
            out.append("netinv con nmap: escaneo activo de puertos; confirma que la autorización lo cubre")
        u = self.modulos.updates_exporter
        if u.activo and not u.deploy:
            out.append(
                "updates_exporter sin `deploy`: Prometheus lee su /metrics.txt, que solo sirve la imagen de "
                "vigia ≥ 0.5 (despliégala antes que el monitor o salta «Exporter sin respuesta»)"
            )
        if (
            not self.monitor.imagenes.get("grafana", "").count(":")
            and self.branding.grafana
            and (self.branding.logo or self.branding.favicon)
        ):
            out.append("branding con logo/favicon y Grafana sin versión fija: puede romperse al actualizar")
        return out

    # -- validación cruzada ----------------------------------------------------------------------------

    @model_validator(mode="after")
    def _cross_validate(self) -> Site:
        errors: list[str] = []
        ids = [h.id for h in self.hosts] + [v.id for v in self.vips]
        duplicates = {i for i in ids if ids.count(i) > 1}
        if duplicates:
            errors.append(f"ids repetidos: {sorted(duplicates)}")
        ids_set = set(ids)

        ips = [ip for h in self.hosts for ip in h.ips] + [v.ip for v in self.vips]
        for ip in ips:
            if self.red.network_of(ip) is None:
                subnets = ", ".join(c for c, _ in self.red.networks)
                errors.append(f"IP {ip} fuera de las subredes del sitio ({subnets})")
        dup_ips = {i for i in ips if ips.count(i) > 1}
        if dup_ips:
            errors.append(f"IPs repetidas: {sorted(dup_ips)}")

        if self.monitor.host not in {h.id for h in self.hosts}:
            errors.append(f"monitor.host {self.monitor.host!r} no es un host")
        elif not self.monitor_host.profile.docker:
            errors.append(f"monitor.host {self.monitor.host!r} es de un tipo sin Docker")

        hosts_by_id = {h.id: h for h in self.hosts}
        for p in self.ping:
            if p.host and p.host not in ids_set:
                errors.append(f"ping: host desconocido {p.host!r}")
            elif p.host in hosts_by_id and p.ip and p.ip not in hosts_by_id[p.host].ips:
                errors.append(f"ping: {p.ip} no es una IP de {p.host}")

        for s in self.servicios:
            if s.host not in ids_set:
                errors.append(f"servicio {s.nombre}: host desconocido {s.host!r}")
            h = hosts_by_id.get(s.host)
            if h and h.discos_hibernan and not s.espera_200:
                errors.append(
                    f"servicio {s.nombre}: {h.id} hiberna sus discos; confirma que responde 200 "
                    "y marca `espera_200: true` (un 403/404 escribe en sus logs y los despierta)"
                )

        for o in self.externos.objetivos:
            target = o.host or urlsplit(o.url or "").hostname or ""
            if target == self.red.dominio or target.endswith("." + self.red.dominio):
                errors.append(
                    f"externo {o.nombre}: {target} es del dominio del sitio; va en `web` o `servicios`"
                )
            try:
                if self.red.network_of(target):
                    errors.append(f"externo {o.nombre}: {target} está en una subred del sitio")
            except ValueError:
                pass  # nombre DNS

        if self.dns:
            for ip in self.dns.servidores:
                if ip not in ips:
                    errors.append(f"dns: {ip} no es un host ni una VIP del sitio")

        m = self.modulos
        if m.pihole_exporter.activo:
            if not self.piholes:
                errors.append("pihole_exporter activo sin ningún host con `pihole`")
            if not m.pihole_exporter.secreto:
                errors.append("pihole_exporter activo sin `secreto`")
        if m.netinv.activo and self.piholes and not m.pihole_exporter.secreto:
            errors.append("netinv consulta las Pi-hole: falta modulos.pihole_exporter.secreto")
        if m.updates_exporter.activo:
            if m.updates_exporter.host not in hosts_by_id:
                errors.append("updates_exporter activo sin `host` válido")
            if not m.updates_exporter.claves:
                errors.append("updates_exporter activo sin `claves`")
        if m.bot.activo:
            if not (self.alertas.activo and self.alertas.telegram):
                errors.append(
                    "bot activo sin alertas por Telegram: usa el bot y el chat de `alertas.telegram`"
                )
            if not m.bot.grafana_token:
                errors.append("bot activo sin `grafana_token` (token de Grafana con rol Viewer)")
        for h in self.hosts:
            if h.actualizaciones and not m.updates_exporter.activo:
                errors.append(f"host {h.id}: tiene `actualizaciones` pero updates_exporter está inactivo")
            if h.snmp:
                if not m.snmp.activo:
                    errors.append(f"host {h.id}: tiene `snmp` pero el módulo snmp está inactivo")
                elif h.snmp.auth not in {a.nombre for a in m.snmp.auths}:
                    errors.append(f"host {h.id}: auth SNMP desconocida {h.snmp.auth!r}")
            if h.cadvisor and h.cadvisor.gestion == "vigia" and h.id != self.monitor.host and not h.deploy:
                errors.append(f"host {h.id}: cAdvisor gestionado por vigia necesita `deploy`")
            if (
                h.node_exporter
                and h.node_exporter.gestion == "vigia"
                and h.id != self.monitor.host
                and not h.deploy
            ):
                errors.append(f"host {h.id}: node_exporter gestionado por vigia necesita `deploy`")

        primaries = [h for h in self.piholes if h.pihole and h.pihole.primaria]
        if len(primaries) > 1:
            errors.append("solo puede haber una Pi-hole primaria")

        for b in self.bridges:
            if b.host not in hosts_by_id:
                errors.append(f"bridges: host desconocido {b.host!r}")

        # el nombre es único por host: las alertas y el panel separan por (host, tarea)
        claves = [(t.host, t.nombre) for t in self.tareas]
        for host in sorted({h for h, n in claves if claves.count((h, n)) > 1}):
            repetidas = sorted({n for h, n in claves if h == host and claves.count((h, n)) > 1})
            errors.append(f"tareas repetidas en {host}: {repetidas}")
        for t in self.tareas:
            th = hosts_by_id.get(t.host)
            if th is None:
                errors.append(f"tarea {t.nombre}: host desconocido {t.host!r}")
            elif not any(e and e.textfile for e in (th.node_exporter, th.windows_exporter)):
                errors.append(
                    f"tarea {t.nombre}: {t.host} no tiene node_exporter ni windows_exporter "
                    "con `textfile: true`"
                )
        wud = [h.id for h in self.hosts if h.imagenes and h.imagenes.gestion == "vigia"]
        if wud and not m.imagenes.clave:
            errors.append(f"hosts con `imagenes` ({', '.join(wud)}) sin `modulos.imagenes.clave`")
        desconocidos = sorted(set(self.ciclos.fecha_aviso) - set(catalogo_ciclos()))
        if desconocidos:
            errors.append(f"ciclos.fecha_aviso: productos que no están en el catálogo: {desconocidos}")
        cat = catalogo_ciclos()
        sin = sorted(p for p in self.ciclos.politica if p not in cat or cat[p].politica is None)
        if sin:
            errors.append(f"ciclos.politica: productos sin política de rama en el catálogo: {sin}")

        inf = self.infografia
        for c in inf.capas:
            for x in c.hosts:
                if x not in ids_set:
                    errors.append(f"infografia.capas {c.id}: host desconocido {x!r}")
        for x in inf.hosts:
            if x not in hosts_by_id:
                errors.append(f"infografia.hosts: host desconocido {x!r}")
        for e in inf.enlaces:
            for x in (e.de, e.a):
                if x not in ids_set:
                    errors.append(f"infografia.enlaces: host desconocido {x!r}")

        if errors:
            raise ValueError("; ".join(errors))
        return self


def load_site(path: Path) -> Site:
    """Lee y valida un site.yaml (solo `yaml.safe_load`)."""
    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if not isinstance(data, dict):
        raise ValueError(f"{path}: se esperaba un mapa YAML")
    bridges = path.parent / "bridges.yaml"
    if "bridges" not in data and bridges.exists():
        with bridges.open(encoding="utf-8") as f:
            data["bridges"] = yaml.safe_load(f) or []
    return Site.model_validate(data)
