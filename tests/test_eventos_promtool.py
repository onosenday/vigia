"""Las alertas de eventos de seguridad evaluadas por Prometheus de verdad (`promtool test rules`).

Se salta si no hay promtool; con Docker, VIGIA_PROMTOOL como en test_ciclos_promtool.py.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from vigia import alerting
from vigia.model import Site

from .test_ciclos_promtool import _promtool


def _dc(id_: str, nombre: str, **eventos: int) -> dict[str, Any]:
    return {
        "id": id_,
        "nombre": nombre,
        "tipo": "windows",
        "ip": f"10.99.0.{40 + int(id_[-1])}",
        "windows_exporter": {
            "puerto": 9182,
            "gestion": "externo",
            "textfile": True,
            "eventos_seguridad": eventos,
        },
    }


def _serie(nombre: str, metrica: str, valores: str, evento: str | None = None) -> dict[str, str]:
    ev = f', evento="{evento}"' if evento else ""
    return {"series": f'{metrica}{{job="windows", nombre="{nombre}"{ev}}}', "values": valores}


def test_alertas_de_eventos_en_prometheus(tmp_path: Path, example_data: dict[str, Any]) -> None:
    cmd = _promtool(tmp_path)
    if not cmd:
        pytest.skip("sin promtool (ver VIGIA_PROMTOOL)")
    # dc1 (el del ejemplo): 3 bloqueos y 50 fallos en 15 min; DC 2: 0 y 10 en 60 min; dc3 no lee nunca
    example_data["hosts"] += [
        _dc("dc2", "DC 2", bloqueos_max=0, fallos_max=10, ventana_min=60),
        _dc("dc3", "DC 3"),
    ]
    ops = {"gt": ">", "lt": "<"}
    exprs = {}  # cada expresión con el umbral que aplica Grafana: lo que queda es lo que avisa
    for r in alerting.security_event_rules(Site.model_validate(example_data)):
        cond = r["data"][1]["model"]["conditions"][0]["evaluator"]
        exprs[r["uid"]] = f"({r['data'][0]['model']['expr']}) {ops[cond['type']]} {cond['params'][0]}"

    total, lectura = "vigia_seguridad_eventos_total", "vigia_seguridad_lectura_timestamp_seconds"
    # una muestra cada 5 min de 0 a 60; los contadores crecen a ritmo fijo: increase da valores exactos
    series = [
        _serie("dc1", total, "0+2x12", "4740"),  # 6 en 15 min: > 3, avisa
        _serie("dc1", total, "0+5x12", "4625"),  # 15 + 15 = 30 en 15 min: <= 50, no avisa
        _serie("dc1", total, "0+5x12", "4771"),
        _serie("dc1", total, "0x12", "4776"),
        _serie("dc1", lectura, "0+300x12"),  # lee al día
        _serie("DC 2", total, "0x12", "4740"),  # 0: no pasa de 0
        _serie("DC 2", total, "0+1x12", "4776"),  # 12 en 60 min: > 10, avisa
        _serie("DC 2", lectura, "0+300x4 1200x7"),  # dejó de leer a los 20 min: 40 min sin leer
    ]
    pruebas = [
        {"expr": exprs["vigia-bloqueos-cuenta"], "eval_time": "60m", "exp_samples": [
            {"labels": '{nombre="dc1"}', "value": 6},
        ]},
        {"expr": exprs["vigia-fallos-credenciales"], "eval_time": "60m", "exp_samples": [
            {"labels": '{nombre="DC 2"}', "value": 12},
        ]},
        {"expr": exprs["vigia-eventos-seguridad-sin-datos"], "eval_time": "60m", "exp_samples": [
            {"labels": '{nombre="DC 2"}', "value": 40},
            {"labels": '{job="windows", nombre="DC 3"}', "value": 1},
        ]},
    ]  # fmt: skip
    (tmp_path / "vacio.yml").write_text("groups: []\n", encoding="utf-8")
    prueba = {
        "rule_files": ["vacio.yml"],
        "evaluation_interval": "5m",
        "tests": [{"interval": "5m", "input_series": series, "promql_expr_test": pruebas}],
    }
    (tmp_path / "prueba.yml").write_text(yaml.safe_dump(prueba, allow_unicode=True), encoding="utf-8")
    res = subprocess.run([*cmd, "test", "rules", "prueba.yml"], cwd=tmp_path, capture_output=True, text=True)  # noqa: S603
    assert res.returncode == 0, res.stdout + res.stderr
