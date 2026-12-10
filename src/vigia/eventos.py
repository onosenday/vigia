"""Eventos de seguridad de los controladores de dominio (docs/eventos-seguridad.md).

Un script en cada DC lee del registro Security los eventos nuevos cada 5 minutos y deja en el textfile de
windows_exporter contadores acumulados, sin cuentas ni IPs (son datos personales):
  vigia_seguridad_eventos_total{evento="4740|4625|4771|4776"}  eventos vistos (del 4776, solo los fallidos)
  vigia_seguridad_lectura_timestamp_seconds                   epoch de la última lectura
La ventana y los máximos solo están en site.yaml: las expresiones usan `increase` sobre los contadores, un
término por host unido con `or`, porque cada host tiene sus propios valores.
"""

from __future__ import annotations

from collections.abc import Callable

from vigia.dashboards.base import promql_escape
from vigia.model import Host, SecurityEvents, Site

EVENTOS = "vigia_seguridad_eventos_total"
LECTURA = "vigia_seguridad_lectura_timestamp_seconds"
BLOQUEOS = "4740"
FALLOS = "4625|4771|4776"
SIN_DATOS_MIN = 30
"""Minutos sin una lectura del script antes de avisar (lee cada 5)."""


def hosts(s: Site) -> list[tuple[Host, SecurityEvents]]:
    return [
        (h, h.windows_exporter.eventos_seguridad)
        for h in s.hosts
        if h.windows_exporter and h.windows_exporter.eventos_seguridad
    ]


def _sel(h: Host) -> str:
    return f'job="windows", nombre="{promql_escape(h.display_name)}"'


def _por_host(s: Site, term: Callable[[Host, SecurityEvents], str]) -> str:
    return " or ".join(term(h, e) for h, e in hosts(s))


def _recuento(h: Host, e: SecurityEvents, eventos: str) -> str:
    return f'sum by (nombre) (increase({EVENTOS}{{{_sel(h)}, evento=~"{eventos}"}}[{e.ventana_min}m]))'


def bloqueos(s: Site) -> str:
    """Bloqueos de cuenta de cada DC en su ventana."""
    return _por_host(s, lambda h, e: _recuento(h, e, BLOQUEOS))


def fallos(s: Site) -> str:
    """Fallos de credenciales de cada DC en su ventana."""
    return _por_host(s, lambda h, e: _recuento(h, e, FALLOS))


def bloqueos_excedidos(s: Site) -> str:
    """Solo los DC por encima de `bloqueos_max`, con su recuento como valor."""
    return _por_host(s, lambda h, e: f"({_recuento(h, e, BLOQUEOS)} > {e.bloqueos_max})")


def fallos_excedidos(s: Site) -> str:
    """Solo los DC por encima de `fallos_max`, con su recuento como valor."""
    return _por_host(s, lambda h, e: f"({_recuento(h, e, FALLOS)} > {e.fallos_max})")


def sin_lectura(s: Site) -> str:
    """Minutos desde la última lectura de los DC que pasan de SIN_DATOS_MIN, o 1 si no ha leído nunca."""
    return _por_host(
        s,
        lambda h, e: (
            f"((time() - max by (nombre) ({LECTURA}{{{_sel(h)}}})) / 60 > {SIN_DATOS_MIN})"
            f" or absent({LECTURA}{{{_sel(h)}}})"
        ),
    )
