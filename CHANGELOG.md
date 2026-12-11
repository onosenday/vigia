# Cambios

## 0.5.11 (2026-12-11)

Al actualizar un sitio: nada cambia en `site.yaml` ni en lo desplegado; solo la infografía.

- **Arreglo**: en la infografía, con un nombre de equipo largo la IP y la etiqueta de capa bajan a la línea siguiente
  de la cabecera de la tarjeta en vez de salirse de ella; un nombre que no cabe solo se corta con «…».

## 0.5.10 (2026-12-11)

Al actualizar un sitio: nada cambia en `site.yaml` ni en lo desplegado; solo la infografía.

- **Cambio**: en la infografía, `infografia.hosts.<id>.equipo` y `.cpu` ganan a lo medido (DMI y `node_cpu_info` dan
  nombres crudos, como «LENOVO 10AAS5B800»); la CPU declarada sale tal cual, sin añadirle los núcleos.
- **Arreglo**: los servicios de red de la VIP enlazan a la URL del servicio de su equipo, y `--huecos` ya no los
  repite en la VIP. Un consumo entero sale sin decimales («2 W», no «2,0 W»).

## 0.5.9 (2026-12-11)

Al actualizar un sitio: nada cambia en `site.yaml` si no se quiere lo nuevo. Tras `vigia deploy agentes:<host>`, el
node_exporter se reinicia con `--collector.cpu.info`. `vigia skill` instala la skill nueva.

- **Nuevo**: `vigia infografia`: un HTML autocontenido con indicadores, esquema de capas y una tarjeta por equipo
  (estado, hardware, medidores, servicios y contenedores), sacado de `site.yaml` y del Prometheus del sitio
  ([docs/infografia.md](docs/infografia.md)), con bloque opcional `infografia:` en `site.yaml` (capas, rol, hardware
  que no se mide, URL y categoría de cada servicio, flechas y notas), catálogo de categorías de servicios,
  `--compartir` (genera la versión sin IPs, MAC, URLs ni nombres internos y aborta si queda alguno) y `--huecos`
  (vigia-cmj.17).
- **Nuevo**: skill `vigia-infografia` (`vigia skill`): genera la infografía, revisa huecos, propone el bloque
  `infografia:` y saca la versión para compartir.
- **Cambio**: `vigia new-site` añade `infografia*.html` al `.gitignore` del sitio.
- **Cambio**: el node_exporter que despliega vigia activa `--collector.cpu.info` (modelo de CPU). Con
  `gestion: externo`, añadirlo a mano si se quiere el modelo en la infografía.
- **Cambio**: la imagen de Grafana por defecto pasa a `grafana/grafana`: `grafana/grafana-oss` no publica versiones
  desde la 13.0.2 (también su `latest`). La plantilla de `new-site` fija `grafana/grafana:13.3.3`. Los sitios que
  fijen `grafana/grafana-oss:13.0.x` siguen igual, pero la 13.0 pierde el soporte el 09-01-2027: cambiar a
  `grafana/grafana:13.3.x` (mismos ficheros de branding, comprobado).
- **Catálogo** refrescado (Traefik 3.8.2, 3.7.22 y 2.11.66).

## 0.5.8 (2026-12-10)

Al actualizar un sitio: nada cambia en `site.yaml` si no se quiere lo nuevo. Tras `vigia deploy`, el bot se recompila
(métricas de decisiones); Grafana recarga paneles y alertas.

- **Nuevo**: bloqueos de cuenta y fallos de credenciales de los controladores de dominio
  ([docs/eventos-seguridad.md](docs/eventos-seguridad.md)). Con `windows_exporter.eventos_seguridad` (y
  `textfile: true`) en el DC y el script de la doc como tarea programada cada 5 minutos, avisa si en `ventana_min`
  hay más de `bloqueos_max` bloqueos (4740, crítica) o de `fallos_max` fallos (4625, 4771 y 4776 fallidos), o si
  el script deja de leer. Solo recuentos, sin cuentas ni IPs. Fila nueva en «Equipos Windows» (vigia-cmj.15).
- **Nuevo**: tabla «Decidido» en el panel «Mantenimiento», con cada decisión de `decisiones.yaml` y su estado
  (vigente, obsoleta, vencida), el mismo que en `/pendientes` (vigia-cmj.16).
- **Nuevo**: `vigia decidir`: elige una línea de lo pendiente sin decidir (del Prometheus del sitio), pide motivo,
  fecha de revisión y referencia, la añade a `decisiones.yaml` y ofrece desplegar el monitor (vigia-cmj.16).
