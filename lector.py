"""Lee y corrige hojas de respuestas OMR escaneadas (generadas con gen_hoja.py).

Uso:
    py lector.py -l hoja_examen_layout.json -s soluciones.json escaneo.pdf
    py lector.py -l layout.json escaneo1.pdf escaneo2.pdf -o notas.csv --revision revision
    py lector.py --help

Entrada: uno o varios PDF del escáner (una página por hoja) o imágenes sueltas
(PNG/JPG/TIF). Si el examen ocupa varias hojas, deben ir en orden: la hoja 1
de cada estudiante seguida de sus hojas 2, 3...

Para cada página:
  1. Localiza los 4 cuadrados negros de las esquinas y, con la marca pequeña de
     orientación, detecta si la hoja está del revés (la gira).
  2. Endereza la página (homografía) al sistema de coordenadas en mm del layout.
  3. Mide el relleno de cada burbuja (fracción de píxeles oscuros en su interior).

Salida: CSV (separador ';' y coma decimal, para Excel en español) con DNI,
modelo, respuestas y, si se da --soluciones, aciertos, errores, blancos y nota.
La columna "revisar" indica las hojas que conviene mirar a mano.
Respuestas en el CSV: letra marcada, vacío = en blanco, '*' = varias marcas.

Soluciones (JSON; ver el README):
    {"modelos": {"A": "abcda bcdab ...", "B": "..."},  # una letra por pregunta;
                                                       # '-' = anulada; espacios ignorados
     "acierto": 1, "error": "auto",                    # auto = -1/(opciones-1)
     "nota_maxima": 10, "nota_minima_cero": true}
Nota = (aciertos·acierto + errores·error) / (preguntas no anuladas·acierto) · nota_maxima.
Las preguntas con varias marcas cuentan como en blanco (y se avisan en "revisar").
Si solo hay un modelo en las soluciones, se usa para todas las hojas.

--alumnos lista.csv (o .xlsx): lista de clase con DNI, apellidos y nombre. Añade
apellidos y nombre al CSV (y al PDF corregido), avisa de los DNI que no están en la
lista (sugiriendo el alumno si solo hay uno parecido) y pone al final del CSV a los
alumnos de la lista sin examen. Para los Erasmus, su código de 8 cifras como DNI.

--modelo "escaneo.pdf p.2=D": modelo indicado a mano para el examen que empieza
en esa página (p. ej., si no lo marcó); se puede repetir. En el CSV queda anotado.
--dni "escaneo.pdf p.50=55080114": igual, para el DNI (con --alumnos pone el nombre).

--corregido hojas.pdf: PDF con cada hoja escaneada (enderezada) y la corrección
en rojo: X sobre cada respuesta equivocada y círculo en la correcta; en la hoja 1,
aciertos, errores, en blanco (incluye las de varias marcas) y nota en sus casillas.
"""
import argparse
import csv
import json
import os
import sys

import cv2
import numpy as np
import pymupdf
from PIL import Image, ImageDraw, ImageFont

S = 8.0                 # px por mm de la imagen enderezada (~203 ppp)
MARCADA = 0.45          # relleno a partir del cual una burbuja está marcada
DUDOSA = 0.18           # entre DUDOSA y MARCADA: marca débil o tachón -> revisar
R_INTERIOR = 0.85        # se mide dentro de un círculo de radio 0.85·r (sin tocar el borde impreso)
EXT_IMAGEN = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp")


# --- Lectura de páginas ------------------------------------------------------
def paginas(rutas, dpi):
    """Genera (etiqueta, imagen en gris) para cada página de cada fichero."""
    for ruta in rutas:
        nombre = os.path.basename(ruta)
        if ruta.lower().endswith(EXT_IMAGEN):
            img = cv2.imdecode(np.fromfile(ruta, np.uint8), cv2.IMREAD_GRAYSCALE)
            if img is None:
                sys.exit(f"error: no se puede leer la imagen {ruta}")
            yield nombre, img
            continue
        with pymupdf.open(ruta) as doc:
            for i, pag in enumerate(doc, start=1):
                pix = pag.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
                img = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, :pix.width]
                yield f"{nombre} p.{i}", img.copy()


