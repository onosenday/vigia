# Eventos de seguridad de los controladores de dominio

vigia avisa cuando en un controlador de dominio hay demasiados bloqueos de cuenta o fallos de credenciales en
poco tiempo: fuerza bruta contra una VPN o un servicio que valida contra el AD, o una contraseña vieja guardada
en algún equipo que bloquea la cuenta una y otra vez.

| Evento | Qué es | Cuenta como |
|--------|--------|-------------|
| 4740 | cuenta bloqueada | bloqueo |
| 4625 | inicio de sesión fallido en el propio DC (LDAP, RDP…) | fallo |
| 4771 | fallo de preautenticación Kerberos | fallo |
| 4776 | validación NTLM, **solo las fallidas** (`Status` distinto de `0x0`) | fallo |

Un script en cada DC lee cada 5 minutos los eventos nuevos del registro Security y deja contadores en el
textfile de windows_exporter. Solo recuentos: ni cuentas ni IPs, que son datos personales y además no caben
como etiquetas en Prometheus. Quién y desde dónde se mira en el visor de eventos del DC.

## En el sitio

```yaml
hosts:
  - id: dc-1
    tipo: windows
    ip: 10.99.0.10
    windows_exporter:
      puerto: 9182
      gestion: externo
      textfile: true                # obligatorio
      eventos_seguridad: {bloqueos_max: 3, fallos_max: 50, ventana_min: 15}
```

Todos los campos tienen esos valores por defecto (`eventos_seguridad: {}` vale). `ventana_min` va de 10 a
1440: el script lee cada 5 minutos y en la ventana tienen que entrar al menos dos lecturas. La ventana y los
máximos solo están en el site.yaml: para cambiarlos basta con `vigia deploy`, sin tocar el DC.

## En cada controlador de dominio

### 1. Auditoría

Los eventos solo se registran si está activa la auditoría de errores de estas subcategorías (por GUID, para
que valga con Windows en cualquier idioma). Para comprobarlo, en PowerShell como administrador:

```powershell
auditpol /get /subcategory:'{0CCE9235-69AE-11D9-BED3-505054503030},{0CCE9215-69AE-11D9-BED3-505054503030},{0CCE9242-69AE-11D9-BED3-505054503030},{0CCE923F-69AE-11D9-BED3-505054503030}'
```

Son, por orden, administración de cuentas de usuario (4740, basta con aciertos), inicio de sesión (4625),
servicio de autenticación Kerberos (4771) y validación de credenciales (4776); las tres últimas necesitan
**errores**. Si falta alguna, actívala en la directiva de los controladores de dominio (Configuración del
equipo → Directivas → Configuración de Windows → Configuración de seguridad → Configuración de directiva de
auditoría avanzada), no con `auditpol /set`: la directiva lo pisaría.

### 2. Script

