"""CLI de vigia."""

from __future__ import annotations

import dataclasses
import datetime as dt
import difflib
import json
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer
import yaml
from pydantic import ValidationError

from vigia import __version__
from vigia.bot import config as bot_cfg
from vigia.bot.decisiones import VIGENTE
from vigia.bot.fuentes import FuenteError, Prometheus, http_json
from vigia.bot.pendientes import candidatos, estado_decisiones
from vigia.build import bot_config, build_site, write_build
from vigia.decisiones import Decision, load_decisiones, quitar_entradas
from vigia.model import Site, load_site

if TYPE_CHECKING:
    from vigia.deploy import Unit

# sin variables locales en las trazas: podrían contener secretos
app = typer.Typer(
    no_args_is_help=True, help="Monitorización de redes por sitio.", pretty_exceptions_show_locals=False
)

SiteOpt = Annotated[
    Path, typer.Option("--site", "-s", help="site.yaml del sitio", exists=True, dir_okay=False)
]


@app.callback()
def main() -> None:
    """Monitorización de redes por sitio."""


@app.command()
def version() -> None:
    """Muestra la versión del paquete."""
    typer.echo(__version__)


def _load(site: Path) -> Site:
    """Lee y valida el site.yaml y, si lo declara, su decisiones.yaml (va en lo generado)."""
    try:
        s = load_site(site)
    except ValidationError as e:
        typer.echo(f"{site}: no es válido", err=True)
        for err in e.errors():
            where = ".".join(str(x) for x in err["loc"]) or "(sitio)"
            typer.echo(f"  - {where}: {err['msg']}", err=True)
        raise typer.Exit(1) from None
    except (OSError, ValueError) as e:
        typer.echo(f"{site}: {e}", err=True)
        raise typer.Exit(1) from None
    _decisiones_del_sitio(s, site)
    return s


def _decisiones_del_sitio(s: Site, site: Path) -> list[Decision]:
    rel = s.modulos.bot.decisiones
    if not rel:
        return []
    try:
        return load_decisiones(site.parent / rel, [h.display_name for h in s.hosts])
    except (OSError, ValueError) as e:
        typer.echo(f"{rel}: {e}", err=True)
        raise typer.Exit(1) from None


@app.command()
def validate(site: SiteOpt = Path("site.yaml")) -> None:
    """Valida el site.yaml."""
    s = _load(site)
    for warning in s.warnings():
        typer.echo(f"aviso: {warning}", err=True)
    extra = f", {len(_decisiones_del_sitio(s, site))} decisiones" if s.modulos.bot.decisiones else ""
    typer.echo(
        f"«{s.sitio.nombre}»: válido ({len(s.hosts)} hosts, {len(s.servicios)} servicios, "
        f"{len(s.web.objetivos)} webs, {len(s.ping)} pings{extra})"
    )


def _bot_cli(s: Site, lista: list[Decision]) -> tuple[bot_cfg.Config, str]:
    """Config del bot para consultar desde aquí el Prometheus del sitio (sin Telegram)."""
    url = f"http://{s.monitor_host.ip}:{s.monitor.puertos.prometheus}"
    cfg = bot_cfg.desde_dict(json.loads(bot_config(s, lista)), {}, sin_telegram=True)
    return dataclasses.replace(cfg, prometheus=url), url


