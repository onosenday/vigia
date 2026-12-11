from __future__ import annotations

import json
from typing import Any

from vigia.dashboards import dashboards_for
from vigia.model import Site

from .conftest import EXAMPLE


def _gen(d: dict[str, Any]) -> dict[str, dict[str, Any]]:
    s = Site.model_validate(d)
    return {k: json.loads(v) for k, v in dashboards_for(s, EXAMPLE).items()}


def test_branding_everywhere(example_data: dict[str, Any]) -> None:
    gen = _gen(example_data)
    for name, d in gen.items():
        if name == "node-exporter-full.json":  # de terceros: conserva su uid
            assert d["title"].startswith("Ejemplo · ")
            continue
        assert d["uid"].startswith("ejm-"), name
        assert d["tags"] == ["Ejemplo"], name
        if name != "inicio.json":
            assert d["title"].startswith("Ejemplo · "), name
            assert d["links"][0]["url"] == "/d/ejm-inicio"


def test_dashboards_by_capability(example_data: dict[str, Any]) -> None:
    gen = _gen(example_data)
    assert {"equipos-snmp.json", "windows.json", "dispositivos.json", "actividad.json", "inicio.json"} <= set(
        gen
    )


def test_minimal_site_probes_only(example_data: dict[str, Any]) -> None:
    d = example_data
    d["hosts"] = [{"id": "nodo1", "tipo": "linux", "ip": "10.99.0.10"}]
    d["vips"], d["servicios"], d["dns"], d["bridges"] = [], [], None, []
    d["tareas"] = []
    d.pop("externos", None)
    d.pop("infografia", None)  # nombra hosts que aquí se quitan
    d["ping"] = [{"host": "nodo1"}]
    d["modulos"] = {"blackbox": True}
    d["branding"]["portada"] = False
    gen = _gen(d)
    assert set(gen) == {"red-y-servicios.json"}
    ids = {p["id"] for p in gen["red-y-servicios.json"]["panels"]}
    assert 21 not in ids and 33 not in ids and 31 in ids and 11 in ids


def test_server_order(example_data: dict[str, Any]) -> None:
    gen = _gen(example_data)
    cpu = next(p for p in gen["servidores.json"]["panels"] if p["id"] == 2)
    assert [t["legendFormat"] for t in cpu["targets"]] == ["Nodo 1", "nodo2"]


def test_panel_tareas(example_data: dict[str, Any]) -> None:
    example_data["tareas"] = []
    assert "tareas.json" not in _gen(example_data)
    example_data["hosts"][2]["node_exporter"]["textfile"] = True
    example_data["tareas"] = [{"nombre": "copias-bd", "host": "nodo2", "max_horas": 26}]
    d = _gen(example_data)["tareas.json"]
    assert d["uid"] == "ejm-tareas" and d["title"] == "Ejemplo · Tareas"
    table = d["panels"][1]
    assert table["type"] == "table"
    exprs = [t["expr"] for t in table["targets"]]
    assert len(exprs) == 3 and "absent(" in exprs[2]
    renames = table["transformations"][1]["options"]["renameByName"]
    assert renames["nombre"] == "Host" and renames["tarea"] == "Tarea"
    assert table["options"]["sortBy"] == [{"displayName": "Host", "desc": False}]


def test_panel_de_mantenimiento(example_data: dict[str, Any]) -> None:
    d = _gen(example_data)["mantenimiento.json"]
    titulos = [p["title"] for p in d["panels"]]
    assert titulos[1:] == [
        "Versiones y soporte",
        "Actualizaciones de los hosts",
        "Imágenes nuevas",
        "Decidido",
    ]
    (dec,) = [p for p in d["panels"] if p["title"] == "Decidido"]
    assert dec["targets"][0]["expr"].endswith("(vigia_bot_decision)")
    assert dec["gridPos"]["y"] == 19  # debajo de actualizaciones e imágenes
    estados = dec["fieldConfig"]["overrides"][0]["properties"][0]["value"][0]["options"]
    assert {k: v["color"] for k, v in estados.items()} == {
        "vigente": "green",
        "obsoleta": "orange",
        "vencida": "red",
    }
    sin = dict(example_data, modulos={**example_data["modulos"], "bot": {**example_data["modulos"]["bot"]}})
    sin["modulos"]["bot"].pop("decisiones")
    assert "Decidido" not in [p["title"] for p in _gen(sin)["mantenimiento.json"]["panels"]]
    (imgs,) = [p for p in d["panels"] if p["title"] == "Imágenes nuevas"]
    assert "unless on (nombre, contenedor, remota) vigia_imagen_descartada" in json.dumps(imgs)
    for h in example_data["hosts"]:
        for k in ("node_exporter", "windows_exporter", "cadvisor", "imagenes", "actualizaciones"):
            h.pop(k, None)
    example_data["modulos"]["updates_exporter"] = {"activo": False}
    example_data["tareas"] = []
    assert "mantenimiento.json" not in _gen(example_data)
