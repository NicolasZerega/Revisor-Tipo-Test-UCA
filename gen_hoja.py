"""Genera una hoja de respuestas OMR (LaTeX/TikZ) y su layout en JSON.

Uso:
    py gen_hoja.py --config hoja.json --pdf
    py gen_hoja.py -n 40 -k 3 --asignatura "Estadística" --titulo "Examen parcial" --pdf
    py gen_hoja.py --help

Los parámetros se toman, por este orden de prioridad: línea de órdenes >
fichero --config (JSON) > valores por defecto (DEFAULTS). Los textos se
escriben normalmente (con tildes y ñ); el script los pasa a notación LaTeX.

Las preguntas se reparten en columnas y, si hace falta, se reduce el tamaño de
las burbujas. Si aun así no caben, se añaden hojas (la 1 lleva DNI y modelo;
las siguientes solo respuestas, con k cuadraditos centrados abajo en la hoja k).

Coordenadas en mm, con origen en la esquina SUPERIOR izquierda de la hoja A4
(210 x 297), x hacia la derecha, y hacia abajo.
"""
import argparse
import json
import math
import os
import subprocess
import sys

DEFAULTS = {
    "asignatura": "Análisis de Datos I",
    "grado": "Grado en Psicología",
    "curso": "Curso 2026-2027",
    "fecha": "",                      # opcional: 4.ª línea bajo el curso (vacía = no sale)
    "titulo": "Examen final",
    "universidad": "Universidad de Cádiz",
    "subtitulo": "Hoja de respuestas – Test",
    "preguntas": 15,
    "opciones": 4,
    "modelos": 4,
    "salida": "Hoja_respuestas",
}
MAX_OPC, MAX_MOD = 10, 6

W, H = 210.0, 297.0

# --- Marcas de registro (cuadrados negros en las esquinas) ------------------
FID = 5.0
fid_centros = {"TL": (12, 12), "TR": (198, 12), "BL": (12, 285), "BR": (198, 285)}
ORIENT = {"centro": (21, 12), "lado": 3.0}        # marca pequeña a la derecha de TL
PAG_MARCA = {"lado": 3.0, "y": 285.0, "dx": 6.0}  # k cuadraditos en la hoja k (si hay >1)

# --- Zonas -------------------------------------------------------------------
AREA_X = (22.0, 188.0)            # ancho útil del contenido
COL_D = (136.0, 188.0)            # columna derecha de la hoja 1 (modelo + profesorado)
AREA_Y1 = (178.0, 276.0)          # hoja 1: (y del título "Respuestas", límite inferior)
AREA_YN = (50.0, 276.0)           # hojas siguientes

# DNI: 8 columnas x 10 filas (dígitos 0-9)
R_DNI, DNI_X0, DNI_DX, DNI_Y0, DNI_DY = 2.3, 33.0, 8.0, 104.0, 6.8
DNI_Y_FIN = DNI_Y0 + 9 * DNI_DY + 5
dni = [[(DNI_X0 + c * DNI_DX, DNI_Y0 + d * DNI_DY) for d in range(10)] for c in range(8)]

# Respuestas: tamaños (radio, separación horizontal, separación vertical),
# de más holgado a más compacto. Se usa el que necesite menos hojas.
TAMANOS = [(2.6, 10.0, 9.5), (2.5, 9.0, 8.5), (2.4, 8.0, 7.5), (2.2, 7.0, 6.5), (2.0, 6.5, 6.0)]
LBL, PAD_R, GAP_MIN = 12.0, 4.0, 4.0  # margen izq. (número), margen dcho., hueco entre bloques

# --- Texto -------------------------------------------------------------------
ACENTOS = {
    "á": r"\'a", "é": r"\'e", "í": r"\'i", "ó": r"\'o", "ú": r"\'u",
    "Á": r"\'A", "É": r"\'E", "Í": r"\'I", "Ó": r"\'O", "Ú": r"\'U",
    "à": r"\`a", "è": r"\`e", "ì": r"\`i", "ò": r"\`o", "ù": r"\`u",
    "ü": r"\"u", "Ü": r"\"U", "ï": r"\"i", "ñ": r"\~n", "Ñ": r"\~N",
    "ç": r"\c{c}", "Ç": r"\c{C}", "–": "--", "—": "---", "º": r"\textordmasculine{}",
    "ª": r"\textordfeminine{}", "¿": r"?`", "¡": r"!`",
}
ESPECIALES = {
    "\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#",
    "_": r"\_", "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}",
}


