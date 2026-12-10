"""El script de docs/eventos-seguridad.md cuenta bien con pwsh (Get-WinEvent sustituido por uno falso)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

DOC = Path(__file__).parent.parent / "docs" / "eventos-seguridad.md"

# Get-WinEvent no existe fuera de Windows: este lo imita con una lista de eventos en JSON. Filtra como el
# XPath del script (los cuatro eventos, del 4776 solo los fallidos, por encima de EventRecordID) y, sin
# coincidencias, falla con el mismo identificador de error que el de verdad.
FALSO = r"""
function Get-WinEvent {
  [CmdletBinding()] param([string]$LogName, [int]$MaxEvents, [string]$FilterXPath)
  if ($env:FALSO_ERROR) { throw 'Acceso denegado' }
  $todos = @(Get-Content -Raw -LiteralPath $env:FALSO_EVENTOS | ConvertFrom-Json)
  if ($MaxEvents) { return $todos | Sort-Object RecordId -Descending | Select-Object -First 1 }
  Set-Content -LiteralPath $env:FALSO_XPATH -Value $FilterXPath
  $desde = [long][regex]::Match($FilterXPath, 'EventRecordID>(\d+)').Groups[1].Value
  $r = @($todos | Where-Object {
    $_.RecordId -gt $desde -and ($_.Id -in 4740, 4625, 4771 -or ($_.Id -eq 4776 -and $_.Status -ne '0x0'))
  })
  if (-not $r) {
    Write-Error -Message 'No events were found' -ErrorId 'NoMatchingEventsFound' -Category ObjectNotFound
    return
  }
  $r
}
. $args[0]
"""


def _script(tmp_path: Path) -> Path:
    texto = DOC.read_text(encoding="utf-8")
    ini = texto.index("# vigia-eventos-seguridad.ps1.")
    fin = texto.index("\nMove-Item -LiteralPath $tmp -Destination $f -Force\n", ini)
    fin += len("\nMove-Item -LiteralPath $tmp -Destination $f -Force")
    script = tmp_path / "vigia-eventos-seguridad.ps1"
    script.write_text(texto[ini:fin] + "\n", encoding="utf-8")
    return script


def _valores(f: Path) -> dict[str, str]:
    return dict(linea.rsplit(" ", 1) for linea in f.read_text(encoding="utf-8").splitlines())


def _ev(record: int, id_: int, status: str = "0xc000006a") -> dict[str, Any]:
    return {"RecordId": record, "Id": id_, "Status": status}


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="sin PowerShell (pwsh)")
def test_script_eventos_seguridad(tmp_path: Path) -> None:
    script = _script(tmp_path)
    envoltorio = tmp_path / "con-falso.ps1"
    envoltorio.write_text(FALSO, encoding="utf-8")
    textfile = tmp_path / "textfile"
    textfile.mkdir()
    eventos = tmp_path / "eventos.json"
    xpath = tmp_path / "xpath.txt"
    prom = textfile / "vigia-eventos-seguridad.prom"
    env = {
        "PATH": "/usr/bin:/bin:/snap/bin",
        "HOME": str(tmp_path),
        "VIGIA_TEXTFILE_DIR": str(textfile),
        "FALSO_EVENTOS": str(eventos),
        "FALSO_XPATH": str(xpath),
    }

    def leer(lista: list[dict[str, Any]], **extra: str) -> int:
        eventos.write_text(json.dumps(lista), encoding="utf-8")
        cmd = ["pwsh", "-NoProfile", "-NonInteractive", "-File", str(envoltorio), str(script)]
        return subprocess.run(cmd, env={**env, **extra}, capture_output=True).returncode

    def cuentas() -> dict[str, str]:
        v = _valores(prom)
        return {k.split('"')[1]: n for k, n in v.items() if k.startswith("vigia_seguridad_eventos_total")}

    # primera lectura: no cuenta el histórico, empieza desde el último registro
    historico = [_ev(99, 4740), _ev(100, 4625)]
    assert leer(historico) == 0
    v = _valores(prom)
    assert cuentas() == {"4740": "0", "4625": "0", "4771": "0", "4776": "0"}
    assert v["vigia_seguridad_ultimo_registro"] == "100"
    primera = int(v["vigia_seguridad_lectura_timestamp_seconds"])
    assert primera > 0
    assert not prom.read_bytes().startswith(b"\xef\xbb\xbf")  # sin BOM

    # eventos nuevos: del 4776 solo el fallido; un evento que no cuenta mueve el último registro
    nuevos = [
        *historico,
        _ev(101, 4740),
        _ev(102, 4776, "0x0"),
        _ev(103, 4776),
        _ev(104, 4625),
        _ev(105, 4624),
    ]
    assert leer(nuevos) == 0
    assert cuentas() == {"4740": "1", "4625": "1", "4771": "0", "4776": "1"}
    assert _valores(prom)["vigia_seguridad_ultimo_registro"] == "105"
    assert "EventRecordID>100" in xpath.read_text(encoding="utf-8")
    assert "Data[@Name='Status']!='0x0'" in xpath.read_text(encoding="utf-8")

    # sin nada nuevo: los contadores siguen y la lectura se renueva
    assert leer(nuevos) == 0
    assert cuentas() == {"4740": "1", "4625": "1", "4771": "0", "4776": "1"}
    assert "EventRecordID>105" in xpath.read_text(encoding="utf-8")

    # registro vaciado: se cuenta todo lo que hay, sin bajar los contadores
    assert leer([_ev(1, 4771), _ev(2, 4740), _ev(3, 4624)]) == 0
    assert cuentas() == {"4740": "2", "4625": "1", "4771": "1", "4776": "1"}
    assert _valores(prom)["vigia_seguridad_ultimo_registro"] == "3"

    # si falla la lectura, no toca el fichero (la lectura envejece y salta «sin datos»)
    antes = prom.read_bytes()
    assert leer([], FALSO_ERROR="1") != 0
    assert prom.read_bytes() == antes
    assert [p.name for p in textfile.iterdir()] == ["vigia-eventos-seguridad.prom"]
