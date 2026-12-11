"""Infografía del sitio (vigia-cmj.17, fase 1), con datos sintéticos.

Para aceptar un cambio intencionado del HTML: VIGIA_UPDATE_GOLDEN=1 uv run pytest tests/test_infografia.py
"""

from __future__ import annotations

import datetime as dt
import os
import re
from pathlib import Path
from typing import Any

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
    assert html.count('class="tarjeta"') == len(_site().hosts) + len(_site().vips)
    assert 'class="medidores"' not in html


def test_capas_por_defecto(example_data: dict[str, Any]) -> None:
    s = _site()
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


def test_html_escapa_lo_de_prometheus() -> None:
    html = _html()
    assert "<panel>" not in html and "ejemplo/&lt;panel&gt;:1" in html


def test_url_de_los_chips() -> None:
    html = _html()
    assert 'href="http://10.99.0.11:8000"' in html  # servicio con URL
    assert 'href="10.99.0.2:25565"' not in html  # TCP: sin enlace
    assert 'href="https://intranet.ejemplo.lan/"' in html  # web por nombre


def test_medidores_y_avisos() -> None:
    html = _html()
    assert "75 % de 16.0 GB" in html  # RAM de Nodo 1
    assert 'class="medidor aviso"' in html  # nodo2: RAM al 94 % y 81 °C


def test_contenedores_de_vigia_aparte() -> None:
    m = inf.recoger(_prom(), INSTANTE)
    t = inf._tarjeta(_site(), m, _site().get_host("nodo1"))
    grupos = {g: [c.nombre for c in chips] for g, chips in t.grupos}
    assert grupos["Contenedores"] == ["pihole"]
    assert grupos["Monitorización"] == ["ejm-grafana", "ejm-prometheus"]


def test_autocontenido() -> None:
    html = _html()
    # sin recursos externos: ni src ni href a otros sitios salvo los enlaces de los chips
    assert not re.search(r'<(script|link|img)[^>]+(src|href)="https?://', html)
    assert 'src="data:image/svg+xml;base64,' in html


def test_golden() -> None:
    html = _html()
    if os.environ.get("VIGIA_UPDATE_GOLDEN") == "1":
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(html, encoding="utf-8")
    assert html == GOLDEN.read_text(encoding="utf-8")


def test_cli_sin_prometheus(tmp_path: Path) -> None:
    out = tmp_path / "info.html"
    res = CliRunner().invoke(
        app, ["infografia", "-s", str(EXAMPLE / "site.yaml"), "--sin-prometheus", "-o", str(out)]
    )
    assert res.exit_code == 0, res.output
    assert out.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")
