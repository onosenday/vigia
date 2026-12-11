"""Infografía del sitio (vigia-cmj.17, fase 1), con datos sintéticos.

Para aceptar un cambio intencionado del HTML: VIGIA_UPDATE_GOLDEN=1 uv run pytest tests/test_infografia.py
"""

from __future__ import annotations

import datetime as dt
import os
import re
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from vigia import infografia as inf
from vigia.bot.fuentes import Prometheus
from vigia.cli import app
from vigia.model import Site, load_site

from .bot_fakes import Serie, fake_http
from .conftest import EXAMPLE

GOLDEN = Path(__file__).parent / "golden" / "infografia" / "sitio-ejemplo.html"
INSTANTE = dt.datetime(2026, 12, 11, 9, 30, tzinfo=dt.UTC)
GB = 1024**3

PROM: dict[str, Serie] = {
    inf.Q_UP: [({"nombre": "Nodo 1"}, 1), ({"nombre": "nodo2"}, 1), ({"nombre": "puesto1"}, 0)],
    inf.Q_PING: [
        ({"nombre": "router"}, 1),
        ({"nombre": "VIP DNS"}, 1),
        ({"nombre": "Nodo 1"}, 1),
        ({"nombre": "nodo2"}, 1),
        ({"nombre": "NAS"}, 1),
        ({"nombre": "Impresora planta 1"}, 0),
    ],
    inf.Q_DMI: [
        ({"nombre": "Nodo 1", "sys_vendor": "Fabricante", "product_name": "Mini-PC 1"}, 1),
        (
            {
                "nombre": "nodo2",
                "sys_vendor": "To Be Filled By O.E.M.",
                "product_name": "Default string",
                "board_vendor": "Placas SA",
                "board_name": "B-100",
            },
            1,
        ),
    ],
    inf.Q_CPU: [({"nombre": "Nodo 1", "model_name": "CPU sintética 4C"}, 4)],
    inf.Q_NUCLEOS: [({"nombre": "Nodo 1"}, 4), ({"nombre": "nodo2"}, 2)],
    inf.Q_OS: [({"nombre": "Nodo 1", "pretty_name": "Debian GNU/Linux 13 (trixie)"}, 1)],
    inf.Q_KERNEL: [({"nombre": "Nodo 1", "release": "6.12.0-1-amd64"}, 1)],
    inf.Q_WIN_OS: [({"nombre": "puesto1", "product": "Windows 11 Pro"}, 1)],
    inf.Q_RAM_TOTAL: [({"nombre": "Nodo 1"}, 16 * GB), ({"nombre": "nodo2"}, 8 * GB)],
    inf.Q_RAM_LIBRE: [({"nombre": "Nodo 1"}, 4 * GB), ({"nombre": "nodo2"}, 0.5 * GB)],
    inf.Q_RAIZ_TOTAL: [({"nombre": "Nodo 1"}, 240 * GB)],
    inf.Q_RAIZ_LIBRE: [({"nombre": "Nodo 1"}, 120 * GB)],
    inf.Q_ALMACEN_TOTAL: [({"nombre": "Nodo 1"}, 740 * GB), ({"nombre": "nodo2"}, 4096 * GB)],
    inf.Q_ALMACEN_LIBRE: [({"nombre": "Nodo 1"}, 400 * GB), ({"nombre": "nodo2"}, 1024 * GB)],
    inf.Q_TEMP: [({"nombre": "Nodo 1"}, 52), ({"nombre": "nodo2"}, 81)],
    inf.Q_CARGA: [({"nombre": "Nodo 1"}, 0.8), ({"nombre": "nodo2"}, 1.9)],
    inf.Q_CONTENEDORES: [
        ({"nombre": "Nodo 1", "name": "ejm-prometheus", "image": "prom/prometheus:v3"}, 1),
        ({"nombre": "Nodo 1", "name": "ejm-grafana", "image": "grafana/grafana-oss:13"}, 1),
        ({"nombre": "Nodo 1", "name": "pihole", "image": "pihole/pihole:latest"}, 1),
        ({"nombre": "nodo2", "name": "/panel", "image": "ejemplo/<panel>:1"}, 1),
        ({"nombre": "nodo2", "name": "node-exporter", "image": "prom/node-exporter"}, 1),
    ],
    inf.Q_SERVICIOS: [({"nombre": "Panel nodo2"}, 1), ({"nombre": "DSM"}, 0), ({"nombre": "Juego"}, 1)],
    inf.Q_WEBS: [({"instance": "https://intranet.ejemplo.lan/"}, 1)],
}