@app.command("decisiones")
def decisiones_cmd(
    site: SiteOpt = Path("site.yaml"),
    limpiar: Annotated[bool, typer.Option("--limpiar", help="quita las obsoletas y vencidas (diff)")] = False,
    yes: Annotated[bool, typer.Option("--yes", help="con --limpiar, escribe el fichero")] = False,
) -> None:
    """Estado de las decisiones de /pendientes contra el Prometheus del sitio."""
    s = _load(site)
    rel = s.modulos.bot.decisiones
    if not rel:
        typer.echo("el sitio no declara `modulos.bot.decisiones`", err=True)
        raise typer.Exit(1)
    path = site.parent / rel
    lista = _decisiones_del_sitio(s, site)
    cfg, url = _bot_cli(s, lista)
    try:
        estados = estado_decisiones(cfg, Prometheus(url, http_json), time.time())
    except FuenteError as e:
        typer.echo(f"Prometheus ({url}) no responde o le faltan datos: {e}", err=True)
        raise typer.Exit(1) from None
    for d, est in estados:
        extra = (f" {d.ofrecido}" if d.ofrecido else "") + (
            f" (revisar {d.revisar:%d-%m-%Y})" if d.revisar else ""
        )
        typer.echo(f"[{est}] {d.seccion} · {d.host} · {d.objeto}{extra}")
    if not limpiar:
        return
    quitar = {i for i, (_, est) in enumerate(estados) if est != VIGENTE}
    if not quitar:
        typer.echo("nada que limpiar")
        return
    antes = path.read_text(encoding="utf-8")
    try:
        despues = quitar_entradas(antes, quitar)
    except ValueError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1) from None
    diff_txt = difflib.unified_diff(antes.splitlines(True), despues.splitlines(True), str(rel), str(rel))
    typer.echo("".join(diff_txt))
    if yes:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(despues, encoding="utf-8")
        os.replace(tmp, path)  # atómico: una interrupción no deja el fichero a medias
        typer.echo(f"{rel}: {len(quitar)} decisiones quitadas")
    else:
        typer.echo("(solo diff: añade --yes para escribir)")


@app.command()
def build(
    site: SiteOpt = Path("site.yaml"),
    output: Annotated[Path, typer.Option("--output", "-o", help="carpeta generada")] = Path("build"),
) -> None:
    """Genera en `build/` todo lo desplegable del sitio."""
    s = _load(site)
    content = build_site(s, site.parent)
    dest = output if output.is_absolute() else site.parent / output
    write_build(content, dest)
    typer.echo(f"«{s.sitio.nombre}»: {len(content)} ficheros en {dest}")


@app.command()
def diff(
    against: Annotated[
        Path, typer.Option("--against", "-a", help="carpeta de referencia", exists=True, file_okay=False)
    ],
    site: SiteOpt = Path("site.yaml"),
    mapping: Annotated[
        list[str] | None,
        typer.Option("--map", "-m", help="generado=referencia, para ficheros con otro nombre"),
    ] = None,
    only_common: Annotated[bool, typer.Option(help="ignora ficheros que solo estén en un lado")] = False,
) -> None:
    """Diff semántico entre lo que se generaría y una carpeta de referencia."""
    from vigia.diffing import compare, read_dir  # noqa: PLC0415

    s = _load(site)
    gen = {k: v if isinstance(v, bytes) else v.encode("utf-8") for k, v in build_site(s, site.parent).items()}
    eq = dict(x.split("=", 1) for x in (mapping or []))
    diffs = compare(gen, read_dir(against), eq)
    if only_common:
        diffs = [d for d in diffs if d.kind == "distinto"]
    for d in diffs:
        typer.echo(f"[{d.kind}] {d.path}")
        if d.detail:
            typer.echo("    " + d.detail.replace("\n", "\n    "))
    typer.echo(f"«{s.sitio.nombre}»: {len(diffs)} diferencias")
    raise typer.Exit(1 if diffs else 0)


EnvOpt = Annotated[
    Path | None,
    typer.Option(
        "--env-file",
        help="fichero de entorno del sitio (por defecto, el `.env` más cercano subiendo desde site.yaml "
        "hasta la raíz del repo)",
    ),
]


def _find_env_file(site: Path) -> Path:
    """`.env` junto a site.yaml o en una carpeta superior, sin salir del repo git del sitio."""
    d = site.resolve().parent
    while True:
        candidate = d / ".env"
        if candidate.is_file():
            return candidate
        if (d / ".git").exists() or d.parent == d:
            return site.parent / ".env"
        d = d.parent


