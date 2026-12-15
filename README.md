# Revisor Tipo Test UCA

Herramientas para generar hojas de respuestas tipo test (OMR), leerlas desde el escáner y corregirlas.

| Script | Qué hace |
|---|---|
| `gen_hoja.py` | Genera la hoja de respuestas en LaTeX/TikZ (`.tex`, y `.pdf` si se pide) y su *layout* (`_layout.json`) con la posición de cada burbuja. |
| `lector.py` | Lee los escaneos (PDF o imágenes), detecta DNI, modelo y respuestas, y opcionalmente corrige y calcula la nota. Escribe un CSV. |
| `revisor_gui.py` | Interfaz gráfica del lector: muestra cada hoja según se lee y permite guardar el CSV. |

## Requisitos

- **Python 3.10 o superior** (probado con 3.13). En Windows, `tkinter` ya viene con el instalador oficial de python.org.
- **Paquetes de Python**: `opencv-python`, `numpy`, `pymupdf` y `pillow`.
- **LaTeX** (solo para generar el PDF de la hoja): una distribución con `pdflatex` en el PATH, como [MiKTeX](https://miktex.org/) o TeX Live. Usa los paquetes `fontenc`, `lmodern`, `geometry` y `tikz`. MiKTeX los instala solo la primera vez.

Instalación de los paquetes:

```bash
py -m pip install -r requirements.txt
```

## Uso

### 1. Generar la hoja de respuestas

Con un fichero de configuración (recomendado):

```bash
py gen_hoja.py --config hoja.json --pdf
```

`hoja.json` puede tener cualquiera de estas claves (las que falten toman el valor por defecto):

```json
{
  "asignatura": "Análisis de Datos I",
  "grado": "Grado en Psicología",
  "curso": "Curso 2026-2027",
  "fecha": "14/12/2026",
  "titulo": "Examen final",
  "universidad": "Universidad de Cádiz",
  "subtitulo": "Hoja de respuestas – Test",
  "preguntas": 15,
  "opciones": 4,
  "modelos": 4,
  "salida": "hoja_examen"
}
```

- `preguntas`: número de preguntas (mínimo 1). Si no caben en una hoja, se añaden más.
- `opciones`: alternativas por pregunta, de 2 a 10.
- `modelos`: modelos de examen, de 0 a 6 (0 o 1 = sin bloque de modelo).
- `fecha`: opcional; si está vacía, no aparece.
- `salida`: nombre base de los ficheros generados.

También se puede hacer todo desde la línea de órdenes, que tiene prioridad sobre el fichero:

```bash
py gen_hoja.py -n 40 -k 3 --asignatura "Estadística" --titulo "Examen parcial" --pdf
py gen_hoja.py --help
```

Se generan `<salida>.tex`, `<salida>_layout.json` y, con `--pdf`, `<salida>.pdf`. **Guarda el `_layout.json`**: el lector lo necesita para leer esas hojas.

### 2. Preparar las soluciones (opcional)

Sin soluciones, el lector solo lee las respuestas. Para corregir, crea un JSON así:

```json
{
  "modelos": {
    "A": "abcda bcdab cdabc",
    "B": "bcdab cdabc dabcd"
  },
  "acierto": 1,
  "error": "auto",
  "nota_maxima": 10,
  "nota_minima_cero": true
}
```

- Una letra por pregunta. `-` = pregunta anulada. Los espacios se ignoran.
- Si solo hay un modelo, se usa para todas las hojas.
- `error`: penalización por fallo; `"auto"` = −1/(opciones−1).
- Nota = (aciertos·acierto + errores·error) / (preguntas no anuladas·acierto) · nota_maxima.
- Las preguntas con varias marcas cuentan como en blanco y se señalan para revisar.

### 3a. Leer y corregir con la interfaz gráfica

```bash
py revisor_gui.py
```

Elige el *layout*, las soluciones y, opcionalmente, la lista de alumnos (ver más abajo); abre el PDF del escáner y verás cada página según se lee: verde = marcada, naranja = dudosa, gris = vacía. Al terminar, **Guardar CSV…**.

Si un alumno no marcó el modelo (o lo marcó mal) y sabes cuál es, selecciona su hoja y elige el modelo en el desplegable **Modelo de este examen** (arriba a la derecha): la nota se recalcula al momento. En la tabla sale con ✎ y en el CSV queda anotado "(modelo X puesto a mano)". Después vuelve a guardar el CSV y el PDF corregido.

Igual con el DNI. Si el lector sugiere un alumno ("¿es García López, Ana?"), aparece el botón **Sí, es García López, Ana** debajo de la hoja. Al pulsarlo se ponen su DNI y su nombre. Con **Cambiar alumno / DNI…** puedes buscar a cualquier alumno de la lista por apellido, nombre o DNI, o escribir el DNI correcto. En el CSV queda anotado "(DNI puesto a mano; se leyó …)". Estos cambios no se guardan entre sesiones: si vuelves a leer el PDF, hay que repetirlos.

### 3b. Leer y corregir por línea de órdenes

```bash
py lector.py -l hoja_examen_layout.json -s soluciones.json escaneo.pdf
py lector.py -l hoja_examen_layout.json -s soluciones.json escaneo.pdf -o notas.csv --revision revision --corregido corregido.pdf
py lector.py --help
```

| Opción | Descripción |
|---|---|
| `escaneos` | Uno o varios PDF del escáner (una página por hoja) o imágenes PNG/JPG/TIF. |
| `-l, --layout` | El `_layout.json` generado por `gen_hoja.py` (obligatorio). |
| `-s, --soluciones` | JSON de soluciones. Sin él, solo lee. |
| `-o, --salida` | CSV de salida (por defecto `resultados.csv`). |
| `--revision CARPETA` | Guarda cada hoja con las lecturas dibujadas. |
| `--corregido PDF` | PDF con las hojas corregidas en rojo (requiere `--soluciones`). |
| `-m, --modelo "PÁGINA=MOD"` | Fija a mano el modelo del examen que empieza en esa página (p. ej. `--modelo "escaneo.pdf p.2=D"`). Se puede repetir. |
| `-d, --dni "PÁGINA=DNI"` | Fija a mano el DNI del examen que empieza en esa página; con `--alumnos` pone también el nombre. Se puede repetir. |
| `-a, --alumnos LISTA` | Lista de clase (CSV o `.xlsx`) para poner apellidos y nombre. |
| `--dpi N` | Resolución al leer los PDF (por defecto 200). |

Si el examen ocupa varias hojas, deben ir en orden: la hoja 1 de cada estudiante seguida de sus hojas 2, 3…

**Formato del CSV**: separador `;` y coma decimal (para Excel en español). Contiene DNI, modelo, respuestas y, si hay soluciones, aciertos, errores, blancos y nota. En las respuestas, vacío = en blanco y `*` = varias marcas. La columna `revisar` señala las hojas que conviene mirar a mano.

### Lista de alumnos (opcional)

Con una lista de clase, el CSV, la tabla de la interfaz y el PDF corregido muestran apellidos y nombre de cada DNI. Vale un CSV (`;` o `,`) o un `.xlsx` (este último necesita `py -m pip install openpyxl`) con una fila de cabecera:

```
DNI;Apellidos;Nombre
12345678Z;García López;Ana
X1234567L;Pérez Ruiz;Juan
```

- La columna del DNI se reconoce por su nombre (DNI, NIF, NIE, Documento, Número de ID…). Los nombres pueden ir en `Apellidos` + `Nombre` o en una sola columna `Apellidos y nombre`. Sirve tal cual la exportación de participantes del Campus Virtual si trae el DNI.
- Se ignoran la letra, los puntos y los guiones. Los ceros a la izquierda dan igual. En los NIE, la X/Y/Z inicial cuenta como 0/1/2, igual que se pide en la hoja.
- Erasmus sin DNI: pon en la lista su código de 8 cifras como DNI.
- El nombre solo se asigna si el DNI coincide **exactamente**. Si no, la columna `revisar` dice "DNI no está en la lista" y, cuando hay un único alumno parecido (una cifra distinta o ilegible), lo sugiere.
- También se avisa de los DNI repetidos. Los alumnos de la lista sin examen aparecen al final del CSV.
- En la interfaz, los CSV/xlsx de la carpeta que parecen listas de clase salen solos en el desplegable **Alumnos**.

## Consejos de escaneo

- Escanea en PDF, a 200 ppp o más, en escala de grises o blanco y negro.
- Los cuatro cuadrados negros de las esquinas tienen que verse enteros. El lector endereza la hoja y la gira si está del revés.

## Privacidad

El `.gitignore` solo deja subir los scripts y la documentación. Los escaneos, soluciones, *layouts*, listas de alumnos, PDF y CSV de resultados se quedan en local.