- **Arreglo**: `vigia-tarea.ps1` (docs/tareas.md) pasa los argumentos extra tal cual: sin ninguno, la orden ya no
  recibe uno vacío, y uno solo ya no se parte en caracteres. **Hay que sustituir el script en los equipos Windows
  que lo tengan**: no se despliega solo (vigia-cmj.14).
- **Catálogo** refrescado (PostgreSQL 19, MariaDB 13.1, Traefik 3.8, Redis 8.12, Valkey 9.2, TrueNAS 27 y versiones
  menores).

## 0.5.7 (2026-11-15)

Al actualizar un sitio: nada cambia en `site.yaml`. Tras `vigia deploy`, netinv se recompila y escucha solo en la IP
del monitor (antes, en todas las del host).

- **Nuevo**: `modulos.netinv.nombres_anunciados: false` para sitios con datos sensibles: netinv no recoge ni exporta
  los nombres que anuncian los aparatos (DHCP, mDNS, NetBIOS, `friendlyName` de UPnP, título web), que pueden ser de
  personas; borra los ya guardados. En `/metrics`, `/devices.json`, el panel y el bot solo quedan MAC, IP, fabricante,
  datos técnicos y la clasificación manual. Las fichas por `nombre_dhcp` dejan de servir y `vigia build` las rechaza
  (vigia-cmj.12).
- **Nuevo**: netinv sirve `/metrics` y `/devices.json` solo en la IP del monitor, o en `modulos.netinv.escucha`
  (IP del host; no `127.0.0.1`, porque Prometheus no llegaría) (vigia-cmj.13).

## 0.5.6 (2026-11-15)

Al actualizar un sitio: nada cambia en `site.yaml`. Tras `vigia deploy`, Grafana recarga las alertas (contact point
nuevo `vigia-silencioso` y política nueva) y el bot y netinv se recompilan (imagen base nueva; *Build* o *Pull* en su stack
si no se recompilan solos). Los avisos que ya estaban activos pueden llegar una vez más con el título
nuevo, porque cambia la agrupación.

- **Nuevo**: el título del aviso dice qué es, no siempre «Problema»: `🔴 Alarma` (incidencia crítica: caído, puerto
  expuesto), `🟠 Aviso` (exporter, impresora, tareas), `🔧 Mantenimiento` (disco, certificado, consumible), `🟠
  Mantenimiento urgente` (sistema sin soporte), `🔵 Información` (versión mayor, catálogo, imágenes) y `✅ Resuelto`.
  Un mensaje ya no mezcla una alarma con un aviso de mantenimiento: se agrupa por `nombre`, `gravedad` y `categoria`
  (vigia-cmj.9).
- **Nuevo**: en Telegram solo suenan las incidencias. Mantenimiento e información llegan al mismo grupo sin sonido
  (contact point `vigia-silencioso`, con `disable_notification`); el correo no cambia (vigia-cmj.10).
- **Arreglo**: dos `tareas` con el mismo nombre en hosts distintos ya no dan «tareas repetidas»: el nombre solo tiene
  que ser único en cada host (vigia-cmj.11).
- **Catálogo** refrescado (Traefik 3.7.19 y 2.11.63).

## 0.5.5 (2026-11-11)

Al actualizar un sitio: nada cambia en `site.yaml`. Tras `vigia deploy`, el bot, netinv y el updates-exporter se
recompilan (imagen base nueva; *Build* o *Pull* en su stack si no se recompilan solos).

- **Arreglo**: con la política de rama, una rama que el catálogo aún no conoce se trata como no LTS: la 3.16 de
  Prometheus ya no se ofrece a quien está en la LTS 3.13 (vigia-9nz). Catálogo refrescado (Prometheus 3.16).
- **Arreglo**: una imagen fijada por *digest* en `monitor.imagenes` ya no avisa como «Imagen nueva sin aplicar» ni sale
  en el panel «Imágenes nuevas»; en `/pendientes` va a «Decidido» con `(vigia)` (vigia-5n7).
- **Nuevo**: `/host` de un equipo SNMP muestra lo de sus paneles: impresora (estado, páginas, consumibles y errores),
  Synology (sistema, temperatura y RAID), switch y QNAP (interfaces conectadas) y SAI (vigia-0w4).