def _site() -> Site:
    return load_site(EXAMPLE / "site.yaml")


def _prom(**kw: Any) -> Prometheus:
    return Prometheus("http://prometheus:9090", fake_http(prom=PROM, **kw))


def _html(prom: Prometheus | None = None) -> str:
    return inf.generar(_site(), inf.recoger(prom or _prom(), INSTANTE), EXAMPLE)


def test_recoger() -> None:
    m = inf.recoger(_prom(), INSTANTE)
    n1, n2 = m.hosts["Nodo 1"], m.hosts["nodo2"]
    assert (n1.up, n1.ping, n1.cpu, n1.nucleos) == (1, 1, "CPU sintética 4C", 4)
    assert n1.equipo == "Fabricante Mini-PC 1"
    assert n2.equipo == "Placas SA B-100"  # DMI sin rellenar: los de la placa
    assert n1.sistema == "Debian GNU/Linux 13 (trixie)" and n1.kernel == "6.12.0-1-amd64"
    assert m.hosts["puesto1"].sistema == "Windows 11 Pro"
    assert n2.contenedores == [("node-exporter", "prom/node-exporter"), ("panel", "ejemplo/<panel>:1")]
    assert m.servicios == {"Panel nodo2": 1, "DSM": 0, "Juego": 1}
    assert m.webs == {"https://intranet.ejemplo.lan/": 1}
    assert m.fallos == []


def test_consulta_caida_sigue_sin_ese_dato() -> None:
    m = inf.recoger(_prom(consulta_caida=inf.Q_TEMP), INSTANTE)
    assert m.fallos == [inf.Q_TEMP]
    assert m.hosts["Nodo 1"].temp is None and m.hosts["Nodo 1"].ram_total == 16 * GB


def test_prometheus_caido_genera_igual() -> None:
    m = inf.recoger(_prom(prom_caido=True), INSTANTE)
    assert not m.hosts and m.fallos
    html = inf.generar(_site(), m, EXAMPLE)
    assert 'class="punto ok"' not in html and "consultas sin respuesta" in html


def test_sin_prometheus() -> None:
    m = inf.recoger(None, INSTANTE)
    assert m.fallos == [] and not m.hosts
    html = inf.generar(_site(), m, EXAMPLE)
    assert html.count('class="card"') == len(_site().hosts) + len(_site().vips)
    assert 'class="medidores"' not in html


def test_capas_por_defecto(example_data: dict[str, Any]) -> None:
    del example_data["infografia"]
    s = Site.model_validate(example_data)
    capas = {h.id: inf.capa_de(s, h) for h in s.hosts}
    assert capas == {
        "router": "red",
        "nodo1": "servicios",
        "nodo2": "servicios",
        "nas1": "almacen",
        "puesto1": "servicios",
        "dc1": "servicios",
        "impresora1": "puntual",
    }
    example_data["hosts"][1]["grupo"] = "core"  # nodo1 comparte grupo con la VIP
    s2 = Site.model_validate(example_data)
    assert inf.capa_de(s2, s2.get_host("nodo1")) == "core"