Guárdalo como `C:\ProgramData\vigia\vigia-eventos-seguridad.ps1`, en la carpeta protegida de
[tareas.md](tareas.md#en-windows) (solo SYSTEM y Administradores pueden escribir):

```powershell
# vigia-eventos-seguridad.ps1. Cuenta los eventos de seguridad nuevos del DC (como SYSTEM, cada 5 min)
# VIGIA_TEXTFILE_DIR cambia la carpeta (por defecto, la del colector textfile de windows_exporter)
$ErrorActionPreference = 'Stop'
$dir = if ($env:VIGIA_TEXTFILE_DIR) { $env:VIGIA_TEXTFILE_DIR } else { "$env:ProgramFiles\windows_exporter\textfile_inputs" }
$f = Join-Path $dir 'vigia-eventos-seguridad.prom'
$total = 'vigia_seguridad_eventos_total'
$registro = 'vigia_seguridad_ultimo_registro'
$ids = '4740', '4625', '4771', '4776'
# estado de la lectura anterior, en el propio .prom: contadores y último EventRecordID visto
$cuenta = @{}
foreach ($id in $ids) { $cuenta[$id] = [long]0 }
$ultimo = $null
foreach ($l in Get-Content -LiteralPath $f -ErrorAction SilentlyContinue) {
  if ($l -match "^$total\{evento=`"(\d+)`"\} (\d+)$" -and $cuenta.ContainsKey($Matches[1])) { $cuenta[$Matches[1]] = [long]$Matches[2] }
  elseif ($l -match "^$registro (\d+)$") { $ultimo = [long]$Matches[1] }
}
$nuevo = [long](Get-WinEvent -LogName Security -MaxEvents 1).RecordId
if ($null -eq $ultimo) {
  $ultimo = $nuevo   # primera lectura: se empieza a contar desde ahora, sin el histórico
} else {
  if ($ultimo -gt $nuevo) { $ultimo = 0 }   # registro vaciado: todo lo que hay es nuevo
  # del 4776, solo los fallidos: también se registra en cada validación NTLM correcta
  $xpath = "*[System[(EventID=4740 or EventID=4625 or EventID=4771) and EventRecordID>$ultimo]] or " +
    "*[System[EventID=4776 and EventRecordID>$ultimo] and EventData[Data[@Name='Status']!='0x0']]"
  $eventos = @()
  try { $eventos = @(Get-WinEvent -LogName Security -FilterXPath $xpath) }
  catch { if ($_.FullyQualifiedErrorId -notlike 'NoMatchingEventsFound*') { throw } }
  foreach ($e in $eventos) {
    $cuenta["$($e.Id)"]++
    if ($e.RecordId -gt $ultimo) { $ultimo = [long]$e.RecordId }
  }
  if ($nuevo -gt $ultimo) { $ultimo = $nuevo }
}
$lineas = @(foreach ($id in $ids) { "$total{evento=`"$id`"} $($cuenta[$id])" })
$lineas += "$registro $ultimo"
$lineas += "vigia_seguridad_lectura_timestamp_seconds $([DateTimeOffset]::UtcNow.ToUnixTimeSeconds())"
$tmp = Join-Path $dir ".vigia-eventos-seguridad.$PID.tmp"   # el colector solo lee *.prom
# UTF-8 sin BOM y saltos \n, el formato que espera el colector
[IO.File]::WriteAllText($tmp, ($lineas -join "`n") + "`n", [Text.UTF8Encoding]::new($false))
Move-Item -LiteralPath $tmp -Destination $f -Force
```

Si falla (sin permiso para leer el registro, por ejemplo), no reescribe el fichero: la lectura envejece y
salta «Eventos de seguridad sin datos».

### 3. Tarea programada

Como SYSTEM y cada 5 minutos (PowerShell como administrador):

```powershell
$accion = New-ScheduledTaskAction -Execute powershell.exe -Argument `
  '-NoProfile -ExecutionPolicy Bypass -File C:\ProgramData\vigia\vigia-eventos-seguridad.ps1'
$disparo = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5)
Register-ScheduledTask -TaskName 'vigia\eventos-seguridad' -Action $accion -Trigger $disparo `
  -User SYSTEM -RunLevel Highest
```

### 4. Comprobación

Tras la segunda ejecución (5 minutos), en el DC:

```powershell
Get-Content "$env:ProgramFiles\windows_exporter\textfile_inputs\vigia-eventos-seguridad.prom"
```

Debe mostrar los cuatro contadores, el último registro y la hora de la lectura. Para comprobar el filtro de
los 4776 (que cuente los fallidos y no las validaciones correctas), lanza un inicio de sesión con una
contraseña errónea contra el DC y mira que sube `vigia_seguridad_eventos_total{evento="4776"}` o el `4771`.

## Alertas y panel

| Alerta | Cuándo |
|--------|--------|
| Bloqueos de cuenta (crítica) | más de `bloqueos_max` eventos 4740 en `ventana_min` |
| Fallos de credenciales | más de `fallos_max` eventos 4625 + 4771 + 4776 fallidos en `ventana_min` |
| Eventos de seguridad sin datos | el script no ha leído en 30 minutos o no ha leído nunca (10 min): tarea sin instalar, textfile inactivo o un error del script |

Cada DC se evalúa por separado. En el panel «Equipos Windows», la fila «Eventos de seguridad» muestra los
bloqueos y los fallos de cada DC en su ventana.