- **Nuevo**: ciclos de vida de los puestos Windows 10/11 (producto `windows`), por build y edición (Pro, Enterprise,
  LTSC, IoT LTSC): avisos de fin de soporte en alertas, Mantenimiento, `/host` y `/pendientes` (vigia-75q.7). Un
  Windows 10 22H2 sale ya sin soporte; si el sitio paga ESU, `ciclos.fecha_aviso: {windows: extendido}`.

## 0.5.4 (2026-11-04)

Al actualizar un sitio: nada cambia en `site.yaml`.

- **Nuevo**: módulo `tcp` para `servicios` sin HTTP en la red del sitio (Samba, una base de datos…):
  `{url: "<ip>:<puerto>", nombre: …, host: …, modulo: tcp}`. Solo abre y cierra la conexión; blackbox lleva el
  módulo solo si algún servicio lo usa.
- **Docs**: en la skill, la lección de What's Up Docker con etiquetas variante (`9-alpine` frente a `9-alpine3.24`).

## 0.5.3 (2026-11-03)

Al actualizar un sitio: nada cambia en `site.yaml`. Tras `vigia deploy`, el bot se recompila (*Build* o *Pull* en
su stack si no se recompila solo). Si el sitio fijaba Prometheus en la 3.15, súbelo a la LTS 3.13
(`monitor.imagenes.prometheus: prom/prometheus:v3.13.5`): la 3.15 pierde el soporte el 06-11-2026.

- **Nuevo**: decisiones en `/pendientes` (`modulos.bot.decisiones`, [docs/bot.md](docs/bot.md)). Lo que el sitio
  ya ha decidido no hacer pasa a un bloque «Decidido» con el motivo; cada decisión caduca cuando cambia lo
  ofrecido o en su fecha `revisar`. `vigia decisiones` dice cuáles siguen vigentes y `--limpiar` quita las demás.
- **Nuevo**: política de rama en el catálogo. Prometheus sigue su LTS: ya no se ofrece la 3.15 a quien está en
  la 3.13 (ni alerta, ni panel, ni `/pendientes`, donde sale en «Decidido»). Un sitio puede seguir todas las
  ramas con `ciclos.politica: {prometheus: todas}`. Si tenías una decisión en `decisiones.yaml` para eso, sobra:
  `vigia decisiones --limpiar`.
- **Arreglo**: la plantilla de sitio fija Prometheus en la LTS 3.13.5 (la 3.15 pierde el soporte el 06-11-2026).

## 0.5.2 (2026-11-01)

Al actualizar un sitio: **reinstala `apt-updates-json.sh`** en cada host Debian/OMV/Proxmox (y, si quieres,
`syno-updates-json.sh` en DSM), como en [docs/actualizaciones.md](docs/actualizaciones.md). Los sudoers no cambian.

- **Arreglo**: `apt-updates-json.sh` llamaba a `sudo apt-get update -qq`, pero la línea de sudoers de la guía solo
  permite `apt-get update` sin argumentos, así que sudo lo rechazaba (en el journal del host, `command not
  allowed`) y la lista de paquetes solo se refrescaba con el temporizador diario de apt. Ahora llama exactamente
  a lo permitido. Los dos scripts usan `sudo -n` (si falta el permiso, fallan en vez de esperar una contraseña) y
  un test comprueba que cada llamada a sudo casa con su línea de sudoers.

## 0.5.1 (2026-11-01)

Al actualizar un sitio:
- El bot, netinv y el updates-exporter se recompilan con bases nuevas fijadas por digest (el updates-exporter,
  de Alpine 3.20 a 3.24): tras `vigia deploy`, *Build* o *Pull* en sus stacks si no se recompilan solos.
- Con el bot activo aparece la alerta «Bot sin contacto con Telegram».
- Nada cambia en `site.yaml`: lo nuevo es opcional (`puertos_cerrados`, `ping: false`, `textfile` en
  windows_exporter).

- **Puertos que deben estar cerrados** (`externos.objetivos[].puertos_cerrados`): sonda TCP al revés, alerta
  «Puerto expuesto» (crítica) si alguno responde desde internet y tabla propia en el panel «Externos»
  ([docs/externos.md](docs/externos.md), aviso sobre el NAT loopback). «Caído» no cuenta estos puertos.
- **Externos sin ping** (`ping: false` en un objetivo `host`): para equipos que filtran ICMP; se vigilan solo por
  sus `puertos` y «Caído» salta por ellos.
- **Tareas vigiladas en Windows** (`windows_exporter: {textfile: true}`): mismas métricas y alertas que en Linux,
  leídas por el colector textfile de windows_exporter, con un envoltorio de PowerShell para el Programador de
  tareas ([docs/tareas.md](docs/tareas.md)).