def test_capas_declaradas_y_su_orden() -> None:
    s = _site()
    secciones = inf._secciones(s, inf.recoger(None, INSTANTE))
    assert [(c.id, [t.id for t in ts]) for c, ts in secciones] == [
        ("red", ["router"]),
        ("core", ["vip", "nodo1"]),
        ("servicios", ["nodo2", "dc1"]),
        ("almacen", ["nas1"]),
        ("puestos", ["puesto1", "impresora1"]),
    ]
    assert secciones[4][0].color == inf.PALETA[0]  # id sin color fijo


def test_capas_mal_declaradas(example_data: dict[str, Any]) -> None:
    from pydantic import ValidationError

    capas = example_data["infografia"]["capas"]
    capas[0]["hosts"].append("nodo1")  # también en core
    with pytest.raises(ValidationError, match="más de una capa"):
        Site.model_validate(example_data)
    capas[0]["hosts"] = ["router", "nadie"]
    with pytest.raises(ValidationError, match="host desconocido 'nadie'"):
        Site.model_validate(example_data)


def test_datos_declarados_en_la_tarjeta() -> None:
    m = inf.recoger(_prom(), INSTANTE)
    s = _site()
    n2 = inf._tarjeta(s, m, s.get_host("nodo2"))
    hw = dict(n2.hardware)
    assert hw["Equipo"] == "Placas SA B-100"  # sin declarar: lo medido
    assert hw["CPU"] == "CPU de 2 núcleos (declarada)"  # declarado: tal cual, sin añadir los núcleos
    assert hw["Discos"] == "SSD 250 GB (sistema) · HDD 4 TB (datos)"
    assert n2.rol == "Ficheros y paneles"
    assert n2.pie == ["2 contenedores", "≈ 25 W"] and n2.nota == "se puede apagar sin perder la red"
    assert ("≈ 37 W", "consumo declarado", "") in inf._indicadores(s, m)


def test_clave_imagen() -> None:
    assert inf.clave_imagen("lscr.io/linuxserver/jellyfin:10.9@sha256:abc") == "jellyfin"
    assert inf.clave_imagen("pihole/pihole") == "pihole"


def _chips(t: inf.Tarjeta) -> dict[str, list[inf.Chip]]:
    return dict(t.grupos)


def test_chips_por_categoria() -> None:
    m = inf.recoger(_prom(), INSTANTE)
    s = _site()
    n1 = _chips(inf._tarjeta(s, m, s.get_host("nodo1")))
    assert [c.nombre for c in n1["Red core"]] == ["Pi-hole"]
    assert [c.nombre for c in n1["Monitorización"]] == ["ejm-grafana", "ejm-prometheus"]
    assert list(n1) == ["Red core", "Monitorización"]  # en el orden del catálogo


def test_url_declarada_gana_y_ocultar(example_data: dict[str, Any]) -> None:
    example_data["web"]["objetivos"].append({"url": "https://ficheros.ejemplo.lan/", "nombre": "Ficheros"})
    example_data["infografia"]["servicios"]["panel"] = {"ocultar": True}
    s = Site.model_validate(example_data)
    m = inf.recoger(_prom(), INSTANTE)
    chips = {c.clave: c for _, cs in inf._tarjeta(s, m, s.get_host("nodo2")).grupos for c in cs}
    assert (chips["Panel nodo2"].url, chips["Panel nodo2"].origen_url) == (
        "https://panel.ejemplo.lan/",
        "declarada",
    )
    assert (chips["Ficheros"].url, chips["Ficheros"].origen_url) == ("https://ficheros.ejemplo.lan/", "web")
    assert "panel" not in chips  # oculto


def test_contenedor_del_mismo_producto_que_un_servicio(example_data: dict[str, Any]) -> None:
    example_data["servicios"].append({"url": "http://10.99.0.10:8081", "nombre": "Pi-hole", "host": "nodo1"})
    s = Site.model_validate(example_data)
    m = inf.recoger(_prom(), INSTANTE)
    red = _chips(inf._tarjeta(s, m, s.get_host("nodo1")))["Red core"]
    assert len(red) == 1 and red[0].detalle == "http://10.99.0.10:8081 · pihole/pihole:latest"


