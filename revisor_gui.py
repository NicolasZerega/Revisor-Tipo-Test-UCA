"""Interfaz gráfica del lector de hojas de respuestas.

Uso:  py revisor_gui.py

Elige la hoja (layout), las soluciones y, si quieres nombres, la lista de alumnos
(CSV o .xlsx con DNI, apellidos y nombre); abre el PDF del escáner y verás cada
página según la va leyendo el lector: verde = marcada, naranja = dudosa,
gris = vacía. Al terminar, "Guardar CSV…" escribe el mismo CSV que lector.py.
"""
import glob
import json
import os
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import cv2
import numpy as np
import pymupdf
from PIL import Image, ImageTk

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
        self.img_actual = None   # PIL.Image de la página seleccionada
        self.foto = None
        self._construir()
        self.after(60, self._atender_cola)

    # --- Interfaz ---------------------------------------------------------------
    def _construir(self):
        barra = ttk.Frame(self, padding=6)
        barra.pack(fill="x")
        ttk.Label(barra, text="Hoja (layout):").pack(side="left")
        layouts = sorted(os.path.basename(p) for p in glob.glob(os.path.join(CARPETA, "*_layout.json")))
        self.layout = ttk.Combobox(barra, values=layouts, width=30)
        if layouts:
            self.layout.set(layouts[0])
        self.layout.pack(side="left", padx=(4, 0))
        ttk.Button(barra, text="…", width=3, command=lambda: self._elegir(
            self.layout, [("Layout", "*_layout.json"), ("JSON", "*.json")])).pack(side="left", padx=(2, 12))

        ttk.Label(barra, text="Soluciones:").pack(side="left")
        sols = [SIN_SOL] + self._ficheros_soluciones()
        self.sol = ttk.Combobox(barra, values=sols, width=30)
        self.sol.set(sols[1] if len(sols) > 1 else SIN_SOL)
        self.sol.pack(side="left", padx=(4, 0))
        ttk.Button(barra, text="…", width=3, command=lambda: self._elegir(
            self.sol, [("JSON", "*.json")])).pack(side="left", padx=(2, 12))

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

    def _elegir(self, combo, tipos):
        p = filedialog.askopenfilename(initialdir=CARPETA, filetypes=tipos)
        if p:
            combo.set(p)

    def _ruta(self, nombre):
        return nombre if os.path.isabs(nombre) else os.path.join(CARPETA, nombre)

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


if __name__ == "__main__":
    App().mainloop()