UnitArg = Annotated[str, typer.Argument(help="unidad: monitor, agentes:<host> o updates")]


def _built(s: Site, site: Path) -> dict[str, bytes]:
    return {k: v if isinstance(v, bytes) else v.encode() for k, v in build_site(s, site.parent).items()}


def _deploy_context(
    site: Path, env_file: Path | None, unit: str
) -> tuple[Site, dict[str, bytes], dict[str, str], Unit]:
    from vigia.deploy import check_no_secrets, read_env_file, secret_names, units  # noqa: PLC0415

    s = _load(site)
    built = _built(s, site)
    secrets = read_env_file(env_file or _find_env_file(site))
    leaks = check_no_secrets(built, secrets, secret_names(s))
    if leaks:
        typer.echo(f"ABORTADO: lo generado contiene el valor de un secreto en: {leaks}", err=True)
        raise typer.Exit(2)
    us = units(s, built)
    if unit not in us:
        typer.echo(f"unidad desconocida {unit!r}; hay: {', '.join(us) or 'ninguna'}", err=True)
        raise typer.Exit(1)
    return s, built, secrets, us[unit]


@app.command("units")
def list_units(site: SiteOpt = Path("site.yaml")) -> None:
    """Lista las unidades desplegables del sitio."""
    from vigia.deploy import units  # noqa: PLC0415

    s = _load(site)
    for name, u in units(s, _built(s, site)).items():
        typer.echo(f"{name:22} {u.deploy.adaptador:9} {u.host.id} ({u.host.ip})")


@app.command()
def deploy(
    unit: UnitArg,
    site: SiteOpt = Path("site.yaml"),
    env_file: EnvOpt = None,
    yes: Annotated[
        bool, typer.Option("--yes", help="aplica de verdad (sin esto solo muestra el diff)")
    ] = False,
) -> None:
    """Muestra qué cambiaría en el host y, con --yes, lo despliega (con copia de seguridad previa)."""
    _deploy(unit, site, env_file, yes)


def _deploy(unit: str, site: Path, env_file: Path | None, yes: bool, pista: bool = True) -> None:
    from vigia.deploy import RemoteError, expected, fetch_remote, run_deploy  # noqa: PLC0415
    from vigia.diffing import compare  # noqa: PLC0415

    s, built, secrets, u = _deploy_context(site, env_file, unit)
    try:
        diffs = compare(expected(u, built), fetch_remote(u, secrets))
        typer.echo(f"«{s.sitio.nombre}» · {unit} en {u.host.id}: {len(diffs)} diferencias con lo desplegado")
        for d in diffs:
            typer.echo(f"[{d.kind}] {d.path}")
            if d.detail:
                typer.echo("    " + d.detail.replace("\n", "\n    "))
        if not yes:
            if pista:
                typer.echo("(solo diff: añade --yes para desplegar)")
            return
        typer.echo(run_deploy(u, built, secrets))
    except RemoteError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from None


def _fecha_revisar(texto: str, hoy: dt.date) -> dt.date:
    """dd-mm-aaaa o aaaa-mm-dd, posterior a hoy (si no, la decisión nacería vencida)."""
    for formato in ("%d-%m-%Y", "%Y-%m-%d"):
        try:
            fecha = dt.datetime.strptime(texto.strip(), formato).date()  # noqa: DTZ007 (solo la fecha)
        except ValueError:
            continue
        if fecha <= hoy:
            raise ValueError("la fecha de revisión tiene que ser posterior a hoy")
        return fecha
    raise ValueError("fecha no válida: usa dd-mm-aaaa")