def test_enlaces_del_esquema() -> None:
    s = _site()
    e = inf._esquema(s, inf._secciones(s, inf.recoger(None, INSTANTE)))
    assert len(e.enlaces) == 1 and e.enlaces[0].texto == "NFS · copias"
    assert " h8 V" in e.enlaces[0].d  # misma columna: corchete por la derecha


def test_compartir_sin_datos_privados() -> None:
    s = _site()
    html = inf.generar(s, inf.recoger(_prom(), INSTANTE), EXAMPLE, compartir=True)
    sin_logo = re.sub(r"data:image/[a-z+]+;base64,[A-Za-z0-9+/=]+", "", html)
    assert not re.search(r"\d+\.\d+\.\d+\.\d+", sin_logo)
    assert (
        "ejemplo.lan" not in html
        and "puesto1" not in html
        and "href=" not in sin_logo.replace('href="#i-', "")
    )
    assert inf.fugas(html, s, {}, set()) == []
    assert 'id="b-compartir"' not in html


def test_fugas_detecta() -> None:
    s = _site()
    html = "<p>10.99.0.10 aa:bb:cc:dd:ee:ff intranet.ejemplo.lan puesto1 s3cr3t0-largo</p>"
    f = inf.fugas(html, s, {"BOT_GRAFANA_TOKEN": "s3cr3t0-largo"}, {"BOT_GRAFANA_TOKEN"})
    assert "IP 10.99.0.10" in f and "MAC aa:bb:cc:dd:ee:ff" in f
    assert "«intranet.ejemplo.lan»" in f and "«puesto1»" in f
    assert "el valor de un secreto del fichero de entorno" in f and not any("s3cr3t0" in x for x in f)


def test_huecos() -> None:
    h = inf.huecos(_site(), inf.recoger(_prom(), INSTANTE))
    assert "host nodo1: sin rol (infografia.hosts.nodo1.rol)" not in h
    assert "host dc1: sin rol (infografia.hosts.dc1.rol)" in h
    assert "vip · Juego: sin enlace" in h
    assert "nas1 · DSM: enlace por IP; ¿tiene URL por nombre?" in h
    assert not any("Panel nodo2" in x for x in h)


def test_html_escapa_lo_de_prometheus() -> None:
    html = _html()
    assert "<panel>" not in html and "ejemplo/&lt;panel&gt;:1" in html


def test_url_de_los_chips() -> None:
    html = _html()
    assert 'href="https://panel.ejemplo.lan/"' in html  # URL declarada
    assert 'href="https://10.99.0.20:5001"' in html  # la del servicio, por IP
    assert 'href="10.99.0.2:25565"' not in html  # TCP: sin enlace
    assert 'href="https://intranet.ejemplo.lan/"' in html  # web por nombre


def test_medidores_y_avisos() -> None:
    html = _html()
    assert ">12 / 16 GB<" in html  # RAM de Nodo 1
    assert '<i class="alto"' in html  # nodo2: RAM al 94 % y 81 °C


def test_autocontenido() -> None:
    html = _html()
    # sin recursos externos: ni src ni href a otros sitios salvo los enlaces de los chips
    assert not re.search(r'<(script|link|img)[^>]+(src|href)="https?://', html)
    assert 'src="data:image/svg+xml;base64,' in html


@pytest.mark.parametrize("compartir", [False, True])
def test_golden(compartir: bool) -> None:
    html = inf.generar(_site(), inf.recoger(_prom(), INSTANTE), EXAMPLE, compartir=compartir)
    golden = GOLDEN.with_name("sitio-ejemplo-compartir.html") if compartir else GOLDEN
    if os.environ.get("VIGIA_UPDATE_GOLDEN") == "1":
        golden.parent.mkdir(parents=True, exist_ok=True)
        golden.write_text(html, encoding="utf-8")
    assert html == golden.read_text(encoding="utf-8")


