"""Interfaz gráfica del lector de hojas de respuestas.

Uso:  py revisor_gui.py

Elige la hoja (layout), las soluciones y, si quieres nombres, la lista de alumnos
(CSV o .xlsx con DNI, apellidos y nombre); abre el PDF del escáner y verás cada
página según la va leyendo el lector: verde = marcada, naranja = dudosa,
gris = vacía. Al terminar, "Guardar CSV…" escribe el mismo CSV que lector.py.

"Nueva…" (junto a la hoja) genera una hoja de respuestas como gen_hoja.py, y
"Editar…" (junto a las soluciones) abre un editor de las claves de cada modelo.
"""
import glob
import json
import math
import os
import queue
import shutil
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import cv2
import numpy as np
import pymupdf
from PIL import Image, ImageTk

import gen_hoja as G
import lector as L

CARPETA = os.path.dirname(os.path.abspath(__file__))
SIN_SOL = "(ninguna: solo leer)"
SIN_LISTA = "(ninguna)"
ZOOMS = ["Ajustar", "Ancho", "50 %", "75 %", "100 %"]


def contar_paginas(rutas):
    n = 0
    for r in rutas:
        if r.lower().endswith(L.EXT_IMAGEN):
            n += 1
        else:
            with pymupdf.open(r) as d:
                n += len(d)
    return n