@app.command()
def decidir(
    site: SiteOpt = Path("site.yaml"),
    env_file: EnvOpt = None,
    desplegar: Annotated[
        bool, typer.Option("--desplegar/--sin-desplegar", help="ofrece desplegar el monitor al terminar")
    ] = True,
) -> None:
    """Elige algo pendiente (del Prometheus del sitio) y añade la decisión a su decisiones.yaml."""
    s = _load(site)
    rel = s.modulos.bot.decisiones
    if not rel:
        typer.echo("el sitio no declara `modulos.bot.decisiones`", err=True)
        raise typer.Exit(1)
    path = site.parent / rel
    cfg, url = _bot_cli(s, _decisiones_del_sitio(s, site))
    try:
        lista = candidatos(cfg, Prometheus(url, http_json), time.time())
    except FuenteError as e:
        typer.echo(f"Prometheus ({url}) no responde o le faltan datos: {e}", err=True)
        raise typer.Exit(1) from None
    if not lista:
        typer.echo("nada pendiente sin decidir")
        return
    for i, c in enumerate(lista, 1):
        typer.echo(f"{i:>3}. [{c.seccion}] {c.texto}")
    while True:
        n = typer.prompt("¿Cuál?", type=int)
        if 1 <= n <= len(lista):
            break
        typer.echo(f"elige un número del 1 al {len(lista)}", err=True)
    c = lista[n - 1]
    motivo = typer.prompt("Motivo").strip()
    hoy = dt.date.today()  # noqa: DTZ011 (fecha local del que decide)
    obligatoria = c.ofrecido is None  # sin versión ofrecida, solo caduca por fecha
    revisar: dt.date | None = None
    while True:
        texto = typer.prompt(
            "Revisar el (dd-mm-aaaa" + (")" if obligatoria else ", vacío si no)"),
            default="",
            show_default=False,
        )
        if not texto.strip() and not obligatoria:
            break
        try:
            revisar = _fecha_revisar(texto, hoy)
            break
        except ValueError as e:
            typer.echo(str(e), err=True)
    ref = typer.prompt("Referencia (vacío si no)", default="", show_default=False).strip()
    entrada = {
        "seccion": c.seccion,
        "host": c.host,
        "objeto": c.objeto,
        "ofrecido": c.ofrecido,
        "motivo": motivo,
    }
    entrada |= {"revisar": revisar, "ref": ref or None}
    try:
        d = Decision.model_validate({k: v for k, v in entrada.items() if v is not None})
    except ValidationError as e:
        typer.echo(f"decisión no válida: {e}", err=True)
        raise typer.Exit(1) from None
    antes = path.read_text(encoding="utf-8")
    bloque = yaml.safe_dump(
        [d.model_dump(mode="json", exclude_none=True)], allow_unicode=True, sort_keys=False, width=1000
    )
    despues = antes + ("\n" if antes and not antes.endswith("\n") else "") + bloque
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(despues, encoding="utf-8")
    try:  # el fichero entero tiene que seguir siendo válido antes de sustituirlo
        load_decisiones(tmp, [h.display_name for h in s.hosts])
    except (ValueError, ValidationError) as e:
        tmp.unlink()
        typer.echo(f"no se añade: {e}", err=True)
        raise typer.Exit(1) from None
    os.replace(tmp, path)  # atómico
    typer.echo(f"añadida a {rel}:\n{bloque}")
    if desplegar:
        _deploy("monitor", site, env_file, yes=False, pista=False)
        if typer.confirm("¿Desplegar ahora el monitor?", default=False):
            _deploy("monitor", site, env_file, yes=True)
        else:
            typer.echo(f"sin desplegar: vigia deploy monitor --site {site} --yes")