# --- Registro de la hoja -----------------------------------------------------
def buscar_cuadrados(img, lado_px):
    """Centros (x, y) de manchas negras casi cuadradas de tamaño parecido a lado_px."""
    _, bn = cv2.threshold(img, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    conts, _ = cv2.findContours(bn, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    res = []
    for c in conts:
        (cx, cy), (w, h), _ = cv2.minAreaRect(c)
        # (la marca de orientación mide 3/5 de una de esquina: debe quedar fuera)
        if min(w, h) < 0.78 * lado_px or max(w, h) > 1.3 * lado_px or max(w, h) > 1.25 * min(w, h):
            continue
        if cv2.contourArea(c) < 0.85 * w * h:      # un círculo relleno da ~0.79
            continue
        res.append((cx, cy))
    return res


def registrar(img, lay):
    """Devuelve la Pagina enderezada o lanza ValueError."""
    if img.shape[1] > img.shape[0]:                 # apaisada: girar a vertical
        img = cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    W, H = lay["pagina"]["ancho"], lay["pagina"]["alto"]
    mr = lay["marcas_registro"]
    for intento in range(2):
        esc = img.shape[1] / W                      # px por mm aproximados del escaneo
        cands = buscar_cuadrados(img, mr["lado"] * esc)
        origen = []
        for clave in ("TL", "TR", "BR", "BL"):
            ex, ey = (v * esc for v in mr["centros"][clave])
            mejor = min(cands, key=lambda p: (p[0] - ex) ** 2 + (p[1] - ey) ** 2, default=None)
            if mejor is None or np.hypot(mejor[0] - ex, mejor[1] - ey) > 25 * esc:
                raise ValueError(f"no se encuentra la marca de la esquina {clave}")
            origen.append(mejor)
        destino = [[x * S, y * S] for x, y in (mr["centros"][c] for c in ("TL", "TR", "BR", "BL"))]
        M = cv2.getPerspectiveTransform(np.float32(origen), np.float32(destino))
        rec = Pagina(cv2.warpPerspective(img, M, (int(W * S), int(H * S)), flags=cv2.INTER_AREA,
                                         borderValue=255))
        # Marca de orientación: junto a TL si está bien; junto a BR si está del revés
        ox, oy = mr["orientacion"]["centro"]
        bien = oscuridad(rec, ox, oy, 0.8)
        reves = oscuridad(rec, W - ox, H - oy, 0.8)
        if bien > 0.5 and bien > reves:
            return rec
        if reves > 0.5 and intento == 0:
            img = cv2.rotate(img, cv2.ROTATE_180)
            continue
        break
    raise ValueError("no se encuentra la marca de orientación")


def oscuridad(rec, x, y, r):
    """Fracción de píxeles oscuros en el círculo de centro (x, y) y radio r (mm)."""
    cx, cy, rp = x * S, y * S, max(r * S, 1.5)
    x0, x1 = int(cx - rp), int(cx + rp) + 1
    y0, y1 = int(cy - rp), int(cy + rp) + 1
    trozo = rec.img[max(y0, 0):y1, max(x0, 0):x1]
    yy, xx = np.mgrid[max(y0, 0):y1, max(x0, 0):x1]
    disco = (xx - cx) ** 2 + (yy - cy) ** 2 <= rp ** 2
    if not disco.any():
        return 0.0
    return float((trozo[disco] < rec.umbral).mean())


class Pagina:
    """Página enderezada (gris, S px/mm) y su umbral de tinta."""

    def __init__(self, img):
        self.orig = img                                     # sin suavizar, para el PDF corregido
        self.img = cv2.GaussianBlur(img, (3, 3), 0)
        papel = np.percentile(self.img, 95)                 # blanco del papel
        otsu, _ = cv2.threshold(self.img, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        self.umbral = min(otsu, 0.75 * papel)               # tinta: claramente más oscura que el papel


# --- Lectura de burbujas -------------------------------------------------------
def leer_grupo(rec, centros, r):
    """Rellenos de un grupo de burbujas excluyentes -> (índices marcados, dudoso, rellenos)."""
    f = [oscuridad(rec, x, y, R_INTERIOR * r) for x, y in centros]
    marcadas = [i for i, v in enumerate(f) if v >= MARCADA]
    dudoso = any(DUDOSA <= v < MARCADA for v in f)
    return marcadas, dudoso, f


def identificar_hoja(rec, lay):
    mh = lay.get("marcas_hoja")
    if not mh:
        return 1
    hoja = 0
    for h, centros in mh["centros"].items():
        if all(oscuridad(rec, x, y, 0.8) > 0.5 for x, y in centros):
            hoja = max(hoja, int(h))
    if hoja == 0:
        raise ValueError("no se reconoce el número de hoja (cuadraditos de abajo)")
    return hoja


def leer_pagina(rec, hoja, lay):
    """Devuelve dict con dni, modelo, respuestas {q: letra|''|'*'}, avisos y
    marcas [(x, y, r, relleno)] para dibujar la revisión."""
    out = {"respuestas": {}, "avisos": [], "marcas": []}

    def grupo(centros, r):
        m, dud, f = leer_grupo(rec, centros, r)
        out["marcas"] += [(x, y, r, v) for (x, y), v in zip(centros, f)]
        return m, dud

    if hoja == 1:
        d = lay["dni"]
        dni = ""
        for c, col in enumerate(d["centros"]):
            m, dud = grupo(col, d["radio"])
            if len(m) == 1:
                dni += str(d["filas_digito"][m[0]])
            else:
                dni += "?"
                out["avisos"].append(f"DNI col. {c + 1} {'vacía' if not m else 'con varias marcas'}")
            if dud:
                out["avisos"].append(f"DNI col. {c + 1} dudosa")
        out["dni"] = dni
        mo = lay.get("modelo")
        if mo:
            m, dud = grupo(mo["centros"], mo["radio"])
            out["modelo"] = mo["etiquetas"][m[0]] if len(m) == 1 else "?"
            if len(m) != 1:
                out["avisos"].append("modelo " + ("sin marcar" if not m else "con varias marcas"))
            if dud:
                out["avisos"].append("modelo dudoso")
        else:
            out["modelo"] = "A"
    rp = lay["respuestas"]
    for q, h in rp["hoja"].items():
        if h != hoja:
            continue
        m, dud = grupo(rp["centros"][q], rp["radio"])
        out["respuestas"][int(q)] = "" if not m else rp["opciones"][m[0]] if len(m) == 1 else "*"
        if dud:
            out["avisos"].append(f"pregunta {q} dudosa")
    return out


def analizar(img, lay):
    """Imagen escaneada -> (Pagina enderezada, nº de hoja, lecturas). Lanza ValueError si no se puede."""
    rec = registrar(img, lay)
    hoja = identificar_hoja(rec, lay)
    return rec, hoja, leer_pagina(rec, hoja, lay)


def dibujar(rec, info):
    """Página enderezada (BGR) con las lecturas: verde = marcada, naranja = dudosa, gris = vacía."""
    img = cv2.cvtColor(rec.img, cv2.COLOR_GRAY2BGR)
    for x, y, r, v in info["marcas"]:
        if v >= MARCADA:
            color, grosor = (0, 170, 0), 2
        elif v >= DUDOSA:
            color, grosor = (0, 140, 255), 3
        else:
            color, grosor = (170, 170, 170), 1
        cv2.circle(img, (int(x * S), int(y * S)), int(r * S) + 3, color, grosor)
    for i, aviso in enumerate(info["avisos"][:12]):
        cv2.putText(img, aviso, (30, 60 + 28 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 220), 2)
    return img


ROJO = (200, 0, 0)


def _fuente(px):
    for nombre in ("arialbd.ttf", "arial.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(nombre, px)
        except OSError:
            pass
    return ImageFont.load_default(px)


def pagina_corregida(gris, hoja, info, al, lay, sol):
    """Página enderezada (gris) -> imagen RGB con la corrección en rojo: X sobre la
    respuesta equivocada, círculo en la correcta y, en la hoja 1, las casillas rellenas."""
    im = Image.fromarray(gris).convert("RGB")
    d = ImageDraw.Draw(im)
    if al.get("clave"):     # nombre según la lista de alumnos, entre la cabecera y "Apellidos y nombre"
        d.text((188 * S, 31 * S), f"{nombre_completo(al)} · {al['clave']}", fill=ROJO,
               font=_fuente(int(3.5 * S)), anchor="rm")
    rp = lay["respuestas"]
    clave = clave_de(al["modelo"], sol)
    if clave:
        R = (rp["radio"] + 0.8) * S
        for q, r in info["respuestas"].items():
            buena = clave[q - 1]
            if r in ("", "*") or buena == "-" or r == buena:
                continue
            cs = rp["centros"][str(q)]
            x, y = (v * S for v in cs[rp["opciones"].index(r)])
            d.line([(x - R, y - R), (x + R, y + R)], fill=ROJO, width=5)
            d.line([(x - R, y + R), (x + R, y - R)], fill=ROJO, width=5)
            x, y = (v * S for v in cs[rp["opciones"].index(buena)])
            d.ellipse([x - R, y - R, x + R, y + R], outline=ROJO, width=5)
    c, _ = resultado(al, lay, sol)
    if hoja == 1 and c:
        valores = {"aciertos": c["aciertos"], "errores": c["errores"],
                   "blancos": c["blancos"] + c["multiples"], "nota": f"{c['nota']:.2f}".replace(".", ",")}
        cas = (lay.get("profesorado") or {}).get("casillas")
        if cas:
            f = _fuente(int(5.5 * S))
            for k, v in valores.items():
                x0, y0, x1, y1 = (t * S for t in cas[k])
                d.text(((x0 + x1) / 2, (y0 + y1) / 2), str(v), fill=ROJO, font=f, anchor="mm")
        else:   # layout antiguo, sin posiciones de las casillas: resumen arriba
            d.text((22 * S, 29 * S), f"Aciertos {valores['aciertos']} · Errores {valores['errores']} · "
                   f"En blanco {valores['blancos']} · Nota {valores['nota']}", fill=ROJO, font=_fuente(int(4 * S)))
    return im


def escribir_pdf_corregido(ruta, hojas, lay, sol):
    """hojas: [(etiqueta, hoja o None si ilegible, info, imagen gris, alumno)] en orden de escaneo."""
    doc = pymupdf.open()
    for etiqueta, hoja, info, gris, al in hojas:
        if hoja is None:
            im = Image.fromarray(gris).convert("RGB")
            ImageDraw.Draw(im).text((40, 40), f"{etiqueta}: no se pudo leer; sin corregir",
                                    fill=ROJO, font=_fuente(40))
        else:
            im = pagina_corregida(gris, hoja, info, al, lay, sol)
        jpg = cv2.imencode(".jpg", cv2.cvtColor(np.asarray(im), cv2.COLOR_RGB2BGR),
                           [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes()
        pag = doc.new_page(width=595.28, height=841.89)          # A4 en puntos
        pag.insert_image(pag.rect, stream=jpg)
    doc.save(ruta, garbage=3, deflate=True)


def guardar_revision(rec, info, carpeta, nombre):
    os.makedirs(carpeta, exist_ok=True)
    limpio = "".join(c if c.isalnum() or c in "-_." else "_" for c in nombre)
    cv2.imencode(".png", dibujar(rec, info))[1].tofile(os.path.join(carpeta, limpio + ".png"))


# --- Lista de alumnos (opcional) -------------------------------------------------
def _sin_tildes(s):
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn").lower().strip()


def normalizar_dni(s):
    """'12345678Z', '1234567', 'X1234567L', '12.345.678-Z' -> 8 dígitos ('01234567'...).
    La X/Y/Z inicial del NIE pasa a 0/1/2, como se pide en la hoja. None si no hay cifras."""
    s = str(s).strip().upper()
    if s and s[0] in "XYZ":
        s = str("XYZ".index(s[0])) + s[1:]
    cifras = "".join(c for c in s if c.isdigit())
    if not cifras or len(cifras) > 8:
        return None
    return cifras.zfill(8)


def _leer_tabla(ruta):
    """Filas (listas de texto) de un CSV o de la primera hoja de un .xlsx."""
    if ruta.lower().endswith((".xlsx", ".xlsm")):
        try:
            import openpyxl
        except ImportError:
            raise ValueError("para leer .xlsx hace falta openpyxl (py -m pip install openpyxl); "
                             "o guarda la lista como CSV desde Excel")
        wb = openpyxl.load_workbook(ruta, read_only=True, data_only=True)
        filas = [["" if v is None else str(v) for v in fila] for fila in wb.worksheets[0].iter_rows(values_only=True)]
        wb.close()
        return filas
    for cod in ("utf-8-sig", "cp1252", "latin-1"):     # latin-1 nunca falla
        try:
            with open(ruta, encoding=cod, newline="") as f:
                texto = f.read()
            break
        except UnicodeDecodeError:
            continue
    try:
        delim = csv.Sniffer().sniff(texto[:4096], delimiters=";,\t").delimiter
    except csv.Error:
        delim = ";"
    return list(csv.reader(texto.splitlines(), delimiter=delim))


def cargar_alumnos(ruta):
    """Lista de clase -> {dni normalizado: {"dni", "apellidos", "nombre"}}. Lanza ValueError.

    Necesita una fila de cabecera con una columna de DNI (DNI, NIF, NIE, Documento,
    Número de ID...) y "Apellidos" + "Nombre", o una sola columna "Apellidos y nombre"."""
    filas = [f for f in _leer_tabla(ruta) if any(c.strip() for c in f)]
    if len(filas) < 2:
        raise ValueError(f"{os.path.basename(ruta)} está vacío o no tiene cabecera")
    cab = [_sin_tildes(c) for c in filas[0]]
    if "paginas" in cab or "revisar" in cab:
        raise ValueError(f"{os.path.basename(ruta)} es un CSV de resultados, no una lista de alumnos")

    def col(pred):
        return next((i for i, c in enumerate(cab) if pred(c)), None)

    i_dni = col(lambda c: any(p in c for p in ("dni", "nif", "nie", "documento", "numero de id",
                                                "id number", "idnumber", "pasaporte")))
    i_ape = col(lambda c: "apellido" in c and "nombre" not in c)
    i_nom = col(lambda c: "nombre" in c and "apellido" not in c and "usuario" not in c)
    i_com = col(lambda c: ("apellido" in c and "nombre" in c) or "nombre completo" in c)
    if i_dni is None:     # sin cabecera reconocible: la columna que más parece un DNI
        cuenta = [sum(normalizar_dni(f[i]) is not None for f in filas[1:] if i < len(f))
                  for i in range(len(filas[0]))]
        if cuenta and max(cuenta) >= 0.8 * (len(filas) - 1):
            i_dni = cuenta.index(max(cuenta))
    if i_dni is None:
        raise ValueError(f"no encuentro la columna del DNI en {os.path.basename(ruta)} "
                         f"(cabecera: {'; '.join(filas[0])})")
    if i_com is None and i_ape is None and i_nom is None:
        raise ValueError(f"no encuentro las columnas de apellidos y nombre en {os.path.basename(ruta)}")

    def celda(f, i):
        return f[i].strip() if i is not None and i < len(f) else ""

    lista, malos = {}, 0
    for f in filas[1:]:
        clave = normalizar_dni(celda(f, i_dni))
        if clave is None:
            malos += 1
            continue
        ape, nom = celda(f, i_ape), celda(f, i_nom)
        if i_ape is None and i_nom is None:
            ape = celda(f, i_com)
        lista[clave] = {"dni": celda(f, i_dni), "apellidos": ape, "nombre": nom}
    if not lista:
        raise ValueError(f"ninguna fila de {os.path.basename(ruta)} tiene un DNI válido")
    return lista


def nombre_completo(p):
    return ", ".join(x for x in (p.get("apellidos", ""), p.get("nombre", "")) if x)


def buscar_alumno(dni, lista):
    """DNI leído (8 caracteres, '?' = columna ilegible) -> (clave en la lista o None, aviso o None,
    clave sugerida o None). Solo se asigna el nombre si el DNI coincide exactamente; si no,
    se sugiere el candidato (si es único) para que el profesorado lo confirme."""
    if dni in lista:
        return dni, None, None
    if "?" in dni:
        cands = [k for k in lista if all(a in ("?", b) for a, b in zip(dni, k))]
    else:
        cands = [k for k in lista if sum(a != b for a, b in zip(dni, k)) == 1]
    if len(cands) == 1:
        return None, f"DNI no está en la lista; ¿es {nombre_completo(lista[cands[0]])} ({cands[0]})?", cands[0]
    return None, "DNI no está en la lista de alumnos", None


def fijar_dni(al, dni, lista=None):
    """DNI indicado a mano (o sugerencia aceptada). Pone apellidos y nombre si está en la
    lista y quita los avisos de lectura del DNI. Lanza ValueError si el DNI no es válido."""
    clave = normalizar_dni(dni)
    if clave is None:
        raise ValueError(f"'{dni}' no es un DNI válido (hasta 8 cifras)")
    if not al.get("dni_leido"):
        al["dni_leido"] = al["dni"]
    al["dni"] = clave
    al["dni_manual"] = True
    al["sugerencia"] = None
    p = (lista or {}).get(clave)
    al["clave"] = clave if p else None
    al["apellidos"], al["nombre"] = (p["apellidos"], p["nombre"]) if p else ("", "")
    al["avisos"] = [a for a in al["avisos"] if not a.startswith("DNI")]
    if lista and not p:
        al["avisos"].append("DNI no está en la lista de alumnos")


def fijar_modelo(al, modelo):
    """Modelo indicado a mano (p. ej. el alumno no lo marcó): sustituye al leído
    y quita los avisos de lectura del modelo."""
    al["modelo"] = modelo
    al["modelo_manual"] = True
    al["avisos"] = [a for a in al["avisos"] if not a.startswith("modelo ")]


def modelos_posibles(lay, sol):
    mo = lay.get("modelo")
    return list(mo["etiquetas"]) if mo else sorted(sol["modelos"]) if sol else ["A"]


def sin_examen(alumnos, lista):
    """Claves de la lista que no aparecen en ningún examen leído."""
    vistos = {al.get("clave") for al in alumnos}
    return [k for k in lista if k not in vistos]


# --- Agrupación de hojas por estudiante -----------------------------------------
def _alumno(paginas, hojas, avisos, dni="", modelo=""):
    return {"paginas": paginas, "dni": dni, "modelo": modelo, "respuestas": {}, "avisos": avisos,
            "hojas": hojas, "clave": None, "apellidos": "", "nombre": "", "sugerencia": None}


class Agrupador:
    """Junta las hojas 1, 2, ... de cada estudiante (en el orden del escaneo).
    Con lista de alumnos ({dni: datos}, ver cargar_alumnos) pone apellidos y nombre."""

    def __init__(self, lista=None):
        self.alumnos, self.actual, self.lista = [], None, lista

    def error(self, etiqueta, ex):
        self.alumnos.append(_alumno([etiqueta], set(), [f"página ilegible: {ex}"]))
        self.actual = None
        return self.alumnos[-1]

    def pagina(self, etiqueta, hoja, info):
        """Añade una hoja leída; devuelve (alumno al que pertenece, aviso o None)."""
        aviso, act = None, self.actual
        if hoja == 1:
            act = _alumno([etiqueta], {1}, [], info["dni"], info["modelo"])
            if "?" not in act["dni"]:
                otro = next((al for al in self.alumnos if al["dni"] == act["dni"] and 1 in al["hojas"]), None)
                if otro:
                    act["avisos"].append(f"DNI repetido (también en {otro['paginas'][0]})")
            if self.lista:
                clave, av, act["sugerencia"] = buscar_alumno(act["dni"], self.lista)
                if clave:
                    act["clave"] = clave
                    act["apellidos"] = self.lista[clave]["apellidos"]
                    act["nombre"] = self.lista[clave]["nombre"]
                if av:
                    act["avisos"].append(av)
            self.alumnos.append(act)
        elif act is None or hoja in act["hojas"] or hoja - 1 not in act["hojas"]:
            aviso = f"hoja {hoja} fuera de orden; se registra aparte"
            act = _alumno([etiqueta], {hoja}, [f"hoja {hoja} sin su hoja 1"])
            self.alumnos.append(act)
        else:
            act["paginas"].append(etiqueta)
            act["hojas"].add(hoja)
        act["respuestas"].update(info["respuestas"])
        act["avisos"] += info["avisos"]
        self.actual = act
        return act, aviso


# --- Corrección ------------------------------------------------------------------
def cargar_soluciones(ruta, lay):
    """Lee y valida el JSON de soluciones. Lanza ValueError si algo no cuadra."""
    with open(ruta, encoding="utf-8") as f:
        sol = json.load(f)
    if not isinstance(sol.get("modelos"), dict) or not sol["modelos"]:
        raise ValueError(f"{os.path.basename(ruta)} no tiene el bloque \"modelos\"")
    n, k = lay["respuestas"]["preguntas"], len(lay["respuestas"]["opciones"])
    sol.setdefault("acierto", 1.0)
    if sol.get("error", "auto") == "auto":
        sol["error"] = -1.0 / (k - 1)
    sol.setdefault("nota_maxima", 10.0)
    sol.setdefault("nota_minima_cero", True)
    validas = set(lay["respuestas"]["opciones"]) | {"-"}
    for mod, clave in sol["modelos"].items():
        clave = clave.replace(" ", "").lower()
        if len(clave) != n:
            raise ValueError(f"la clave del modelo {mod} tiene {len(clave)} respuestas y deberían ser {n}")
        if set(clave) - validas:
            raise ValueError(f"letras no válidas en la clave del modelo {mod}: "
                             f"{''.join(sorted(set(clave) - validas))}")
        sol["modelos"][mod] = clave
    return sol


def clave_de(modelo, sol):
    claves = sol["modelos"]
    if len(claves) == 1:
        return next(iter(claves.values()))
    return claves.get(modelo)


def corregir(resp, modelo, sol):
    clave = clave_de(modelo, sol)
    if clave is None:
        return None
    a = e = b = mult = 0
    for q, buena in enumerate(clave, start=1):
        if buena == "-":                          # pregunta anulada: no cuenta
            continue
        r = resp.get(q, "")
        if r == "":
            b += 1
        elif r == "*":                            # varias marcas: cuenta como en blanco
            mult += 1
        elif r == buena:
            a += 1
        else:
            e += 1
    validas = sum(c != "-" for c in clave)
    bruto = a * sol["acierto"] + e * sol["error"]
    nota = bruto / (validas * sol["acierto"]) * sol["nota_maxima"] if validas else 0.0
    if sol["nota_minima_cero"]:
        nota = max(nota, 0.0)
    return {"aciertos": a, "errores": e, "blancos": b, "multiples": mult, "nota": round(nota, 2)}


def resultado(al, lay, sol):
    """Corrección y avisos finales de un alumno -> (dict de corrección o None, lista de avisos)."""
    avisos = list(al["avisos"])
    n_hojas = lay["hojas"]
    if al["hojas"] and len(al["hojas"]) < n_hojas:
        avisos.append(f"faltan hojas ({len(al['hojas'])} de {n_hojas})")
    if any(v == "*" for v in al["respuestas"].values()):
        avisos.append("preguntas con varias marcas: " +
                      ", ".join(str(q) for q, v in sorted(al["respuestas"].items()) if v == "*"))
    c = None
    if sol and al["hojas"]:
        c = corregir(al["respuestas"], al["modelo"], sol)
        if c is None:
            avisos.append(f"no hay clave para el modelo '{al['modelo']}'")
    return c, avisos


def escribir_csv(ruta, alumnos, lay, sol, lista=None):
    """Con lista de alumnos añade apellidos y nombre, y al final una fila por cada
    alumno de la lista sin examen leído."""
    n = lay["respuestas"]["preguntas"]
    campos = ["paginas", "dni"] + (["apellidos", "nombre"] if lista else []) + ["modelo"]
    if sol:
        campos += ["aciertos", "errores", "blancos", "multiples", "nota"]
    campos += ["revisar"] + [f"p{q}" for q in range(1, n + 1)]
    with open(ruta, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(campos)
        for al in alumnos:
            c, avisos = resultado(al, lay, sol)
            fila = [" + ".join(al["paginas"]), al["dni"]]
            if lista:
                fila += [al["apellidos"], al["nombre"]]
            fila.append(al["modelo"])
            if sol:
                fila += [""] * 5 if c is None else [
                    c["aciertos"], c["errores"], c["blancos"], c["multiples"],
                    f"{c['nota']:.2f}".replace(".", ",")]
            if al.get("modelo_manual"):         # queda constancia, pero no es un aviso
                avisos = [f"(modelo {al['modelo']} puesto a mano)"] + avisos
            if al.get("dni_manual"):
                avisos = [f"(DNI puesto a mano; se leyó {al['dni_leido'] or 'nada'})"] + avisos
            fila.append("; ".join(avisos))
            fila += [al["respuestas"].get(q, "") for q in range(1, n + 1)]
            w.writerow(fila)
        for k in sin_examen(alumnos, lista or {}):
            p = lista[k]
            w.writerow(["", k, p["apellidos"], p["nombre"], ""] + [""] * (5 if sol else 0)
                       + ["sin examen (no presentado o DNI mal marcado)"] + [""] * n)


# --- Principal --------------------------------------------------------------------
def main():
    p = argparse.ArgumentParser(description="Lee y corrige hojas de respuestas escaneadas.")
    p.add_argument("escaneos", nargs="+", help="PDF del escáner o imágenes de las hojas")
    p.add_argument("-l", "--layout", required=True, help="el _layout.json generado por gen_hoja.py")
    p.add_argument("-s", "--soluciones", help="JSON con las claves de respuestas (sin él, solo lee)")
    p.add_argument("-o", "--salida", default="resultados.csv", help="CSV de salida (def. resultados.csv)")
    p.add_argument("--revision", help="carpeta donde guardar cada hoja con las lecturas dibujadas")
    p.add_argument("--corregido", help="PDF de salida con las hojas corregidas (requiere --soluciones)")
    p.add_argument("-a", "--alumnos", help="lista de clase (CSV o .xlsx) con DNI, apellidos y nombre")
    p.add_argument("-m", "--modelo", action="append", default=[], metavar="'PÁGINA=MOD'",
                   help="fija a mano el modelo del examen que empieza en esa página, p. ej. "
                        "--modelo \"escaneo.pdf p.2=D\" (se puede repetir)")
    p.add_argument("-d", "--dni", action="append", default=[], metavar="'PÁGINA=DNI'",
                   help="fija a mano el DNI del examen que empieza en esa página (con --alumnos "
                        "pone también el nombre), p. ej. --dni \"escaneo.pdf p.50=55080114\"")
    p.add_argument("--dpi", type=int, default=200, help="resolución al leer los PDF (def. 200)")
    args = p.parse_args()
    if args.corregido and not args.soluciones:
        sys.exit("error: --corregido necesita --soluciones")

    with open(args.layout, encoding="utf-8") as f:
        lay = json.load(f)
    try:
        sol = cargar_soluciones(args.soluciones, lay) if args.soluciones else None
        lista = cargar_alumnos(args.alumnos) if args.alumnos else None
    except (OSError, ValueError) as ex:
        sys.exit(f"error: {ex}")
    if lista:
        print(f"Lista de alumnos: {len(lista)} con DNI")
    fijos = {}
    validos = modelos_posibles(lay, sol)
    for m in args.modelo:
        pag, _, mod = m.rpartition("=")
        if not pag or mod.strip().upper() not in validos:
            sys.exit(f"error: --modelo \"{m}\": usa \"PÁGINA=MODELO\" con modelo {', '.join(validos)}")
        fijos[pag.strip()] = mod.strip().upper()
    dnis = {}
    for m in args.dni:
        pag, _, d = m.rpartition("=")
        if not pag or normalizar_dni(d) is None:
            sys.exit(f"error: --dni \"{m}\": usa \"PÁGINA=DNI\" (hasta 8 cifras)")
        dnis[pag.strip()] = d.strip()

    grupos, hojas = Agrupador(lista), []
    for etiqueta, img in paginas(args.escaneos, args.dpi):
        try:
            rec, hoja, info = analizar(img, lay)
        except ValueError as ex:
            print(f"{etiqueta}: ERROR, {ex}")
            al = grupos.error(etiqueta, ex)
            if args.corregido:
                hojas.append((etiqueta, None, None, img, al))
            continue
        if args.revision:
            guardar_revision(rec, info, args.revision, etiqueta)
        al, aviso = grupos.pagina(etiqueta, hoja, info)
        if args.corregido:
            hojas.append((etiqueta, hoja, info, rec.orig, al))
        if aviso:
            print(f"{etiqueta}: AVISO, {aviso}")
        quien = f" ({nombre_completo(al)})" if hoja == 1 and al["clave"] else ""
        avs = al["avisos"] if hoja == 1 else info["avisos"]     # en la hoja 1, también los de la lista
        print(f"{etiqueta}: hoja {hoja}" + (f", DNI {info['dni']}{quien}, modelo {info['modelo']}" if hoja == 1 else "")
              + (f"  [{'; '.join(avs)}]" if avs else ""))

    for al in grupos.alumnos:
        pag = al["paginas"][0]
        if pag in fijos and 1 in al["hojas"]:
            fijar_modelo(al, fijos.pop(pag))
            print(f"{pag}: modelo fijado a mano en {al['modelo']}")
        if pag in dnis and 1 in al["hojas"]:
            fijar_dni(al, dnis.pop(pag), lista)
            print(f"{pag}: DNI fijado a mano en {al['dni']}" + (f" ({nombre_completo(al)})" if al["clave"] else ""))
    for pag in list(fijos) + list(dnis):
        print(f"AVISO: --modelo/--dni: no hay ningún examen que empiece en \"{pag}\"")

    escribir_csv(args.salida, grupos.alumnos, lay, sol, lista)
    if args.corregido:
        escribir_pdf_corregido(args.corregido, hojas, lay, sol)
        print(f"Hojas corregidas -> {args.corregido}")
    dudosos = sum(1 for al in grupos.alumnos if resultado(al, lay, sol)[1])
    print(f"\n{len(grupos.alumnos)} examen(es) -> {args.salida}"
          + (f"  ({dudosos} con avisos: mira la columna 'revisar')" if dudosos else ""))
    if lista:
        faltan = len(sin_examen(grupos.alumnos, lista))
        if faltan:
            print(f"{faltan} alumno(s) de la lista sin examen: van al final del CSV")


if __name__ == "__main__":
    main()
