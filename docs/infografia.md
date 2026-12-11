# Infografía del sitio

`vigia infografia` genera un único HTML autocontenido (CSS, iconos y JS en línea, sin recursos externos) con la
vista de conjunto del sitio, para consultarla, imprimirla o enseñarla:

```bash
uv run vigia infografia                      # infografia.html junto a site.yaml
uv run vigia infografia -o /ruta/salida.html
uv run vigia infografia --sin-prometheus     # solo site.yaml: sin estado ni medidas
uv run vigia infografia --prometheus http://10.0.0.10:9390
```

**El HTML lleva IPs y URLs internas**: no lo compartas tal cual. El botón «Modo compartir» solo las oculta en
pantalla.

## Qué sale y de dónde

| Parte | Fuente |
|-------|--------|
| Equipos, tipo, IPs, VIPs, servicios y webs | `site.yaml` (`hosts`, `vips`, `servicios`, `web`) |
| Estado del equipo | `up` de node_exporter o windows_exporter y el ping; gris si no hay ninguno |
| Equipo (fabricante y modelo) | `node_dmi_info` (si el sistema no lo rellena, los de la placa) |
| CPU | `node_cpu_info{model_name}` (necesita `--collector.cpu.info`, ver abajo) |
| Sistema y kernel | `node_os_info`, `node_uname_info`, `windows_os_info` |
| Medidores | RAM, disco raíz (o `C:`), temperatura máxima y carga de 5 min por núcleo; en color de aviso por encima del 85 % (75 °C) |
| Almacén | suma de los discos locales (ext4, xfs, btrfs, zfs, f2fs) |
| Contenedores | cAdvisor; los de vigia van aparte, en «Monitorización» |
| Estado de servicios y webs | sondas de blackbox (`probe_success`) |

Si una consulta falla, la infografía sale igual sin ese dato y lo avisa en la cabecera.

### Capas

Por defecto: **Red** (router, switch, AP), **Core** (hosts cuyo `grupo` es el de una VIP, y las VIPs),
**Servicios** (servidores), **Almacén** (NAS) y **Puntual y periféricos** (el resto).

### Enlaces de los servicios

Un servicio de `servicios:` con URL `http(s)://` es enlace; uno `host:puerto` (TCP) no. Las webs de `web:` enlazan a su
URL. Nunca se supone un dominio.

## Modelo de CPU

El node_exporter que despliega vigia lleva `--collector.cpu.info`. Con `node_exporter.gestion: externo`, añádelo a sus
argumentos (en Debian, `ARGS` de `/etc/default/prometheus-node-exporter`, sin quitar los que ya tenga) y reinicia
el servicio; sin él, la tarjeta sale sin CPU.

## Impresión

«Imprimir A3» usa el CSS de impresión: hoja A3 apaisada, siempre en claro y con los colores exactos.