@app.command()
def infografia(
    site: SiteOpt = Path("site.yaml"),
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="HTML de salida, relativo a site.yaml (infografia.html o, con --compartir, "
            "infografia-compartir.html)",
        ),
    ] = None,
    compartir: Annotated[
        bool, typer.Option("--compartir", help="sin IPs, MAC, URLs ni nombres internos, para enviar")
    ] = False,
    huecos: Annotated[
        bool, typer.Option("--huecos", help="lista lo que falta y se puede declarar en `infografia:`")
    ] = False,
    prometheus: Annotated[
        str | None, typer.Option("--prometheus", help="URL de Prometheus (por defecto, la del monitor)")
    ] = None,
    sin_prometheus: Annotated[
        bool, typer.Option("--sin-prometheus", help="solo con site.yaml: sin estado ni medidas")
    ] = False,
    env_file: EnvOpt = None,
) -> None:
    """Genera una infografía HTML autocontenida del sitio (equipos, estado, hardware y servicios)."""
    from vigia import infografia as inf  # noqa: PLC0415
    from vigia.deploy import read_env_file, secret_names  # noqa: PLC0415

    s = _load(site)
    url = prometheus or f"http://{s.monitor_host.ip}:{s.monitor.puertos.prometheus}"
    prom = None if sin_prometheus else Prometheus(url, http_json)
    m = inf.recoger(prom, dt.datetime.now().astimezone())
    if m.fallos and not m.hosts:
        typer.echo(f"aviso: Prometheus ({url}) no responde; sale sin estado ni medidas", err=True)
    elif m.fallos:
        typer.echo(f"aviso: {len(m.fallos)} consultas sin respuesta; faltan esos datos", err=True)
    nombre = "infografia-compartir.html" if compartir else "infografia.html"
    out = output or Path(nombre)
    dest = out if out.is_absolute() else site.parent / out
    html = inf.generar(s, m, site.parent, compartir=compartir)
    if compartir:
        secretos = read_env_file(env_file or _find_env_file(site))
        fugas = inf.fugas(html, s, secretos, secret_names(s))
        if fugas:
            typer.echo("ABORTADO: la versión para compartir aún contiene: " + ", ".join(fugas), err=True)
            raise typer.Exit(2)
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.write_text(html, encoding="utf-8")
    os.replace(tmp, dest)
    aviso = "sin datos privados" if compartir else "contiene IPs: no la compartas tal cual"
    typer.echo(f"«{s.sitio.nombre}»: infografía en {dest} ({aviso})")
    if huecos:
        lista = inf.huecos(s, m)
        typer.echo(f"{len(lista)} huecos:" if lista else "sin huecos")
        for h in lista:
            typer.echo(f"  - {h}")


@app.command()
def rollback(
    unit: UnitArg,
    site: SiteOpt = Path("site.yaml"),
    env_file: EnvOpt = None,
    yes: Annotated[bool, typer.Option("--yes", help="restaura de verdad")] = False,
) -> None:
    """Restaura la última copia de seguridad de la unidad en su host."""
    from vigia.deploy import RemoteError, rollback_script, run_rollback  # noqa: PLC0415

    _, _, secrets, u = _deploy_context(site, env_file, unit)
    if not yes:
        typer.echo(rollback_script(u))
        typer.echo("(solo muestra el script: añade --yes para restaurar)")
        return
    try:
        typer.echo(run_rollback(u, secrets))
    except RemoteError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from None


@app.command()
def bridges(site: SiteOpt = Path("site.yaml"), env_file: EnvOpt = None) -> None:
    """Lee las redes Docker de los hosts y las guarda en bridges.yaml (junto a site.yaml)."""
    from vigia.bridges import collect  # noqa: PLC0415
    from vigia.deploy import RemoteError, read_env_file  # noqa: PLC0415
    from vigia.render import dump_yaml  # noqa: PLC0415

    s = _load(site)
    try:
        nets = collect(s, read_env_file(env_file or _find_env_file(site)))
    except RemoteError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from None
    dest = site.parent / "bridges.yaml"
    dest.write_text(
        dump_yaml(nets, "# Redes Docker por host (salida de `vigia bridges`): nombran las br-<id>."),
        encoding="utf-8",
    )
    typer.echo(f"{len(nets)} redes en {dest}")