def trabajador(rutas, lay, dpi, cola, parar):
    """Hilo de fondo: lee cada página y manda el resultado a la cola."""
    try:
        cola.put(("total", contar_paginas(rutas)))
        for etiqueta, img in L.paginas(rutas, dpi):
            if parar.is_set():
                break
            try:
                rec, hoja, info = L.analizar(img, lay)
                dib = cv2.imencode(".jpg", L.dibujar(rec, info))[1].tobytes()
                orig = cv2.imencode(".jpg", rec.orig)[1].tobytes()      # para el PDF corregido
                cola.put(("pagina", etiqueta, hoja, info, dib, orig, None))
            except ValueError as ex:
                crudo = cv2.imencode(".jpg", img)[1].tobytes()
                cola.put(("pagina", etiqueta, None, None, crudo, crudo, str(ex)))
    except Exception as ex:                       # PDF dañado, etc.
        cola.put(("fallo", str(ex)))
    cola.put(("fin",))


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Revisor de hojas tipo test")
        self.geometry("1400x900")
        self.minsize(900, 600)
        self.cola, self.parar, self.hilo = queue.Queue(), threading.Event(), None
        self.filas = {}          # iid -> dict(etiqueta, hoja, info, jpg, error, alumno)
        self.iids_alumno = {}    # id(alumno) -> [iid, ...]
        self.lay, self.sol_cargada = None, None   # los de la última lectura
        self.img_actual = None   # PIL.Image de la página seleccionada
        self.foto = None
        self._construir()
        self.after(60, self._atender_cola)

    # --- Interfaz ---------------------------------------------------------------
    def _construir(self):
        barra = ttk.Frame(self, padding=6)
        barra.pack(fill="x")
        ttk.Label(barra, text="Hoja (layout):").pack(side="left")
        layouts = self._ficheros_layout()
        self.layout = ttk.Combobox(barra, values=layouts, width=26)
        if layouts:
            self.layout.set(layouts[0])
        self.layout.pack(side="left", padx=(4, 0))
        ttk.Button(barra, text="…", width=3, command=lambda: self._elegir(
            self.layout, [("Layout", "*_layout.json"), ("JSON", "*.json")])).pack(side="left", padx=(2, 0))
        ttk.Button(barra, text="Nueva…", command=self._nueva_hoja).pack(side="left", padx=(2, 12))

        ttk.Label(barra, text="Soluciones:").pack(side="left")
        sols = [SIN_SOL] + self._ficheros_soluciones()
        self.sol = ttk.Combobox(barra, values=sols, width=26)
        self.sol.set(sols[1] if len(sols) > 1 else SIN_SOL)
        self.sol.bind("<<ComboboxSelected>>", lambda e: self._recargar_soluciones())
        self.sol.pack(side="left", padx=(4, 0))
        ttk.Button(barra, text="…", width=3, command=lambda: self._elegir(
            self.sol, [("JSON", "*.json")], self._recargar_soluciones)).pack(side="left", padx=(2, 0))
        ttk.Button(barra, text="Editar…", command=self._editar_soluciones).pack(side="left", padx=(2, 12))

        ttk.Label(barra, text="Alumnos:").pack(side="left")
        listas = [SIN_LISTA] + self._ficheros_alumnos()
        self.alumnos = ttk.Combobox(barra, values=listas, width=26)
        self.alumnos.set(listas[1] if len(listas) > 1 else SIN_LISTA)
        self.alumnos.pack(side="left", padx=(4, 0))
        ttk.Button(barra, text="…", width=3, command=lambda: self._elegir(
            self.alumnos, [("Lista de clase", "*.csv *.xlsx"), ("Todos", "*.*")])).pack(side="left", padx=(2, 12))

        self.b_abrir = ttk.Button(barra, text="Abrir PDF…", command=self.abrir)
        self.b_abrir.pack(side="left")
        self.b_parar = ttk.Button(barra, text="Detener", command=self.parar.set, state="disabled")
        self.b_parar.pack(side="left", padx=4)
        self.b_csv = ttk.Button(barra, text="Guardar CSV…", command=self.guardar, state="disabled")
        self.b_csv.pack(side="left")
        self.b_pdf = ttk.Button(barra, text="PDF corregido…", command=self.guardar_pdf, state="disabled")
        self.b_pdf.pack(side="left", padx=4)

        est = ttk.Frame(self, padding=(6, 0, 6, 4))
        est.pack(fill="x")
        self.progreso = ttk.Progressbar(est, length=260)
        self.progreso.pack(side="left")
        self.estado = tk.StringVar(value="Elige la hoja y las soluciones y abre el PDF del escáner.")
        ttk.Label(est, textvariable=self.estado).pack(side="left", padx=8)

        panel = ttk.PanedWindow(self, orient="horizontal")
        panel.pack(fill="both", expand=True, padx=6, pady=(0, 6))

        # Lista de páginas
        izq = ttk.Frame(panel)
        cols = ("pag", "hoja", "dni", "alumno", "mod", "nota", "avisos")
        self.tabla = ttk.Treeview(izq, columns=cols, show="headings", selectmode="browse")
        for c, t, w in zip(cols, ("Página", "Hoja", "DNI", "Alumno", "Mod.", "Nota", "Avisos"),
                           (130, 40, 80, 170, 40, 50, 200)):
            self.tabla.heading(c, text=t)
            self.tabla.column(c, width=w, anchor="w" if c in ("pag", "alumno", "avisos") else "center")
        self.tabla.tag_configure("error", background="#f6c9cc")
        self.tabla.tag_configure("aviso", background="#ffe8b3")
        sb = ttk.Scrollbar(izq, command=self.tabla.yview)
        self.tabla.configure(yscrollcommand=sb.set)
        self.seguir = tk.BooleanVar(value=True)
        ttk.Checkbutton(izq, text="Mostrar cada página según se lee", variable=self.seguir).pack(
            side="bottom", anchor="w", pady=(4, 0))
        sb.pack(side="right", fill="y")
        self.tabla.pack(side="left", fill="both", expand=True)
        self.tabla.bind("<<TreeviewSelect>>", lambda e: self._mostrar())
        panel.add(izq, weight=1)

        # Vista de la página + detalle
        dch = ttk.Frame(panel)
        vbar = ttk.Frame(dch)
        vbar.pack(fill="x")
        ttk.Label(vbar, text="Zoom:").pack(side="left")
        self.zoom = ttk.Combobox(vbar, values=ZOOMS, width=8, state="readonly")
        self.zoom.set("Ajustar")
        self.zoom.bind("<<ComboboxSelected>>", lambda e: self._pintar())
        self.zoom.pack(side="left", padx=4)
        ttk.Label(vbar, text="  Verde = marcada · Naranja = dudosa · Gris = vacía",
                  foreground="#555").pack(side="left")
        self.modelo = ttk.Combobox(vbar, width=4, state="disabled")
        self.modelo.bind("<<ComboboxSelected>>", lambda e: self._cambiar_modelo())
        self.modelo.pack(side="right")
        ttk.Label(vbar, text="Modelo de este examen (cambiar a mano):").pack(side="right", padx=4)

        lienzo = ttk.Frame(dch)
        lienzo.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(lienzo, background="#808080", highlightthickness=0)
        hs = ttk.Scrollbar(lienzo, orient="horizontal", command=self.canvas.xview)
        vs = ttk.Scrollbar(lienzo, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(xscrollcommand=hs.set, yscrollcommand=vs.set)
        hs.pack(side="bottom", fill="x")
        vs.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda e: self._pintar() if self.zoom.get() in ZOOMS[:2] else None)
        self.canvas.bind("<MouseWheel>", lambda e: self.canvas.yview_scroll(-e.delta // 120, "units"))

        acc = ttk.Frame(dch)
        acc.pack(fill="x", pady=(4, 0))
        self.b_sugerencia = ttk.Button(acc, text="Sí, es…", command=self._aceptar_sugerencia)
        self.b_cambiar_dni = ttk.Button(acc, text="Cambiar alumno / DNI…", command=self._elegir_alumno,
                                        state="disabled")
        self.b_cambiar_dni.pack(side="left")

        self.detalle = tk.Text(dch, height=9, wrap="word", font=("Consolas", 10))
        self.detalle.tag_configure("bien", foreground="#107010")
        self.detalle.tag_configure("mal", foreground="#c00000")
        self.detalle.tag_configure("gris", foreground="#888888")
        self.detalle.tag_configure("negrita", font=("Consolas", 10, "bold"))
        self.detalle.tag_configure("aviso", foreground="#b05a00")
        self.detalle.pack(fill="x", pady=(4, 0))
        panel.add(dch, weight=3)

    def _ficheros_layout(self):
        return sorted(os.path.basename(p) for p in glob.glob(os.path.join(CARPETA, "*_layout.json")))

    def _ficheros_soluciones(self):
        res = []
        for p in sorted(glob.glob(os.path.join(CARPETA, "*.json"))):
            if p.endswith("_layout.json"):
                continue
            try:
                with open(p, encoding="utf-8") as f:
                    if isinstance(json.load(f).get("modelos"), dict):   # la config de la hoja también
                                                                        # tiene "modelos", pero es un número
                        res.append(os.path.basename(p))
            except (OSError, ValueError):
                pass
        return res

    def _ficheros_alumnos(self):
        """CSV/xlsx de la carpeta que parecen listas de clase (los CSV de notas se descartan)."""
        res = []
        for p in sorted(glob.glob(os.path.join(CARPETA, "*.csv")) + glob.glob(os.path.join(CARPETA, "*.xlsx"))):
            try:
                L.cargar_alumnos(p)
                res.append(os.path.basename(p))
            except (OSError, ValueError):
                pass
        return res

    def _elegir(self, combo, tipos, despues=None):
        p = filedialog.askopenfilename(initialdir=CARPETA, filetypes=tipos)
        if p:
            combo.set(p)
            if despues:
                despues()

    def _ruta(self, nombre):
        return nombre if os.path.isabs(nombre) else os.path.join(CARPETA, nombre)

    def _nombre(self, ruta):
        """Nombre corto para los desplegables si el fichero está en la carpeta del programa."""
        r = os.path.abspath(ruta)
        return os.path.basename(r) if os.path.normcase(os.path.dirname(r)) == os.path.normcase(CARPETA) else r

    # --- Generar la hoja y editar las soluciones -------------------------------------
    def _nueva_hoja(self):
        cfg = dict(G.DEFAULTS)
        try:            # parte de la hoja elegida, para cambiar solo lo que haga falta
            with open(self._ruta(self.layout.get()), encoding="utf-8") as f:
                cfg.update({c: v for c, v in json.load(f)["config"].items() if c in G.DEFAULTS})
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        DialogoHoja(self, cfg, self._usar_layout)

    def _usar_layout(self, ruta):
        self.layout.configure(values=self._ficheros_layout())
        self.layout.set(self._nombre(ruta))

    def _editar_soluciones(self):
        try:
            with open(self._ruta(self.layout.get()), encoding="utf-8") as f:
                lay = json.load(f)
            lay["respuestas"]["preguntas"], lay["respuestas"]["opciones"]
        except (OSError, ValueError, KeyError, TypeError) as ex:
            messagebox.showerror("Falta la hoja", "Elige primero la hoja (layout) del examen, o genérala "
                                 f"con «Nueva…»: las soluciones dependen de sus preguntas y opciones.\n\n{ex}")
            return
        s = self.sol.get()
        DialogoSoluciones(self, lay, os.path.basename(self.layout.get()),
                          None if s in ("", SIN_SOL) else self._ruta(s), self._usar_soluciones)

    def _usar_soluciones(self, ruta):
        self.sol.configure(values=[SIN_SOL] + self._ficheros_soluciones())
        self.sol.set(self._nombre(ruta))
        self._recargar_soluciones()

    def _recargar_soluciones(self):
        """Si ya hay hojas leídas, las vuelve a corregir con las soluciones elegidas."""
        if not self.filas or self.lay is None:
            return
        s = self.sol.get()
        try:
            self.sol_cargada = None if s in ("", SIN_SOL) else L.cargar_soluciones(self._ruta(s), self.lay)
        except (OSError, ValueError, KeyError) as ex:
            self.estado.set(f"No se pudo corregir con {os.path.basename(s)}: {ex}")
            return
        for iid in self.filas:
            self._actualizar_fila(iid)
        f = self._seleccionada()
        if f:
            self._controles_alumno(f["alumno"])
            self._detalle(f)
        leyendo = self.hilo is not None and self.hilo.is_alive()
        self.b_pdf.configure(state="normal" if self.sol_cargada and self.grupos.alumnos and not leyendo
                             else "disabled")
        self.estado.set("Notas recalculadas con " + (os.path.basename(s) if self.sol_cargada else "ninguna solución")
                        + ". Vuelve a guardar el CSV / PDF corregido.")

    # --- Lectura ----------------------------------------------------------------
    def abrir(self):
        try:
            with open(self._ruta(self.layout.get()), encoding="utf-8") as f:
                self.lay = json.load(f)
            s = self.sol.get()
            self.sol_cargada = None if s in ("", SIN_SOL) else L.cargar_soluciones(self._ruta(s), self.lay)
            a = self.alumnos.get()
            self.lista = None if a in ("", SIN_LISTA) else L.cargar_alumnos(self._ruta(a))
        except (OSError, ValueError, KeyError) as ex:
            messagebox.showerror("No se puede empezar", f"Revisa la hoja, las soluciones y la lista de alumnos:\n\n{ex}")
            return
        rutas = filedialog.askopenfilenames(
            initialdir=CARPETA, title="Escaneos a corregir",
            filetypes=[("PDF o imágenes", "*.pdf *.png *.jpg *.jpeg *.tif *.tiff"), ("Todos", "*.*")])
        if not rutas:
            return
        self.rutas = list(rutas)
        self.tabla.delete(*self.tabla.get_children())
        self.filas.clear()
        self.iids_alumno.clear()
        self.grupos = L.Agrupador(self.lista)
        self.img_actual = None
        self._controles_alumno(None)
        self.canvas.delete("all")
        self.detalle.delete("1.0", "end")
        self.parar.clear()
        self.progreso.configure(value=0, maximum=1)
        self.b_abrir.configure(state="disabled")
        self.b_csv.configure(state="disabled")
        self.b_pdf.configure(state="disabled")
        self.b_parar.configure(state="normal")
        self.estado.set("Leyendo…")
        self.hilo = threading.Thread(target=trabajador, daemon=True,
                                     args=(self.rutas, self.lay, 200, self.cola, self.parar))
        self.hilo.start()

    def _atender_cola(self):
        try:
            for _ in range(20):
                msg = self.cola.get_nowait()
                getattr(self, "_m_" + msg[0])(*msg[1:])
        except queue.Empty:
            pass
        self.after(60, self._atender_cola)

    def _m_total(self, n):
        self.progreso.configure(maximum=max(n, 1))

    def _m_pagina(self, etiqueta, hoja, info, jpg, orig, error):
        if error:
            alumno = self.grupos.error(etiqueta, error)
        else:
            alumno, _ = self.grupos.pagina(etiqueta, hoja, info)
        iid = str(len(self.filas))
        self.filas[iid] = {"etiqueta": etiqueta, "hoja": hoja, "info": info, "jpg": jpg,
                           "orig": orig, "error": error, "alumno": alumno}
        self.iids_alumno.setdefault(id(alumno), []).append(iid)
        self.tabla.insert("", "end", iid=iid)
        for i in self.iids_alumno[id(alumno)]:      # la nota cambia al llegar las hojas 2, 3...
            self._actualizar_fila(i)
        n = len(self.filas)
        self.progreso.configure(value=n)
        self.estado.set(f"Leyendo… {n} de {int(self.progreso['maximum'])} páginas")
        if self.seguir.get():
            self.tabla.selection_set(iid)
            self.tabla.see(iid)

    def _actualizar_fila(self, iid):
        f = self.filas[iid]
        al = f["alumno"]
        c, avisos = L.resultado(al, self.lay, self.sol_cargada)
        nota = f"{c['nota']:.2f}".replace(".", ",") if c else ""
        if f["error"]:
            vals = (f["etiqueta"], "?", "", "", "", "", f"ilegible: {f['error']}")
            tag = "error"
        else:
            mod = al["modelo"] + (" ✎" if al.get("modelo_manual") else "")
            dni = al["dni"] + (" ✎" if al.get("dni_manual") else "")
            vals = (f["etiqueta"], f["hoja"], dni, L.nombre_completo(al), mod, nota,
                    "; ".join(avisos))
            tag = "aviso" if avisos else ""
        self.tabla.item(iid, values=vals, tags=(tag,))

    def _m_fallo(self, texto):
        messagebox.showerror("Error al leer", texto)

    def _m_fin(self):
        self.b_abrir.configure(state="normal")
        self.b_parar.configure(state="disabled")
        als = self.grupos.alumnos
        if als:
            self.b_csv.configure(state="normal")
            if self.sol_cargada:
                self.b_pdf.configure(state="normal")
        con = sum(1 for al in als if L.resultado(al, self.lay, self.sol_cargada)[1])
        parado = " (detenido)" if self.parar.is_set() else ""
        faltan = len(L.sin_examen(als, self.lista)) if self.lista else 0
        self.estado.set(f"Terminado{parado}: {len(self.filas)} páginas, {len(als)} examen(es), "
                        f"{con} con avisos (en naranja/rojo)"
                        + (f", {faltan} de la lista sin examen (al final del CSV)" if faltan else "")
                        + ". Guarda el CSV cuando quieras.")

    def guardar(self):
        base = os.path.splitext(os.path.basename(self.rutas[0]))[0]
        p = filedialog.asksaveasfilename(
            initialdir=os.path.dirname(self.rutas[0]), initialfile=f"notas_{base}.csv",
            defaultextension=".csv", filetypes=[("CSV", "*.csv")])
        if not p:
            return
        try:
            L.escribir_csv(p, self.grupos.alumnos, self.lay, self.sol_cargada, self.lista)
        except OSError as ex:
            messagebox.showerror("No se pudo guardar", f"{ex}\n\n¿Está abierto en Excel?")
            return
        self.estado.set(f"Guardado: {p}")

    def guardar_pdf(self):
        base = os.path.splitext(os.path.basename(self.rutas[0]))[0]
        p = filedialog.asksaveasfilename(
            initialdir=os.path.dirname(self.rutas[0]), initialfile=f"corregido_{base}.pdf",
            defaultextension=".pdf", filetypes=[("PDF", "*.pdf")])
        if not p:
            return
        self.estado.set("Generando el PDF corregido…")
        self.update_idletasks()
        hojas = [(f["etiqueta"], None if f["error"] else f["hoja"], f["info"],
                  cv2.imdecode(np.frombuffer(f["orig"], np.uint8), cv2.IMREAD_GRAYSCALE), f["alumno"])
                 for f in self.filas.values()]
        try:
            L.escribir_pdf_corregido(p, hojas, self.lay, self.sol_cargada)
        except Exception as ex:
            messagebox.showerror("No se pudo guardar", f"{ex}\n\n¿Está abierto en otro programa?")
            return
        self.estado.set(f"Guardado: {p}")

    # --- Vista ------------------------------------------------------------------
    def _mostrar(self):
        sel = self.tabla.selection()
        if not sel:
            return
        f = self.filas[sel[0]]
        al = f["alumno"]
        self._controles_alumno(al)
        bgr = cv2.imdecode(np.frombuffer(f["jpg"], np.uint8), cv2.IMREAD_COLOR)
        self.img_actual = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
        self._pintar()
        self._detalle(f)

    # --- Cambios a mano (modelo, DNI) -------------------------------------------------
    def _seleccionada(self):
        sel = self.tabla.selection()
        return self.filas[sel[0]] if sel else None

    def _controles_alumno(self, al):
        """Activa el modelo y los botones de DNI solo en exámenes con su hoja 1."""
        ok = al is not None and 1 in al["hojas"]
        if ok:
            self.modelo.configure(state="readonly", values=L.modelos_posibles(self.lay, self.sol_cargada))
            self.modelo.set(al["modelo"])
        else:
            self.modelo.set("")
            self.modelo.configure(state="disabled")
        self.b_cambiar_dni.configure(state="normal" if ok else "disabled")
        sug = al.get("sugerencia") if ok and self.lista else None
        if sug:
            self.b_sugerencia.configure(text=f"Sí, es {L.nombre_completo(self.lista[sug])} ({sug})")
            self.b_sugerencia.pack(side="left", padx=(0, 6), before=self.b_cambiar_dni)
        else:
            self.b_sugerencia.pack_forget()

    def _tras_cambio(self, f, texto):
        al = f["alumno"]
        for i in self.iids_alumno[id(al)]:
            self._actualizar_fila(i)
        self._detalle(f)
        self._controles_alumno(al)
        self.estado.set(f"{al['paginas'][0]}: {texto}. Vuelve a guardar el CSV / PDF corregido.")

    def _cambiar_modelo(self):
        f = self._seleccionada()
        if not f:
            return
        al, nuevo = f["alumno"], self.modelo.get()
        if not nuevo or nuevo == al["modelo"]:
            return
        L.fijar_modelo(al, nuevo)
        self._tras_cambio(f, f"modelo cambiado a mano a {nuevo}")

    def _poner_dni(self, f, dni):
        al = f["alumno"]
        otro = next((a for a in self.grupos.alumnos if a is not al and a["dni"] == L.normalizar_dni(dni)
                     and 1 in a["hojas"]), None)
        if otro and not messagebox.askyesno(
                "DNI repetido", f"El DNI {L.normalizar_dni(dni)} ya está en el examen de "
                                f"{otro['paginas'][0]}. ¿Ponerlo de todas formas?"):
            return
        L.fijar_dni(al, dni, self.lista)
        quien = f" ({L.nombre_completo(al)})" if al["clave"] else ""
        self._tras_cambio(f, f"DNI cambiado a mano a {al['dni']}{quien}")

    def _aceptar_sugerencia(self):
        f = self._seleccionada()
        if f and f["alumno"].get("sugerencia"):
            self._poner_dni(f, f["alumno"]["sugerencia"])

    def _elegir_alumno(self):
        f = self._seleccionada()
        if f:
            DialogoAlumno(self, f["alumno"], self.lista, lambda dni: self._poner_dni(f, dni))

    def _pintar(self):
        if self.img_actual is None:
            return
        cw, ch = max(self.canvas.winfo_width(), 50), max(self.canvas.winfo_height(), 50)
        w, h = self.img_actual.size
        z = self.zoom.get()
        if z == "Ajustar":
            esc = min(cw / w, ch / h)
        elif z == "Ancho":
            esc = cw / w
        else:
            esc = int(z.split()[0]) / 100
        img = self.img_actual.resize((max(int(w * esc), 1), max(int(h * esc), 1)), Image.LANCZOS)
        self.foto = ImageTk.PhotoImage(img)
        self.canvas.delete("all")
        x0 = max((cw - img.width) // 2, 0)
        self.canvas.create_image(x0, 0, anchor="nw", image=self.foto)
        self.canvas.configure(scrollregion=(0, 0, max(img.width, cw), img.height))

    def _detalle(self, f):
        t = self.detalle
        t.delete("1.0", "end")
        if f["error"]:
            t.insert("end", f"{f['etiqueta']}: no se pudo leer la página.\n", "negrita")
            t.insert("end", f"Motivo: {f['error']}\n", "mal")
            t.insert("end", "Comprueba que se ven bien los cuatro cuadrados negros de las esquinas.", "gris")
            return
        al, info = f["alumno"], f["info"]
        c, avisos = L.resultado(al, self.lay, self.sol_cargada)
        quien = f" ({L.nombre_completo(al)})" if al["clave"] else ""
        if al.get("dni_manual"):
            quien += f" [a mano; se leyó {al['dni_leido'] or 'nada'}]"
        t.insert("end", f"{f['etiqueta']}  ·  hoja {f['hoja']}  ·  DNI {al['dni'] or '—'}{quien}  ·  "
                        f"modelo {al['modelo'] or '—'}" + (" (a mano)" if al.get("modelo_manual") else ""),
                 "negrita")
        if c:
            t.insert("end", f"   →  nota {c['nota']:.2f}".replace(".", ",") +
                     f"  ({c['aciertos']} aciertos, {c['errores']} errores, {c['blancos']} en blanco"
                     + (f", {c['multiples']} con varias marcas" if c["multiples"] else "") + ")", "negrita")
        t.insert("end", "\n")
        clave = L.clave_de(al["modelo"], self.sol_cargada) if self.sol_cargada else None
        for q, r in sorted(info["respuestas"].items()):
            buena = clave[q - 1] if clave else None
            txt = r if r else "·"
            if buena == "-":
                tag = "gris"
            elif buena is None or r in ("", "*"):
                tag = "gris" if r == "" else "aviso" if r == "*" else ""
            else:
                tag = "bien" if r == buena else "mal"
            extra = f"({buena})" if buena and buena != "-" and r != buena else ""
            t.insert("end", f"{q:>3}:{txt}{extra:<4}", tag)
        if avisos:
            t.insert("end", "\n\nRevisar: " + "; ".join(avisos), "aviso")


class DialogoAlumno(tk.Toplevel):
    """Elegir el alumno de la lista (con buscador) o escribir el DNI a mano."""

    def __init__(self, padre, al, lista, al_aceptar):
        super().__init__(padre)
        self.title(f"Alumno del examen {al['paginas'][0]}")
        self.transient(padre)
        self.geometry("520x440")
        self.lista, self.al_aceptar = lista or {}, al_aceptar
        ttk.Label(self, padding=(8, 8, 8, 0), text=f"DNI leído: {al.get('dni_leido') or al['dni'] or '—'}.  "
                  + ("Busca por apellido, nombre o DNI, o escribe el DNI correcto:" if lista
                     else "Escribe el DNI correcto (sin lista de alumnos no se pone nombre):")).pack(anchor="w")
        self.texto = tk.StringVar()
        e = ttk.Entry(self, textvariable=self.texto)
        e.pack(fill="x", padx=8, pady=6)
        e.focus_set()
        self.caja = tk.Listbox(self, activestyle="dotbox", font=("Consolas", 10))
        if lista:
            self.caja.pack(fill="both", expand=True, padx=8)
        self.caja.bind("<Double-Button-1>", lambda ev: self._aceptar())
        bot = ttk.Frame(self, padding=8)
        bot.pack(fill="x")
        ttk.Button(bot, text="Cancelar", command=self.destroy).pack(side="right")
        ttk.Button(bot, text="Aceptar", command=self._aceptar).pack(side="right", padx=6)
        self.bind("<Return>", lambda ev: self._aceptar())
        self.bind("<Escape>", lambda ev: self.destroy())
        self.orden = sorted(self.lista, key=lambda k: L._sin_tildes(L.nombre_completo(self.lista[k])))
        self.texto.trace_add("write", lambda *a: self._filtrar())
        self._filtrar()
        sug = al.get("sugerencia") or (al["dni"] if al["dni"] in self.lista else None)
        if sug in self.visibles:
            i = self.visibles.index(sug)
            self.caja.selection_set(i)
            self.caja.see(i)

    def _filtrar(self):
        q = L._sin_tildes(self.texto.get())
        self.visibles = [k for k in self.orden
                         if not q or q in L._sin_tildes(L.nombre_completo(self.lista[k])) or q in k]
        self.caja.delete(0, "end")
        for k in self.visibles:
            self.caja.insert("end", f"{k}  {L.nombre_completo(self.lista[k])}")
        if len(self.visibles) == 1:
            self.caja.selection_set(0)

    def _aceptar(self):
        sel = self.caja.curselection()
        if sel:
            dni = self.visibles[sel[0]]
        elif L.normalizar_dni(self.texto.get()):
            dni = self.texto.get()
        else:
            messagebox.showwarning("Falta el alumno", "Elige un alumno de la lista o escribe un DNI "
                                   "(hasta 8 cifras).", parent=self)
            return
        self.destroy()
        self.al_aceptar(dni)




# --- Generar la hoja de respuestas ---------------------------------------------------
TEXTOS_HOJA = [("asignatura", "Asignatura"), ("grado", "Grado"), ("curso", "Curso"),
               ("fecha", "Fecha (opcional)"), ("titulo", "Título"), ("universidad", "Universidad"),
               ("subtitulo", "Subtítulo")]
NUMEROS_HOJA = [("preguntas", "Preguntas", 1, 300, ""),
                ("opciones", "Opciones por pregunta", 2, G.MAX_OPC, "letras a, b, c…"),
                ("modelos", "Modelos de examen", 0, G.MAX_MOD, "0 o 1 = sin casilla de modelo")]


class DialogoHoja(tk.Toplevel):
    """Formulario con los mismos datos que gen_hoja.py; genera .tex, _layout.json y PDF."""

    def __init__(self, padre, cfg, al_generar):
        super().__init__(padre)
        self.title("Generar hoja de respuestas")
        self.transient(padre)
        self.resizable(False, False)
        self.al_generar, self.vars, self.hilo, self.confirmada = al_generar, {}, None, None
        f = ttk.Frame(self, padding=10)
        f.pack(fill="both", expand=True)
        f.columnconfigure(1, weight=1)
        arr = ttk.Frame(f)
        arr.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        ttk.Button(arr, text="Copiar datos de otra hoja…", command=self._cargar).pack(side="left")
        ttk.Label(arr, text="  (su _layout.json o su .json de configuración)", foreground="#555").pack(side="left")
        fila = 1
        for c, t in TEXTOS_HOJA:
            ttk.Label(f, text=t + ":").grid(row=fila, column=0, sticky="w", pady=2, padx=(0, 8))
            self.vars[c] = tk.StringVar()
            ttk.Entry(f, textvariable=self.vars[c], width=56).grid(row=fila, column=1, columnspan=2,
                                                                   sticky="ew", pady=2)
            fila += 1
        ttk.Separator(f).grid(row=fila, column=0, columnspan=3, sticky="ew", pady=8)
        fila += 1
        for c, t, lo, hi, nota in NUMEROS_HOJA:
            ttk.Label(f, text=t + ":").grid(row=fila, column=0, sticky="w", pady=2)
            self.vars[c] = tk.StringVar()
            ttk.Spinbox(f, from_=lo, to=hi, textvariable=self.vars[c], width=6).grid(
                row=fila, column=1, sticky="w", pady=2)
            ttk.Label(f, text=nota, foreground="#555").grid(row=fila, column=2, sticky="w")
            fila += 1
        self.plan = tk.StringVar()
        ttk.Label(f, textvariable=self.plan, foreground="#1a5fb4").grid(row=fila, column=0, columnspan=3,
                                                                        sticky="w", pady=(4, 0))
        fila += 1
        ttk.Separator(f).grid(row=fila, column=0, columnspan=3, sticky="ew", pady=8)
        fila += 1
        ttk.Label(f, text="Guardar como:").grid(row=fila, column=0, sticky="w")
        self.salida = tk.StringVar()
        ttk.Entry(f, textvariable=self.salida).grid(row=fila, column=1, sticky="ew")
        ttk.Button(f, text="…", width=3, command=self._elegir_salida).grid(row=fila, column=2, sticky="w",
                                                                           padx=(2, 0))
        fila += 1
        ttk.Label(f, foreground="#555", wraplength=520, justify="left",
                  text="Se crean <nombre>.tex, <nombre>_layout.json (el lector lo necesita para leer "
                       "estas hojas: no lo borres) y <nombre>.pdf para imprimir.").grid(
            row=fila, column=0, columnspan=3, sticky="w", pady=(2, 4))
        fila += 1
        hay_latex = shutil.which("pdflatex") is not None
        self.pdf = tk.BooleanVar(value=hay_latex)
        ttk.Checkbutton(f, variable=self.pdf, text="Compilar el PDF (necesita pdflatex: MiKTeX o TeX Live)"
                        + ("" if hay_latex else " — no se encuentra pdflatex")).grid(
            row=fila, column=0, columnspan=3, sticky="w")
        fila += 1
        self.guardar_cfg = tk.BooleanVar(value=True)
        ttk.Checkbutton(f, variable=self.guardar_cfg,
                        text="Guardar también la configuración (<nombre>.json, para gen_hoja.py --config)").grid(
            row=fila, column=0, columnspan=3, sticky="w")
        fila += 1
        bot = ttk.Frame(f)
        bot.grid(row=fila, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        self.estado = tk.StringVar()
        ttk.Label(bot, textvariable=self.estado).pack(side="left")
        self.b_cerrar = ttk.Button(bot, text="Cerrar", command=self._cerrar)
        self.b_cerrar.pack(side="right")
        self.b_generar = ttk.Button(bot, text="Generar", command=self._generar)
        self.b_generar.pack(side="right", padx=6)
        self.protocol("WM_DELETE_WINDOW", self._cerrar)
        self.bind("<Escape>", lambda e: self._cerrar())

        self._poner(cfg)
        for c in ("preguntas", "opciones", "modelos"):
            self.vars[c].trace_add("write", lambda *a: self._previsualizar())
        self._previsualizar()

    def _poner(self, cfg):
        cfg = {**G.DEFAULTS, **{c: v for c, v in cfg.items() if c in G.DEFAULTS}}
        for c, v in self.vars.items():
            v.set(str(cfg[c]))
        s = str(cfg["salida"])
        self.salida.set(os.path.normpath(s if os.path.isabs(s) else os.path.join(CARPETA, s)))
        self.confirmada = None

    def _cargar(self):
        p = filedialog.askopenfilename(parent=self, initialdir=CARPETA, title="Hoja de la que copiar los datos",
                                       filetypes=[("Layout o configuración", "*.json")])
        if not p:
            return
        try:
            with open(p, encoding="utf-8") as fh:
                d = json.load(fh)
            d = d.get("config", d)
            if not isinstance(d, dict) or not isinstance(d.get("preguntas"), int):
                raise ValueError("no parece la configuración de una hoja de respuestas")
        except (OSError, ValueError, AttributeError) as ex:
            messagebox.showerror("No se puede usar", f"{os.path.basename(p)}: {ex}", parent=self)
            return
        self._poner(d)

    def _previsualizar(self):
        try:
            n, k, m = (int(self.vars[c].get()) for c in ("preguntas", "opciones", "modelos"))
            if n < 1 or not 2 <= k <= G.MAX_OPC or not 0 <= m <= G.MAX_MOD:
                raise ValueError
            t, reparto = G.planificar(n, k)
        except ValueError:
            self.plan.set("")
            return
        mods = f"modelos {G.MODELOS[0]}–{G.MODELOS[m - 1]}" if m > 1 else "sin modelo"
        self.plan.set(f"→ opciones {G.LETRAS[0]}–{G.LETRAS[k - 1]}, {mods}; "
                      f"{len(reparto)} hoja(s) por alumno, burbujas de {t[0]} mm de radio")

    def _base(self):
        b = self.salida.get().strip()
        if os.path.splitext(b)[1].lower() in (".pdf", ".tex", ".json"):
            b = os.path.splitext(b)[0]
        if b.endswith("_layout"):
            b = b[:-len("_layout")]
        return os.path.normpath(b if os.path.isabs(b) else os.path.join(CARPETA, b)) if b else ""

    def _elegir_salida(self):
        b = self._base() or os.path.join(CARPETA, G.DEFAULTS["salida"])
        p = filedialog.asksaveasfilename(parent=self, initialdir=os.path.dirname(b),
                                         initialfile=os.path.basename(b) + ".pdf", defaultextension=".pdf",
                                         filetypes=[("PDF", "*.pdf")], title="Guardar la hoja como")
        if p:
            self.salida.set(os.path.normpath(os.path.splitext(p)[0]))
            self.confirmada = self._base()          # el diálogo ya ha preguntado si sobrescribir

    def _generar(self):
        base = self._base()
        cfg = {c: v.get().strip() for c, v in self.vars.items()}
        cfg["salida"] = os.path.basename(base)
        try:
            if not base:
                raise ValueError("falta el nombre de los ficheros (Guardar como)")
            if not os.path.isdir(os.path.dirname(base)):
                raise ValueError(f"no existe la carpeta {os.path.dirname(base)}")
            cfg = G.validar(cfg)
        except ValueError as ex:
            messagebox.showerror("Revisa los datos", str(ex), parent=self)
            return
        if (base != self.confirmada and os.path.exists(base + "_layout.json") and not messagebox.askyesno(
                "Ya existe", f"Ya existe {os.path.basename(base)}_layout.json y se sobrescribirá.\n\n"
                "Si ya imprimiste hojas con él y cambias las preguntas, las opciones o los modelos, "
                "no podrás leerlas. ¿Seguir?", icon="warning", parent=self)):
            return
        self.b_generar.configure(state="disabled")
        self.b_cerrar.configure(state="disabled")
        pdf = self.pdf.get()
        self.estado.set("Compilando el PDF…" if pdf else "Generando…")
        self.config(cursor="watch")
        self.resultado = None

        def tarea():
            try:
                self.resultado = ("ok", G.generar(cfg, pdf, base))
            except Exception as ex:                   # ValueError, RuntimeError (pdflatex), OSError
                self.resultado = ("error", ex)

        self.hilo = threading.Thread(target=tarea, daemon=True)
        self.hilo.start()
        self._esperar(cfg, base)

    def _esperar(self, cfg, base):
        if self.hilo.is_alive():
            self.after(150, self._esperar, cfg, base)
            return
        self.config(cursor="")
        self.b_generar.configure(state="normal")
        self.b_cerrar.configure(state="normal")
        self.estado.set("")
        tipo, res = self.resultado
        if tipo == "error":
            hecho = os.path.exists(base + "_layout.json") and isinstance(res, RuntimeError)
            if hecho:
                self.al_generar(base + "_layout.json")
            messagebox.showerror("No se pudo generar", str(res) + (
                "\n\nEl .tex y el _layout.json sí se han creado." if hecho else ""), parent=self)
            return
        if self.guardar_cfg.get():
            try:
                with open(base + ".json", "w", encoding="utf-8") as fh:
                    json.dump(cfg, fh, ensure_ascii=False, indent=2)
            except OSError as ex:
                messagebox.showwarning("Configuración", f"No se pudo guardar {base}.json:\n{ex}", parent=self)
        self.al_generar(res["layout"])
        texto = (f"{res['resumen']}.\n\nCreados en {os.path.dirname(base)}:\n  {os.path.basename(res['tex'])}\n"
                 f"  {os.path.basename(res['layout'])}" + (f"\n  {os.path.basename(res['pdf'])}" if res["pdf"] else ""))
        self.destroy()
        if res["pdf"]:
            if messagebox.askyesno("Hoja generada", texto + "\n\n¿Abrir el PDF?", parent=self.master):
                try:
                    os.startfile(res["pdf"])
                except (OSError, AttributeError) as ex:
                    messagebox.showerror("No se pudo abrir", str(ex), parent=self.master)
        else:
            messagebox.showinfo("Hoja generada", texto + "\n\nCompila el .tex con pdflatex para imprimirla.",
                                parent=self.master)

    def _cerrar(self):
        if self.hilo is None or not self.hilo.is_alive():
            self.destroy()


# --- Editor de soluciones --------------------------------------------------------------
class DialogoSoluciones(tk.Toplevel):
    """Una pestaña por modelo con una fila de botones (a, b, c… y – = anulada) por pregunta,
    y un campo para escribir la clave de corrido. Guarda el JSON que lee lector.py."""
    POR_COLUMNA = 20

    def __init__(self, padre, lay, nombre_lay, ruta, al_guardar):
        super().__init__(padre)
        self.transient(padre)
        self.lay, self.ruta, self.al_guardar = lay, ruta, al_guardar
        self.nombre_lay = nombre_lay
        self.n = lay["respuestas"]["preguntas"]
        self.letras = list(lay["respuestas"]["opciones"])
        self.cargando, self.cambios = True, False
        sol = {}
        if ruta:
            try:
                with open(ruta, encoding="utf-8") as fh:
                    sol = json.load(fh)
                if not isinstance(sol.get("modelos"), dict):
                    raise ValueError('no tiene el bloque "modelos"')
            except (OSError, ValueError, AttributeError) as ex:
                messagebox.showwarning("Soluciones", f"No se pudo abrir {os.path.basename(ruta)} ({ex}); "
                                       "se empieza con unas nuevas.", parent=padre)
                sol, self.ruta = {}, None
        self.modelos = L.modelos_posibles(lay, None)
        self.modelos += [m for m in sol.get("modelos", {}) if m not in self.modelos]
        k = len(self.letras)
        alto = min(self.n, self.POR_COLUMNA) * 29 + 330
        ancho = min(max(math.ceil(self.n / self.POR_COLUMNA) * (k + 2) * 30 + 80, 760), 1300)
        self.geometry(f"{ancho}x{min(alto, 900)}")
        self.minsize(640, 420)

        cab = ttk.Frame(self, padding=(10, 8, 10, 0))
        cab.pack(fill="x")
        ttk.Label(cab, text=f"Hoja: {nombre_lay}  ·  {self.n} preguntas  ·  opciones "
                            f"{self.letras[0]}–{self.letras[-1]}  ·  "
                            + (f"modelos {', '.join(self.modelos)}" if len(self.modelos) > 1 else "un solo modelo"),
                  font=("Segoe UI", 10, "bold")).pack(anchor="w")
        ttk.Label(cab, foreground="#555", text="Pulsa la respuesta correcta de cada pregunta (– = anulada) "
                  "o escríbela de corrido arriba de cada pestaña.").pack(anchor="w")

        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=10, pady=6)
        self.pestanas = {}
        for m in self.modelos:
            self._pestana(m)

        pun = ttk.LabelFrame(self, text="Puntuación", padding=8)
        pun.pack(fill="x", padx=10)
        auto = -1 / (k - 1)
        self.acierto = tk.StringVar(value=self._num(sol.get("acierto", 1)))
        err = sol.get("error", "auto")
        self.error = tk.StringVar(value="auto" if err == "auto" else self._num(err))
        self.maxima = tk.StringVar(value=self._num(sol.get("nota_maxima", 10)))
        self.min0 = tk.BooleanVar(value=bool(sol.get("nota_minima_cero", True)))
        ttk.Label(pun, text="Acierto:").grid(row=0, column=0, sticky="w")
        ttk.Entry(pun, textvariable=self.acierto, width=7).grid(row=0, column=1, padx=(4, 16))
        ttk.Label(pun, text="Error:").grid(row=0, column=2, sticky="w")
        ttk.Combobox(pun, textvariable=self.error, width=7,
                     values=["auto", "0", self._num(round(auto, 4))]).grid(row=0, column=3, padx=(4, 16))
        ttk.Label(pun, text="Nota máxima:").grid(row=0, column=4, sticky="w")
        ttk.Entry(pun, textvariable=self.maxima, width=7).grid(row=0, column=5, padx=(4, 16))
        ttk.Checkbutton(pun, text="La nota no baja de 0", variable=self.min0).grid(row=0, column=6, sticky="w")
        ttk.Label(pun, foreground="#555",
                  text=f"auto = −1/(opciones−1) = {self._num(round(auto, 3))} por fallo.  Nota = (aciertos·acierto"
                       " + errores·error) / (preguntas no anuladas·acierto) · nota máxima").grid(
            row=1, column=0, columnspan=7, sticky="w", pady=(6, 0))
        for v in (self.acierto, self.error, self.maxima, self.min0):
            v.trace_add("write", lambda *a: self._cambio())

        bot = ttk.Frame(self, padding=10)
        bot.pack(fill="x")
        self.estado = tk.StringVar()
        ttk.Label(bot, textvariable=self.estado).pack(side="left")
        ttk.Button(bot, text="Cerrar", command=self._cerrar).pack(side="right")
        ttk.Button(bot, text="Guardar como…", command=self._guardar_como).pack(side="right", padx=6)
        ttk.Button(bot, text="Guardar", command=self._guardar).pack(side="right")
        self.protocol("WM_DELETE_WINDOW", self._cerrar)
        self.bind("<Escape>", lambda e: self._cerrar())
        self.bind("<Control-s>", lambda e: self._guardar())
        self.bind("<MouseWheel>", self._rueda)

        for m, clave in sol.get("modelos", {}).items():
            self.pestanas[m]["txt"].set(str(clave))       # rellena los botones
        self.cargando = False
        self._titulo()

    @staticmethod
    def _num(x):
        try:
            x = float(x)
        except (TypeError, ValueError):
            return str(x)
        return (str(int(x)) if x == int(x) else f"{x:g}").replace(".", ",")

    def _titulo(self):
        nombre = os.path.basename(self.ruta) if self.ruta else "(nuevas, sin guardar)"
        self.title(f"Soluciones: {nombre}" + (" *" if self.cambios else ""))

    def _cambio(self):
        if not self.cargando and not self.cambios:
            self.cambios = True
            self._titulo()

    def _pestana(self, mod):
        fr = ttk.Frame(self.nb, padding=6)
        self.nb.add(fr, text=f"Modelo {mod}" if len(self.modelos) > 1 else "Clave (modelo único)")
        arr = ttk.Frame(fr)
        arr.pack(fill="x")
        ttk.Label(arr, text="De corrido:").pack(side="left")
        txt = tk.StringVar()
        ttk.Entry(arr, textvariable=txt, font=("Consolas", 11)).pack(side="left", fill="x", expand=True, padx=4)
        cuenta = ttk.Label(arr, width=18)
        cuenta.pack(side="left")
        ttk.Label(fr, foreground="#555", text="Una letra por pregunta, '-' = anulada, '?' = sin poner; "
                  "los espacios se ignoran.").pack(anchor="w")

        cont = ttk.Frame(fr)
        cont.pack(fill="both", expand=True, pady=(6, 0))
        cv = tk.Canvas(cont, highlightthickness=0)
        vs = ttk.Scrollbar(cont, orient="vertical", command=cv.yview)
        hs = ttk.Scrollbar(cont, orient="horizontal", command=cv.xview)
        cv.configure(yscrollcommand=vs.set, xscrollcommand=hs.set)
        hs.pack(side="bottom", fill="x")
        vs.pack(side="right", fill="y")
        cv.pack(side="left", fill="both", expand=True)
        rej = tk.Frame(cv)
        cv.create_window(0, 0, anchor="nw", window=rej)
        rej.bind("<Configure>", lambda e: cv.configure(scrollregion=cv.bbox("all")))

        k = len(self.letras)
        vars_ = []
        for q in range(1, self.n + 1):
            c, f = divmod(q - 1, self.POR_COLUMNA)
            col0 = c * (k + 2)
            tk.Label(rej, text=f"{q}.", font=("Segoe UI", 9, "bold"), anchor="e", width=4).grid(
                row=f, column=col0, padx=(18 if c else 0, 4))
            v = tk.StringVar()
            for j, letra in enumerate(self.letras + ["-"]):
                tk.Radiobutton(rej, text="–" if letra == "-" else letra, value=letra, variable=v,
                               tristatevalue="\x00", indicatoron=False, width=2, cursor="hand2",
                               selectcolor="#c9c9c9" if letra == "-" else "#9fd89f").grid(
                    row=f, column=col0 + 1 + j, padx=1, pady=1)
            vars_.append(v)
        d = {"vars": vars_, "txt": txt, "cuenta": cuenta, "canvas": cv, "sync": False}
        for v in vars_:
            v.trace_add("write", lambda *a, d=d: self._de_botones(d))
        txt.trace_add("write", lambda *a, d=d: self._de_texto(d))
        self.pestanas[mod] = d
        self._contar(d)

    def _de_botones(self, d):
        if d["sync"]:
            return
        s = "".join(v.get() or "?" for v in d["vars"])
        d["sync"] = True
        d["txt"].set(" ".join(s[i:i + 5] for i in range(0, len(s), 5)))
        d["sync"] = False
        self._contar(d)
        self._cambio()

    def _de_texto(self, d):
        if d["sync"]:
            return
        s = d["txt"].get().replace(" ", "").lower()
        d["sync"] = True
        for i, v in enumerate(d["vars"]):
            ch = s[i] if i < len(s) else ""
            v.set(ch if ch in self.letras or ch == "-" else "")
        d["sync"] = False
        self._contar(d)
        self._cambio()

    def _contar(self, d):
        puestas = sum(1 for v in d["vars"] if v.get())
        sobran = len(d["txt"].get().replace(" ", "")) - self.n
        if sobran > 0:
            d["cuenta"].configure(text=f"¡sobran {sobran}!", foreground="#c00000")
        else:
            d["cuenta"].configure(text=f"{puestas} de {self.n} puestas",
                                  foreground="#107010" if puestas == self.n else "#b05a00")

    def _rueda(self, e):
        try:
            mod = self.modelos[self.nb.index("current")]
        except tk.TclError:
            return
        self.pestanas[mod]["canvas"].yview_scroll(-e.delta // 120, "units")

    def _datos(self):
        """-> (dict para el JSON, lista de huecos por modelo). Lanza ValueError si un número no vale."""
        claves, huecos = {}, []
        for m, d in self.pestanas.items():
            s = "".join(v.get() or "?" for v in d["vars"])
            claves[m] = " ".join(s[i:i + 5] for i in range(0, len(s), 5))
            faltan = [str(i + 1) for i, c in enumerate(s) if c == "?"]
            if faltan:
                huecos.append(f"modelo {m}: " + ", ".join(faltan[:12]) + ("…" if len(faltan) > 12 else ""))

        def num(var, nombre):
            try:
                x = float(var.get().strip().replace(",", "."))
            except ValueError:
                raise ValueError(f"«{nombre}» tiene que ser un número") from None
            return int(x) if x == int(x) else x

        err = self.error.get().strip().lower()
        datos = {"modelos": claves, "acierto": num(self.acierto, "Acierto"),
                 "error": "auto" if err in ("", "auto") else num(self.error, "Error"),
                 "nota_maxima": num(self.maxima, "Nota máxima"), "nota_minima_cero": self.min0.get()}
        if datos["acierto"] <= 0:
            raise ValueError("«Acierto» tiene que ser mayor que 0")
        return datos, huecos

    def _guardar(self):
        return self._escribir(self.ruta) if self.ruta else self._guardar_como()

    def _guardar_como(self):
        base = self.nombre_lay[:-len("_layout.json")] if self.nombre_lay.endswith("_layout.json") \
            else os.path.splitext(self.nombre_lay)[0]
        p = filedialog.asksaveasfilename(
            parent=self, initialdir=os.path.dirname(self.ruta) if self.ruta else CARPETA,
            initialfile=os.path.basename(self.ruta) if self.ruta else f"soluciones_{base}.json",
            defaultextension=".json", filetypes=[("JSON", "*.json")], title="Guardar las soluciones como")
        return self._escribir(p) if p else False

    def _escribir(self, ruta):
        try:
            datos, huecos = self._datos()
        except ValueError as ex:
            messagebox.showerror("Revisa la puntuación", str(ex), parent=self)
            return False
        if huecos and not messagebox.askyesno(
                "Faltan respuestas", "Hay preguntas sin respuesta correcta:\n\n" + "\n".join(huecos)
                + "\n\nMarca – en las anuladas. ¿Guardar igualmente? (No se podrá corregir con este "
                "fichero hasta completarlo.)", icon="warning", parent=self):
            return False
        if (os.path.normcase(os.path.abspath(ruta)).endswith("_layout.json")
                or os.path.exists(ruta) and not self._es_solucion(ruta)):
            messagebox.showerror("Fichero equivocado", f"{os.path.basename(ruta)} no es un fichero de "
                                 "soluciones; elige otro nombre.", parent=self)
            return False
        try:
            with open(ruta, "w", encoding="utf-8") as fh:
                json.dump(datos, fh, ensure_ascii=False, indent=2)
        except OSError as ex:
            messagebox.showerror("No se pudo guardar", str(ex), parent=self)
            return False
        self.ruta, self.cambios = ruta, False
        self._titulo()
        self.estado.set(f"Guardado: {os.path.basename(ruta)}" + ("  (incompleto)" if huecos else ""))
        self.al_guardar(ruta)
        return True

    @staticmethod
    def _es_solucion(ruta):
        try:
            with open(ruta, encoding="utf-8") as fh:
                return isinstance(json.load(fh).get("modelos"), dict)
        except (OSError, ValueError, AttributeError):
            return False

    def _cerrar(self):
        if self.cambios:
            r = messagebox.askyesnocancel("Cambios sin guardar", "¿Guardar las soluciones antes de cerrar?",
                                          parent=self)
            if r is None or (r and not self._guardar()):
                return
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
