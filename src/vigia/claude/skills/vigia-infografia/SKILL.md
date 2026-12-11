---
name: vigia-infografia
description: Generar y completar la infografía del sitio con vigia - un HTML autocontenido con los equipos, su estado, hardware, servicios y el esquema de capas, sacado de site.yaml y del Prometheus del sitio - revisar sus huecos, proponer el bloque `infografia:` que los rellena y sacar la versión para compartir sin datos privados. Usar cuando el usuario pida una infografía, un mapa o una vista de conjunto de la red para consultarla, imprimirla o enseñarla.
---

# Infografía del sitio

Desde la raíz del repo del sitio (el que tiene `site.yaml`). Detalle de cada dato: `docs/infografia.md` de vigia.

## 1. Generar y ver los huecos

```bash
uv run vigia infografia --huecos
```

Escribe `infografia.html` junto a `site.yaml` y lista lo que falta. Ábrelo y revísalo con el usuario. Si el aviso dice
que Prometheus no responde, comprueba el monitor antes de seguir (sin él no hay estado ni hardware).

**`infografia.html` lleva IPs y URLs internas**: no se sube a ningún sitio ni se adjunta a nada. Si el repo del sitio
no lo ignora, propón añadir `infografia*.html` a su `.gitignore`.

## 2. Rellenar los huecos

Agrupa los huecos y propón **un único bloque `infografia:`** para `site.yaml`; todo es opcional:

- **Capas** (`capas`): pregunta qué equipos forman el núcleo que no se apaga, cuáles son almacén y cuáles se
  encienden solo a ratos. Nombres cortos («Core · siempre encendida», «Puntual»).
- **Rol y nota** (`hosts.<id>.rol`, `.nota`): una frase sobre para qué sirve el equipo y, si hace falta, qué pasa
  si se apaga.
- **Lo que no se mide** (`hosts.<id>.equipo`, `.cpu`, `.discos`, `.gpu`, `.consumo_w`): pregúntaselo al usuario;
  no lo inventes ni lo saques por SSH sin su OK. Lo declarado en `equipo` y `cpu` gana a lo medido (DMI y
  cpu.info dan nombres crudos).
- **Enlaces de los servicios** (`servicios.<nombre>.url`): para cada «enlace por IP» o «sin enlace», pregunta si
  hay una URL por nombre (la del proxy) y ponla. Nunca supongas un dominio.
- **Categorías** (`servicios.<nombre>.categoria`, `.nombre`): para lo que cae en «otros», propón una de `red`,
  `panel`, `media`, `fotos`, `ia`, `casa`, `ocio`, `monitorizacion`, `bd`, `almacen`. Lo que no interesa,
  `ocultar: true`.
- **Flechas** (`enlaces`) y **notas** (`notas`): solo si el usuario quiere explicar cómo encaja (NFS, copias, DNS).

Después: `uv run vigia validate` y vuelve al paso 1 hasta que los huecos que quedan sean los que el usuario acepta.

## 3. Versión para compartir

```bash
uv run vigia infografia --compartir
```

Escribe `infografia-compartir.html` **sin** IPs, MAC, URLs, dominio interno ni nombres de host de las URLs del
sitio, y sin enlaces ni tooltips. Si queda algo de eso o el valor de un secreto del fichero de entorno, aborta y no
escribe nada. Antes, pregunta al usuario qué nombres no deben salir (equipos con el nombre de una persona, de
un cliente) y añádelos a `infografia.compartir.ocultar`. Ábrela y repásala con él antes de que la envíe.

El botón «Modo compartir» del HTML normal solo oculta en pantalla: **lo que se envía es el fichero generado con
`--compartir`**.

## 4. Imprimir

El botón «Imprimir A3» deja la página en una hoja A3 apaisada, en claro. Si no cabe en una hoja, díselo al usuario.