@app.command("grafana-brand")
def grafana_brand(
    site: SiteOpt = Path("site.yaml"),
    env_file: EnvOpt = None,
    yes: Annotated[bool, typer.Option("--yes", help="aplica el cambio")] = False,
) -> None:
    """Pone el nombre del sitio a la organización de Grafana (lo único de la marca que va por API)."""
    from vigia.deploy import read_env_file  # noqa: PLC0415
    from vigia.grafana import GrafanaError, brand  # noqa: PLC0415

    s = _load(site)
    try:
        typer.echo(brand(s, read_env_file(env_file or _find_env_file(site)), yes))
    except GrafanaError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from None


@app.command()
def descubrir(
    site: SiteOpt = Path("site.yaml"),
    fuente: Annotated[
        str, typer.Option("--fuente", help="auto (netinv si está activo), netinv o local")
    ] = "auto",
    salida: Annotated[Path, typer.Option("--salida", help="propuesta (fuera de git)")] = Path(
        "propuesta.yaml"
    ),
    yes: Annotated[bool, typer.Option("--yes", help="lanza el descubrimiento")] = False,
    subred: Annotated[str | None, typer.Option("--subred", help="solo esta subred del sitio")] = None,
) -> None:
    """Propone hosts para site.yaml a partir de lo que hay en la red (solo con autorización)."""
    from vigia.discover import discover, is_ignored, plan, render  # noqa: PLC0415

    s = _load(site)
    if fuente not in ("auto", "netinv", "local"):
        typer.echo("error: --fuente es auto, netinv o local", err=True)
        raise typer.Exit(2)
    if s.modulos.netinv.autorizacion is None:
        typer.echo(
            "ABORTADO: descubrir exige modulos.netinv.autorizacion (responsable, fecha y referencia) "
            "en site.yaml",
            err=True,
        )
        raise typer.Exit(1)
    out = salida if salida.is_absolute() else site.parent / salida
    if is_ignored(str(out.resolve()), str(out.resolve().parent)) is False:
        typer.echo(
            f"ABORTADO: {out} no está en .gitignore (la propuesta lleva nombres vistos en la red)", err=True
        )
        raise typer.Exit(1)
    if not yes:
        try:
            typer.echo(plan(s, fuente, subred))
        except ValueError as e:
            typer.echo(f"error: {e}", err=True)
            raise typer.Exit(1) from None
        return
    try:
        r = discover(s, fuente, subnet=subred)
    except (OSError, ValueError) as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from None
    out.write_text(render(s, r), encoding="utf-8")
    typer.echo(
        f"{len(r.proposals)} equipos propuestos, {r.clients} clientes sin proponer, "
        f"{r.known} ya en el sitio, {len(r.silent)} del sitio sin respuesta (fuente: {r.source}) → {out}"
    )


@app.command("new-site")
def new_site(
    dest: Annotated[Path, typer.Argument(help="carpeta del repo del sitio (se crea si no existe)")],
    id_: Annotated[str, typer.Option("--id", help="id corto del sitio (minúsculas): uid, contenedores…")],
    name: Annotated[str, typer.Option("--name", help="nombre largo («Red de la oficina»)")],
    brand: Annotated[str, typer.Option("--brand", help="marca corta para títulos y alertas («Oficina»)")],
    subnet: Annotated[str, typer.Option("--subnet", help="subred, p. ej. 10.0.0.0/24")],
    domain: Annotated[str, typer.Option("--domain", help="dominio interno, p. ej. oficina.lan")],
    monitor_ip: Annotated[
        str, typer.Option("--monitor-ip", help="IP del host que ejecutará la monitorización")
    ],
    ssh_user: Annotated[str, typer.Option("--ssh-user", help="usuario SSH de ese host")],
    monitor_id: Annotated[str, typer.Option("--monitor-id", help="id del host del monitor")] = "monitor",
    monitor_type: Annotated[
        str, typer.Option("--monitor-type", help="tipo del host (linux, omv…)")
    ] = "linux",
    sensitive: Annotated[bool, typer.Option("--sensitive", help="el sitio trata datos sensibles")] = False,
    vigia_path: Annotated[str | None, typer.Option(help="usar una copia local de vigia")] = None,
) -> None:
    """Crea el esqueleto de un sitio: site.yaml válido, CLAUDE.md, skill de vigia, .gitignore y pyproject."""
    from vigia.newsite import NewSite, create  # noqa: PLC0415

    try:
        p = NewSite(
            id=id_,
            nombre=name,
            marca=brand,
            subred=subnet,
            dominio=domain,
            monitor_id=monitor_id,
            monitor_ip=monitor_ip,
            monitor_tipo=monitor_type,
            usuario=ssh_user,
            sensible=sensitive,
            vigia_path=vigia_path,
        )
        res = create(p, dest)
    except ValidationError as e:
        for err in e.errors():
            typer.echo(f"  - {'.'.join(str(x) for x in err['loc'])}: {err['msg']}", err=True)
        raise typer.Exit(1) from None
    except (FileExistsError, ValueError) as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"sitio «{name}» creado en {res.root}: {', '.join(res.files)}")
    typer.echo("siguiente: completar hosts/servicios en site.yaml, `uv sync`, `uv run vigia validate`")