- **Fin de soporte de Linux Mint y Windows Server**: Mint por `node_os_info` (id `linuxmint`); Windows Server por
  `windows_os_info` de windows_exporter, con el ciclo buscado por la versión exacta (`windows_producto` en el
  catálogo y la tabla `vigia_ciclo_version`). Mismos avisos, `/host` y panel Mantenimiento que el resto
  ([docs/ciclos.md](docs/ciclos.md)).
- **Bot**: alerta «Bot sin contacto con Telegram» (más de 10 minutos sin respuesta de getUpdates), más resultados
  en `vigia_bot_mensajes_total` (ignorado, sin_respuesta, fallo_envio) y un aviso único cuando se limita
  ([docs/bot.md](docs/bot.md)).
- **Imágenes base fijadas por digest** (`<etiqueta>@sha256:…`): el bot, netinv y el updates-exporter se compilan
  siempre igual. El updates-exporter pasa de Alpine 3.20 (sin soporte desde 04-2026) a 3.24. Al publicar una
  versión se refrescan los digests.

## 0.5.0 (2026-10-29)

Al actualizar un sitio:
- Todas las alertas ganan las etiquetas `gravedad` y `categoria`: las que estén disparadas se resuelven y
  vuelven a dispararse una vez (un aviso repetido) y su `for` empieza de cero.
- El job `actualizaciones` lee `/metrics.txt` del updates-exporter, que solo sirve su imagen nueva: despliega
  `updates` antes que `monitor` (si no, «Exporter sin respuesta» hasta que llegue). Para tener versiones de OMV,
  Proxmox y DSM, reinstala en cada host su script (formato v2, [docs/actualizaciones.md](docs/actualizaciones.md)).
- `imagenes` necesita `modulos.imagenes.clave` en el fichero de entorno (sin `$`).

- **Catálogo de ciclos de vida** (`vigia ciclos lista|actualizar`, `ciclos.fecha_aviso` en el sitio): fechas de fin
  de soporte de Debian, Ubuntu, Proxmox VE, TrueNAS (desde endoflife.date), OpenMediaVault y Synology DSM (a
  mano), llevadas a Prometheus como reglas de grabación (`prometheus/rules/ciclos.yml`,
  [docs/ciclos.md](docs/ciclos.md)).
- **Avisos de fin de soporte**: sistema sin soporte, fin de soporte cercano (`umbrales.soporte_dias`), versión
  mayor disponible, versión fuera del catálogo y catálogo antiguo (`umbrales.catalogo_dias`), con la versión de
  la distribución de `node_os_info`.
- **Fin de soporte del software de los contenedores**: PostgreSQL, MariaDB, MySQL, MongoDB, Redis, Valkey,
  Grafana, Prometheus, nginx y Traefik, por la etiqueta de la imagen (cAdvisor). Margen de aviso por producto
  (`aviso_dias`) y sin aviso de versión mayor en los de ciclos cortos (`aviso_version`).
- **Imágenes nuevas de los contenedores** (`imagenes` por host, `modulos.imagenes`): What's Up Docker junto
  a los agentes y avisos de versión nueva de una imagen y de imagen nueva sin aplicar
  (`umbrales.imagen_durante`, para lo que queda fuera de watchtower) ([docs/imagenes.md](docs/imagenes.md)).
  What's Up Docker no toca el socket de Docker: pasa por un proxy de solo lectura (sin POST), corre con el
  sistema de ficheros de solo lectura y sin capacidades, y publica su puerto solo en la IP del host.
- **`/pendientes`** en el bot (certificados, consumibles, discos, soporte, versiones mayores,
  actualizaciones, imágenes nuevas; ⚠ si ya avisa, «próximo» dentro de `modulos.bot.proximo`), **versión y
  soporte en `/host`** y panel **Mantenimiento** ([docs/bot.md](docs/bot.md)).
- **`vigia deploy` copia `prometheus/rules/`** (las reglas de ciclos).
- **updates-exporter con métricas** (`/metrics.txt`, job `actualizaciones`) y **scripts de host v2**, que
  además informan de la versión del sistema y de OMV, Proxmox VE y DSM. Alertas de seguridad pendiente
  (`umbrales.seguridad_durante`), script antiguo y host sin comprobar ([docs/actualizaciones.md](docs/actualizaciones.md)).
  Hay que reinstalar el script en cada host para tener sus versiones.
