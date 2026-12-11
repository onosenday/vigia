# Infografía del sitio

`vigia infografia` genera un único HTML autocontenido (CSS, iconos y JS en línea, sin recursos externos) con la
vista de conjunto del sitio, para consultarla, imprimirla o enseñarla:

```bash
uv run vigia infografia                      # infografia.html junto a site.yaml
uv run vigia infografia -o /ruta/salida.html
uv run vigia infografia --sin-prometheus     # solo site.yaml: sin estado ni medidas
uv run vigia infografia --prometheus http://10.0.0.10:9390
uv run vigia infografia --huecos             # además, lista lo que falta y se puede declarar
uv run vigia infografia --compartir          # infografia-compartir.html, sin datos privados
```

**El HTML normal lleva IPs y URLs internas**: no lo compartas tal cual (el botón «Modo compartir» solo las oculta en
pantalla). Para enviar, la versión `--compartir`. `vigia new-site` ya pone `infografia*.html` en el `.gitignore`.

La skill `vigia-infografia` (`vigia skill`) guía el proceso: generar, revisar huecos, proponer el bloque
`infografia:` y sacar la versión para compartir.

## Qué sale y de dónde

| Parte | Fuente |
|-------|--------|
| Equipos, tipo, IPs, VIPs, servicios y webs | `site.yaml` (`hosts`, `vips`, `servicios`, `web`) |
| Estado del equipo | `up` de node_exporter o windows_exporter y el ping; gris si no hay ninguno |
| Equipo (fabricante y modelo) | `infografia.hosts.<id>.equipo`; si no, `node_dmi_info` (si el sistema no lo rellena, los de la placa) |
| CPU | `infografia.hosts.<id>.cpu`; si no, `node_cpu_info{model_name}` (necesita `--collector.cpu.info`, ver abajo) |
| Sistema y kernel | `node_os_info`, `node_uname_info`, `windows_os_info` |
| Medidores | RAM, disco raíz (o `C:`), temperatura máxima y carga de 5 min por núcleo; en color de aviso por encima del 85 % (75 °C) |
| Almacén | suma de los discos locales (ext4, xfs, btrfs, zfs, f2fs) |
| Contenedores | cAdvisor; los de vigia van aparte, en «Monitorización» |
| Estado de servicios y webs | sondas de blackbox (`probe_success`) |

Si una consulta falla, la infografía sale igual sin ese dato y lo avisa en la cabecera.

### Capas

Por defecto: **Red** (router, switch, AP), **Core** (hosts cuyo `grupo` es el de una VIP, y las VIPs),
**Servicios** (servidores), **Almacén** (NAS) y **Puntual y periféricos** (el resto). Con `infografia.capas`, las
declaradas van primero y en su orden; un host no declarado cae en su capa por defecto.

### Servicios y contenedores

Los chips de cada tarjeta se agrupan por categoría según el catálogo de vigia (`src/vigia/categorias.yaml`: imagen,
nombre del contenedor o una palabra del nombre del servicio). Lo que no está en el catálogo va a «otros»; los
contenedores de vigia, a «Monitorización». Un contenedor que es el mismo producto que un servicio con sonda del
mismo host no se repite: su imagen va al tooltip del servicio (cAdvisor no da los puertos, así que el cruce es por
nombre, no por puerto).

La URL de cada chip, por este orden; nunca se supone un dominio:

1. `infografia.servicios.<nombre>.url`.
2. La URL de la web de `web:` con el mismo nombre.
3. La URL `http(s)://` del servicio en `servicios:`.
4. Ninguna: el chip no es enlace (servicios `host:puerto` por TCP, contenedores).

## Bloque `infografia:` de site.yaml

Todo es opcional; sin él sale una infografía útil solo con lo automático. Ejemplo completo en
`examples/sitio-ejemplo/site.yaml`.

```yaml
infografia:
  titulo: Red de la oficina            # por defecto, sitio.nombre
  capas:
    - {id: core, nombre: "Core · siempre encendida", hosts: [vip, nodo-a, nodo-b]}
    - {id: almacen, nombre: Almacén, hosts: [nas-1]}
    - {id: puntual, nombre: Puntual, hosts: [estacion-gpu], color: "#e8590c"}
  hosts:
    servidor-1:
      rol: Todo lo que se usa a diario
      equipo: Mini-PC                  # gana a lo que da DMI
      cpu: CPU de 4 núcleos            # gana a node_cpu_info (tal cual, sin añadir núcleos)
      discos: ["SSD 250 GB (sistema)", "NVMe 512 GB (datos)"]
      gpu: GPU de 12 GB
      consumo_w: 14
      nota: se puede apagar sin perder la red
  servicios:                           # por nombre de servicio (servicios:/web:) o de contenedor
    jellyfin: {url: "https://cine.ejemplo.lan/", categoria: media, nombre: Jellyfin}
    watchtower: {ocultar: true}
  enlaces:                             # flechas del esquema entre hosts o VIPs
    - {de: servidor-1, a: nas-1, texto: NFS · copias}
  notas:
    - "Todo se abre por nombre: el DNS resuelve a la VIP y el proxy reparte."
  compartir:
    ocultar: ["nombre-de-una-persona"]
```

Categorías: `red`, `panel`, `media`, `fotos`, `ia`, `casa`, `ocio`, `monitorizacion`, `bd`, `almacen`, `otros`
(se admite cualquier otro id).

## Versión para compartir

`--compartir` **genera** otro fichero (`infografia-compartir.html`), no lo oculta con CSS: sin IPs (v4 y v6), MAC,
URLs, enlaces ni tooltips; el dominio interno, los nombres de host de las URLs del sitio (webs, servicios, externos,
Grafana) y los literales de `infografia.compartir.ocultar` se sustituyen por `•••`. Antes de escribir comprueba que
no queda nada de eso ni el valor de ningún secreto del fichero de entorno (como `deploy`); si queda, aborta sin
escribir.

## Modelo de CPU

El node_exporter que despliega vigia lleva `--collector.cpu.info`. Con `node_exporter.gestion: externo`, añádelo a sus
argumentos (en Debian, `ARGS` de `/etc/default/prometheus-node-exporter`, sin quitar los que ya tenga) y reinicia
el servicio; sin él, la tarjeta sale sin CPU.

## Impresión

«Imprimir A3» usa el CSS de impresión: hoja A3 apaisada, siempre en claro y con los colores exactos.