def tex(s):
    """Texto normal -> LaTeX (tildes y ñ en notación de acentos, especiales escapados)."""
    out = "".join(ESPECIALES.get(c, ACENTOS.get(c, c)) for c in str(s))
    if any(ord(c) > 127 for c in out):
        malos = sorted({c for c in out if ord(c) > 127})
        raise ValueError(f"caracteres sin traducción a LaTeX: {' '.join(malos)}")
    return out


def P(x, y):
    """mm desde arriba-izquierda -> coordenada TikZ (origen abajo-izquierda)."""
    return f"({x:.2f}mm,{H - y:.2f}mm)"


# --- Reparto de las respuestas ----------------------------------------------
def ancho_bloque(k, t):
    r, dx, _ = t
    return LBL + (k - 1) * dx + r + PAD_R


def capacidad(area_y, k, t):
    """(columnas, filas) máximas que caben en la zona."""
    ancho = AREA_X[1] - AREA_X[0]
    ncol = int((ancho + GAP_MIN) // (ancho_bloque(k, t) + GAP_MIN))
    y0 = area_y[0] + 16
    nfil = int((area_y[1] - 6 - y0) // t[2]) + 1
    return ncol, max(nfil, 0)


def planificar(n, k):
    """Elige tamaño y reparte las preguntas en hojas. Devuelve (tamaño, [[preguntas hoja 1], ...])."""
    mejor = None
    for t in TAMANOS:
        cap1 = math.prod(capacidad(AREA_Y1, k, t))
        capn = math.prod(capacidad(AREA_YN, k, t))
        if capn == 0:
            continue
        hojas = 1 + math.ceil(max(0, n - cap1) / capn)
        if mejor is None or hojas < mejor[0]:
            mejor = (hojas, t, cap1, capn)
    if mejor is None:
        raise ValueError(f"{k} opciones no caben a lo ancho de la hoja")
    _, t, cap1, capn = mejor
    qs = list(range(1, n + 1))
    reparto = [qs[:cap1]] if cap1 else [[]]
    resto = qs[cap1:]
    while resto:
        reparto.append(resto[:capn])
        resto = resto[capn:]
    return t, reparto


# --- Dibujo --------------------------------------------------------------------
def marcas(a, hoja, n_hojas):
    for (cx, cy) in fid_centros.values():
        a(rf"\fill[black] {P(cx - FID/2, cy - FID/2)} rectangle {P(cx + FID/2, cy + FID/2)};")
    (ox, oy), s = ORIENT["centro"], ORIENT["lado"] / 2
    a(rf"\fill[black] {P(ox - s, oy - s)} rectangle {P(ox + s, oy + s)};")
    centros = []
    if n_hojas > 1:
        s = PAG_MARCA["lado"] / 2
        for i in range(hoja):
            cx = W / 2 + (i - (hoja - 1) / 2) * PAG_MARCA["dx"]
            centros.append((cx, PAG_MARCA["y"]))
            a(rf"\fill[black] {P(cx - s, PAG_MARCA['y'] - s)} rectangle {P(cx + s, PAG_MARCA['y'] + s)};")
    return centros


def cabecera(a, cfg, hoja, n_hojas):
    izq = r"\\".join(tex(cfg[c]) for c in ("asignatura", "grado", "curso", "fecha") if cfg[c])
    dcha = r"\\".join(tex(cfg[c]) for c in ("titulo", "universidad", "subtitulo"))
    a(rf"\node[anchor=north west,align=left,font=\scshape\small] at {P(28, 9)} {{{izq}}};")
    a(rf"\node[anchor=north east,align=right,font=\scshape\small] at {P(182, 9)} {{{dcha}}};")
    a(rf"\draw[line width=0.4pt] {P(AREA_X[0], 27)} -- {P(AREA_X[1], 27)};")
    if n_hojas > 1:
        a(rf"\node[anchor=north east,font=\scriptsize] at {P(AREA_X[1], 28)} {{Hoja {hoja} de {n_hojas}}};")


def linea(a, x, y, etiqueta, x0, x1):
    a(rf"\node[anchor=west,font=\bfseries\small] at {P(x, y)} {{{etiqueta}}};")
    a(rf"\draw[dotted] {P(x0, y + 1.5)} -- {P(x1, y + 1.5)};")


def respuestas(a, preguntas, area_y, k, t):
    r, dx, dy = t
    nfil_max = capacidad(area_y, k, t)[1]
    ncol = math.ceil(len(preguntas) / nfil_max)
    nfil = math.ceil(len(preguntas) / ncol)
    bw = ancho_bloque(k, t)
    ancho = AREA_X[1] - AREA_X[0]
    gap = (ancho - ncol * bw) / (ncol - 1) if ncol > 1 else 0   # bloques justificados
    y0 = area_y[0] + 16
    a(rf"\node[tit,anchor=west] at {P(AREA_X[0] - 1, area_y[0])} {{Respuestas}};")
    centros = {}
    for c in range(ncol):
        qs = preguntas[c * nfil:(c + 1) * nfil]
        bx = AREA_X[0] + c * (bw + gap)
        xa = bx + LBL
        for j in range(k):
            a(rf"\node[lbl,font=\bfseries\footnotesize] at {P(xa + j * dx, y0 - 8)} {{{LETRAS[j]}}};")
        for f, q in enumerate(qs):
            y = y0 + f * dy
            a(rf"\node[lbl,font=\bfseries\footnotesize,anchor=east] at {P(xa - r - 2, y)} {{{q}.}};")
            centros[q] = [(xa + j * dx, y) for j in range(k)]
            for (x, yy) in centros[q]:
                a(rf"\draw[burb] {P(x, yy)} circle ({r}mm);")
        a(rf"\draw[line width=0.4pt,rounded corners=1mm] {P(bx, y0 - 13)} rectangle "
          rf"{P(bx + bw, y0 + (nfil - 1) * dy + 6)};")
    return centros


def hoja1(a, cfg):
    """Datos, instrucciones, DNI, modelo y casilla del profesorado. Devuelve centros del modelo."""
    X0, X1 = AREA_X
    linea(a, X0, 37, "Apellidos y nombre:", X0 + 37, X1)
    linea(a, X0, 47, "Grupo:", X0 + 15, X0 + 65)
    linea(a, X0 + 75, 47, "Firma:", X0 + 89, X1)

    a(rf"\node[anchor=north west,text width={X1 - X0}mm,align=left,font=\scriptsize] at {P(X0, 55)} {{"
      r"\textbf{Instrucciones.} Use bol\'igrafo \textbf{negro o azul oscuro} y rellene "
      r"\textbf{completamente} el c\'irculo elegido. Marque una sola opci\'on por pregunta. "
      r"La correcci\'on es autom\'atica: \textbf{no tache ni corrija}; si se equivoca, "
      r"pida una hoja nueva. No escriba, doble ni grape la hoja fuera de los recuadros, y no "
      r"marque cerca de los cuadrados negros de las esquinas. "
      r"Si tiene NIE, sustituya la letra inicial X, Y, Z por 0, 1, 2. "
      r"Si no tiene DNI ni NIE, marque el c\'odigo de 8 cifras que le indique el profesorado.\par"
      r"\medskip Ejemplo correcto: \tikz[baseline=-0.6ex]{\fill (0,0) circle (2.3mm);}"
      r"\qquad Incorrectos: \tikz[baseline=-0.6ex]{\draw (0,0) circle (2.3mm); "
      r"\draw (-1.6mm,-1.6mm)--(1.6mm,1.6mm) (-1.6mm,1.6mm)--(1.6mm,-1.6mm);}\;"
      r"\tikz[baseline=-0.6ex]{\draw (0,0) circle (2.3mm); \draw (-1.8mm,-0.2mm)--(-0.5mm,-1.5mm)--(1.8mm,1.6mm);}\;"
      r"\tikz[baseline=-0.6ex]{\draw (0,0) circle (2.3mm); \fill (0,0) circle (0.8mm);}"
      r"};")

    # DNI
    a(rf"\node[tit,anchor=west] at {P(DNI_X0 - 12, 83)} {{DNI / NIE (8 d\'igitos, sin letra)}};")
    for col in dni:
        x = col[0][0]
        a(rf"\draw[line width=0.4pt] {P(x - 3.2, 89)} rectangle {P(x + 3.2, 97)};")
    for d in range(10):
        a(rf"\node[lbl] at {P(DNI_X0 - 7, DNI_Y0 + d * DNI_DY)} {{{d}}};")
    for col in dni:
        for (x, y) in col:
            a(rf"\draw[burb] {P(x, y)} circle ({R_DNI}mm);")
    a(rf"\draw[line width=0.4pt,rounded corners=1mm] {P(DNI_X0 - 11, 86)} rectangle "
      rf"{P(DNI_X0 + 7 * DNI_DX + 5, DNI_Y_FIN)};")

    # Modelo (fila horizontal, centrada en la columna derecha)
    CX0, CX1 = COL_D
    m, modelo, res_y0 = cfg["modelos"], [], 86.0
    if m > 1:                      # con 0 o 1 modelo no hay nada que marcar
        mod_y, mdx = 106.0, min(10.0, 36.0 / max(m - 1, 1))
        r_mod = min(2.6, mdx / 2 - 1)
        modelo = [((CX0 + CX1) / 2 + (i - (m - 1) / 2) * mdx, mod_y) for i in range(m)]
        a(rf"\node[tit,anchor=west] at {P(CX0 - 1, 83)} {{Modelo}};")
        for i, (x, y) in enumerate(modelo):
            a(rf"\node[lbl,font=\bfseries\footnotesize] at {P(x, y - 8)} {{{MODELOS[i]}}};")
            a(rf"\draw[burb] {P(x, y)} circle ({r_mod}mm);")
        a(rf"\draw[line width=0.4pt,rounded corners=1mm] {P(CX0, 86)} rectangle {P(CX1, mod_y + 7)};")
        a(rf"\node[anchor=north west,text width={CX1 - CX0}mm,font=\scriptsize,align=left] at {P(CX0, mod_y + 9)} "
          r"{Marque el modelo que figura en su enunciado.};")
        res_y0 = 128.0
    else:
        r_mod = None

    # Casilla de uso interno: altura fija (con modelo, termina a la altura del DNI;
    # sin modelo, sube arriba y deja libre el resto de la columna)
    res_y1 = res_y0 + (DNI_Y_FIN - 128.0)
    a(rf"\node[tit,anchor=west,font=\itshape\small] at {P(CX0 - 1, res_y0 - 3)} {{Reservado al profesorado}};")
    a(rf"\draw[line width=0.4pt,rounded corners=1mm] {P(CX0, res_y0)} rectangle {P(CX1, res_y1)};")
    casillas = {}
    for i, (txt, clave) in enumerate([("Aciertos", "aciertos"), ("Errores", "errores"),
                                      ("En blanco", "blancos"), ("Nota", "nota")]):
        y = res_y0 + 6 + i * (res_y1 - res_y0 - 12) / 3
        a(rf"\node[anchor=west,font=\small] at {P(CX0 + 4, y)} {{{txt}}};")
        a(rf"\draw[line width=0.4pt] {P(CX1 - 26, y - 3.5)} rectangle {P(CX1 - 4, y + 3.5)};")
        casillas[clave] = [CX1 - 26, y - 3.5, CX1 - 4, y + 3.5]
    return modelo, r_mod, casillas


def hoja_extra(a):
    X0, X1 = AREA_X
    linea(a, X0, 37, "Apellidos y nombre:", X0 + 37, X1 - 50)
    linea(a, X1 - 45, 37, "DNI:", X1 - 35, X1)


# --- Principal -----------------------------------------------------------------
def leer_config():
    p = argparse.ArgumentParser(description="Genera la hoja de respuestas OMR (.tex + layout .json).")
    p.add_argument("-c", "--config", help="fichero JSON con cualquiera de los parámetros de abajo")
    p.add_argument("-n", "--preguntas", type=int, help=f"número de preguntas (def. {DEFAULTS['preguntas']})")
    p.add_argument("-k", "--opciones", type=int, help=f"alternativas por pregunta, 2-{MAX_OPC} (def. {DEFAULTS['opciones']})")
    p.add_argument("-m", "--modelos", type=int, help=f"modelos de examen, 0-{MAX_MOD}; 0 o 1 = sin bloque (def. {DEFAULTS['modelos']})")
    for c in ("asignatura", "grado", "curso", "fecha", "titulo", "universidad", "subtitulo"):
        p.add_argument(f"--{c}", help=f"def. \"{DEFAULTS[c]}\"")
    p.add_argument("-o", "--salida", help=f"nombre base de los ficheros de salida (def. {DEFAULTS['salida']})")
    p.add_argument("--pdf", action="store_true", help="compila también el PDF con pdflatex")
    args = p.parse_args()

    cfg = dict(DEFAULTS)
    if args.config:
        with open(args.config, encoding="utf-8") as f:
            fich = json.load(f)
        desconocidas = set(fich) - set(DEFAULTS)
        if desconocidas:
            sys.exit(f"error: claves desconocidas en {args.config}: {', '.join(sorted(desconocidas))}")
        cfg.update(fich)
    cfg.update({c: v for c, v in vars(args).items() if c in DEFAULTS and v is not None})
    return cfg, args.pdf


def validar(cfg):
    """Completa cfg con DEFAULTS y comprueba los valores. Lanza ValueError si algo no vale."""
    desconocidas = set(cfg) - set(DEFAULTS)
    if desconocidas:
        raise ValueError(f"claves desconocidas: {', '.join(sorted(desconocidas))}")
    cfg = {**DEFAULTS, **cfg}
    for c in ("preguntas", "opciones", "modelos"):
        try:
            cfg[c] = int(cfg[c])
        except (TypeError, ValueError):
            raise ValueError(f"\"{c}\" tiene que ser un número entero") from None
    if cfg["preguntas"] < 1:
        raise ValueError("tiene que haber al menos 1 pregunta")
    if not 2 <= cfg["opciones"] <= MAX_OPC:
        raise ValueError(f"las opciones deben estar entre 2 y {MAX_OPC}")
    if not 0 <= cfg["modelos"] <= MAX_MOD:
        raise ValueError(f"los modelos deben estar entre 0 y {MAX_MOD}")
    if not str(cfg["salida"]).strip():
        raise ValueError("falta el nombre de los ficheros de salida")
    for c in ("asignatura", "grado", "curso", "fecha", "titulo", "universidad", "subtitulo"):
        tex(cfg[c])                       # caracteres que LaTeX no admite
    return cfg


LETRAS, MODELOS = "abcdefghij", "ABCDEF"


def generar(cfg, pdf=False, base=None):
    """Escribe <base>.tex, <base>_layout.json y, con pdf=True, <base>.pdf.
    base = ruta sin extensión (por defecto cfg["salida"], relativa a la carpeta actual).
    Devuelve {"tex", "layout", "pdf" (o None), "resumen"}. Lanza ValueError si la
    configuración no vale y RuntimeError si falla pdflatex."""
    cfg = validar(cfg)
    base = base or cfg["salida"]
    n, k = cfg["preguntas"], cfg["opciones"]
    t, reparto = planificar(n, k)
    n_hojas = len(reparto)

    L = []
    a = L.append
    a(r"""\documentclass[10pt]{article}
\usepackage[T1]{fontenc}
\usepackage{lmodern}
\renewcommand{\familydefault}{\sfdefault}
\usepackage[a4paper,margin=0mm]{geometry}
\usepackage{tikz}
\pagestyle{empty}\hyphenpenalty=10000\exhyphenpenalty=10000
\begin{document}""")

    centros_resp, hoja_de, marcas_hoja, modelo, r_mod, casillas = {}, {}, {}, [], None, {}
    for h, qs in enumerate(reparto, start=1):
        if h > 1:
            a(r"\newpage")
        a(r"""\noindent\begin{tikzpicture}[x=1mm,y=1mm,
  burb/.style={draw,line width=0.35pt},
  lbl/.style={font=\footnotesize},
  tit/.style={font=\bfseries\small}]
\useasboundingbox (0,0) rectangle (210mm,297mm);""")
        marcas_hoja[h] = marcas(a, h, n_hojas)
        cabecera(a, cfg, h, n_hojas)
        if h == 1:
            modelo, r_mod, casillas = hoja1(a, cfg)
        else:
            hoja_extra(a)
        if qs:
            c = respuestas(a, qs, AREA_Y1 if h == 1 else AREA_YN, k, t)
            centros_resp.update(c)
            hoja_de.update({q: h for q in c})
        a(r"\end{tikzpicture}")
    a(r"\end{document}")

    with open(base + ".tex", "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")

    layout = {
        "unidades": "mm",
        "origen": "esquina superior izquierda de la hoja A4; x a la derecha, y hacia abajo",
        "pagina": {"ancho": W, "alto": H},
        "config": cfg,
        "hojas": n_hojas,
        "marcas_registro": {
            "lado": FID, "centros": fid_centros, "orientacion": ORIENT,
            "nota": "Iguales en todas las hojas. La marca de orientación (pequeña) está a la "
                    "derecha de TL: si aparece en otra esquina, la hoja está girada."},
        "marcas_hoja": None if n_hojas == 1 else {
            "lado": PAG_MARCA["lado"], "centros": {str(h): [list(p) for p in c] for h, c in marcas_hoja.items()},
            "nota": "En la hoja k hay k cuadraditos centrados en el borde inferior."},
        "dni": {"hoja": 1, "radio": R_DNI, "columnas": 8, "filas_digito": list(range(10)),
                "centros": [[list(p) for p in col] for col in dni],
                "nota": "centros[columna][dígito]"},
        "profesorado": {"hoja": 1, "casillas": casillas,
                        "nota": "rectángulos [x0, y0, x1, y1] de las casillas del profesorado"},
        "modelo": None if not modelo else {
            "hoja": 1, "radio": r_mod, "etiquetas": list(MODELOS[:len(modelo)]),
            "centros": [list(p) for p in modelo]},
        "respuestas": {"radio": t[0], "opciones": list(LETRAS[:k]), "preguntas": n,
                       "hoja": {str(q): h for q, h in hoja_de.items()},
                       "centros": {str(q): [list(p) for p in fila] for q, fila in centros_resp.items()}},
    }
    with open(base + "_layout.json", "w", encoding="utf-8") as f:
        json.dump(layout, f, ensure_ascii=False, indent=2)

    out = {"tex": base + ".tex", "layout": base + "_layout.json", "pdf": None,
           "resumen": f"{n} preguntas x {k} opciones, {n_hojas} hoja(s), burbujas de radio {t[0]} mm"}

    if pdf:
        carpeta, nombre = os.path.split(os.path.abspath(base + ".tex"))
        try:
            res = subprocess.run(["pdflatex", "-interaction=nonstopmode", "-halt-on-error", nombre],
                                 cwd=carpeta, capture_output=True, text=True, errors="replace",
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except FileNotFoundError:
            raise RuntimeError("no se encuentra pdflatex: instala MiKTeX o TeX Live "
                               "(o genera solo el .tex)") from None
        if res.returncode != 0:
            raise RuntimeError("error al compilar con pdflatex; mira el .log\n" + res.stdout[-1500:])
        for ext in (".aux", ".log"):
            try:
                os.remove(os.path.join(carpeta, nombre[:-4] + ext))
            except OSError:
                pass
        out["pdf"] = base + ".pdf"
    return out


def main():
    cfg, pdf = leer_config()
    try:
        out = generar(cfg, pdf)
    except (ValueError, RuntimeError) as ex:
        sys.exit(f"error: {ex}")
    print(f"{out['tex']} y {out['layout']}: {out['resumen']}")
    if out["pdf"]:
        print(out["pdf"])


if __name__ == "__main__":
    main()