- **Gravedad y categoría** en todas las alertas (etiquetas `gravedad` y `categoria`); los avisos `info` se
  repiten cada `alertas.repetir_info` (168h).

## 0.4.1 (2026-10-29)

- **Contexto SNMPv3** (`contexto` en `modulos.snmp.auths`, solo v3) → `context_name` de snmp_exporter. Para
  equipos que sin él devuelven el walk vacío (impresoras HP con Jetdirect).
- **Skill `vigia`**: impresoras (contexto, MD5/DES, v1/v2 en solo lectura para los drivers, equipos dormidos),
  falsos positivos del control de fugas de `deploy`, paso de un node_exporter de paquete al stack de agentes y
  diagnóstico de SNMP sin datos por `snmp_scrape_pdus_returned`.
- **Skill `vigia-actualizar`**: además del riesgo, revisa las novedades contra el sitio (aplicable ya, útil más
  adelante, no aplica) y deja lo aprovechable anotado en el proyecto del sitio (tareas y su `CLAUDE.md`).

## 0.4.0 (2026-10-28)

- **Tareas programadas** (`tareas`, `node_exporter.textfile`): alertas de tarea retrasada, con error y sin datos,
  y panel «Tareas», con el colector textfile de node_exporter ([docs/tareas.md](docs/tareas.md)).
- **Bot de consultas por Telegram** (`modulos.bot`): `/estado`, `/alertas`, `/host`, `/dispositivo`,
  `/info`, `/lista` y `/ayuda` en el chat de las alertas; solo lectura, solo ese chat, sin puertos
  publicados ([docs/bot.md](docs/bot.md)).
- **SNMPv3 con otros protocolos**: `protocolo_auth` (MD5, SHA, SHA224…SHA512) y `protocolo_priv` (DES, AES,
  AES192, AES256) en cada `modulos.snmp.auths`; por defecto SHA256/AES. Para equipos que solo admiten SHA-1.

## 0.3.1 (2026-10-28)

- **Skill `vigia-actualizar`**: comprueba en seco el riesgo de subir a otra versión (lo desplegado, novedades,
  validación y diferencias de lo generado por riesgo). `vigia skill` instala todas las skills del paquete.

## 0.3.0 (2026-10-28)

- **Impresoras por SNMP**: panel propio y alertas de consumible bajo y de error (sin papel, atasco, puerta…).
- **Objetivos externos** (`externos.objetivos`): equipos y webs fuera de la red del sitio, solo con sondas
  salientes y validación estricta de destinos ([docs/externos.md](docs/externos.md)).
- **Varias subredes por sitio** (`red.subredes_extra`); `descubrir` las barre todas o una con `--subred`.
- **Actividad de dispositivos**: dashboard nuevo con cuándo ha estado activo cada dispositivo que ve netinv,
  válido en rangos largos (cada punto marca activo si se vio en algún momento de su tramo).
- **`descubrir`**: propone servidores Windows (WinRM, controlador de dominio), clasifica por el título y la
  cabecera `Server` de la web cuando no se ve el fabricante, lista comentados los clientes sin proponer y los
  hosts del sitio que no responden, y no propone las IPs del propio equipo.
- Alertas: guía del grupo privado de Telegram para compartir los avisos y prueba por la API de Grafana 12.
- **Rango**: los sitios pasan a `vigia: ">=0.3,<0.4"`.

## 0.2.1 (2026-10-27)

- El `site.yaml` no carga si la versión instalada de vigia no está en su rango `vigia:`.
- `new-site` genera el rango de la serie instalada y el tag del `pyproject.toml` a partir de la versión.

## 0.2.0 (2026-10-27)

- **Alertas** de Grafana con la marca del sitio, por Telegram y correo: caído, certificado a punto de caducar,
  disco casi lleno y exporter sin respuesta; `alerta: false` para lo que se apaga a propósito
  ([docs/alertas.md](docs/alertas.md)).
- En OpenMediaVault, el despliegue comprueba que el *Environment* del stack tiene las variables que usa el
  compose antes de tocar nada.
- **`vigia descubrir`**: propone hosts de infraestructura a partir de netinv o de un barrido local, solo con
  autorización en `site.yaml` y `--yes`; la propuesta va a un fichero fuera de git.

## 0.1.0 (2026-10-26)

- Primera versión: `site.yaml` validado, perfiles por tipo de equipo, paneles con branding, despliegue
  (compose, OMV, Synology) con diff, copia y rollback, `bridges`, `grafana-brand`, `new-site` y skill de
  Claude Code.
