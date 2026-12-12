# -*- coding: utf-8 -*-
"""Mixin de ShareInspector: sección 💾 Espacio en disco (categoría Disco y Archivos), 6.0.0.

Operativa de MASize integrada en MASys: motor = copia propia en msys/domain/espacio (no se propagan cambios; la app
MASize no se toca); el modelo del árbol y los gráficos pasados a PyQt5 en msys/ui/espacio; las pantallas, rehechas con
las piezas de MASys. 💽 Discos Duros (salud, limpieza y duplicados de siempre) sigue igual.

Pestañas: Unidades · Carpetas (árbol + detalle) · Mapa · Tipos · Archivos grandes · Repetidos · Aplicaciones ·
Limpieza · Historial · Opciones. Todo borrado o limpieza: confirmación, Papelera o definitivo según se elija, y entrada
en el historial de reparaciones."""

import os
import subprocess
import threading
import time
from typing import List, Optional

from PyQt5.QtCore import QModelIndex, QObject, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QGuiApplication
from PyQt5.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QFormLayout, QFrame, QGridLayout,
                             QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMenu, QMessageBox,
                             QPlainTextEdit, QProgressBar, QScrollArea, QSpinBox, QSplitter, QStackedWidget,
                             QTreeView, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from msys.core.utils import dialogo_elegir_carpeta, dialogo_guardar_archivo, get_informes_folder
from msys.domain.espacio import apps as apps_mod
from msys.domain.espacio import cleanup, drives, dupes, fileinfo, fmt, history, kinds, mft, report
from msys.domain.espacio.config import Config
from msys.domain.espacio.model import Dir, detach, remove_from_totals
from msys.domain.espacio.walker import Walker, collect_files, real_name
from msys.models.tabla_simple import TablaSimple
from msys.ui import piezas
from msys.ui.escaner_red_piezas import FiltroCombo, busqueda, objeto_en, tabla_red
from msys.ui.espacio import tema
from msys.ui.espacio.charts import Donut, SplitBar, TreeMap
from msys.ui.espacio.tree_model import C_PCT, C_SIZE, COLS, PercentDelegate, TreeModel

SECCION = "💾 Espacio en disco"


def _abrir(path: str):
    try:
        os.startfile(path)
    except OSError:
        pass


def _explorador(path: str):
    try:
        if os.path.isdir(path):
            os.startfile(path)
        else:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
    except OSError:
        pass


def _copiar(texto: str):
    QGuiApplication.clipboard().setText(texto)


# ── Controlador ────────────────────────────────────────────────────────────────
class Controlador(QObject):
    """Análisis en segundo plano (tabla NTFS si se puede, si no carpeta a carpeta), último resultado y borrar."""
    scan_started = pyqtSignal(str)
    scan_progress = pyqtSignal(dict)
    scan_done = pyqtSignal(object)
    tree_changed = pyqtSignal()
    ir_a = pyqtSignal(str)

    def __init__(self, host, cfg: Config):
        super().__init__()
        self.host, self.cfg = host, cfg
        self.scan = None
        self.focus: Optional[Dir] = None
        self._stop = threading.Event()
        self.busy = False
        self.last_error = ""

    def analyze(self, path: str):
        if self.busy:
            return
        path = real_name(os.path.normpath(path))
        if not os.path.isdir(path):
            self.last_error = "La carpeta no existe o no se puede abrir"
            self.scan_done.emit(None)
            return
        self.busy = True
        self._stop = threading.Event()
        self.cfg.remember_recent(path)
        self.scan_started.emit(path)
        threading.Thread(target=self._run, args=(path, self._stop), daemon=True, name="espacio-scan").start()

    def stop(self):
        self._stop.set()

    def _run(self, path: str, stop: threading.Event):
        big_min = max(0, int(self.cfg.get("big_min_mb") or 1)) << 20
        result = None
        self.last_error = ""
        try:
            if self.cfg.get("method") == "auto" and mft.can_use(path):
                try:
                    result = mft.MftReader(mft.volume_of(path), lambda d, t: self.scan_progress.emit(
                        {"phase": "mft", "done": d, "total": t, "path": path}), stop, big_min).scan(path)
                except mft.MftError:
                    if stop.is_set():
                        raise
                    result = None
            if result is None and not stop.is_set():
                result = Walker(int(self.cfg.get("threads") or 8), big_min, lambda f, b, d, cur: self.scan_progress.emit(
                    {"phase": "folders", "files": f, "bytes": b, "dirs": d, "path": cur}), stop).walk(path)
            if result is not None and not result.stopped and self.cfg.get("save_history"):
                history.save(result, int(self.cfg.get("history_keep") or 30))
        except mft.MftError:
            result = None
            self.last_error = "Análisis parado"
        except Exception as e:  # el error se enseña en la sección
            self.last_error = str(e)
            result = None
        self.busy = False
        if result is not None:
            self.scan = result
            self.focus = result.root
        self.scan_done.emit(result)

    def to_trash(self) -> bool:
        return self.cfg.get("delete_mode") != "delete"

    def delete_paths(self, items: list, to_trash: bool):
        """items: (ruta, Dir|None, tamaño, en disco, Dir padre). Devuelve (bytes, hechos, errores)."""
        import shutil
        freed = done = 0
        errors = []
        for path, node, size, alloc, parent in items:
            if kinds.protected(path):
                errors.append(f"{path}: carpeta protegida (de Windows o de los usuarios)")
                continue
            try:
                if to_trash:
                    from send2trash import send2trash
                    send2trash(path)
                elif os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)
            except Exception as e:
                errors.append(f"{path}: {e}")
                continue
            done += 1
            freed += size
            if self.scan is not None:
                if node is not None:
                    detach(self.scan, node)
                elif parent is not None:
                    k = [0] * kinds.N
                    k[kinds.kind_of(os.path.basename(path))] = size
                    parent.own_size = max(0, parent.own_size - size)
                    parent.own_alloc = max(0, parent.own_alloc - alloc)
                    parent.own_files = max(0, parent.own_files - 1)
                    remove_from_totals(parent, size, alloc, 1, 0, k)
                    pn = os.path.normcase(path)
                    self.scan.big = [b for b in self.scan.big if os.path.normcase(b.path()) != pn]
        if done:
            self.tree_changed.emit()
        accion = "Enviar a la Papelera" if to_trash else "Borrar definitivamente"
        objetivo = items[0][0] if len(items) == 1 else f"{len(items)} elementos"
        self.host._registrar_historial(SECCION, accion, objetivo, not errors,
                                       f"{done} hechos, {fmt.size(freed)}" + (f"; errores: {'; '.join(errors[:5])}" if errors else ""))
        return freed, done, errors


class _Tab(QWidget):
    def __init__(self, host, ctl: Controlador):
        super().__init__()
        self.host, self.ctl = host, ctl
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(10, 10, 10, 10)
        self.lay.setSpacing(8)

    def avisar(self, texto: str, icono=QMessageBox.Information):
        self.host._avisar(SECCION, texto, icono)

    def confirmar(self, titulo: str, texto: str, peligro: bool = False) -> bool:
        return self.host._confirmar_accion(titulo, texto + "\n\n¿Continuar?",
                                           QMessageBox.Warning if peligro else QMessageBox.Question)

    def confirmar_borrar(self, paths: List[str], total: int, to_trash: bool) -> bool:
        n = len(paths)
        que = f"«{os.path.basename(paths[0]) or paths[0]}»" if n == 1 else f"{n} elementos"
        if to_trash:
            return self.confirmar("Enviar a la Papelera", f"{que} ({fmt.size(total)}) irá a la Papelera. Se puede "
                                  "recuperar desde allí.")
        return self.confirmar("Borrar definitivamente", f"{que} ({fmt.size(total)}) se borrará sin pasar por la "
                              "Papelera. No se puede deshacer.", peligro=True)

    def menu_archivos(self, paths: List[str], on_delete=None, extra=None) -> QMenu:
        m = QMenu(self)
        one = paths[0] if paths else ""
        if len(paths) == 1:
            if os.path.isfile(one):
                m.addAction("📄 Abrir", lambda: _abrir(one))
            m.addAction("📂 Mostrar en el Explorador", lambda: _explorador(one))
        m.addAction("📋 Copiar ruta" if len(paths) == 1 else "📋 Copiar rutas", lambda: _copiar("\n".join(paths)))
        for texto, fn in extra or []:
            m.addAction(texto, fn)
        if on_delete:
            m.addSeparator()
            m.addAction("🗑️ Enviar a la Papelera", lambda: on_delete(True))
            m.addAction("✕ Borrar definitivamente", lambda: on_delete(False))
        return m

    def guardar_csv(self, nombre: str, cabeceras, filas):
        ruta = dialogo_guardar_archivo(self, "Guardar", os.path.join(get_informes_folder(), nombre), "Excel (CSV) (*.csv)")
        if not ruta:
            return
        try:
            report.write_csv(ruta, cabeceras, filas)
        except OSError as e:
            self.avisar(f"No se pudo guardar:\n\n{e}", QMessageBox.Warning)
            return
        self.host.set_status(f"✅ Guardado en {ruta}")

    def sin_analisis(self) -> QLabel:
        lb = QLabel("Todavía no hay ningún análisis: elige una unidad o una carpeta en 💽 Unidades.")
        lb.setAlignment(Qt.AlignCenter)
        lb.setObjectName("hintLabel")
        return lb

    def tablas_export(self):
        return []


# ── 💽 Unidades ────────────────────────────────────────────────────────────────
class UnidadesTab(_Tab):
    def __init__(self, host, ctl):
        super().__init__(host, ctl)
        self.lay.addLayout(piezas.fila(piezas.boton("📂 Analizar una carpeta…", "primary", self.elegir_carpeta),
                                       piezas.boton("🌐 Ruta de red…", "ghost", self.ruta_red,
                                                    "Analizar una carpeta compartida (\\\\equipo\\carpeta)"),
                                       None, piezas.boton("🔄 Actualizar", "primary", self.recargar), estirar=False))
        if not mft.is_admin():
            self.lay.addWidget(piezas.nota("⚠️ MASys no está abierto como administrador: el análisis va carpeta a carpeta "
                                           "(más lento) y no entra en las carpetas cerradas. Como administrador, las "
                                           "unidades NTFS se leen de su tabla de archivos (unas 3 veces más rápido)."))
        self.prog_box = QFrame()
        pv = QVBoxLayout(self.prog_box)
        pv.setContentsMargins(0, 0, 0, 0)
        self.prog_titulo = QLabel("")
        self.prog_titulo.setObjectName("fieldLabel")
        self.prog = QProgressBar()
        self.prog_texto = QLabel("")
        self.prog_texto.setObjectName("mutedInfoLabel")
        self.prog_texto.setWordWrap(True)
        pv.addLayout(piezas.fila(self.prog_titulo, None, piezas.boton("⏹ Parar", "danger", ctl.stop), estirar=False))
        pv.addWidget(self.prog)
        pv.addWidget(self.prog_texto)
        self.prog_box.hide()
        self.lay.addWidget(self.prog_box)
        self.m = TablaSimple(["Unidad", "Tipo", "Sistema de archivos", "Usado", "Libre", "Total", "% usado", "Ruta de red"],
                             color=lambda d, c: (("#dc2626" if d.used / d.total > 0.9 else "#ca8a04" if d.used / d.total > 0.75
                                                  else None) if c == 6 and d.total else None))
        self.t, self.p = tabla_red(self.m, self, columna_ancha=0)
        self.t.doubleClicked.connect(lambda i: self._analizar(objeto_en(self.t, self.p, self.m, i)))
        self.lay.addWidget(QLabel("💽 Unidades del equipo (doble clic para analizar)"))
        self.lay.addWidget(self.t, 2)
        self.lay.addLayout(piezas.fila(piezas.boton("🔍 Analizar la unidad elegida", "primary",
                                                    lambda: self._analizar(objeto_en(self.t, self.p, self.m)))))
        self.lay.addWidget(QLabel("🕓 Analizadas hace poco (doble clic para volver a analizar)"))
        self.m_r = TablaSimple(["Carpeta"])
        self.t_r, self.p_r = piezas.tabla(self.m_r, self, columna_ancha=0)
        self.t_r.doubleClicked.connect(lambda i: self._reciente(objeto_en(self.t_r, self.p_r, self.m_r, i)))
        self.lay.addWidget(self.t_r, 1)
        ctl.scan_started.connect(self._empieza)
        ctl.scan_progress.connect(self._avance)
        ctl.scan_done.connect(self._fin)
        self.recargar()

    def recargar(self):
        lista = drives.list_drives()
        self.m.set_datos([[d.title, d.kind_label, d.fs, fmt.size(d.used) if d.total else "", fmt.size(d.free) if d.total else "",
                           fmt.size(d.total) if d.total else "", fmt.pct(d.used, d.total) if d.total else "", d.remote]
                          for d in lista], lista)
        rec = list(self.ctl.cfg.get("recent") or [])
        self.m_r.set_datos([[p] for p in rec], rec)

    def _analizar(self, d):
        if d is not None and not self.ctl.busy:
            self.ctl.analyze(d.root)

    def _reciente(self, p):
        if not p or self.ctl.busy:
            return
        if os.path.isdir(p):
            self.ctl.analyze(p)
        else:
            self.avisar(f"«{p}» ya no existe o no está conectada.", QMessageBox.Warning)

    def elegir_carpeta(self):
        if self.ctl.busy:
            return
        p = dialogo_elegir_carpeta(self, "Carpeta que analizar", self.ctl.cfg.get("last_dir") or "")
        if p:
            self.ctl.cfg.set("last_dir", p)
            self.ctl.analyze(p)

    def ruta_red(self):
        if self.ctl.busy:
            return
        dlg = QInputDialog(self)
        dlg.setWindowFlags(dlg.windowFlags() & ~Qt.WindowContextHelpButtonHint)
        dlg.setWindowTitle("Ruta de red")
        dlg.setLabelText("Carpeta compartida (por ejemplo \\\\servidor\\datos)")
        dlg.setTextValue("\\\\")
        if dlg.exec_() != QDialog.Accepted:
            return
        p = dlg.textValue().strip()
        if not os.path.isdir(p):
            self.avisar(f"«{p}» no existe o no hay permiso para leerla.", QMessageBox.Warning)
            return
        self.ctl.analyze(p)

    def _empieza(self, path):
        self.prog_titulo.setText(f"⏳ Analizando {path}")
        self.prog.setRange(0, 0)
        self.prog_texto.setText("Empezando")
        self.prog_box.show()
        self.host.set_status(f"💾 Analizando {path}…")

    def _avance(self, st: dict):
        if st.get("phase") == "mft":
            self.prog.setRange(0, 1000)
            self.prog.setValue(int(1000 * st["done"] / max(1, st["total"])))
            self.prog_texto.setText(f"Leyendo la tabla de archivos de la unidad: {fmt.num(st['done'])} de "
                                    f"{fmt.num(st['total'])} registros")
        else:
            self.prog.setRange(0, 0)
            self.prog_texto.setText(f"{fmt.num(st['files'])} archivos · {fmt.size(st['bytes'])} · {fmt.num(st['dirs'])} "
                                    f"carpetas · {st.get('path', '')}")

    def _fin(self, scan):
        self.prog_box.hide()
        self.recargar()
        if scan is None:
            if self.ctl.last_error and self.ctl.last_error != "Análisis parado":
                self.avisar(f"No se pudo analizar:\n\n{self.ctl.last_error}", QMessageBox.Warning)
            self.host.set_status("⏹ Análisis parado" if self.ctl.last_error == "Análisis parado" else "✕ Análisis sin terminar")
            return
        self.host.set_status(f"✅ {scan.root_path}: {fmt.size(scan.root.size)} en {fmt.seconds(scan.seconds)}")
        self.ctl.ir_a.emit("carpetas")

    def tablas_export(self):
        return [(f"{SECCION} · Unidades", self.m.HEADERS, self.m.filas())]