@app.command()
def skill(dest: Annotated[Path, typer.Argument(help="repo del sitio")] = Path(".")) -> None:
    """Instala o actualiza las skills de vigia para Claude Code en `.claude/skills/` del sitio."""
    from vigia.newsite import install_skill  # noqa: PLC0415

    for f in install_skill(dest):
        typer.echo(f"skill actualizada: {f}")


ciclos_app = typer.Typer(no_args_is_help=True, help="Catálogo de ciclos de vida (docs/ciclos.md).")
app.add_typer(ciclos_app, name="ciclos")


@ciclos_app.command("lista")
def ciclos_lista() -> None:
    """Productos del catálogo: ciclo de referencia y fecha de la última comprobación."""
    from vigia import ciclos  # noqa: PLC0415

    for p in ciclos.catalogo().values():
        fin = p.ultimo.fin(p.fecha_aviso)
        typer.echo(
            f"{p.producto:16} {p.nombre:16} último {p.ultimo.ciclo:7} "
            f"(soporte {fin or 'sin fecha'})  comprobado {p.comprobado}  [{p.fuente}]"
        )


@ciclos_app.command("actualizar")
def ciclos_actualizar(
    productos: Annotated[list[str] | None, typer.Argument(help="productos (por defecto, todos)")] = None,
    directorio: Annotated[
        Path | None, typer.Option("--dir", help="carpeta del catálogo (por defecto, la del paquete)")
    ] = None,
) -> None:
    """Refresca desde endoflife.date los productos que se mantienen desde allí (para el mantenedor)."""
    from vigia import ciclos  # noqa: PLC0415

    d = directorio or ciclos.CATALOGO_DIR
    cat = ciclos.cargar(d)
    desconocidos = sorted(set(productos or []) - set(cat))
    if desconocidos:
        typer.echo(f"productos desconocidos: {', '.join(desconocidos)}", err=True)
        raise typer.Exit(1)
    fallos = 0
    for p in cat.values():
        if productos and p.producto not in productos:
            continue
        if p.fuente == "manual":
            typer.echo(f"{p.producto}: a mano (comprobado {p.comprobado}; {p.referencia})")
            continue
        try:
            nuevo = ciclos.desde_endoflife(p)
        except (OSError, ValueError, KeyError) as e:
            typer.echo(f"{p.producto}: no se pudo actualizar: {e}", err=True)
            fallos += 1
            continue
        antes = {c.ciclo: c for c in p.ciclos}
        cambios = [c.ciclo for c in nuevo.ciclos if antes.get(c.ciclo) != c]
        ciclos.guardar(nuevo, d)
        typer.echo(f"{p.producto}: {len(nuevo.ciclos)} ciclos, cambian {', '.join(cambios) or 'ninguno'}")
    if fallos:
        raise typer.Exit(1)