def test_cli_sin_prometheus(tmp_path: Path) -> None:
    out = tmp_path / "info.html"
    res = CliRunner().invoke(
        app, ["infografia", "-s", str(EXAMPLE / "site.yaml"), "--sin-prometheus", "-o", str(out)]
    )
    assert res.exit_code == 0, res.output
    assert out.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")


def test_cli_compartir_aborta_si_hay_fugas(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "c.html"
    monkeypatch.setattr(inf, "fugas", lambda *a: ["IP 10.99.0.10"])
    res = CliRunner().invoke(
        app,
        ["infografia", "-s", str(EXAMPLE / "site.yaml"), "--sin-prometheus", "--compartir", "-o", str(out)],
    )
    assert res.exit_code == 2 and "IP 10.99.0.10" in res.output
    assert not out.exists()


def test_misma_clave_sin_guiones_ni_espacios_y_chips_fusionados() -> None:
    assert inf._en_catalogo("Open WebUI", None) == ("open-webui", ("ia", "Open WebUI"))
    assert inf._en_catalogo("Pi-hole primaria", None) == ("pihole", ("red", "Pi-hole"))
    hm = inf.HostMedido(
        contenedores=[("immich-a", "ghcr.io/immich-app/immich-server:v2"), ("immich-b", "immich:1")]
    )
    grupos = dict(inf._grupos(_site(), inf.recoger(None, INSTANTE), "nodo1", hm))
    assert [c.nombre for c in grupos["Fotos y documentos"]] == ["Immich"]
    assert grupos["Fotos y documentos"][0].detalle == "ghcr.io/immich-app/immich-server:v2 · immich:1"


def test_vip_muestra_los_servicios_de_red_de_su_capa() -> None:
    secciones = dict((c.id, ts) for c, ts in inf._secciones(_site(), inf.recoger(_prom(), INSTANTE)))
    vip = next(t for t in secciones["core"] if t.id == "vip")
    grupos = dict(vip.grupos)
    assert [(c.nombre, c.detalle) for c in grupos["Red core"]] == [("Pi-hole", "Nodo 1")]
    assert [c.nombre for c in grupos["Ocio"]] == ["Juego"]
    assert vip.pie == ["IP virtual de Nodo 1"]


def test_lo_declarado_gana_a_lo_medido(example_data: dict[str, Any]) -> None:
    example_data["infografia"]["hosts"]["nodo1"] |= {
        "equipo": "Mini-PC de la oficina",
        "cpu": "CPU de 4 núcleos",
    }
    s = Site.model_validate(example_data)
    hw = dict(inf._tarjeta(s, inf.recoger(_prom(), INSTANTE), s.get_host("nodo1")).hardware)
    assert (hw["Equipo"], hw["CPU"]) == ("Mini-PC de la oficina", "CPU de 4 núcleos")


def test_consumo_entero_sin_decimales() -> None:
    assert (inf._num(2.0), inf._num(2.5), inf._num(14)) == ("2", "2,5", "14")


def test_vip_enlaza_y_no_repite_huecos(example_data: dict[str, Any]) -> None:
    example_data["servicios"].append({"url": "http://10.99.0.10:8081", "nombre": "Pi-hole", "host": "nodo1"})
    s = Site.model_validate(example_data)
    m = inf.recoger(_prom(), INSTANTE)
    vip = next(t for c, ts in inf._secciones(s, m) for t in ts if t.id == "vip")
    assert dict(vip.grupos)["Red core"][0].url == "http://10.99.0.10:8081"
    h = inf.huecos(s, m)
    assert "nodo1 · Pi-hole: enlace por IP; ¿tiene URL por nombre?" in h
    assert not any(x.startswith("vip · Pi-hole") for x in h)