# ── 📁 Carpetas ────────────────────────────────────────────────────────────────
def class_split(root: Dir, max_depth: int = 5) -> dict:
    res = {k: 0 for k in kinds.CLASSES}
    root_cls = kinds.classify(root.path())[0]
    res[root_cls] += root.size
    stack = [(root, root_cls, 0)]
    while stack:
        n, cls, d = stack.pop()
        if d >= max_depth:
            continue
        for c in n.children:
            cc = kinds.classify(c.path())[0]
            if cc != cls and cc != "other":
                res[cc] += c.size
                res[cls] -= c.size
                stack.append((c, cc, d + 1))
            else:
                stack.append((c, cls, d + 1))
    return res


class DetalleCarpeta(QWidget):
    def __init__(self):
        super().__init__()
        v = QVBoxLayout(self)
        v.setContentsMargins(4, 0, 4, 4)
        v.setSpacing(8)
        self.nombre = QLabel("")
        self.nombre.setObjectName("fieldLabel")
        self.nombre.setWordWrap(True)
        self.ruta = QLabel("")
        self.ruta.setObjectName("mutedInfoLabel")
        self.ruta.setWordWrap(True)
        self.ruta.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.clase = QLabel("")
        self.clase.setWordWrap(True)
        v.addWidget(self.nombre)
        v.addWidget(self.ruta)
        v.addWidget(self.clase)
        g = QGridLayout()
        self.vals = {}
        for i, (k, t) in enumerate((("size", "Tamaño"), ("alloc", "En disco"), ("files", "Archivos"), ("dirs", "Carpetas"))):
            lb = QLabel(t)
            lb.setObjectName("mutedInfoLabel")
            val = QLabel("—")
            val.setObjectName("fieldLabel")
            g.addWidget(lb, (i // 2) * 2, i % 2)
            g.addWidget(val, (i // 2) * 2 + 1, i % 2)
            self.vals[k] = val
        v.addLayout(g)
        v.addWidget(QLabel("<b>Qué ocupa dentro</b>"))
        self.anillo = Donut()
        v.addWidget(self.anillo)
        self.t_rep = QLabel("<b>Reparto por clase</b>")
        v.addWidget(self.t_rep)
        self.reparto = Donut()
        v.addWidget(self.reparto)
        v.addWidget(QLabel("<b>Por tipo de archivo</b>"))
        self.barra = SplitBar()
        v.addWidget(self.barra)
        self.tipos = QLabel("")
        self.tipos.setWordWrap(True)
        v.addWidget(self.tipos)
        v.addStretch(1)

    def mostrar(self, d: Optional[Dir], total: int):
        if d is None:
            return
        cls, tip = kinds.classify(d.path())
        cname, ccol, _ic = kinds.CLASSES[cls]
        corto = os.path.basename(d.name.rstrip("\\")) or d.name
        self.nombre.setText(f"📁 {corto}".replace("\\", "\\​"))
        self.ruta.setText(d.path().replace("\\", "\\​"))
        self.clase.setText(f"<b style='color:{tema.themed(ccol).name()}'>{cname}</b> · {tip}" if cls != "other" else
                           (f"<b>{fmt.pct(d.size, total)}</b> de lo analizado" if total else ""))
        self.vals["size"].setText(fmt.size(d.size))
        self.vals["alloc"].setText(fmt.size(d.alloc))
        self.vals["files"].setText(fmt.num(d.files))
        self.vals["dirs"].setText(fmt.num(d.dirs))
        kids = sorted(d.children, key=lambda c: -c.size)
        pal = tema.chart_colors()
        items = [(c.name, c.size, pal[i % len(pal)]) for i, c in enumerate(kids[:7])]
        rest = sum(c.size for c in kids[7:])
        if rest:
            items.append(("Otras carpetas", rest, tema.chart_other()))
        if d.own_size:
            items.append(("Archivos sueltos", d.own_size, "#9AA3AE"))
        self.anillo.set_items(items, fmt.size(d.size), f"{len(d.children)} carpetas")
        sp = class_split(d) if d.parent is None else {}
        ver = d.parent is None and sum(1 for k, x in sp.items() if x > 0 and k != "other") >= 1
        if ver:
            self.reparto.set_items([(kinds.CLASSES[k][0], x, kinds.CLASSES[k][1]) for k, x in
                                    sorted(sp.items(), key=lambda kv: -kv[1]) if x > 0], fmt.size(d.size), "por clase")
        self.reparto.setVisible(ver)
        self.t_rep.setVisible(ver)
        self.barra.set_items([(kinds.KINDS[i][1], d.kind[i], kinds.KINDS[i][3]) for i in range(kinds.N)])
        tops = sorted(range(kinds.N), key=lambda i: -d.kind[i])
        self.tipos.setText(" · ".join(f"<span style='color:{tema.themed(kinds.KINDS[i][3]).name()}'>●</span> "
                                      f"{kinds.KINDS[i][1]} {fmt.size(d.kind[i])}" for i in tops if d.kind[i] > 0))


class CarpetasTab(_Tab):
    def __init__(self, host, ctl, limpieza):
        super().__init__(host, ctl)
        self.limpieza = limpieza
        self.buscar = busqueda("🔍 Buscar carpeta por nombre (Intro = siguiente)")
        self.buscar.setMinimumWidth(260)
        self.buscar.returnPressed.connect(self.siguiente)
        self.b_otra = piezas.boton("🔄 Volver a analizar", "ghost", self.reanalizar)
        self.b_arriba = piezas.boton("⬆️ Analizar la de arriba", "ghost", self.analizar_arriba)
        self.b_sueltos = QCheckBox("Archivos sueltos")
        self.b_sueltos.setChecked(True)
        self.b_sueltos.setToolTip("Mostrar también los archivos de cada carpeta (se leen al abrirla)")
        self.b_sueltos.toggled.connect(self._sueltos)
        self.b_panel = QCheckBox("Detalle")
        self.b_panel.setChecked(bool(ctl.cfg.get("side_panel")))
        self.b_panel.toggled.connect(self._panel)
        self.lay.addLayout(piezas.fila(self.b_otra, self.b_arriba, self.buscar, self.b_sueltos, self.b_panel,
                                       piezas.boton("🌐 Informe…", "ghost", self.informe, "Informe HTML del análisis"),
                                       piezas.boton("📤 Carpetas a CSV…", "ghost", self.csv), estirar=False))
        self.pila = QStackedWidget()
        self.pila.addWidget(self.sin_analisis())
        cuerpo = QWidget()
        cv = QVBoxLayout(cuerpo)
        cv.setContentsMargins(0, 0, 0, 0)
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        self.tree = QTreeView()
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.setSortingEnabled(True)
        self.model = TreeModel(parent=self)
        self.tree.setModel(self.model)
        self.tree.setItemDelegateForColumn(C_PCT, PercentDelegate(self.tree))
        head = self.tree.header()
        head.setSectionResizeMode(QHeaderView.Interactive)
        head.setStretchLastSection(True)
        head.setSortIndicator(C_SIZE, Qt.DescendingOrder)
        for i, w in enumerate([330, 104, 104, 120, 96, 92, 104, 64, 130][:len(COLS)]):
            self.tree.setColumnWidth(i, w)
        self.panel = QScrollArea()
        self.panel.setWidgetResizable(True)
        self.panel.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.panel.setMinimumWidth(330)
        self.detalle = DetalleCarpeta()
        self.panel.setWidget(self.detalle)
        split.addWidget(self.tree)
        split.addWidget(self.panel)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 1)
        split.setSizes([900, 360])
        cv.addWidget(split, 1)
        self.estado = QLabel("")
        self.estado.setObjectName("mutedInfoLabel")
        self.estado.setWordWrap(True)
        cv.addWidget(self.estado)
        self.pila.addWidget(cuerpo)
        self.lay.addWidget(self.pila, 1)
        self.panel.setVisible(self.b_panel.isChecked())
        self.tree.clicked.connect(self._clic)
        self.tree.selectionModel().currentChanged.connect(self._actual)
        self.tree.customContextMenuRequested.connect(self._menu)
        ctl.scan_done.connect(lambda s: self.cargar(s) if s is not None else None)
        ctl.tree_changed.connect(self._arbol_cambiado)
        self._coinc, self._ci, self._cq = [], -1, ""
        self._botones()

    def _botones(self):
        s = self.ctl.scan
        self.b_otra.setEnabled(s is not None)
        self.b_arriba.setEnabled(s is not None and os.path.dirname(s.root_path) != s.root_path)

    def cargar(self, scan):
        self.model.set_root(scan.root, scan.cluster)
        self.pila.setCurrentIndex(1)
        r = self.model.index(0, 0)
        self.tree.expand(r)
        self.tree.setCurrentIndex(r)
        metodo = "con la tabla de archivos de la unidad" if scan.method == "mft" else "carpeta a carpeta"
        extra = f" · {scan.denied} carpetas sin permiso (en rojo)" if scan.denied else ""
        parado = " · PARADO: faltan carpetas" if scan.stopped else ""
        disco = f" · unidad: {fmt.size(scan.disk_free)} libres de {fmt.size(scan.disk_total)}" if scan.disk_total else ""
        self.estado.setText(f"{scan.root.path()} · analizado el {fmt.date(scan.finished)} a las {fmt.hour(scan.finished)} "
                            f"en {fmt.seconds(scan.seconds)} {metodo}{disco}{extra}{parado}")
        self.detalle.mostrar(scan.root, scan.root.size)
        self._botones()
        piezas.refrescar_export(self.host)

    def reanalizar(self):
        if self.ctl.scan is not None and not self.ctl.busy:
            self.ctl.ir_a.emit("unidades")
            self.ctl.analyze(self.ctl.scan.root_path)

    def analizar_arriba(self):
        if self.ctl.scan is not None and not self.ctl.busy:
            up = os.path.dirname(self.ctl.scan.root_path)
            if up and up != self.ctl.scan.root_path:
                self.ctl.ir_a.emit("unidades")
                self.ctl.analyze(up)

    def _clic(self, idx: QModelIndex):
        if not idx.isValid():
            return
        i0 = idx.sibling(idx.row(), 0)
        if self.model.hasChildren(i0):
            self.tree.setExpanded(i0, not self.tree.isExpanded(i0))

    def _actual(self, cur, _prev):
        r = self.model.row_of(cur)
        if r is None:
            return
        d = r.dir if r.is_dir else (r.parent.dir if r.parent else None)
        if d is not None and self.ctl.scan is not None:
            self.detalle.mostrar(d, self.ctl.scan.root.size)
            self.ctl.focus = d

    def seleccionar(self, d: Optional[Dir]):
        if d is None:
            return
        r = self.model.row_for_dir(d)
        if r is None:
            return
        idx = self.model.index_of(r, 0)
        p = idx.parent()
        while p.isValid():
            self.tree.expand(p)
            p = p.parent()
        self.tree.setCurrentIndex(idx)
        self.tree.scrollTo(idx, QAbstractItemView.PositionAtCenter)

    def _panel(self, on):
        self.panel.setVisible(on)
        self.ctl.cfg.set("side_panel", bool(on))

    def _sueltos(self, on):
        self.model.show_files = bool(on)
        self._arbol_cambiado()

    def _arbol_cambiado(self):
        if self.ctl.scan is None:
            return
        abiertas, pila = [], [self.model.index(0, 0)]
        while pila:
            i = pila.pop()
            if not i.isValid():
                continue
            if self.tree.isExpanded(i):
                r = self.model.row_of(i)
                if r is not None and r.dir is not None:
                    abiertas.append(r.dir)
                for k in range(self.model.rowCount(i)):
                    pila.append(self.model.index(k, 0, i))
        cur = self.model.row_of(self.tree.currentIndex())
        cur_dir = cur.dir if cur is not None and cur.is_dir else None
        self.model.reload()
        for d in abiertas:
            r = self.model.row_for_dir(d)
            if r is not None:
                self.tree.expand(self.model.index_of(r, 0))
        if cur_dir is not None:
            self.seleccionar(cur_dir)
        self.detalle.mostrar(self.ctl.focus or self.ctl.scan.root, self.ctl.scan.root.size)

    def siguiente(self):
        q = self.buscar.text().strip().lower()
        if not q or self.ctl.scan is None:
            return
        if q != self._cq:
            self._cq, self._coinc, self._ci = q, [], -1
            pila = [self.ctl.scan.root]
            while pila:
                n = pila.pop()
                if q in n.name.lower():
                    self._coinc.append(n)
                pila.extend(sorted(n.children, key=lambda c: c.size))
        if not self._coinc:
            self.host.set_status(f"Ninguna carpeta con «{q}» en el nombre")
            return
        self._ci = (self._ci + 1) % len(self._coinc)
        self.seleccionar(self._coinc[self._ci])
        self.host.set_status(f"🔍 {self._ci + 1} de {len(self._coinc)}")

    def _filas(self):
        return [r for r in (self.model.row_of(i) for i in self.tree.selectionModel().selectedRows(0)) if r is not None]

    def _menu(self, pos):
        idx = self.tree.indexAt(pos)
        if not idx.isValid():
            return
        if not self.tree.selectionModel().isSelected(idx):
            self.tree.setCurrentIndex(idx)
        filas = self._filas()
        if not filas:
            return
        extra = []
        seguro = fileinfo.clean_item_for(self.limpieza.items, filas[0].path()) if len(filas) == 1 else None
        if seguro is not None:
            extra.append((f"🧹 Vaciar con seguridad ({seguro.name})", lambda it=seguro: self._a_limpieza(it)))
        if len(filas) == 1 and filas[0].is_dir:
            r = filas[0]
            extra.append(("🗺️ Ver en el mapa", lambda: (setattr(self.ctl, "focus", r.dir), self.ctl.ir_a.emit("mapa"))))
            extra.append(("🔍 Analizar solo esta carpeta", lambda: (self.ctl.ir_a.emit("unidades"), self.ctl.analyze(r.path()))))
        self.menu_archivos([r.path() for r in filas], lambda trash: self.borrar(filas, trash), extra).exec_(
            self.tree.viewport().mapToGlobal(pos))

    def _a_limpieza(self, it):
        self.ctl.ir_a.emit("limpieza")
        self.limpieza.enfocar(it.id)

    def borrar(self, filas, to_trash: bool):
        filas = [r for r in filas if r.parent is not None]
        if not filas:
            self.avisar("La carpeta analizada entera no se borra desde aquí.")
            return
        prot = [r.path() for r in filas if kinds.protected(r.path())]
        seguro = fileinfo.clean_item_for(self.limpieza.items, prot[0]) if len(prot) == 1 and len(filas) == 1 else None
        if seguro is not None:
            if self.confirmar("Carpeta de Windows", f"«{prot[0]}» es de Windows: la carpeta no se borra, pero su contenido "
                              f"se puede vaciar con seguridad en Limpieza ({seguro.name}). ¿Ir a Limpieza?"):
                self._a_limpieza(seguro)
            return
        if prot:
            self.avisar("MASys no borra carpetas de Windows, de programas ni de los usuarios enteras:\n" + "\n".join(prot[:5]),
                        QMessageBox.Warning)
            return
        total = sum(r.size for r in filas)
        if not self.confirmar_borrar([r.path() for r in filas], total, to_trash):
            return
        items = [(r.path(), r.dir if r.is_dir else None, r.size, r.alloc, r.parent.dir if r.parent else None) for r in filas]
        liberado, hechos, errores = self.ctl.delete_paths(items, to_trash)
        if errores:
            self.avisar("Algunos no se pudieron borrar:\n" + "\n".join(errores[:8]), QMessageBox.Warning)
        if hechos:
            self.host.set_status(f"✅ {'A la Papelera' if to_trash else 'Borrado'}: {fmt.size(liberado)}")

    def informe(self):
        if self.ctl.scan is None:
            return
        ruta = dialogo_guardar_archivo(self, "Guardar el informe", os.path.join(
            get_informes_folder(), report.default_name(self.ctl.scan, "informe", "html")), "Página web (*.html)")
        if not ruta:
            return
        try:
            report.write_html(self.ctl.scan, ruta)
        except OSError as e:
            self.avisar(f"No se pudo guardar:\n\n{e}", QMessageBox.Warning)
            return
        _abrir(ruta)

    def csv(self):
        if self.ctl.scan is not None:
            self.guardar_csv(report.default_name(self.ctl.scan, "carpetas", "csv"), report.FOLDERS_HEADER,
                             list(report.folders_rows(self.ctl.scan)))

    def tablas_export(self):
        if self.ctl.scan is None:
            return []
        return [(f"{SECCION} · Carpetas", report.FOLDERS_HEADER,
                 [[str(x) for x in f] for f in report.folders_rows(self.ctl.scan, 3)])]


# ── 🗺️ Mapa ────────────────────────────────────────────────────────────────────
class MapaTab(_Tab):
    def __init__(self, host, ctl, carpetas: CarpetasTab):
        super().__init__(host, ctl)
        self.carpetas = carpetas
        self.nodo: Optional[Dir] = None
        self._elegida: Optional[Dir] = None
        self.b_up = piezas.boton("⬆️ Subir", "ghost", self.subir, "Ver la carpeta de arriba")
        self.b_top = piezas.boton("🏠 Inicio", "ghost", self.inicio, "Volver a lo analizado entero")
        self.b_tree = piezas.boton("📁 Ver en Carpetas", "ghost", self.en_arbol, "Ver la carpeta elegida en el árbol")
        self.lay.addLayout(piezas.fila(self.b_up, self.b_top, self.b_tree))
        self.donde = QLabel("")
        self.donde.setObjectName("fieldLabel")
        self.donde.setWordWrap(True)
        self.lay.addWidget(self.donde)
        self.pila = QStackedWidget()
        self.pila.addWidget(self.sin_analisis())
        self.mapa = TreeMap()
        self.pila.addWidget(self.mapa)
        self.lay.addWidget(self.pila, 1)
        self.lay.addWidget(QLabel("  ".join(f"<span style='color:{c}; font-size:13pt'>■</span> {n}"
                                            for _k, n, _i, c in kinds.KINDS)))
        self.lay.addWidget(piezas.nota("Cada cuadro es una carpeta, del tamaño de lo que ocupa, con el color del tipo de "
                                       "archivo que más ocupa. Clic = elegirla; doble clic = entrar."))
        self.mapa.clicked.connect(self._clic)
        self.mapa.opened.connect(self.entrar)
        ctl.scan_done.connect(lambda s: self.entrar(s.root) if s is not None else None)
        ctl.tree_changed.connect(lambda: self.entrar(self.nodo if self.nodo is not None and self._viva(self.nodo)
                                                     else (ctl.scan.root if ctl.scan else None)))
        self._botones()

    def _viva(self, d: Dir) -> bool:
        n = d
        while n.parent is not None:
            if n not in n.parent.children:
                return False
            n = n.parent
        return self.ctl.scan is not None and n is self.ctl.scan.root

    def entrar(self, d: Optional[Dir]):
        self.nodo, self._elegida = d, None
        self.pila.setCurrentIndex(1 if d is not None else 0)
        self.mapa.set_node(d)
        if d is not None:
            self.donde.setText(f"{d.path()} · {fmt.size(d.size)}")
        self._botones()

    def _botones(self):
        si = self.nodo is not None
        self.b_up.setEnabled(si and self.nodo.parent is not None)
        self.b_top.setEnabled(si and self.nodo.parent is not None)
        self.b_tree.setEnabled(si)

    def _clic(self, d):
        self._elegida = d
        t = d or self.nodo
        if t is not None:
            self.donde.setText(f"{t.path()} · {fmt.size(t.size)}" +
                               (f" · {fmt.pct(t.size, self.nodo.size)} de esta" if d is not None and self.nodo else ""))
            self.ctl.focus = t

    def subir(self):
        if self.nodo is not None and self.nodo.parent is not None:
            self.entrar(self.nodo.parent)

    def inicio(self):
        if self.ctl.scan is not None:
            self.entrar(self.ctl.scan.root)

    def en_arbol(self):
        d = self._elegida or self.nodo
        if d is not None:
            self.ctl.ir_a.emit("carpetas")
            self.carpetas.seleccionar(d)

    def showEvent(self, e):
        super().showEvent(e)
        f = self.ctl.focus
        if f is not None and self.ctl.scan is not None and f is not self.nodo:
            t = f if f.children else (f.parent or f)
            if t is not self.nodo:
                self.entrar(t)


# ── 🗂️ Tipos ───────────────────────────────────────────────────────────────────
class TiposTab(_Tab):
    def __init__(self, host, ctl, grandes):
        super().__init__(host, ctl)
        self.grandes = grandes
        self.pila = QStackedWidget()
        self.pila.addWidget(self.sin_analisis())
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        izq = QWidget()
        iv = QVBoxLayout(izq)
        iv.setContentsMargins(0, 0, 0, 0)
        self.m_k = TablaSimple(["Tipo", "Archivos", "Tamaño", "%"],
                               color=lambda i, c: kinds.KINDS[i][3] if c == 0 else None)
        self.t_k, self.p_k = piezas.tabla(self.m_k, self, columna_ancha=0)
        self.t_k.selectionModel().selectionChanged.connect(lambda *_a: self._tipo_elegido())
        iv.addWidget(self.t_k, 1)
        self.anillo = Donut()
        iv.addWidget(self.anillo)
        der = QWidget()
        dv = QVBoxLayout(der)
        dv.setContentsMargins(0, 0, 0, 0)
        self.filtro = QComboBox()
        self.filtro.addItem("Todos los tipos", -1)
        for i, (_k, n, _ic, _c) in enumerate(kinds.KINDS):
            self.filtro.addItem(n, i)
        piezas.ajustar_combo(self.filtro)
        self.filtro.activated.connect(lambda _i: self._exts())
        dv.addLayout(piezas.fila(QLabel("Por extensión"), self.filtro))
        self.m_e = TablaSimple(["Extensión", "Tipo", "Archivos", "Tamaño", "%"],
                               color=lambda f, c: kinds.KINDS[f[1]][3] if c == 1 else None)
        self.t_e, self.p_e = piezas.tabla(self.m_e, self, columna_ancha=1)
        self.t_e.doubleClicked.connect(lambda i: self._abrir_ext(objeto_en(self.t_e, self.p_e, self.m_e, i)))
        dv.addWidget(self.t_e, 1)
        dv.addWidget(piezas.nota("Doble clic en una extensión para ver sus archivos grandes."))
        split.addWidget(izq)
        split.addWidget(der)
        split.setSizes([560, 600])
        self.pila.addWidget(split)
        self.lay.addWidget(self.pila, 1)
        ctl.scan_done.connect(lambda s: self.cargar() if s is not None else None)
        ctl.tree_changed.connect(self.cargar)

    def cargar(self):
        s = self.ctl.scan
        self.pila.setCurrentIndex(1 if s is not None else 0)
        if s is None:
            return
        r = s.root
        orden = sorted(range(kinds.N), key=lambda i: -r.kind[i])
        self.m_k.set_datos([[kinds.KINDS[i][1], fmt.num(s.kind_files[i]), fmt.size(r.kind[i]), fmt.pct(r.kind[i], r.size or 1)]
                            for i in orden], orden)
        self.anillo.set_items([(kinds.KINDS[i][1], r.kind[i], kinds.KINDS[i][3]) for i in orden], fmt.size(r.size),
                              f"{fmt.num(r.files)} archivos")
        self._exts()
        piezas.refrescar_export(self.host)

    def _tipo_elegido(self):
        k = objeto_en(self.t_k, self.p_k, self.m_k)
        if k is not None:
            self.filtro.setCurrentIndex(max(0, self.filtro.findData(k)))
            self._exts()

    def _exts(self):
        s = self.ctl.scan
        if s is None:
            return
        want = self.filtro.currentData()
        total = s.root.size or 1
        filas, objs = [], []
        for x, (n, b) in sorted(s.ext.items(), key=lambda kv: -kv[1][1]):
            k = kinds.EXT_KIND.get(x, kinds.OTHER)
            if want not in (None, -1) and k != want:
                continue
            filas.append([("." + x) if x else "Sin extensión", kinds.KINDS[k][1], fmt.num(n), fmt.size(b), fmt.pct(b, total)])
            objs.append((x, k))
            if len(filas) >= 2000:
                break
        self.m_e.set_datos(filas, objs)

    def _abrir_ext(self, o):
        if o is not None:
            self.ctl.ir_a.emit("grandes")
            self.grandes.solo_ext(o[0])

    def tablas_export(self):
        return [(f"{SECCION} · Tipos", self.m_k.HEADERS, self.m_k.filas()),
                (f"{SECCION} · Extensiones", self.m_e.HEADERS, self.m_e.filas())]


# ── 📦 Archivos grandes ────────────────────────────────────────────────────────
TAMANOS = [(1, "1 MB"), (10, "10 MB"), (50, "50 MB"), (100, "100 MB"), (250, "250 MB"), (500, "500 MB"), (1024, "1 GB"),
           (2048, "2 GB"), (5120, "5 GB"), (10240, "10 GB")]
EDADES = [(0, "Cualquier fecha"), (180, "Sin tocar en 6 meses"), (365, "Sin tocar en 1 año"), (730, "Sin tocar en 2 años"),
          (1825, "Sin tocar en 5 años")]
MAX_FILAS = 5000


class GrandesTab(_Tab):
    def __init__(self, host, ctl, limpieza):
        super().__init__(host, ctl)
        self.limpieza = limpieza
        self.ext = ""
        self.tam = QComboBox()
        self.tam.setToolTip("Tamaño mínimo")
        self.tipo = QComboBox()
        self.tipo.addItem("Todos los tipos", -1)
        for i, (_k, n, _ic, _c) in enumerate(kinds.KINDS):
            self.tipo.addItem(n, i)
        piezas.ajustar_combo(self.tipo)
        self.edad = QComboBox()
        for d, t in EDADES:
            self.edad.addItem(t, d)
        piezas.ajustar_combo(self.edad)
        self.q = busqueda("🔍 Buscar por nombre o carpeta")
        self.q.textChanged.connect(lambda _t: self.llenar())
        self.b_ext = piezas.boton("✕ Quitar extensión", "ghost", lambda: self.solo_ext(""))
        for c in (self.tam, self.tipo, self.edad):
            c.activated.connect(lambda _i: self._cambio())
        self.cuenta = QLabel("")
        self.cuenta.setObjectName("countLabel")
        self.lay.addLayout(piezas.fila(QLabel("Desde"), self.tam, self.tipo, self.edad, self.q, self.b_ext, None, self.cuenta,
                                       estirar=False))
        self.lay.addLayout(piezas.fila(piezas.boton("📄 Abrir", "ghost", self._abrir),
                                       piezas.boton("ℹ️ Información", "ghost", self.info,
                                                    "Qué es, si es de Windows y si se puede eliminar"),
                                       piezas.boton("📂 Mostrar en el Explorador", "ghost", self._explorador),
                                       piezas.boton("🗑️ Enviar a la Papelera", "ghost", lambda: self.borrar(True)),
                                       piezas.boton("✕ Borrar definitivamente", "danger", lambda: self.borrar(False)),
                                       None, piezas.boton("📤 CSV…", "ghost", self.csv), estirar=False))
        self.pila = QStackedWidget()
        self.pila.addWidget(self.sin_analisis())
        self.m = TablaSimple(["Nombre", "Carpeta", "Tamaño", "En disco", "Tipo", "Modificado", "Hora"],
                             color=lambda b, c: kinds.KINDS[b.kind][3] if c == 4 else None)
        self.t, self.p = tabla_red(self.m, self, columna_ancha=1)
        self.t.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.t.doubleClicked.connect(lambda i: _abrir(objeto_en(self.t, self.p, self.m, i).path()))
        self.t.setContextMenuPolicy(Qt.CustomContextMenu)
        self.t.customContextMenuRequested.connect(self._menu)
        self.pila.addWidget(self.t)
        self.lay.addWidget(self.pila, 1)
        self.nota = piezas.nota("")
        self.lay.addWidget(self.nota)
        ctl.scan_done.connect(lambda s: self.recargar() if s is not None else None)
        ctl.tree_changed.connect(self.llenar)
        self.recargar()

    def recargar(self):
        suelo = int(self.ctl.cfg.get("big_min_mb") or 1)
        quiero = int(self.ctl.cfg.get("big_view_min_mb") or 100)
        self.tam.clear()
        for mb, t in TAMANOS:
            if mb >= suelo:
                self.tam.addItem(t, mb)
        self.tam.setCurrentIndex(max(0, self.tam.findData(quiero)))
        piezas.ajustar_combo(self.tam)
        self.nota.setText(f"Al analizar se apuntan los archivos desde {fmt.size(suelo << 20)} (se cambia en ⚙️ Opciones).")
        self.llenar()

    def _cambio(self):
        self.ctl.cfg.set("big_view_min_mb", self.tam.currentData())
        self.llenar()

    def solo_ext(self, x: str):
        self.ext = x or ""
        self.llenar()

    def llenar(self):
        s = self.ctl.scan
        self.pila.setCurrentIndex(1 if s is not None else 0)
        self.b_ext.setVisible(bool(self.ext))
        self.b_ext.setText(f"✕ Quitar .{self.ext}" if self.ext else "✕ Quitar extensión")
        if s is None:
            return
        mn = (self.tam.currentData() or 1) << 20
        k = self.tipo.currentData()
        dias = self.edad.currentData() or 0
        viejo = time.time() - dias * 86400 if dias else None
        q = self.q.text().strip().lower()
        filas, objs, total = [], [], 0
        for b in s.big:
            if b.size < mn:
                break
            if k not in (None, -1) and b.kind != k:
                continue
            if viejo is not None and b.mtime > viejo:
                continue
            if self.ext and kinds.ext_of(b.name) != self.ext:
                continue
            carpeta = b.dir.path()
            if q and q not in b.name.lower() and q not in carpeta.lower():
                continue
            total += b.size
            if len(filas) < MAX_FILAS:
                filas.append([b.name, carpeta, fmt.size(b.size), fmt.size(b.alloc), kinds.KINDS[b.kind][1],
                              fmt.date(b.mtime), fmt.hour(b.mtime)])
                objs.append(b)
        self.m.set_datos(filas, objs)
        mas = f" (se ven los {fmt.num(MAX_FILAS)} mayores)" if len(objs) >= MAX_FILAS else ""
        self.cuenta.setText(f"📦 {fmt.num(len(objs))} archivos · {fmt.size(total)}{mas}" if objs else "Ningún archivo con estos filtros")
        piezas.refrescar_export(self.host)

    def _sel(self):
        return [self.m.objeto(self.p.mapToSource(i).row()) for i in self.t.selectionModel().selectedRows()]

    def _abrir(self):
        s = self._sel()
        if s:
            _abrir(s[0].path())

    def _explorador(self):
        s = self._sel()
        if s:
            _explorador(s[0].path())

    def info(self):
        s = self._sel()
        if not s:
            self.avisar("Elige un archivo de la lista.")
            return
        ficha_archivo(self, s[0].path(), s[0].alloc, self.limpieza, self.ctl)

    def _menu(self, pos):
        i = self.t.indexAt(pos)
        if not i.isValid():
            return
        if not self.t.selectionModel().isSelected(i):
            self.t.selectRow(i.row())
        sel = self._sel()
        extra = [("ℹ️ Información", self.info)] if len(sel) == 1 else []
        self.menu_archivos([b.path() for b in sel], self.borrar, extra).exec_(self.t.viewport().mapToGlobal(pos))

    def borrar(self, to_trash: bool):
        sel = self._sel()
        if not sel:
            self.avisar("Elige uno o varios archivos de la lista.")
            return
        total = sum(b.size for b in sel)
        if not self.confirmar_borrar([b.path() for b in sel], total, to_trash):
            return
        liberado, hechos, errores = self.ctl.delete_paths([(b.path(), None, b.size, b.alloc, b.dir) for b in sel], to_trash)
        if errores:
            self.avisar("Algunos no se pudieron borrar:\n" + "\n".join(errores[:8]), QMessageBox.Warning)
        if hechos:
            self.host.set_status(f"✅ {'A la Papelera' if to_trash else 'Borrado'}: {fmt.size(liberado)}")
            self.llenar()

    def csv(self):
        if self.ctl.scan is None:
            return
        filas = [[b.name, b.dir.path(), b.size, b.alloc, kinds.KINDS[b.kind][1], fmt.date(b.mtime), fmt.hour(b.mtime)]
                 for b in self.m.objetos()]
        self.guardar_csv(report.default_name(self.ctl.scan, "archivos_grandes", "csv"),
                         ["Nombre", "Carpeta", "Tamaño (bytes)", "En disco (bytes)", "Tipo", "Modificado", "Hora"], filas)

    def tablas_export(self):
        return [(f"{SECCION} · Archivos grandes", self.m.HEADERS, self.m.filas())]


def ficha_archivo(padre, path: str, alloc, limpieza, ctl):
    """Qué es, si es de Windows, de qué programa o usuario, quién lo tiene abierto y si se puede eliminar."""
    item = fileinfo.clean_item_for(limpieza.items, path)
    info = fileinfo.describe(path, item)
    dlg = QDialog(padre)
    dlg.setWindowFlags(dlg.windowFlags() & ~Qt.WindowContextHelpButtonHint)
    dlg.setWindowTitle("Información del archivo")
    dlg.setMinimumWidth(620)
    v = QVBoxLayout(dlg)
    t = QLabel(f"📄 {info['name']}")
    t.setObjectName("headerTitle")
    t.setWordWrap(True)
    t.setTextInteractionFlags(Qt.TextSelectableByMouse)
    v.addWidget(t)
    w = QLabel(info["what"])
    w.setWordWrap(True)
    v.addWidget(w)
    p = QLabel(info["folder"])
    p.setObjectName("mutedInfoLabel")
    p.setWordWrap(True)
    p.setTextInteractionFlags(Qt.TextSelectableByMouse)
    v.addWidget(p)
    titulo, color, _ic = fileinfo.VERDICT[info["verdict"]]
    banda = QLabel("<br>".join([f"<b style='color:{color}'>{titulo}</b>", info["how"]] + info["reasons"]))
    banda.setWordWrap(True)
    banda.setStyleSheet(f"border:1px solid {color}; border-radius:8px; padding:8px;")
    v.addWidget(banda)
    f = QFormLayout()
    cname = fileinfo.kinds.CLASSES[info["class"]][0]
    filas = [("Tamaño", fmt.size(info["size"]) + (f"  ·  en disco {fmt.size(alloc)}" if alloc is not None else "")),
             ("Ubicación", cname + (f" · {info['class_tip']}" if info["class_tip"] and info["class_tip"] != info["how"] else ""))]
    if info["program"]:
        filas.append(("Programa", info["program"]))
    if info["user"]:
        filas.append(("Usuario", info["user"]))
    ver = info["version"]
    if ver:
        filas.append(("Descripción", " · ".join(x for x in (ver.get("FileDescription"), ver.get("ProductName")) if x) or "—"))
        if ver.get("CompanyName"):
            filas.append(("Fabricante", ver["CompanyName"]))
        if ver.get("FileVersion"):
            filas.append(("Versión", ver["FileVersion"]))

    def cuando(ts):
        return f"{fmt.date(ts)}  ·  {fmt.hour(ts)}" if ts else "—"
    filas += [("Creado", cuando(info["created"])), ("Modificado", cuando(info["modified"])),
              ("Último acceso", cuando(info["accessed"])), ("Atributos", ", ".join(info["attrs"]) or "Ninguno"),
              ("En uso", "No se pudo saber" if info["in_use"] is None else
               (", ".join(info["in_use"]) if info["in_use"] else "No: ningún programa lo tiene abierto"))]
    if not info["exists"]:
        filas.insert(0, ("Estado", "Ya no existe en el disco"))
    for k, val in filas:
        lv = QLabel(val)
        lv.setWordWrap(True)
        lv.setTextInteractionFlags(Qt.TextSelectableByMouse)
        f.addRow(k, lv)
    v.addLayout(f)
    botones = [piezas.boton("📂 Mostrar en el Explorador", "ghost", lambda: _explorador(info["path"])),
               piezas.boton("📋 Copiar ruta", "ghost", lambda: _copiar(info["path"])), None]
    if info["clean_item"] is not None:
        def a_limpieza():
            dlg.accept()
            ctl.ir_a.emit("limpieza")
            limpieza.enfocar(info["clean_item"].id)
        botones.append(piezas.boton("🧹 Vaciar con seguridad", "ghost", a_limpieza))
    botones.append(piezas.boton("Cerrar", "primary", dlg.accept))
    v.addLayout(piezas.fila(*botones, estirar=False))
    dlg.exec_()
    dlg.deleteLater()


# ── 👯 Repetidos ───────────────────────────────────────────────────────────────
MINIMOS = [(0, "Todos"), (1, "1 MB"), (10, "10 MB"), (50, "50 MB"), (100, "100 MB"), (500, "500 MB"), (1024, "1 GB")]


class _SigRep(QObject):
    avance = pyqtSignal(str, int, int)
    fin = pyqtSignal(object, str)


class RepetidosTab(_Tab):
    def __init__(self, host, ctl):
        super().__init__(host, ctl)
        self.carpeta = ""
        self.grupos = []
        self._stop = threading.Event()
        self._ocupado = False
        self._buscado = False
        self.sig = _SigRep()
        self.sig.avance.connect(self._avance)
        self.sig.fin.connect(self._fin)
        self.donde = QLabel("")
        self.donde.setObjectName("fieldLabel")
        self.donde.setWordWrap(True)
        self.b_buscar = piezas.boton("🔍 Buscar repetidos", "primary", self.buscar)
        self.b_parar = piezas.boton("⏹ Parar", "danger", lambda: self._stop.set())
        self.b_parar.hide()
        self.lay.addLayout(piezas.fila(QLabel("Dónde:"), self.donde, piezas.boton("📂 Otra carpeta…", "ghost", self.otra),
                                       self.b_buscar, self.b_parar, estirar=False))
        self.minimo = QComboBox()
        for mb, t in MINIMOS:
            self.minimo.addItem(t, mb)
        self.minimo.setCurrentIndex(max(0, self.minimo.findData(int(ctl.cfg.get("dup_min_mb")))))
        self.minimo.activated.connect(lambda _i: ctl.cfg.set("dup_min_mb", self.minimo.currentData()))
        self.mismo = QCheckBox("Solo con el mismo nombre")
        self.mismo.setChecked(bool(ctl.cfg.get("dup_same_name")))
        self.mismo.toggled.connect(lambda on: ctl.cfg.set("dup_same_name", bool(on)))
        self.conservar = QComboBox()
        for k, t in (("oldest", "Conservar la más antigua"), ("newest", "Conservar la más nueva"),
                     ("folder", "Conservar la de una carpeta…")):
            self.conservar.addItem(t, k)
        self.conservar.setCurrentIndex(max(0, self.conservar.findData(ctl.cfg.get("dup_keep"))))
        self.conservar.activated.connect(self._conservar)
        piezas.ajustar_combo(self.conservar)
        self.l_conservar = QLabel("")
        self.l_conservar.setObjectName("mutedInfoLabel")
        self.lay.addLayout(piezas.fila(QLabel("Tamaño mínimo"), self.minimo, self.mismo, self.conservar, self.l_conservar))
        self.prog = QProgressBar()
        self.prog.hide()
        self.prog_t = QLabel("")
        self.prog_t.setObjectName("mutedInfoLabel")
        self.prog_t.setWordWrap(True)
        self.prog_t.hide()
        self.lay.addWidget(self.prog)
        self.lay.addWidget(self.prog_t)
        self.lay.addLayout(piezas.fila(piezas.boton("☑️ Marcar las que sobran", "ghost", self.marcar,
                                                    "Marcar todas menos la que se conserva en cada grupo"),
                                       piezas.boton("☐ Quitar marcas", "ghost", self.desmarcar),
                                       piezas.boton("🗑️ Enviar a la Papelera", "ghost", lambda: self.borrar(True)),
                                       piezas.boton("✕ Eliminar definitivamente", "danger", lambda: self.borrar(False)),
                                       None, piezas.boton("📤 CSV…", "ghost", self.csv), estirar=False))
        self.t = QTreeWidget()
        self.t.setHeaderLabels(["Archivo", "Carpeta", "Tamaño", "Modificado", "Hora"])
        self.t.setAlternatingRowColors(True)
        self.t.setContextMenuPolicy(Qt.CustomContextMenu)
        self.t.setColumnWidth(0, 320)
        self.t.setColumnWidth(1, 420)
        self.t.itemChanged.connect(self._cambia)
        self.t.itemDoubleClicked.connect(lambda it, _c: _abrir(it.data(0, Qt.UserRole + 1)) if it.data(0, Qt.UserRole + 1) else None)
        self.t.customContextMenuRequested.connect(self._menu)
        self.lay.addWidget(self.t, 1)
        self.resumen = QLabel("")
        self.resumen.setObjectName("countLabel")
        self.lay.addWidget(self.resumen)
        ctl.scan_done.connect(lambda s: (setattr(self, "carpeta", ""), self._donde()) if s is not None and not self._ocupado else None)
        self._donde()
        self._etiqueta()

    def destino(self) -> str:
        return self.carpeta or (self.ctl.scan.root_path if self.ctl.scan is not None else "")

    def _donde(self):
        self.donde.setText(self.destino() or "Elige una carpeta (o analiza una unidad)")

    def otra(self):
        p = dialogo_elegir_carpeta(self, "Carpeta donde buscar repetidos", self.destino() or "")
        if p:
            self.carpeta = p
            self._donde()

    def _conservar(self, _i):
        k = self.conservar.currentData()
        if k == "folder":
            p = dialogo_elegir_carpeta(self, "Carpeta cuyas copias se conservan", self.ctl.cfg.get("dup_keep_folder") or self.destino())
            if not p:
                antes = self.ctl.cfg.get("dup_keep")
                self.conservar.setCurrentIndex(max(0, self.conservar.findData(antes if antes != "folder" else "oldest")))
                return
            self.ctl.cfg.set("dup_keep_folder", p)
        self.ctl.cfg.set("dup_keep", k)
        self._etiqueta()
        if self.grupos:
            self.marcar()

    def _etiqueta(self):
        f = self.ctl.cfg.get("dup_keep_folder")
        self.l_conservar.setText(f if self.conservar.currentData() == "folder" and f else "")

    def buscar(self):
        path = self.destino()
        if not path or not os.path.isdir(path):
            self.avisar("Analiza una unidad o elige una carpeta con «📂 Otra carpeta…».")
            return
        if self._ocupado:
            return
        self._ocupado = True
        self._stop = threading.Event()
        self.b_buscar.hide()
        self.b_parar.show()
        self.prog.show()
        self.prog_t.show()
        self.prog.setRange(0, 0)
        self.prog_t.setText("Buscando archivos")
        mn = int(self.minimo.currentData() or 0) << 20
        mismo, hilos, stop = self.mismo.isChecked(), int(self.ctl.cfg.get("threads") or 8), self._stop

        def run():
            try:
                files = collect_files(path, max(1, mn), hilos, stop,
                                      lambda n, p: self.sig.avance.emit(f"Buscando archivos: {fmt.num(n)} carpetas · {p}", 0, 0))
                if stop.is_set():
                    self.sig.fin.emit(None, "Parado")
                    return

                def prog(fase, hecho, total):
                    if fase == 1:
                        self.sig.avance.emit(f"Comparando principio y final: {fmt.num(hecho)} de {fmt.num(total)}", hecho, total)
                    else:
                        self.sig.avance.emit(f"Comparando el contenido: {fmt.size(hecho)} de {fmt.size(total)}",
                                             int(hecho >> 20), int(max(1, total >> 20)))
                grupos = dupes.find(files, mismo, stop, prog)
                self.sig.fin.emit(None if stop.is_set() else grupos, "Parado" if stop.is_set() else "")
            except Exception as e:
                self.sig.fin.emit(None, str(e))
        threading.Thread(target=run, daemon=True, name="espacio-repetidos").start()

    def _avance(self, texto, hecho, total):
        self.prog_t.setText(texto)
        if total:
            self.prog.setRange(0, total)
            self.prog.setValue(hecho)
        else:
            self.prog.setRange(0, 0)

    def _fin(self, grupos, error):
        self._ocupado = False
        self.b_buscar.show()
        self.b_parar.hide()
        self.prog.hide()
        self.prog_t.hide()
        if grupos is None:
            if error and error != "Parado":
                self.avisar(f"No se pudo buscar:\n\n{error}", QMessageBox.Warning)
            return
        self.grupos = grupos
        self._buscado = True
        self.llenar()
        self.marcar()

    def llenar(self):
        self.t.blockSignals(True)
        self.t.clear()
        negrita = self.t.font()
        negrita.setBold(True)
        for g in self.grupos:
            cab = QTreeWidgetItem(self.t, [f"👯 {len(g.files)} copias · {os.path.basename(g.files[0][0])}",
                                           f"Sobran {fmt.size(g.wasted)}", fmt.size(g.size), "", ""])
            cab.setFont(0, negrita)
            cab.setForeground(1, QColor("#dc2626"))
            cab.setData(0, Qt.UserRole + 2, g)
            for p, m in g.files:
                it = QTreeWidgetItem(cab, [os.path.basename(p), os.path.dirname(p), fmt.size(g.size), fmt.date(m), fmt.hour(m)])
                it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                it.setCheckState(0, Qt.Unchecked)
                it.setData(0, Qt.UserRole + 1, p)
                it.setToolTip(1, os.path.dirname(p))
            cab.setExpanded(len(self.grupos) <= 200)
        self.t.blockSignals(False)
        self._cuenta()

    def _marcadas(self):
        out = []
        for i in range(self.t.topLevelItemCount()):
            h = self.t.topLevelItem(i)
            g = h.data(0, Qt.UserRole + 2)
            for k in range(h.childCount()):
                c = h.child(k)
                if c.checkState(0) == Qt.Checked:
                    out.append((c.data(0, Qt.UserRole + 1), g.size))
        return out

    def _cuenta(self):
        m = self._marcadas()
        n, sobran = len(self.grupos), sum(g.wasted for g in self.grupos)
        txt = f"{fmt.num(n)} grupos · sobran {fmt.size(sobran)}" if n else ("Sin repetidos con estas opciones" if self._buscado else "")
        if m:
            txt += f" · marcadas {fmt.num(len(m))} ({fmt.size(sum(s for _p, s in m))})"
        self.resumen.setText(txt)
        piezas.refrescar_export(self.host)

    def marcar(self):
        regla = self.conservar.currentData()
        carpeta = self.ctl.cfg.get("dup_keep_folder") if regla == "folder" else ""
        self.t.blockSignals(True)
        for i in range(self.t.topLevelItemCount()):
            h = self.t.topLevelItem(i)
            keep = dupes.keep_index(h.data(0, Qt.UserRole + 2), regla, carpeta)
            for k in range(h.childCount()):
                h.child(k).setCheckState(0, Qt.Unchecked if k == keep else Qt.Checked)
        self.t.blockSignals(False)
        self._cuenta()

    def desmarcar(self):
        self.t.blockSignals(True)
        for i in range(self.t.topLevelItemCount()):
            h = self.t.topLevelItem(i)
            for k in range(h.childCount()):
                h.child(k).setCheckState(0, Qt.Unchecked)
        self.t.blockSignals(False)
        self._cuenta()

    def _cambia(self, it, col):
        if col == 0 and it.parent() is not None:
            h = it.parent()
            if all(h.child(k).checkState(0) == Qt.Checked for k in range(h.childCount())):
                self.t.blockSignals(True)
                it.setCheckState(0, Qt.Unchecked)
                self.t.blockSignals(False)
                self.host.set_status("Se conserva al menos una copia de cada grupo")
            self._cuenta()

    def _menu(self, pos):
        it = self.t.itemAt(pos)
        if it is None or it.parent() is None:
            return
        self.menu_archivos([it.data(0, Qt.UserRole + 1)]).exec_(self.t.viewport().mapToGlobal(pos))

    def borrar(self, to_trash: bool):
        m = self._marcadas()
        if not m:
            self.avisar("Marca las copias que sobran (o pulsa «☑️ Marcar las que sobran»).")
            return
        if not self.confirmar_borrar([p for p, _s in m], sum(s for _p, s in m), to_trash):
            return
        s = self.ctl.scan
        items = [(p, None, sz, sz, s.find(os.path.dirname(p)) if s is not None else None) for p, sz in m]
        liberado, hechos, errores = self.ctl.delete_paths(items, to_trash)
        if errores:
            self.avisar("Algunos no se pudieron borrar:\n" + "\n".join(errores[:8]), QMessageBox.Warning)
        idos = {os.path.normcase(p) for p, _s in m} - {os.path.normcase(e.split(": ")[0]) for e in errores}
        for g in self.grupos:
            g.files = [f for f in g.files if os.path.normcase(f[0]) not in idos]
        self.grupos = [g for g in self.grupos if len(g.files) > 1]
        self.llenar()
        if hechos:
            self.host.set_status(f"✅ {'A la Papelera' if to_trash else 'Borrado'}: {fmt.size(liberado)}")

    def _filas(self):
        return [[n, os.path.basename(f), os.path.dirname(f), g.size, fmt.date(m), fmt.hour(m)]
                for n, g in enumerate(self.grupos, 1) for f, m in g.files]

    def csv(self):
        if not self.grupos:
            self.avisar("Busca repetidos primero.")
            return
        self.guardar_csv("MASys_espacio_repetidos.csv", ["Grupo", "Archivo", "Carpeta", "Tamaño (bytes)", "Modificado", "Hora"],
                         self._filas())

    def tablas_export(self):
        return [(f"{SECCION} · Repetidos", ["Grupo", "Archivo", "Carpeta", "Tamaño (bytes)", "Modificado", "Hora"],
                 [[str(x) for x in f] for f in self._filas()])]

    def parar(self):
        self._stop.set()


# ── 🧩 Aplicaciones ────────────────────────────────────────────────────────────
class _SigApps(QObject):
    cargadas = pyqtSignal(object)
    medida = pyqtSignal(int, int)
    medidas = pyqtSignal()


class AplicacionesTab(_Tab):
    def __init__(self, host, ctl):
        super().__init__(host, ctl)
        self.apps, self.cargadas = [], False
        self._stop = threading.Event()
        self.sig = _SigApps()
        self.sig.cargadas.connect(self._cargadas)
        self.sig.medida.connect(self._medida)
        self.sig.medidas.connect(self._medidas)
        self.clase = QComboBox()
        for k, t in (("all", "Todas"), ("user", "Usuario"), ("system", "Sistema"), ("store", "Tienda")):
            self.clase.addItem(t, k)
        self.clase.setCurrentIndex(1)
        self.clase.activated.connect(lambda _i: self.llenar())
        piezas.ajustar_combo(self.clase)
        self.para = QComboBox()
        for k, t in (("any", "Todos los usuarios y este"), ("all", "Para todos los usuarios"), ("user", "Solo este usuario")):
            self.para.addItem(t, k)
        self.para.activated.connect(lambda _i: self.llenar())
        piezas.ajustar_combo(self.para)
        self.q = busqueda("🔍 Buscar por nombre o editor")
        self.q.textChanged.connect(lambda _t: self.llenar())
        self.b_medir = piezas.boton("📏 Medir tamaños", "ghost", self.medir, "Medir lo que ocupa la carpeta de cada una")
        self.lay.addLayout(piezas.fila(self.clase, self.para, self.q,
                                       piezas.boton("✕ Desinstalar…", "danger", self.desinstalar,
                                                    "Abrir el desinstalador de la aplicación elegida"),
                                       piezas.boton("📂 Abrir su carpeta", "ghost", self.carpeta), self.b_medir,
                                       None, piezas.boton("📤 CSV…", "ghost", self.csv),
                                       piezas.boton("🔄 Actualizar", "primary", self.cargar), estirar=False))
        self.m = TablaSimple(["Nombre", "Editor", "Versión", "Clase", "Para", "Tamaño real", "Según Windows", "Instalada",
                              "Carpeta"],
                             color=lambda a, c: ({"Sistema": "#dc2626", "Tienda": "#7c3aed"}.get(a.kind_label, "#2a78d6")
                                                 if c == 3 else None))
        self.t, self.p = tabla_red(self.m, self, columna_ancha=8)
        self.t.doubleClicked.connect(lambda _i: self.carpeta())
        self.t.setContextMenuPolicy(Qt.CustomContextMenu)
        self.t.customContextMenuRequested.connect(self._menu)
        self.lay.addWidget(self.t, 1)
        self.estado = QLabel("")
        self.estado.setObjectName("mutedInfoLabel")
        self.lay.addWidget(self.estado)
        self.lay.addWidget(piezas.nota("«Tamaño real» es lo que ocupa su carpeta (medido); Windows a veces da otra cifra o "
                                       "ninguna."))

    def showEvent(self, e):
        super().showEvent(e)
        if not self.cargadas:
            self.cargar()

    def cargar(self):
        self.cargadas = True
        self._stop.set()
        self._stop = threading.Event()
        self.estado.setText("⏳ Leyendo el registro y la Tienda de Microsoft")
        threading.Thread(target=lambda: self.sig.cargadas.emit(apps_mod.all_apps()), daemon=True,
                         name="espacio-apps").start()

    def _cargadas(self, lista):
        self.apps = lista
        s = self.ctl.scan
        for a in self.apps:
            if a.location and s is not None:
                d = s.find(a.location)
                if d is not None:
                    a.real = d.size
            if not a.location:
                a.real = -2
        self.llenar()
        self.estado.setText(f"{len(self.apps)} aplicaciones")
        self.medir()

    def medir(self):
        self._stop.set()
        self._stop = threading.Event()
        stop = self._stop
        pendientes = [(i, a.location) for i, a in enumerate(self.apps) if a.location and a.real < 0]
        if not pendientes:
            return
        self.b_medir.setEnabled(False)
        self.estado.setText(f"⏳ Midiendo {len(pendientes)} carpetas")

        def run():
            vistos = {}
            for i, loc in pendientes:
                if stop.is_set():
                    break
                k = os.path.normcase(loc)
                if k not in vistos:
                    vistos[k] = apps_mod.folder_size(loc, stop)
                self.sig.medida.emit(i, vistos[k])
            self.sig.medidas.emit()
        threading.Thread(target=run, daemon=True, name="espacio-appsize").start()

    def _medida(self, i, size):
        if 0 <= i < len(self.apps):
            self.apps[i].real = size

    def _medidas(self):
        self.b_medir.setEnabled(True)
        total = sum(a.real for a in self.apps if a.real > 0)
        self.estado.setText(f"{len(self.apps)} aplicaciones · medidas: {fmt.size(total)} en total")
        self.llenar()

    def llenar(self):
        clase, para, q = self.clase.currentData(), self.para.currentData(), self.q.text().strip().lower()
        filas, objs = [], []
        for a in self.apps:
            if clase == "system" and not a.system or clase == "user" and (a.system or a.source == "store") or \
                    clase == "store" and (a.source != "store" or a.system):
                continue
            if para in ("all", "user") and a.scope != para:
                continue
            if q and q not in a.name.lower() and q not in a.publisher.lower():
                continue
            real = fmt.size(a.real) if a.real >= 0 else ("Sin carpeta" if a.real == -2 else "Sin medir")
            filas.append([a.name, a.publisher, a.version, a.kind_label, a.scope_label, real,
                          fmt.size(a.reported) if a.reported else "", a.date_text, a.location])
            objs.append(a)
        self.m.set_datos(filas, objs)
        piezas.refrescar_export(self.host)

    def _actual(self):
        return objeto_en(self.t, self.p, self.m)

    def _menu(self, pos):
        i = self.t.indexAt(pos)
        if not i.isValid():
            return
        self.t.selectRow(i.row())
        a = self._actual()
        if a is None:
            return
        m = QMenu(self.t)
        if a.location:
            m.addAction("📂 Abrir su carpeta", self.carpeta)
            m.addAction("📋 Copiar la ruta", lambda: _copiar(a.location))
        m.addAction("📋 Copiar el nombre", lambda: _copiar(a.name))
        m.addSeparator()
        m.addAction("✕ Desinstalar…", self.desinstalar)
        m.exec_(self.t.viewport().mapToGlobal(pos))

    def carpeta(self):
        a = self._actual()
        if a is None:
            return
        if a.location and os.path.isdir(a.location):
            _explorador(a.location)
        else:
            self.avisar("Windows no dice dónde está instalada esta aplicación.")

    def desinstalar(self):
        a = self._actual()
        if a is None:
            self.avisar("Elige una aplicación de la lista.")
            return
        cmd = apps_mod.uninstall_command(a)
        if not cmd:
            self.avisar("Esta aplicación no tiene desinstalador (suele ser parte de Windows).")
            return
        aviso = "\n\nEs de Sistema: quitarla puede hacer que algo de Windows deje de funcionar." if a.system else ""
        if not self.confirmar("Desinstalar", f"Se abrirá el desinstalador de «{a.name}».{aviso}", peligro=a.system):
            return
        try:
            if isinstance(cmd, list):
                subprocess.Popen(cmd, creationflags=apps_mod.NO_WINDOW)
            else:
                subprocess.Popen(cmd, shell=True)
        except OSError as e:
            self.host._registrar_historial(SECCION, "Desinstalar", a.name, False, str(e))
            self.avisar(f"No se pudo desinstalar:\n\n{e}", QMessageBox.Warning)
            return
        self.host._registrar_historial(SECCION, "Desinstalar", a.name, True, "desinstalador abierto")
        self.host.set_status("✅ Desinstalador abierto · al terminar, pulsa 🔄 Actualizar")

    def _filas(self):
        return [[a.name, a.publisher, a.version, a.kind_label, a.scope_label, a.real if a.real >= 0 else "",
                 a.reported or "", a.date_text, a.location] for a in self.apps]

    def csv(self):
        if self.apps:
            self.guardar_csv("MASys_espacio_aplicaciones.csv", ["Nombre", "Editor", "Versión", "Clase", "Para",
                                                                "Tamaño real (bytes)", "Según Windows (bytes)", "Instalada",
                                                                "Carpeta"], self._filas())

    def tablas_export(self):
        return [(f"{SECCION} · Aplicaciones", self.m.HEADERS, self.m.filas())]

    def parar(self):
        self._stop.set()


# ── 🧹 Limpieza ────────────────────────────────────────────────────────────────
NOTA_PAPELERA = "Solo borrando"


class _SigLimp(QObject):
    paso = pyqtSignal(str)
    avance = pyqtSignal(float)
    linea = pyqtSignal(str)
    medido = pyqtSignal()
    limpio = pyqtSignal(int, int, int, bool)
    resultados = pyqtSignal(object)


class LimpiezaTab(_Tab):
    def __init__(self, host, ctl):
        super().__init__(host, ctl)
        self.items = cleanup.items()
        self.marcas = {it.id: it.default for it in self.items}
        self.admin = mft.is_admin()
        self.sig = _SigLimp()
        self.sig.paso.connect(lambda t: self.p_titulo.setText(t))
        self.sig.avance.connect(lambda f: self.prog.setValue(int(max(0.0, min(1.0, f)) * 1000)))
        self.sig.linea.connect(self._linea)
        self.sig.medido.connect(self._medido)
        self.sig.limpio.connect(self._limpio)
        self.sig.resultados.connect(lambda d: self._meta.update(d) if getattr(self, "_meta", None) else None)
        self._ocupado, self._resumen, self._stop, self._meta = False, "", threading.Event(), None
        self.b_medir = piezas.boton("📏 Medir", "ghost", self.medir, "Calcular cuánto se libera")
        self.b_limpiar = piezas.boton("🧹 Limpiar lo marcado", "primary", self.limpiar)
        self.modo = QComboBox()
        self.modo.addItem("Enviar a la Papelera", "trash")
        self.modo.addItem("Borrar definitivamente", "delete")
        self.modo.currentIndexChanged.connect(lambda _i: self.llenar())
        piezas.ajustar_combo(self.modo)
        self.viejos = QCheckBox("Temporales: solo los de más de un día")
        self.viejos.setChecked(True)
        self.viejos.setToolTip("Los recientes pueden estar en uso")
        self.viejos.toggled.connect(lambda _on: self.medir())
        self.total = QLabel("")
        self.total.setObjectName("countLabel")
        self.lay.addLayout(piezas.fila(self.b_medir, self.b_limpiar, self.modo, self.viejos, None, self.total, estirar=False))
        self.caja = QFrame()
        cv = QVBoxLayout(self.caja)
        cv.setContentsMargins(0, 0, 0, 0)
        self.p_titulo = QLabel("")
        self.p_titulo.setObjectName("fieldLabel")
        self.b_parar = piezas.boton("⏹ Parar", "danger", self.parar, "Parar después del paso en curso")
        self.b_txt = piezas.boton("📤 Registro .txt", "ghost", lambda: self.exportar("txt"))
        self.b_html = piezas.boton("🌐 Registro .html", "ghost", lambda: self.exportar("html"))
        self.b_cerrar = piezas.boton("✕", "ghost", lambda: None if self._ocupado else self.caja.hide(), "Cerrar el registro")
        cv.addLayout(piezas.fila(self.p_titulo, None, self.b_parar, self.b_txt, self.b_html, self.b_cerrar, estirar=False))
        self.prog = QProgressBar()
        self.prog.setRange(0, 1000)
        self.prog.setFormat("%p %")
        cv.addWidget(self.prog)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(150)
        self.log.setPlaceholderText("Pasos")
        cv.addWidget(self.log)
        self.caja.hide()
        self.lay.addWidget(self.caja)
        self.t = QTreeWidget()
        self.t.setHeaderLabels(["Qué", "Detalle", "Tamaño", "Elementos", "Nota"])
        self.t.setRootIsDecorated(False)
        self.t.setAlternatingRowColors(True)
        self.t.setColumnWidth(0, 330)
        self.t.setColumnWidth(1, 360)
        self.t.itemChanged.connect(self._cambia)
        self.lay.addWidget(self.t, 1)
        if not self.admin:
            self.lay.addWidget(piezas.nota("Sin administrador, los elementos que lo necesitan no se pueden marcar."))
        self.llenar()

    def _papelera(self) -> bool:
        return self.modo.currentData() == "trash"

    def _bloqueado(self, it) -> str:
        if it.unavailable:
            return it.unavailable
        if it.admin and not self.admin:
            return "Necesita administrador"
        if it.delete_only and self._papelera():
            return NOTA_PAPELERA
        return ""

    def llenar(self):
        self.t.blockSignals(True)
        self.t.clear()
        for i, it in enumerate(self.items):
            por = self._bloqueado(it)
            if it.special in ("dism", "dism_reset"):
                tam, n = "Al terminar", ""
            else:
                tam = fmt.size(it.size) if it.size >= 0 else "Sin medir"
                n = "" if it.size < 0 else fmt.num(it.count)
            fila = QTreeWidgetItem(self.t, [it.name, it.detail, tam, n, por or ("Administrador" if it.admin else "")])
            fila.setData(0, Qt.UserRole + 1, i)
            fila.setToolTip(1, it.detail)
            if por:
                fila.setFlags(fila.flags() & ~Qt.ItemIsUserCheckable & ~Qt.ItemIsEnabled)
                fila.setForeground(4, QColor("#ca8a04"))
                fila.setToolTip(4, "No puede ir a la Papelera: elige «Borrar definitivamente»" if por == NOTA_PAPELERA else por)
            else:
                fila.setFlags(fila.flags() | Qt.ItemIsUserCheckable)
                fila.setCheckState(0, Qt.Checked if self.marcas.get(it.id) else Qt.Unchecked)
        self.t.blockSignals(False)
        self._suma()

    def _cambia(self, fila, col):
        if col == 0:
            i = fila.data(0, Qt.UserRole + 1)
            if i is not None and fila.flags() & Qt.ItemIsEnabled:
                self.marcas[self.items[i].id] = fila.checkState(0) == Qt.Checked
            self._suma()

    def _marcados(self):
        out = []
        for k in range(self.t.topLevelItemCount()):
            f = self.t.topLevelItem(k)
            if f.flags() & Qt.ItemIsEnabled and f.checkState(0) == Qt.Checked:
                out.append(self.items[f.data(0, Qt.UserRole + 1)])
        return out

    def _suma(self):
        total = sum(it.size for it in self._marcados() if it.size > 0)
        self.total.setText(f"🧹 Se puede liberar (lo marcado): {fmt.size(total)}" if any(it.size >= 0 for it in self.items)
                           else "🧹 Sin medir")

    def _empieza(self, titulo, con_registro):
        self._ocupado = True
        self._stop.clear()
        for b in (self.b_medir, self.b_limpiar, self.modo):
            b.setEnabled(False)
        self.p_titulo.setText(titulo)
        self.prog.setValue(0)
        self.b_parar.show()
        for b in (self.b_cerrar, self.b_txt, self.b_html):
            b.hide()
        if con_registro:
            self.log.clear()
        self.log.setVisible(bool(self.log.toPlainText()) or con_registro)
        self.caja.show()

    def _termina(self):
        self._ocupado = False
        for b in (self.b_medir, self.b_limpiar, self.modo):
            b.setEnabled(True)
        self.b_parar.hide()

    def _linea(self, texto):
        self.log.show()
        self.log.appendPlainText(f"{time.strftime('%H:%M:%S')}  {texto}")

    def parar(self):
        self._stop.set()
        cleanup.kill_running()
        self.p_titulo.setText("Parando…")

    def medir(self):
        if self._ocupado:
            return
        pend = [it for it in self.items if not (it.admin and not self.admin) and it.special not in ("dism", "dism_reset")]
        self._empieza("Midiendo", False)
        viejos, sig, stop = self.viejos.isChecked(), self.sig, self._stop

        def run():
            for k, it in enumerate(pend):
                if stop.is_set():
                    break
                sig.paso.emit(f"Midiendo: {it.name}")
                sig.avance.emit(k / max(1, len(pend)))
                try:
                    cleanup.measure(it, viejos)
                except Exception:
                    cleanup.log.exception("Medir %s", it.id)
            sig.avance.emit(1.0)
            sig.medido.emit()
        threading.Thread(target=run, daemon=True, name="espacio-medir").start()

    def _medido(self):
        self._termina()
        if self.log.toPlainText():
            self.p_titulo.setText(self._resumen or "Terminado")
            self.prog.setValue(1000)
            self.b_cerrar.show()
            self.b_txt.setVisible(bool(self._meta))
            self.b_html.setVisible(bool(self._meta))
        else:
            self.caja.hide()
        self.llenar()

    def limpiar(self):
        if self._ocupado:
            return
        sel = self._marcados()
        if not sel:
            self.avisar("Marca lo que quieres limpiar.")
            return
        if any(it.special == "dism_reset" for it in sel):
            sel = [it for it in sel if it.special != "dism"]
        papelera = self._papelera()
        total = sum(it.size for it in sel if it.size > 0)
        nombres = ", ".join(it.name for it in sel)
        lentos = [it.name for it in sel if it.special in ("dism", "dism_reset", "winold", "drivers")]
        extra = f"\n\nTarda: {', '.join(lentos)}." if lentos else ""
        if any(it.special == "hiber" for it in sel):
            extra += "\n\nSe apagan la hibernación y el inicio rápido (powercfg /hibernate on los vuelve a encender)."
        if papelera:
            ok = self.confirmar("Limpiar", f"{nombres}\n\nSe enviará a la Papelera ({fmt.size(total)} medidos). El espacio no "
                                f"se libera hasta vaciarla.{extra}")
        else:
            ok = self.confirmar("Borrar definitivamente", f"{nombres}\n\nSe borrará sin pasar por la Papelera "
                                f"({fmt.size(total)} medidos). No se puede deshacer.{extra}", peligro=True)
        if not ok:
            return
        self._resumen = ""
        self._meta = {"date": fmt.date(time.time()), "hour": fmt.hour(time.time()),
                      "computer": os.environ.get("COMPUTERNAME", ""), "mode": "A la Papelera" if papelera else
                      "Borrar definitivamente", "items": [it.name for it in sel], "summary": "", "freed": "",
                      "to_trash": papelera, "results": [], "disk": {}}
        self._empieza("Limpiando", True)
        viejos, sig, stop, n = self.viejos.isChecked(), self.sig, self._stop, len(sel)

        def run():
            liberado = hechos = saltados = 0
            t0 = time.time()
            disco = cleanup.disk_info()
            res = []
            for k, it in enumerate(sel):
                if stop.is_set():
                    break
                sig.paso.emit(f"{k + 1} de {n}: {it.name}")
                sig.avance.emit(k / n)
                base = k / n
                pasos = []

                def tick(f, base=base):
                    sig.avance.emit(base + max(0.0, min(1.0, f)) / n)

                def say(texto, pasos=pasos):
                    pasos.append(f"{time.strftime('%H:%M:%S')}  {texto}")
                    sig.linea.emit(texto)
                r = {"name": it.name, "detail": it.detail, "icon": it.icon, "measured": it.size, "freed": 0, "done": 0,
                     "skipped": 0, "status": "ok", "error": "", "steps": pasos, "seconds": 0.0}
                ts = time.time()
                try:
                    f, d, sk = cleanup.clean_item(it, papelera, viejos, stop, tick, say)
                except Exception as e:
                    cleanup.log.exception("Limpiar %s", it.id)
                    r.update(status="error", error=str(e), seconds=time.time() - ts)
                    say(f"{it.name}: no se pudo ({e})")
                    res.append(r)
                    continue
                r.update(freed=f, done=d, skipped=sk, seconds=time.time() - ts,
                         status=report.clean_status(f, d, sk, pasos, stop.is_set()))
                res.append(r)
                liberado += f
                hechos += d
                saltados += sk
                msg = f"{it.name}: {fmt.size(f)} liberados"
                if sk:
                    msg += f" · {fmt.num(sk)} en uso o sin permiso (se dejan)"
                sig.linea.emit(msg)
            for it in sel[len(res):]:
                res.append({"name": it.name, "detail": it.detail, "icon": it.icon, "measured": it.size, "freed": 0,
                            "done": 0, "skipped": 0, "status": "not_run", "error": "", "steps": [], "seconds": 0.0})
            disco["free_after"] = cleanup.disk_info().get("free_before", 0)
            sig.avance.emit(1.0)
            sig.resultados.emit({"results": res, "disk": disco, "seconds": time.time() - t0})
            sig.limpio.emit(liberado, hechos, saltados, stop.is_set())
        threading.Thread(target=run, daemon=True, name="espacio-limpiar").start()

    def _limpio(self, liberado, hechos, saltados, parado):
        msg = f"{'Parado' if parado else 'Terminado'}: {fmt.size(liberado)} liberados ({fmt.num(hechos)} elementos)"
        if saltados:
            msg += f" · {fmt.num(saltados)} en uso o sin permiso (se dejan)"
        self._resumen = msg
        if self._meta:
            self._meta.update(summary=msg, freed=fmt.size(liberado), freed_bytes=liberado, stopped=parado)
            self.host._registrar_historial(SECCION, "Limpieza", ", ".join(self._meta.get("items", [])), not parado, msg)
        self._linea(msg)
        self._termina()
        self.p_titulo.setText(msg)
        self.b_cerrar.show()
        self.host.set_status(f"🧹 {msg}")
        self.medir()

    def enfocar(self, item_id: str):
        """Desde Carpetas o Información («Vaciar con seguridad»): solo ese elemento marcado, medido y a la vista."""
        if self._ocupado:
            return
        it = next((x for x in self.items if x.id == item_id), None)
        if it is None:
            return
        if it.delete_only:
            self.modo.setCurrentIndex(max(0, self.modo.findData("delete")))
        for x in self.items:
            self.marcas[x.id] = x.id == item_id
        self.llenar()
        for k in range(self.t.topLevelItemCount()):
            f = self.t.topLevelItem(k)
            if self.items[f.data(0, Qt.UserRole + 1)].id == item_id:
                self.t.setCurrentItem(f)
                self.t.scrollToItem(f)
        por = self._bloqueado(it)
        self.host.set_status(por if por else f"Marcado solo «{it.name}»: pulsa 🧹 Limpiar lo marcado")
        self.medir()

    def exportar(self, tipo: str):
        lineas = [ln for ln in self.log.toPlainText().splitlines() if ln.strip()]
        if not self._meta or not lineas:
            self.avisar("Limpia algo primero: el registro se guarda al terminar.")
            return
        nombre = f"MASys_limpieza_{self._meta.get('computer') or 'equipo'}_{time.strftime('%d-%m-%Y_%H%M')}.{tipo}"
        ruta = dialogo_guardar_archivo(self, "Guardar el registro", os.path.join(get_informes_folder(), nombre),
                                       "Texto (*.txt)" if tipo == "txt" else "Página web (*.html)")
        if not ruta:
            return
        try:
            if tipo == "txt":
                with open(ruta, "w", encoding="utf-8-sig", newline="") as f:
                    f.write(report.clean_log_text(lineas, self._meta))
            else:
                with open(ruta, "w", encoding="utf-8") as f:
                    f.write(report.clean_log_html(lineas, self._meta))
        except OSError as e:
            self.avisar(f"No se pudo guardar:\n\n{e}", QMessageBox.Warning)
            return
        self.host.set_status(f"✅ Registro guardado en {ruta}")

    def tablas_export(self):
        filas = [[self.t.topLevelItem(k).text(c) for c in range(5)] for k in range(self.t.topLevelItemCount())]
        return [(f"{SECCION} · Limpieza", ["Qué", "Detalle", "Tamaño", "Elementos", "Nota"], filas)]


# ── 🕓 Historial ───────────────────────────────────────────────────────────────
class HistorialTab(_Tab):
    def __init__(self, host, ctl):
        super().__init__(host, ctl)
        self.filas, self.par = [], None
        self.lay.addLayout(piezas.fila(piezas.boton("🔀 Comparar", "primary", self.comparar,
                                                    "Comparar el elegido con el anterior, o los dos elegidos"),
                                       piezas.boton("✕ Quitar del historial", "danger", self.quitar),
                                       None, piezas.boton("📤 CSV…", "ghost", self.csv),
                                       piezas.boton("🔄 Actualizar", "primary", self.cargar), estirar=False))
        split = QSplitter(Qt.Vertical)
        self.m_h = TablaSimple(["Carpeta", "Analizado", "Hora", "Tamaño", "Archivos", "Cómo"])
        self.t_h, self.p_h = piezas.tabla(self.m_h, self, columna_ancha=0, seleccion_multiple=True)
        self.t_h.doubleClicked.connect(lambda _i: self.comparar())
        abajo = QWidget()
        av = QVBoxLayout(abajo)
        av.setContentsMargins(0, 0, 0, 0)
        self.ver = QComboBox()
        for k, t in (("grow", "Las que crecen"), ("shrink", "Las que bajan"), ("all", "Todas las que cambian")):
            self.ver.addItem(t, k)
        self.ver.activated.connect(lambda _i: self.llenar())
        self.minimo = QComboBox()
        for mb, t in ((0, "Cualquier cambio"), (1, "1 MB o más"), (10, "10 MB o más"), (100, "100 MB o más"),
                      (1024, "1 GB o más")):
            self.minimo.addItem(t, mb)
        self.minimo.setCurrentIndex(2)
        self.minimo.activated.connect(lambda _i: self.llenar())
        for c in (self.ver, self.minimo):
            piezas.ajustar_combo(c)
        self.cual = QLabel("")
        self.cual.setObjectName("countLabel")
        av.addLayout(piezas.fila(self.ver, self.minimo, self.cual))
        self.m_c = TablaSimple(["Carpeta", "Antes", "Ahora", "Diferencia", "Archivos antes", "Archivos ahora"],
                               color=lambda f, c: ("#dc2626" if f[3] > 0 else "#16a34a") if c == 3 else None)
        self.t_c, _p = piezas.tabla(self.m_c, self, columna_ancha=0)
        av.addWidget(self.t_c, 1)
        split.addWidget(self.t_h)
        split.addWidget(abajo)
        split.setSizes([260, 420])
        self.lay.addWidget(split, 1)
        self.lay.addWidget(piezas.nota("Cada análisis terminado se guarda aquí (se puede apagar en ⚙️ Opciones). Elige uno "
                                       "para compararlo con el anterior de la misma carpeta, o dos con Ctrl + clic."))
        ctl.scan_done.connect(lambda _s: self.cargar())
        self.cargar()

    def cargar(self):
        e = sorted(history.entries(), key=lambda e: -e["when"])
        self.m_h.set_datos([[x["root"], fmt.date(x["when"]), fmt.hour(x["when"]), fmt.size(x["size"]), fmt.num(x["files"]),
                             "Tabla de la unidad" if x.get("method") == "mft" else "Carpeta a carpeta"] for x in e], e)

    def _sel(self):
        return [self.m_h.objeto(self.p_h.mapToSource(i).row()) for i in self.t_h.selectionModel().selectedRows()]

    def comparar(self):
        sel = self._sel()
        if not sel:
            self.avisar("Elige un análisis (o dos con Ctrl + clic).")
            return
        if len(sel) >= 2:
            a, b = sorted(sel[:2], key=lambda e: e["when"])
            if os.path.normcase(a["root"]) != os.path.normcase(b["root"]) and not self.confirmar(
                    "Carpetas distintas", "Los dos análisis son de carpetas distintas: solo coincidirán las rutas comunes."):
                return
        else:
            b = sel[0]
            antes = sorted([e for e in history.entries() if os.path.normcase(e["root"]) == os.path.normcase(b["root"])
                            and e["when"] < b["when"]], key=lambda e: e["when"])
            if not antes:
                self.avisar("No hay un análisis anterior de esta carpeta. Vuelve a analizarla otro día para ver qué cambia.")
                return
            a = antes[-1]
        old, new = history.load(a["id"]), history.load(b["id"])
        if old is None or new is None:
            self.avisar("Uno de los análisis guardados está dañado.", QMessageBox.Warning)
            return
        self.par = (old, new)
        self.filas = history.compare(old, new)
        self.cual.setText(f"{fmt.date(old['when'])} {fmt.hour(old['when'])} → {fmt.date(new['when'])} {fmt.hour(new['when'])} · "
                          f"total {fmt.size(new['size'] - old['size'], signed=True)}")
        self.llenar()

    def llenar(self):
        modo, mn = self.ver.currentData(), (self.minimo.currentData() or 0) << 20
        filas, objs = [], []
        for p, s0, s1, d, f0, f1 in self.filas:
            if modo == "grow" and d <= 0 or modo == "shrink" and d >= 0 or abs(d) < mn:
                continue
            filas.append([p, fmt.size(s0) if s0 else "—", fmt.size(s1) if s1 else "—", fmt.size(d, signed=True),
                          fmt.num(f0), fmt.num(f1)])
            objs.append((p, s0, s1, d, f0, f1))
            if len(filas) >= 5000:
                break
        objs_orden = sorted(range(len(objs)), key=lambda i: -objs[i][3] if modo != "shrink" else objs[i][3])
        self.m_c.set_datos([filas[i] for i in objs_orden], [objs[i] for i in objs_orden])
        piezas.refrescar_export(self.host)

    def quitar(self):
        sel = self._sel()
        if not sel or not self.confirmar("Quitar del historial", f"Se quitarán {len(sel)} análisis guardados."):
            return
        for e in sel:
            history.remove(e["id"])
        self.cargar()

    def csv(self):
        if not self.filas:
            self.avisar("Compara dos análisis primero.")
            return
        self.guardar_csv("MASys_espacio_comparacion.csv", ["Carpeta", "Antes (bytes)", "Ahora (bytes)",
                                                           "Diferencia (bytes)", "Archivos antes", "Archivos ahora"],
                         [list(r) for r in self.filas])

    def tablas_export(self):
        return [(f"{SECCION} · Comparación", self.m_c.HEADERS, self.m_c.filas())] if self.filas else \
            [(f"{SECCION} · Historial", self.m_h.HEADERS, self.m_h.filas())]


# ── ⚙️ Opciones ────────────────────────────────────────────────────────────────
class OpcionesTab(_Tab):
    def __init__(self, host, ctl):
        super().__init__(host, ctl)
        cfg = ctl.cfg
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        cuerpo = QWidget()
        v = QVBoxLayout(cuerpo)
        g, gl = piezas.grupo("🔍 Análisis")
        f = QFormLayout()
        self.metodo = QComboBox()
        self.metodo.addItem("Tabla de la unidad si se puede (más rápido)", "auto")
        self.metodo.addItem("Siempre carpeta a carpeta", "folders")
        self.metodo.setCurrentIndex(max(0, self.metodo.findData(cfg.get("method"))))
        self.metodo.activated.connect(lambda _i: cfg.set("method", self.metodo.currentData()))
        piezas.ajustar_combo(self.metodo)
        f.addRow("Método", self.metodo)
        f.addRow("Carpetas a la vez", self._spin("threads", 1, 64, ""))
        f.addRow("Apuntar archivos desde", self._spin("big_min_mb", 1, 10240, " MB"))
        c = QCheckBox("Guardar cada análisis para compararlo después")
        c.setChecked(bool(cfg.get("save_history")))
        c.toggled.connect(lambda on: cfg.set("save_history", bool(on)))
        f.addRow("", c)
        f.addRow("Análisis guardados por carpeta", self._spin("history_keep", 1, 500, ""))
        gl.addLayout(f)
        v.addWidget(g)
        g, gl = piezas.grupo("🗑️ Borrar")
        f = QFormLayout()
        self.borrar = QComboBox()
        self.borrar.addItem("A la Papelera", "trash")
        self.borrar.addItem("Definitivo (con confirmación)", "delete")
        self.borrar.setCurrentIndex(max(0, self.borrar.findData(cfg.get("delete_mode"))))
        self.borrar.activated.connect(lambda _i: cfg.set("delete_mode", self.borrar.currentData()))
        piezas.ajustar_combo(self.borrar)
        f.addRow("Modo de serie", self.borrar)
        gl.addLayout(f)
        gl.addWidget(piezas.nota("En Carpetas, Archivos grandes y Repetidos se elige en cada borrado; siempre se pide "
                                 "confirmación y queda en el historial de reparaciones."))
        v.addWidget(g)
        g, gl = piezas.grupo("🗄️ Datos")
        gl.addWidget(piezas.nota("Ajustes en espacio_ajustes.json e historial de análisis en HISTORIAL_ESPACIO, junto a "
                                 "multisys.db. Son independientes de los de MASize."))
        v.addWidget(g)
        v.addStretch(1)
        sc.setWidget(cuerpo)
        self.lay.addWidget(sc, 1)

    def _spin(self, clave, lo, hi, suf):
        s = QSpinBox()
        s.setRange(lo, hi)
        s.setSuffix(suf)
        s.setValue(int(self.ctl.cfg.get(clave)))
        s.setMaximumWidth(160)
        s.valueChanged.connect(lambda x: self.ctl.cfg.set(clave, int(x)))
        return s


# ── Sección ────────────────────────────────────────────────────────────────────
class EspacioDiscoMixin:
    def crear_tab_espacio_disco(self):
        tab = piezas.PaginaPerezosa(self._espacio_montar)
        self._espacio_lay = QVBoxLayout(tab)
        self._espacio_lay.setContentsMargins(10, 10, 10, 10)
        self._espacio_ctl = None
        self.registrar_export(SECCION, self._espacio_export)
        return tab

    def _espacio_montar(self):
        tema.poner_oscuro(getattr(self, "current_theme", "light") == "dark")
        try:
            ctl = Controlador(self, Config())
        except Exception as e:
            lb = QLabel(f"❌ No se pudieron abrir los ajustes del espacio en disco:\n\n{e}")
            lb.setWordWrap(True)
            self._espacio_lay.addWidget(lb)
            return
        self._espacio_ctl = ctl
        e = {}
        e["limpieza"] = LimpiezaTab(self, ctl)
        e["unidades"] = UnidadesTab(self, ctl)
        e["carpetas"] = CarpetasTab(self, ctl, e["limpieza"])
        e["mapa"] = MapaTab(self, ctl, e["carpetas"])
        e["grandes"] = GrandesTab(self, ctl, e["limpieza"])
        e["tipos"] = TiposTab(self, ctl, e["grandes"])
        e["repetidos"] = RepetidosTab(self, ctl)
        e["aplicaciones"] = AplicacionesTab(self, ctl)
        e["historial"] = HistorialTab(self, ctl)
        e["opciones"] = OpcionesTab(self, ctl)
        titulos = [("unidades", "💽 Unidades"), ("carpetas", "📁 Carpetas"), ("mapa", "🗺️ Mapa"), ("tipos", "🗂️ Tipos"),
                   ("grandes", "📦 Archivos grandes"), ("repetidos", "👯 Repetidos"), ("aplicaciones", "🧩 Aplicaciones"),
                   ("limpieza", "🧹 Limpieza"), ("historial", "🕓 Historial"), ("opciones", "⚙️ Opciones")]
        self.esp_tabs = piezas.pestanas()
        for k, t in titulos:
            self.esp_tabs.addTab(e[k], t)
        self.esp = e
        self.esp_tabs.currentChanged.connect(self._espacio_pestana)
        self._espacio_lay.addWidget(self.esp_tabs, 1)
        ctl.ir_a.connect(lambda k: self.esp_tabs.setCurrentWidget(self.esp[k]) if k in self.esp else None)
        self._actualizar_barra_exportacion()

    def _espacio_pestana(self, _i):
        tema.poner_oscuro(getattr(self, "current_theme", "light") == "dark")
        self._actualizar_barra_exportacion()

    def _espacio_export(self):
        tabs = getattr(self, "esp_tabs", None)
        w = tabs.currentWidget() if tabs is not None else None
        if w is None or not hasattr(w, "tablas_export"):
            return []
        return [s for s in w.tablas_export() if s and s[2]]

    def _espacio_cerrar(self):
        ctl = getattr(self, "_espacio_ctl", None)
        if ctl is not None:
            ctl.stop()
            for k in ("repetidos", "aplicaciones"):
                w = getattr(self, "esp", {}).get(k)
                if w is not None:
                    w.parar()
            cleanup.kill_running()
