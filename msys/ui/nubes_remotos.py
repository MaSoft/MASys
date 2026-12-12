# -*- coding: utf-8 -*-
"""Mixin de ShareInspector: sección ☁️ Nubes y remotos (categoría Disco y Archivos), 6.1.0.

Operativa de MArchivos escritorio integrada en MASys: motor = copia propia en msys/domain/nubes (rclone propio con su
rclone.conf CIFRADO y la clave protegida con DPAPI; no se propagan cambios; la app MArchivos no se toca); el modelo de la
tabla de Comparar y las tareas en segundo plano pasados a PyQt5 en msys/ui/nubes; las pantallas, con las piezas de MASys.

Pestañas: Explorar (dos paneles: copiar o mover de uno al otro, también arrastrando) · Conexiones (nubes con inicio de
sesión y remotos con usuario y contraseña; editor y «Buscar en la red» en el panel lateral) · Transferencias (cola con
pausar, reanudar, reintentar, descartar y cancelar; historial con informe) · Comparar (dos carpetas; copiar lo marcado y
borrar de A o de B lo que se ve) · Unidades (una nube o un remoto como letra de unidad, con WinFsp) · Opciones."""

import json
import os
import shutil
import threading
import time
import uuid
from typing import List, Optional

from PyQt5.QtCore import QMimeData, QObject, Qt, QTimer, QUrl, pyqtSignal
from PyQt5.QtGui import QColor, QDesktopServices, QDrag, QGuiApplication, QKeySequence, QPixmap
from PyQt5.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QFormLayout, QFrame, QHBoxLayout,
                             QInputDialog, QLabel, QLineEdit, QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
                             QScrollArea, QShortcut, QSpinBox, QSplitter, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from msys.core.utils import dialogo_guardar_archivo, get_informes_folder
from msys.domain.nubes import comparar as K
from msys.domain.nubes import conexiones as C
from msys.domain.nubes import fmt, historial, red_local, rutas
from msys.domain.nubes import unidades as U
from msys.domain.nubes.ajustes import Ajustes
from msys.domain.nubes.rclone_base import ErrorRclone
from msys.domain.nubes.sitios import Sitio, bajar, cambiar_nombre, crear_carpeta, eliminar, enlace, listar, medir, \
    nombre_unidad, unidades as unidades_equipo
from msys.domain.nubes.transferencias import CANCELADA, ERRORES, ESPERA, HECHA, MARCHA, PAUSA, TEXTO, Cola, Origen
from msys.models.tabla_simple import TablaSimple
from msys.ui import piezas
from msys.ui.nubes import tareas
from msys.ui.nubes.modelo_comparar import VistaComparar

SECCION = "☁️ Nubes y remotos"
TIPO_ARRASTRE = "application/x-masys-nubes"
ROL = Qt.UserRole + 1
COLOR_ESTADO = {HECHA: "#16a34a", ERRORES: "#dc2626", PAUSA: "#ca8a04", CANCELADA: "#8a94a6"}


def emoji_de(sitio: Optional[Sitio]) -> str:
    if sitio is None:
        return "📁"
    if sitio.local:
        return "💻"
    c = C.buscar(sitio.conexion)
    return "🖧" if c is not None and c.clase == C.REMOTO else "☁️"


def _sin_ayuda(dlg):
    dlg.setWindowFlags(dlg.windowFlags() & ~Qt.WindowContextHelpButtonHint)


def pedir_texto(padre, titulo: str, etiqueta: str, inicial: str = "") -> Optional[str]:
    dlg = QInputDialog(padre)
    _sin_ayuda(dlg)
    dlg.setWindowTitle(titulo)
    dlg.setLabelText(etiqueta)
    dlg.setTextValue(inicial)
    if dlg.exec_() != QDialog.Accepted:
        return None
    return dlg.textValue().strip() or None


# ── Control ────────────────────────────────────────────────────────────────────
class Control(QObject):
    tarea_cambiada = pyqtSignal(object)
    conexiones_cambiadas = pyqtSignal()
    ir_a = pyqtSignal(str)

    def __init__(self, host, ajustes: Ajustes):
        super().__init__()
        self.host = host
        self.ajustes = ajustes
        self.cola = Cola(al_cambiar=self._aviso_tarea, a_la_vez=int(ajustes.get("a_la_vez") or 2))
        self.unidades = U.Unidades()
        self.explorar = None

    def _aviso_tarea(self, t):
        try:
            self.tarea_cambiada.emit(t)
        except RuntimeError:
            pass

    def aviso(self, texto: str):
        self.host.set_status(f"☁️ {texto}")

    def parar(self):
        self.cola.cerrar()
        try:
            self.unidades.quitar_todas()
        except Exception:
            pass
        shutil.rmtree(rutas.vista_previa(), ignore_errors=True)


class _Tab(QWidget):
    def __init__(self, host, ctl: Control):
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

    def historial(self, accion: str, objetivo: str, exito: bool, detalle: str = ""):
        self.host._registrar_historial(SECCION, accion, objetivo, exito, detalle)

    def tablas_export(self):
        return []


# ── Elegir sitio y carpeta ─────────────────────────────────────────────────────
class ElegirSitio(QDialog):
    """Árbol Nubes / Remotos / Este equipo / Favoritos con buscador."""

    def __init__(self, padre, titulo: str, ajustes, actual: Optional[Sitio], solo_conexiones: bool):
        super().__init__(padre)
        _sin_ayuda(self)
        self.setWindowTitle(titulo)
        self.resize(460, 560)
        self.elegido = None
        lay = QVBoxLayout(self)
        self.buscar = QLineEdit()
        self.buscar.setPlaceholderText("🔍 Buscar sitio")
        self.buscar.setClearButtonEnabled(True)
        self.buscar.textChanged.connect(self._filtrar)
        lay.addWidget(self.buscar)
        self.arbol = QTreeWidget()
        self.arbol.setHeaderLabels(["Sitio"])
        self.arbol.itemDoubleClicked.connect(lambda it, _c: self._aceptar(it))
        self.arbol.currentItemChanged.connect(lambda it, _p: self.ok.setEnabled(bool(it and it.data(0, Qt.UserRole))))
        lay.addWidget(self.arbol, 1)
        self.ok = piezas.boton("✔️ Elegir", "primary", lambda: self._aceptar(self.arbol.currentItem()))
        self.ok.setEnabled(False)
        lay.addLayout(piezas.fila(None, piezas.boton("Cancelar", "ghost", self.reject), self.ok, estirar=False))
        try:
            todas = C.listar()
        except ErrorRclone as e:
            todas = []
            QMessageBox.warning(self, "Conexiones", e.texto)
        favoritos = [Sitio.de_clave(k) for k in ajustes.get("favoritos") or []]
        marcado = None
        for clave, texto, emoji in (("nube", "Nubes", "☁️"), ("remoto", "Remotos", "🖧"), ("equipo", "Este equipo", "💻"),
                                    ("favoritos", "Favoritos", "⭐")):
            if solo_conexiones and clave == "equipo":
                continue
            if clave in ("nube", "remoto"):
                filas = [(c.nombre, c.tipo_nombre, Sitio(c.nombre, "")) for c in todas if c.clase == clave]
            elif clave == "equipo":
                filas = [(nombre_unidad(u), "Unidad", Sitio(None, u)) for u in unidades_equipo()]
            else:
                filas = [(f.texto(), "Favorito", f) for f in favoritos if not (solo_conexiones and f.local)]
            g = QTreeWidgetItem(self.arbol, [f"{emoji} {texto}  ({len(filas)})"])
            g.setFlags(Qt.ItemIsEnabled)
            letra = g.font(0)
            letra.setBold(True)
            g.setFont(0, letra)
            for nombre, tipo, sitio in filas:
                it = QTreeWidgetItem(g, [f"{emoji} {nombre}"])
                it.setToolTip(0, f"{nombre} · {tipo}")
                it.setData(0, Qt.UserRole, sitio.clave())
                if actual is not None and sitio == actual:
                    marcado = it
            if not filas:
                v = QTreeWidgetItem(g, ["Sin favoritos" if clave == "favoritos" else "Ninguna todavía"])
                v.setFlags(Qt.NoItemFlags)
            g.setExpanded(True)
        if marcado is not None:
            self.arbol.setCurrentItem(marcado)

    def _filtrar(self, texto: str):
        q = texto.strip().lower()
        for i in range(self.arbol.topLevelItemCount()):
            g = self.arbol.topLevelItem(i)
            alguno = False
            for j in range(g.childCount()):
                it = g.child(j)
                ver = not q or q in it.toolTip(0).lower()
                it.setHidden(not ver)
                alguno |= ver
            g.setHidden(bool(q) and not alguno)

    def _aceptar(self, it):
        clave = it.data(0, Qt.UserRole) if it else None
        if clave is not None:
            self.elegido = Sitio.de_clave(clave)
            self.accept()

    @staticmethod
    def pedir(padre, titulo, ajustes, actual=None, solo_conexiones=False) -> Optional[Sitio]:
        d = ElegirSitio(padre, titulo, ajustes, actual, solo_conexiones)
        try:
            return d.elegido if d.exec_() == QDialog.Accepted else None
        finally:
            d.deleteLater()


class ElegirCarpeta(QDialog):
    """El sitio arriba, la ruta y las carpetas; doble clic entra, ⬆️ sube. «Elegir esta carpeta» = la marcada o la que se ve."""

    def __init__(self, padre, titulo: str, ajustes, inicio: Optional[Sitio], solo_conexiones: bool):
        super().__init__(padre)
        _sin_ayuda(self)
        self.setWindowTitle(titulo)
        self.resize(560, 600)
        self.sitio, self.elegido, self._n = None, None, 0
        lay = QVBoxLayout(self)
        self.selector = SelectorSitio("Sitio", ajustes, solo_conexiones=solo_conexiones)
        self.selector.cambiado.connect(self.ir)
        lay.addWidget(self.selector)
        self.subir_b = piezas.boton("⬆️", "ghost", self._subir, "Subir un nivel")
        self.ruta = QLabel("")
        self.ruta.setObjectName("mutedInfoLabel")
        self.nueva_b = piezas.boton("➕ Nueva carpeta", "ghost", self._nueva)
        lay.addLayout(piezas.fila(self.subir_b, self.ruta, None, self.nueva_b, estirar=False))
        self.lista = QTreeWidget()
        self.lista.setHeaderHidden(True)
        self.lista.setRootIsDecorated(False)
        self.lista.itemDoubleClicked.connect(lambda it, _c: self.ir(Sitio.de_clave(it.data(0, Qt.UserRole))))
        lay.addWidget(self.lista, 1)
        self.estado = QLabel("")
        self.estado.setObjectName("mutedInfoLabel")
        lay.addWidget(self.estado)
        self.ok = piezas.boton("✔️ Elegir esta carpeta", "primary", self._elegir)
        lay.addLayout(piezas.fila(None, piezas.boton("Cancelar", "ghost", self.reject), self.ok, estirar=False))
        if inicio is not None:
            self.ir(inicio)
        else:
            for b in (self.ok, self.subir_b, self.nueva_b):
                b.setEnabled(False)
            self.estado.setText("Elige el sitio arriba")

    def ir(self, sitio: Optional[Sitio]):
        if sitio is None:
            return
        self.sitio = sitio
        self.selector.poner(Sitio(sitio.conexion, "") if not sitio.local else Sitio(None, sitio.ruta[:3]))
        self.ruta.setText(sitio.texto())
        self.subir_b.setEnabled(sitio.padre() is not None)
        valida = bool(sitio.ruta) or not sitio.local
        self.ok.setEnabled(valida)
        self.nueva_b.setEnabled(valida)
        self.lista.clear()
        self.estado.setText("⏳ Cargando…")
        self._n += 1
        n = self._n
        tareas.lanzar(lambda: listar(sitio), lambda els: self._mostrar(n, els),
                      lambda texto: n == self._n and self.estado.setText(texto), dueno=self)

    def _mostrar(self, n, elementos):
        if n != self._n:
            return
        carpetas = sorted((e for e in elementos if e.carpeta), key=lambda e: e.nombre.lower())
        for e in carpetas:
            it = QTreeWidgetItem(self.lista, [f"📁 {e.nombre}"])
            it.setData(0, Qt.UserRole, e.sitio.clave())
        self.estado.setText(f"{len(carpetas)} carpetas" if carpetas else "Sin carpetas dentro")

    def _subir(self):
        p = self.sitio.padre() if self.sitio else None
        if p is not None:
            self.ir(p)

    def _nueva(self):
        nombre = pedir_texto(self, "Nueva carpeta", "Nombre")
        if not nombre or self.sitio is None:
            return
        actual = self.sitio
        tareas.lanzar(lambda: crear_carpeta(actual, nombre), lambda _r: self.ir(actual),
                      lambda texto: QMessageBox.warning(self, "Nueva carpeta", texto), dueno=self)

    def _elegir(self):
        it = self.lista.currentItem()
        self.elegido = Sitio.de_clave(it.data(0, Qt.UserRole)) if it is not None and it.isSelected() else self.sitio
        self.accept()

    @staticmethod
    def pedir(padre, titulo, ajustes, inicio=None, solo_conexiones=False) -> Optional[Sitio]:
        d = ElegirCarpeta(padre, titulo, ajustes, inicio, solo_conexiones)
        try:
            return d.elegido if d.exec_() == QDialog.Accepted else None
        finally:
            d.deleteLater()


class SelectorSitio(QPushButton):
    """«Etiqueta: valor ▾». carpetas=True abre ElegirCarpeta (Comparar y Unidades); si no, ElegirSitio."""
    cambiado = pyqtSignal(object)

    def __init__(self, etiqueta: str, ajustes, carpetas: bool = False, solo_conexiones: bool = False):
        super().__init__()
        self.etiqueta, self.ajustes = etiqueta, ajustes
        self.carpetas, self.solo_conexiones = carpetas, solo_conexiones
        self.sitio: Optional[Sitio] = None
        self.setObjectName("ghost")
        self.setMinimumWidth(220)
        self.clicked.connect(lambda _=False: self.elegir())
        self._texto()

    def poner(self, sitio: Optional[Sitio], avisar: bool = False):
        self.sitio = sitio
        self._texto()
        self.setToolTip(sitio.texto() if sitio else "")
        if avisar:
            self.cambiado.emit(sitio)

    def _texto(self):
        valor = f"{emoji_de(self.sitio)} {self.sitio.texto()}" if self.sitio else "Elegir…"
        ancho = max(60, self.width() - 60)
        txt = self.fontMetrics().elidedText(valor, Qt.ElideMiddle, ancho)
        self.setText(f"{self.etiqueta}: {txt}  ▾")

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._texto()

    def elegir(self):
        if self.carpetas:
            s = ElegirCarpeta.pedir(self.window(), self.etiqueta, self.ajustes, self.sitio, self.solo_conexiones)
        else:
            s = ElegirSitio.pedir(self.window(), self.etiqueta, self.ajustes, self.sitio, self.solo_conexiones)
        if s is not None:
            self.poner(s, avisar=True)


# ── Vista previa ───────────────────────────────────────────────────────────────
IMAGENES = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".ico", ".tif", ".tiff"}
TEXTOS = {".txt", ".log", ".md", ".csv", ".json", ".xml", ".ini", ".cfg", ".conf", ".py", ".ps1", ".bat", ".cmd", ".kt",
          ".java", ".js", ".ts", ".css", ".html", ".htm", ".sql", ".yaml", ".yml", ".toml", ".srt"}
GRANDE = 50 * 1024 * 1024
TEXTO_MAX = 1024 * 1024


def vista_previa(tab: _Tab, elemento):
    ext = os.path.splitext(elemento.nombre)[1].lower()
    dentro = ext in IMAGENES or ext in TEXTOS
    if elemento.sitio.local:
        _abrir_vista(tab, elemento, elemento.sitio.ruta, dentro)
        return
    if elemento.tamano > GRANDE and not tab.confirmar("Archivo grande", f"«{elemento.nombre}» ocupa "
                                                     f"{fmt.size(elemento.tamano)}: hay que bajarlo entero para verlo."):
        return
    destino = os.path.join(rutas.vista_previa(), uuid.uuid4().hex[:10])
    tab.ctl.aviso(f"Bajando «{elemento.nombre}»…")
    tareas.lanzar(lambda: bajar(elemento.sitio, destino), lambda ruta: _abrir_vista(tab, elemento, ruta, dentro),
                  lambda texto: tab.avisar(texto, QMessageBox.Warning), dueno=tab)


def _abrir_vista(tab, elemento, ruta, dentro):
    if not dentro:
        try:
            os.startfile(ruta)
        except OSError as e:
            tab.avisar(f"No se pudo abrir:\n\n{e}", QMessageBox.Warning)
        return
    d = QDialog(tab)
    _sin_ayuda(d)
    d.setWindowFlag(Qt.WindowMaximizeButtonHint, True)
    d.setWindowTitle(elemento.nombre)
    d.resize(900, 680)
    v = QVBoxLayout(d)
    datos = fmt.size(elemento.tamano) if elemento.tamano >= 0 else ""
    if elemento.fecha:
        datos += f" · {fmt.date(elemento.fecha)} {fmt.hour(elemento.fecha)}"
    v.addWidget(QLabel(f"<b>{elemento.nombre}</b>  {datos}"))
    if os.path.splitext(elemento.nombre)[1].lower() in IMAGENES:
        zona = QScrollArea()
        zona.setWidgetResizable(True)
        img = QLabel()
        img.setAlignment(Qt.AlignCenter)
        pm = QPixmap(ruta)
        if pm.isNull():
            img.setText("No se puede mostrar esta imagen")
        else:
            img.setPixmap(pm if pm.width() <= 860 and pm.height() <= 560 else
                          pm.scaled(860, 560, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        zona.setWidget(img)
        v.addWidget(zona, 1)
    else:
        ed = QPlainTextEdit()
        ed.setReadOnly(True)
        with open(ruta, "rb") as f:
            texto = f.read(TEXTO_MAX).decode("utf-8", "replace")
        if os.path.getsize(ruta) > TEXTO_MAX:
            texto += "\n\n… (solo se muestra el primer mega)"
        ed.setPlainText(texto)
        v.addWidget(ed, 1)
    v.addLayout(piezas.fila(None, piezas.boton("📂 Abrir con su programa", "ghost", lambda: os.startfile(ruta)),
                            piezas.boton("Cerrar", "primary", d.accept), estirar=False))
    d.exec_()
    d.deleteLater()


# ── 📂 Explorar ────────────────────────────────────────────────────────────────
class TablaArchivos(QTreeWidget):
    """Tabla de un panel con arrastrar y soltar entre paneles."""

    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.setHeaderLabels(["Nombre", "Tamaño", "Fecha", "Hora"])
        self.setRootIsDecorated(False)
        self.setAlternatingRowColors(True)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.setSortingEnabled(True)
        self.sortByColumn(0, Qt.AscendingOrder)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(False)
        self.setColumnWidth(0, 300)
        self.setColumnWidth(1, 90)
        self.setColumnWidth(2, 90)

    def startDrag(self, _acciones):
        origenes = self.panel.origenes_elegidos()
        if not origenes:
            return
        md = QMimeData()
        md.setData(TIPO_ARRASTRE, json.dumps({"panel": id(self.panel), "origenes": [[o.sitio.clave(), o.carpeta, o.tamano]
                                                                                    for o in origenes]}).encode("utf-8"))
        d = QDrag(self)
        d.setMimeData(md)
        d.exec_(Qt.CopyAction | Qt.MoveAction)

    def _vale(self, e) -> bool:
        md = e.mimeData()
        return md.hasFormat(TIPO_ARRASTRE) and self.panel.sitio is not None and \
            json.loads(bytes(md.data(TIPO_ARRASTRE)).decode("utf-8"))["panel"] != id(self.panel)

    def dragEnterEvent(self, e):
        e.acceptProposedAction() if self._vale(e) else e.ignore()

    def dragMoveEvent(self, e):
        e.acceptProposedAction() if self._vale(e) else e.ignore()

    def dropEvent(self, e):
        if not self._vale(e):
            e.ignore()
            return
        datos = json.loads(bytes(e.mimeData().data(TIPO_ARRASTRE)).decode("utf-8"))
        origenes = [Origen(Sitio.de_clave(k), c, t) for k, c, t in datos["origenes"]]
        e.acceptProposedAction()
        self.panel.soltado.emit(origenes, bool(e.keyboardModifiers() & Qt.ShiftModifier))


class _Fila(QTreeWidgetItem):
    """Orden propio: carpetas primero y por el valor guardado (tamaño o fecha), no por el texto."""

    def __lt__(self, otra):
        col = self.treeWidget().sortColumn() if self.treeWidget() else 0
        a, b = self.data(col, Qt.UserRole), otra.data(col, Qt.UserRole)
        try:
            return a < b
        except TypeError:
            return str(a) < str(b)


class Panel(QFrame):
    activado = pyqtSignal(object)
    soltado = pyqtSignal(list, bool)
    seleccion = pyqtSignal()

    def __init__(self, tab, lado: str):
        super().__init__()
        self.tab, self.ctl, self.lado = tab, tab.ctl, lado
        self.setFrameShape(QFrame.StyledPanel)
        self.sitio: Optional[Sitio] = None
        self.elementos, self.atras, self._carga = [], [], 0
        v = QVBoxLayout(self)
        v.setContentsMargins(6, 6, 6, 6)
        self.selector = SelectorSitio("Panel izquierdo" if lado == "izquierdo" else "Panel derecho", self.ctl.ajustes)
        self.selector.cambiado.connect(self.ir)
        v.addWidget(self.selector)
        self.b_atras = piezas.boton("◀", "ghost", self.volver, "Atrás (Alt+Izquierda)")
        self.b_subir = piezas.boton("⬆️", "ghost", self.subir, "Subir un nivel (Retroceso)")
        self.ruta = QLabel("")
        self.ruta.setObjectName("mutedInfoLabel")
        self.ruta.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.b_tamano = piezas.boton("📊", "ghost", self._medir_elegida, "Tamaño de la carpeta (elige una carpeta)")
        self.b_fav = piezas.boton("☆", "ghost", self.favorito, "Añadir a Favoritos")
        v.addLayout(piezas.fila(self.b_atras, self.b_subir, self.ruta, None, self.b_tamano, self.b_fav,
                                piezas.boton("🔄", "ghost", self.recargar, "Actualizar (F5)"), estirar=False))
        self.filtro = QLineEdit()
        self.filtro.setPlaceholderText("🔍 Filtrar por nombre")
        self.filtro.setClearButtonEnabled(True)
        self.filtro.textChanged.connect(self._filtrar)
        v.addWidget(self.filtro)
        self.tabla = TablaArchivos(self)
        self.tabla.itemDoubleClicked.connect(self._abrir)
        self.tabla.customContextMenuRequested.connect(self._menu)
        self.tabla.itemSelectionChanged.connect(self._eleccion)
        v.addWidget(self.tabla, 1)
        self.estado = QLabel("Elige un sitio arriba: una nube, un remoto o una unidad")
        self.estado.setObjectName("mutedInfoLabel")
        v.addWidget(self.estado)
        for w in (self.tabla.viewport(), self.filtro):
            w.installEventFilter(self)

    def eventFilter(self, obj, ev):
        if ev.type() in (ev.FocusIn, ev.MouseButtonPress):
            self.activado.emit(self)
        return False

    def marcar_activo(self, si: bool):
        self.setStyleSheet("Panel { border: 2px solid #3498db; border-radius: 6px; }" if si else "")

    def ir(self, sitio: Optional[Sitio], recordar: bool = True):
        if sitio is None:
            return
        if recordar and self.sitio is not None and self.sitio != sitio:
            self.atras = (self.atras + [self.sitio])[-50:]
        self.sitio = sitio
        self.selector.poner(Sitio(sitio.conexion, "") if not sitio.local else Sitio(None, sitio.ruta[:3]))
        self.ruta.setText(sitio.texto())
        self.b_atras.setEnabled(bool(self.atras))
        self.b_subir.setEnabled(sitio.padre() is not None)
        self._icono_favorito()
        self.filtro.clear()
        self.ctl.ajustes.set(f"panel_{self.lado}", sitio.clave())
        self.recargar()

    def recargar(self):
        if self.sitio is None:
            return
        sitio = self.sitio
        self._carga += 1
        n = self._carga
        self.estado.setText("⏳ Cargando…")
        self.elementos = []
        self.tabla.clear()
        tareas.lanzar(lambda: listar(sitio), lambda els: self._llenar(n, els), lambda texto: self._fallo(n, texto), dueno=self)

    def _fallo(self, n, texto):
        if n == self._carga:
            self.tabla.clear()
            self.estado.setText(f"✕ No se pudo abrir: {texto}")

    def _llenar(self, n, elementos):
        if n != self._carga:
            return
        self.elementos = elementos
        self.tabla.setSortingEnabled(False)
        self.tabla.clear()
        for e in elementos:
            it = _Fila(self.tabla, [("📁 " if e.carpeta else "📄 ") + e.nombre,
                                    "" if e.carpeta or e.tamano < 0 else fmt.size(e.tamano),
                                    fmt.date(e.fecha) if e.fecha else "", fmt.hour(e.fecha) if e.fecha else ""])
            for c, valor in enumerate(((0 if e.carpeta else 1, e.nombre.lower()), (0 if e.carpeta else 1, e.tamano),
                                       e.fecha or 0, e.fecha or 0)):
                it.setData(c, Qt.UserRole, valor)
            it.setData(1, ROL, e)
            it.setFlags(it.flags() | Qt.ItemIsDragEnabled)
            for c in (1, 2, 3):
                it.setTextAlignment(c, Qt.AlignRight | Qt.AlignVCenter)
        self.tabla.setSortingEnabled(True)
        self._filtrar()
        self._eleccion()
        if not elementos:
            self.estado.setText("Carpeta vacía: suelta aquí lo del otro panel para copiarlo")

    def _filtrar(self):
        q = self.filtro.text().strip().lower()
        for i in range(self.tabla.topLevelItemCount()):
            it = self.tabla.topLevelItem(i)
            it.setHidden(bool(q) and q not in it.text(0).lower())

    def volver(self):
        if self.atras:
            self.ir(self.atras.pop(), recordar=False)
            self.b_atras.setEnabled(bool(self.atras))

    def subir(self):
        p = self.sitio.padre() if self.sitio else None
        if p is not None:
            self.ir(p)

    def _abrir(self, it, _c=0):
        e = it.data(1, ROL)
        if e is None:
            return
        if e.carpeta:
            self.ir(e.sitio)
        else:
            vista_previa(self.tab, e)

    def elegidos(self) -> list:
        return [it.data(1, ROL) for it in self.tabla.selectedItems() if not it.isHidden() and it.data(1, ROL) is not None]

    def origenes_elegidos(self) -> list:
        return [Origen(e.sitio, e.carpeta, -1 if e.carpeta else e.tamano) for e in self.elegidos()]

    def _eleccion(self):
        el = self.elegidos()
        if el:
            peso = sum(e.tamano for e in el if not e.carpeta and e.tamano > 0)
            self.estado.setText(f"{len(el)} elegidos" + (f" · {fmt.size(peso)}" if peso else ""))
        elif self.sitio is not None and self.elementos:
            self.estado.setText(f"{len(self.elementos)} elementos")
        carpeta = len(el) == 1 and el[0].carpeta
        self.b_tamano.setEnabled(carpeta)
        self.seleccion.emit()

    def _medir_elegida(self):
        el = self.elegidos()
        if len(el) == 1 and el[0].carpeta:
            self.tab.tamano(el[0])

    def _icono_favorito(self):
        es = self.sitio is not None and self.sitio.clave() in (self.ctl.ajustes.get("favoritos") or [])
        self.b_fav.setText("⭐" if es else "☆")
        self.b_fav.setToolTip("Quitar de Favoritos" if es else "Añadir a Favoritos")

    def favorito(self):
        if self.sitio is None:
            return
        favs = list(self.ctl.ajustes.get("favoritos") or [])
        k = self.sitio.clave()
        if k in favs:
            favs.remove(k)
            self.ctl.aviso("Quitado de Favoritos")
        else:
            favs.append(k)
            self.ctl.aviso("Añadido a Favoritos")
        self.ctl.ajustes.set("favoritos", favs)
        self._icono_favorito()

    def _menu(self, pos):
        self.activado.emit(self)
        t = self.tab
        elegidos = list(self.elegidos())
        m = QMenu(self)
        if len(elegidos) == 1:
            e = elegidos[0]
            if e.carpeta:
                m.addAction("📂 Abrir", lambda: self.ir(e.sitio))
            else:
                m.addAction("👁️ Vista previa", lambda: vista_previa(t, e))
            m.addSeparator()
        if elegidos:
            otro = t.otro(self)
            if otro.sitio is not None:
                nombre = otro.sitio.nombre() or otro.sitio.texto()
                m.addAction(f"{'➡️' if self.lado == 'izquierdo' else '⬅️'} Copiar a «{nombre}»",
                            lambda: t.enviar("copiar", self, elegidos))
                m.addAction(f"🔀 Mover a «{nombre}»", lambda: t.enviar("mover", self, elegidos))
            m.addAction("📋 Copiar a…", lambda: t.enviar_a("copiar", elegidos))
            m.addAction("🔀 Mover a…", lambda: t.enviar_a("mover", elegidos))
            m.addSeparator()
        if len(elegidos) == 1:
            e = elegidos[0]
            m.addAction("✏️ Cambiar nombre (F2)", lambda: t.renombrar(self, e))
            if not e.sitio.local:
                m.addAction("🔗 Enlace para compartir", lambda: t.compartir(e))
            if e.carpeta:
                m.addAction("📊 Tamaño de la carpeta", lambda: t.tamano(e))
        if self.sitio is not None:
            m.addAction("➕ Nueva carpeta", lambda: t.nueva_carpeta(self))
            rutas_txt = "\n".join(e.sitio.rclone() if not e.sitio.local else e.sitio.ruta for e in elegidos) \
                if elegidos else (self.sitio.ruta if self.sitio.local else self.sitio.rclone())
            m.addAction("📋 Copiar ruta", lambda: QGuiApplication.clipboard().setText(rutas_txt))
        if elegidos:
            m.addSeparator()
            m.addAction("✕ Eliminar (Supr)", lambda: t.eliminar(self, elegidos))
        m.exec_(self.tabla.viewport().mapToGlobal(pos))


class ExplorarTab(_Tab):
    def __init__(self, host, ctl):
        super().__init__(host, ctl)
        self.b_copiar = piezas.boton("➡️ Copiar al otro panel", "primary", lambda: self.enviar("copiar", self.activo))
        self.b_mover = piezas.boton("🔀 Mover al otro panel", "ghost", lambda: self.enviar("mover", self.activo),
                                    "Copia, comprueba que ha llegado igual y quita el original")
        self.b_nueva = piezas.boton("➕ Nueva carpeta", "ghost", lambda: self.nueva_carpeta(self.activo))
        self.b_ren = piezas.boton("✏️ Cambiar nombre", "ghost", self._renombrar_elegido, "F2")
        self.b_enlace = piezas.boton("🔗 Enlace", "ghost", self._compartir_elegido, "Enlace para compartir")
        self.b_vista = piezas.boton("👁️ Vista previa", "ghost", self._vista_elegido)
        self.b_borrar = piezas.boton("✕ Eliminar", "danger", lambda: self.eliminar(self.activo, self.activo.elegidos()), "Supr")
        self.lay.addLayout(piezas.fila(self.b_copiar, self.b_mover, self.b_nueva, self.b_ren, self.b_enlace, self.b_vista,
                                       piezas.boton("⇄ Intercambiar", "ghost", self.intercambiar, "Intercambiar los paneles"),
                                       None, self.b_borrar, estirar=False))
        partir = QSplitter(Qt.Horizontal)
        partir.setChildrenCollapsible(False)
        self.izq = Panel(self, "izquierdo")
        self.der = Panel(self, "derecho")
        partir.addWidget(self.izq)
        partir.addWidget(self.der)
        self.lay.addWidget(partir, 1)
        self.lay.addWidget(piezas.nota("Arrastra de un panel al otro para copiar (Mayús al soltar = mover). Todo va a "
                                       "Transferencias: se comprueba que llega igual y, al mover, solo se quita lo comprobado."))
        self.activo = self.izq
        for p in (self.izq, self.der):
            p.activado.connect(self._activar)
            p.soltado.connect(lambda origenes, mover, p=p: self._encolar("mover" if mover else "copiar", origenes, p.sitio))
            p.seleccion.connect(self._botones)
        self._activar(self.izq)
        for tecla, f in (("F5", lambda: self.activo.recargar()), ("Delete", lambda: self.eliminar(self.activo, self.activo.elegidos())),
                         ("F2", self._renombrar_elegido), ("Backspace", lambda: self.activo.subir()),
                         ("Alt+Left", lambda: self.activo.volver())):
            QShortcut(QKeySequence(tecla), self, f, context=Qt.WidgetWithChildrenShortcut)
        self._recuperar()

    def _recuperar(self):
        for p in (self.izq, self.der):
            k = self.ctl.ajustes.get(f"panel_{p.lado}")
            if k:
                s = Sitio.de_clave(k)
                try:
                    vale = os.path.isdir(s.ruta) if s.local else C.buscar(s.conexion) is not None
                except Exception:
                    vale = False
                if vale:
                    p.ir(s, recordar=False)
                    continue
            if p is self.izq:
                p.ir(Sitio(None, os.path.expanduser("~")), recordar=False)

    def _activar(self, p):
        self.activo = p
        self.izq.marcar_activo(p is self.izq)
        self.der.marcar_activo(p is self.der)
        self._botones()

    def otro(self, p):
        return self.der if p is self.izq else self.izq

    def _botones(self):
        el = self.activo.elegidos()
        destino = self.otro(self.activo).sitio
        self.b_copiar.setEnabled(bool(el) and destino is not None)
        self.b_mover.setEnabled(bool(el) and destino is not None)
        self.b_copiar.setText("➡️ Copiar al otro panel" if self.activo is self.izq else "⬅️ Copiar al otro panel")
        s = self.activo.sitio
        self.b_nueva.setEnabled(s is not None and (bool(s.ruta) or not s.local))
        self.b_ren.setEnabled(len(el) == 1)
        self.b_enlace.setEnabled(len(el) == 1 and not el[0].sitio.local)
        self.b_vista.setEnabled(len(el) == 1 and not el[0].carpeta)
        self.b_borrar.setEnabled(bool(el))

    def enviar(self, operacion: str, panel, elementos=None):
        destino = self.otro(panel).sitio
        origenes = [Origen(e.sitio, e.carpeta, -1 if e.carpeta else e.tamano) for e in elementos] \
            if elementos is not None else panel.origenes_elegidos()
        if origenes and destino is not None:
            self._encolar(operacion, origenes, destino)

    def enviar_a(self, operacion: str, elementos):
        destino = ElegirCarpeta.pedir(self.window(), "Copiar a…" if operacion == "copiar" else "Mover a…",
                                      self.ctl.ajustes, self.otro(self.activo).sitio)
        if destino is not None:
            self._encolar(operacion, [Origen(e.sitio, e.carpeta, -1 if e.carpeta else e.tamano) for e in elementos], destino)

    def _encolar(self, operacion, origenes, destino):
        if destino is None or not origenes:
            return
        if any((o.sitio.padre() or o.sitio) == destino for o in origenes):
            self.avisar("El origen y el destino son la misma carpeta.")
            return
        sep = "\\" if destino.local else "/"
        if any(o.carpeta and o.sitio.conexion == destino.conexion and (destino.ruta + sep).startswith(o.sitio.ruta + sep)
               for o in origenes):
            self.avisar("Una carpeta no se puede copiar dentro de sí misma.")
            return
        t = self.ctl.cola.anadir(operacion, origenes, destino, saltar=self.ctl.ajustes.get("si_existe") == "saltar")
        self.ctl.aviso(f"{t.titulo} → {destino.texto()}: en Transferencias")

    def nueva_carpeta(self, panel):
        s = panel.sitio
        if s is None or (s.local and not s.ruta):
            return
        nombre = pedir_texto(self, "Nueva carpeta", "Nombre")
        if nombre:
            tareas.lanzar(lambda: crear_carpeta(s, nombre), lambda _r: panel.recargar(),
                          lambda texto: self.avisar(texto, QMessageBox.Warning), dueno=self)

    def renombrar(self, panel, e):
        nuevo = pedir_texto(self, "Cambiar nombre", "Nombre nuevo", e.nombre)
        if nuevo and nuevo != e.nombre:
            tareas.lanzar(lambda: cambiar_nombre(e.sitio, nuevo), lambda _r: panel.recargar(),
                          lambda texto: self.avisar(texto, QMessageBox.Warning), dueno=self)

    def _renombrar_elegido(self):
        el = self.activo.elegidos()
        if len(el) == 1:
            self.renombrar(self.activo, el[0])

    def eliminar(self, panel, elegidos):
        if not elegidos:
            return
        que = f"«{elegidos[0].nombre}»" if len(elegidos) == 1 else f"{len(elegidos)} elementos"
        local = elegidos[0].sitio.local
        texto = (f"{que} irá a la Papelera de Windows." if local else
                 f"{que} se eliminará de «{elegidos[0].sitio.conexion}». Las nubes con papelera propia (Google Drive, "
                 "OneDrive…) lo guardan en ella; en un remoto no se puede deshacer.")
        if not self.confirmar("Eliminar", texto, peligro=not local):
            return

        def hacer():
            fallos = []
            for e in elegidos:
                try:
                    eliminar(e.sitio, e.carpeta)
                except Exception as ex:
                    fallos.append(f"{e.nombre}: {getattr(ex, 'texto', ex)}")
            return fallos

        def hecho(fallos):
            panel.recargar()
            objetivo = elegidos[0].sitio.texto() if len(elegidos) == 1 else f"{len(elegidos)} elementos"
            self.historial("Eliminar", objetivo, not fallos, "; ".join(fallos[:5]))
            if fallos:
                self.avisar("Algunos no se pudieron eliminar:\n" + "\n".join(fallos[:8]), QMessageBox.Warning)
            else:
                self.ctl.aviso("Eliminado")
        tareas.lanzar(hacer, hecho, dueno=self)

    def compartir(self, e):
        def listo(url):
            QGuiApplication.clipboard().setText(url)
            self.avisar(f"Enlace copiado al portapapeles:\n{url}")
        tareas.lanzar(lambda: enlace(e.sitio), listo, lambda texto: self.avisar(texto, QMessageBox.Warning), dueno=self)

    def _compartir_elegido(self):
        el = self.activo.elegidos()
        if len(el) == 1 and not el[0].sitio.local:
            self.compartir(el[0])

    def tamano(self, e):
        self.ctl.aviso(f"Midiendo «{e.nombre}»…")
        tareas.lanzar(lambda: medir(e.sitio),
                      lambda r: self.avisar(f"«{e.nombre}»: {fmt.size(r[0])} en {fmt.num(r[1])} archivos"),
                      lambda texto: self.avisar(texto, QMessageBox.Warning), dueno=self)

    def _vista_elegido(self):
        el = self.activo.elegidos()
        if len(el) == 1 and not el[0].carpeta:
            vista_previa(self, el[0])

    def intercambiar(self):
        a, b = self.izq.sitio, self.der.sitio
        if b is not None:
            self.izq.ir(b)
        if a is not None:
            self.der.ir(a)


# ── 🔑 Conexiones ──────────────────────────────────────────────────────────────
class EditorConexion(QWidget):
    """Panel lateral: 1) el tipo (Nubes / Remotos); 2) nombre y datos, o nombre e «Iniciar sesión»."""
    guardado = pyqtSignal(str, str)
    cerrado = pyqtSignal()
    abrir_url = pyqtSignal(str)

    def __init__(self, existente: Optional[C.Conexion] = None, previo: Optional[dict] = None):
        super().__init__()
        self.abrir_url.connect(lambda url: QDesktopServices.openUrl(QUrl(url)))
        self.existente, self.tipo, self.campos, self.ocultos = existente, None, {}, set()
        self.cancelar = threading.Event()
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        self.titulo = QLabel("")
        self.titulo.setObjectName("headerTitle")
        self.titulo.setWordWrap(True)
        v.addLayout(piezas.fila(self.titulo, None, piezas.boton("✕", "ghost", self.cerrado.emit, "Cerrar (Esc)"), estirar=False))
        self.zona = QScrollArea()
        self.zona.setWidgetResizable(True)
        self.zona.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        v.addWidget(self.zona, 1)
        self.mensaje = piezas.nota("")
        v.addWidget(self.mensaje)
        self.b_atras = piezas.boton("◀ Atrás", "ghost", self._tipos)
        self.b_ok = piezas.boton("💾 Guardar", "primary", self._guardar)
        v.addLayout(piezas.fila(self.b_atras, None, piezas.boton("Cancelar", "ghost", self.cerrado.emit), self.b_ok,
                                estirar=False))
        if existente is not None:
            try:
                valores, self.ocultos = C.datos_para_editar(existente.nombre)
            except ErrorRclone as e:
                valores = {}
                self.mensaje.setText(e.texto)
            self._formulario(existente.info, valores)
            self.b_atras.hide()
        elif previo:
            self._formulario(C.tipo(previo["tipo"]), previo)
        else:
            self._tipos()

    def _cuerpo(self) -> QVBoxLayout:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 6, 0)
        self.zona.setWidget(w)
        return lay

    def _tipos(self):
        self.tipo = None
        self.titulo.setText("➕ Añadir conexión · elige el tipo")
        self.b_atras.hide()
        self.b_ok.hide()
        self.mensaje.setText("")
        lay = self._cuerpo()
        for clase, titulo, emoji in ((C.NUBE, "Nubes", "☁️"), (C.REMOTO, "Remotos (de casa o de la empresa)", "🖧")):
            lay.addWidget(QLabel(f"<b>{titulo}</b>"))
            for tp in C.tipos(clase):
                como = "Iniciar sesión" if tp.sesion else "Claves" if tp.clave == "s3" else "Usuario y contraseña"
                b = QPushButton(f"{emoji} {tp.nombre}  ·  {como}")
                b.setObjectName("ghost")
                b.setStyleSheet("text-align: left; padding: 6px 10px;")
                b.clicked.connect(lambda _=False, tp=tp: self._formulario(tp, {}))
                lay.addWidget(b)
        lay.addStretch(1)

    def _formulario(self, tp, valores: dict):
        if tp is None:
            return
        self.tipo, self.campos = tp, {}
        nuevo = self.existente is None
        self.titulo.setText((f"➕ Nueva conexión · {tp.nombre}" if nuevo else f"✏️ Editar «{self.existente.nombre}» · {tp.nombre}"))
        self.b_atras.setVisible(nuevo)
        self.b_ok.show()
        self.mensaje.setText("")
        lay = self._cuerpo()
        f = QFormLayout()
        self.nombre = QLineEdit(self.existente.nombre if self.existente else (valores.get("nombre") or self._sugerido(tp)))
        self.nombre.setEnabled(nuevo)
        f.addRow("Nombre", self.nombre)
        if tp.sesion:
            f.addRow("", piezas.nota("Se abre el navegador para entrar en tu cuenta (eliges cuál). Solo se guarda el "
                                     "permiso, cifrado; nunca tu contraseña."))
            self.b_ok.setText("🔑 Volver a iniciar sesión" if not nuevo else "🔑 Iniciar sesión")
        else:
            for c in tp.campos:
                if c.opciones:
                    w = QComboBox()
                    for valor, texto in c.opciones:
                        w.addItem(texto, valor)
                    i = w.findData(valores.get(c.clave, c.serie))
                    w.setCurrentIndex(i if i >= 0 else 0)
                else:
                    w = QLineEdit()
                    if c.secreto:
                        w.setEchoMode(QLineEdit.Password)
                    if not nuevo and (c.secreto or c.clave in self.ocultos):
                        w.setPlaceholderText("Sin cambios")
                    else:
                        w.setText(valores.get(c.clave, ""))
                        w.setPlaceholderText(c.ejemplo or c.serie)
                f.addRow(c.etiqueta + (" (opcional)" if c.opcional else ""), w)
                self.campos[c.clave] = w
            self.b_ok.setText("💾 Guardar")
        lay.addLayout(f)
        lay.addStretch(1)
        self.nombre.setFocus()

    def _sugerido(self, tp) -> str:
        base, n = tp.nombre.split(" (")[0], 2
        nombre = base
        try:
            usados = {c.nombre.lower() for c in C.listar()}
        except ErrorRclone:
            usados = set()
        while nombre.lower() in usados:
            nombre = f"{base} {n}"
            n += 1
        return nombre

    def _valores(self) -> dict:
        return {k: (w.currentData() if isinstance(w, QComboBox) else w.text()) for k, w in self.campos.items()}

    def _ocupado(self, texto):
        self.mensaje.setText("⏳ " + texto)
        self.b_ok.setEnabled(False)
        self.b_atras.setEnabled(False)

    def _fallo(self, texto):
        self.mensaje.setText("✕ " + texto)
        self.b_ok.setEnabled(True)
        self.b_atras.setEnabled(True)

    def _guardar(self):
        tp = self.tipo
        nombre = self.nombre.text().strip()
        nuevo = self.existente is None
        if nuevo:
            motivo = C.nombre_libre(nombre)
            if motivo:
                self.mensaje.setText(motivo)
                return
        if not tp.sesion:
            valores = self._valores()
            faltan = [c.etiqueta for c in tp.campos if not c.opcional and not (valores.get(c.clave) or "").strip()
                      and (nuevo or not (c.secreto or c.clave in self.ocultos))]
            if faltan:
                self.mensaje.setText("Falta: " + ", ".join(faltan))
                return
            self._ocupado("Guardando y probando…")
            if nuevo:
                trabajo = lambda: (C.crear_con_datos(nombre, tp.clave, valores), C.probar(nombre))[1]  # noqa: E731
            else:
                trabajo = lambda: (C.cambiar_datos(nombre, tp.clave, valores), C.probar(nombre))[1]  # noqa: E731
            tareas.lanzar(trabajo, lambda aviso: self.guardado.emit(nombre, aviso or ""), self._fallo, dueno=self)
            return
        self._ocupado("Esperando a que inicies sesión en el navegador (hasta 5 minutos)…")
        self.cancelar.clear()

        def trabajo():
            permiso = C.iniciar_sesion(tp.clave, self.abrir_url.emit, self.cancelar.is_set)
            if nuevo:
                C.crear_con_sesion(nombre, tp.clave, permiso)
            else:
                C.renovar_sesion(nombre, permiso)
            return C.probar(nombre)
        tareas.lanzar(trabajo, lambda aviso: self.guardado.emit(nombre, aviso or ""), self._fallo, dueno=self)


class PanelRed(QWidget):
    """Panel lateral: equipos de esta red con carpetas compartidas (SMB), SFTP o FTP; elegir uno abre el alta."""
    elegido = pyqtSignal(dict)
    cerrado = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.cancelar = threading.Event()
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        t = QLabel("🔎 Buscar en la red")
        t.setObjectName("headerTitle")
        v.addLayout(piezas.fila(t, None, piezas.boton("✕", "ghost", self.cerrado.emit, "Cerrar (Esc)"), estirar=False))
        self.estado = QLabel("⏳ Buscando en esta red equipos con carpetas compartidas, SFTP o FTP…")
        self.estado.setWordWrap(True)
        self.estado.setObjectName("mutedInfoLabel")
        v.addWidget(self.estado)
        self.lista = QTreeWidget()
        self.lista.setHeaderLabels(["Equipo", "Servicio", "IP"])
        self.lista.setRootIsDecorated(False)
        self.lista.itemDoubleClicked.connect(lambda _it, _c: self._usar())
        v.addWidget(self.lista, 1)
        self.b_ok = piezas.boton("➕ Añadir este", "primary", self._usar)
        self.b_ok.setEnabled(False)
        self.lista.currentItemChanged.connect(lambda *_: self.b_ok.setEnabled(self.lista.currentItem() is not None))
        v.addLayout(piezas.fila(None, piezas.boton("Cerrar", "ghost", self.cerrado.emit), self.b_ok, estirar=False))
        tareas.lanzar(lambda: red_local.buscar(self.cancelar.is_set), self._mostrar,
                      lambda texto: self.estado.setText(texto), dueno=self)

    def _mostrar(self, equipos):
        nombres = {"smb": "Carpetas compartidas (SMB)", "sftp": "SFTP", "ftp": "FTP"}
        for e in equipos:
            for s in e.servicios:
                it = QTreeWidgetItem(self.lista, [e.nombre or e.ip, nombres[s], e.ip])
                it.setData(0, Qt.UserRole, {"tipo": s, "host": e.nombre or e.ip, "nombre": e.nombre or e.ip})
        self.estado.setText(f"{len(equipos)} equipos encontrados" if equipos else
                            "No se ha encontrado ninguno. Puedes añadirlo con su nombre o su IP.")

    def _usar(self):
        it = self.lista.currentItem()
        if it is not None:
            self.elegido.emit(it.data(0, Qt.UserRole))


class ConexionesTab(_Tab):
    def __init__(self, host, ctl):
        super().__init__(host, ctl)
        self.lay.addLayout(piezas.fila(piezas.boton("➕ Añadir conexión", "primary", lambda: self.anadir()),
                                       piezas.boton("🔎 Buscar en la red", "ghost", self.buscar_red,
                                                    "Equipos de esta red con carpetas compartidas, SFTP o FTP"),
                                       piezas.boton("📂 Explorar", "ghost", self.explorar),
                                       piezas.boton("✔️ Probar", "ghost", self.probar),
                                       piezas.boton("✏️ Editar", "ghost", self.editar),
                                       piezas.boton("🏷️ Cambiar nombre", "ghost", self.renombrar),
                                       piezas.boton("✕ Quitar", "danger", self.quitar), None,
                                       piezas.boton("🔄 Actualizar", "primary", self.recargar), estirar=False))
        self.partir = QSplitter(Qt.Horizontal)
        self.partir.setChildrenCollapsible(False)
        self.t = QTreeWidget()
        self.t.setHeaderLabels(["Conexión", "Tipo", "Clase", "Espacio", "Estado"])
        self.t.setRootIsDecorated(False)
        self.t.setAlternatingRowColors(True)
        self.t.setColumnWidth(0, 220)
        self.t.setColumnWidth(1, 170)
        self.t.setColumnWidth(2, 90)
        self.t.setColumnWidth(3, 330)
        self.t.itemDoubleClicked.connect(lambda _it, _c: self.explorar())
        self.panel = QFrame()
        self.panel_lay = QVBoxLayout(self.panel)
        self.panel.setMinimumWidth(400)
        self.partir.addWidget(self.t)
        self.partir.addWidget(self.panel)
        self.panel.hide()
        self.lay.addWidget(self.partir, 1)
        self.lay.addWidget(piezas.nota("Las conexiones de esta sección son propias de MASys (independientes de las de "
                                       "MArchivos) y se guardan cifradas en NUBES, solo legibles por este usuario de Windows."))
        self._editor = None
        QShortcut(QKeySequence("Escape"), self, self.cerrar_panel, context=Qt.WidgetWithChildrenShortcut)
        ctl.conexiones_cambiadas.connect(self.recargar)
        self.recargar()

    def recargar(self):
        self.t.clear()
        try:
            todas = C.listar()
        except ErrorRclone as e:
            todas = []
            self.avisar(e.texto, QMessageBox.Warning)
        for c in todas:
            it = QTreeWidgetItem(self.t, [f"{'☁️' if c.clase == C.NUBE else '🖧'} {c.nombre}", c.tipo_nombre,
                                          "Nube" if c.clase == C.NUBE else "Remoto",
                                          "⏳ Leyendo el espacio…" if c.clase == C.NUBE else "", ""])
            it.setData(0, Qt.UserRole, c)
            if c.clase == C.NUBE:
                tareas.lanzar(lambda n=c.nombre: C.espacio(n), lambda d, it=it: self._espacio(it, d),
                              lambda texto, it=it: self._poner(it, 3, "El servicio no informa del espacio"), dueno=self)

    def _poner(self, it, col, texto, color=None):
        try:
            it.setText(col, texto)
            if color:
                it.setForeground(col, QColor(color))
        except RuntimeError:
            pass

    def _espacio(self, it, d: dict):
        total, usado, libre = int(d.get("total") or 0), int(d.get("used") or 0), int(d.get("free") or 0)
        if not total and usado and libre:
            total = usado + libre
        if total:
            pct = usado / total
            txt = f"{fmt.size(max(0, total - usado))} libres de {fmt.size(total)} · usado {fmt.pct(usado, total)}"
            if d.get("trashed"):
                txt += f" · papelera {fmt.size(int(d['trashed']))}"
            self._poner(it, 3, txt, "#dc2626" if pct > 0.9 else "#ca8a04" if pct > 0.75 else None)
        else:
            self._poner(it, 3, f"Usado {fmt.size(usado)}" if usado else "El servicio no informa del espacio")

    def _actual(self) -> Optional[C.Conexion]:
        it = self.t.currentItem()
        c = it.data(0, Qt.UserRole) if it is not None else None
        if c is None:
            self.avisar("Elige una conexión de la lista.")
        return c

    def _abrir_panel(self, w):
        self.cerrar_panel()
        self._editor = w
        self.panel_lay.addWidget(w)
        w.cerrado.connect(self.cerrar_panel)
        self.panel.show()
        total = self.partir.width() or self.width()
        self.partir.setSizes([max(0, total - 480), 480])

    def cerrar_panel(self):
        if self._editor is None:
            return
        ed, self._editor = self._editor, None
        ed.hide()
        self.panel_lay.removeWidget(ed)
        if hasattr(ed, "cancelar"):
            ed.cancelar.set()
        ed.deleteLater()
        self.panel.hide()

    def anadir(self, previo: Optional[dict] = None):
        ed = EditorConexion(previo=previo)
        ed.guardado.connect(self._guardado)
        self._abrir_panel(ed)

    def editar(self):
        c = self._actual()
        if c is None:
            return
        if c.info is None:
            self.avisar("Este tipo de conexión no se edita desde aquí.")
            return
        ed = EditorConexion(existente=c)
        ed.guardado.connect(self._guardado)
        self._abrir_panel(ed)

    def _guardado(self, nombre, aviso):
        self.cerrar_panel()
        self.historial("Guardar conexión", nombre, not aviso, aviso)
        self.ctl.conexiones_cambiadas.emit()
        if aviso:
            self.avisar(f"«{nombre}» guardada, pero no responde:\n\n{aviso}", QMessageBox.Warning)
        else:
            self.ctl.aviso(f"«{nombre}» guardada y responde bien")

    def buscar_red(self):
        p = PanelRed()
        p.elegido.connect(lambda datos: self.anadir(datos))
        self._abrir_panel(p)

    def explorar(self):
        c = self._actual()
        if c is not None and self.ctl.explorar is not None:
            self.ctl.ir_a.emit("explorar")
            self.ctl.explorar.activo.ir(Sitio(c.nombre, ""))

    def probar(self):
        c = self._actual()
        if c is None:
            return
        it = self.t.currentItem()
        self._poner(it, 4, "⏳ Probando…")

        def hecho(motivo):
            self._poner(it, 4, "✕ No responde" if motivo else "✅ Responde bien", "#dc2626" if motivo else "#16a34a")
            if motivo:
                self.avisar(f"«{c.nombre}» no responde:\n\n{motivo}", QMessageBox.Warning)
        tareas.lanzar(lambda: C.probar(c.nombre), hecho, lambda texto: self.avisar(texto, QMessageBox.Warning), dueno=self)

    def renombrar(self):
        c = self._actual()
        if c is None:
            return
        nuevo = pedir_texto(self, "Cambiar nombre", "Nombre nuevo", c.nombre)
        if not nuevo or nuevo == c.nombre:
            return
        motivo = C.nombre_libre(nuevo, c.nombre)
        if motivo:
            self.avisar(motivo, QMessageBox.Warning)
            return

        def hecho(_r):
            favs = [k.replace(f"{c.nombre}|", f"{nuevo}|", 1) if k.startswith(f"{c.nombre}|") else k
                    for k in self.ctl.ajustes.get("favoritos") or []]
            self.ctl.ajustes.set("favoritos", favs)
            self.ctl.conexiones_cambiadas.emit()
        tareas.lanzar(lambda: C.cambiar_nombre(c.nombre, nuevo), hecho,
                      lambda texto: self.avisar(texto, QMessageBox.Warning), dueno=self)

    def quitar(self):
        c = self._actual()
        if c is None:
            return
        if not self.confirmar("Quitar la conexión", f"«{c.nombre}» se quita de MASys. Los archivos de la nube o del "
                              "servidor NO se tocan.", peligro=True):
            return

        def hecho(_r):
            self.historial("Quitar conexión", c.nombre, True)
            self.ctl.conexiones_cambiadas.emit()
        tareas.lanzar(lambda: C.quitar(c.nombre), hecho, lambda texto: self.avisar(texto, QMessageBox.Warning), dueno=self)


# ── 🔄 Transferencias ──────────────────────────────────────────────────────────
class TransferenciasTab(_Tab):
    def __init__(self, host, ctl):
        super().__init__(host, ctl)
        self.lay.addLayout(piezas.fila(piezas.boton("⏸ Pausar", "ghost", lambda: self._accion("pausar")),
                                       piezas.boton("▶️ Reanudar", "ghost", lambda: self._accion("reanudar")),
                                       piezas.boton("🔁 Reintentar", "ghost", lambda: self._accion("reanudar")),
                                       piezas.boton("📜 Descartar", "ghost", lambda: self._accion("descartar"),
                                                    "Quitarla de la cola y dejarla en el historial"),
                                       piezas.boton("✕ Cancelar", "danger", lambda: self._accion("cancelar")), None,
                                       piezas.boton("⏸ Pausar todas", "ghost", self.pausar_todas),
                                       piezas.boton("▶️ Reanudar todas", "ghost", self.reanudar_todas),
                                       piezas.boton("🧹 Quitar las terminadas", "ghost", self.quitar_terminadas),
                                       estirar=False))
        partir = QSplitter(Qt.Vertical)
        partir.setChildrenCollapsible(False)
        arriba = QWidget()
        av = QVBoxLayout(arriba)
        av.setContentsMargins(0, 0, 0, 0)
        self.l_cola = QLabel("<b>Cola</b>")
        av.addWidget(self.l_cola)
        self.cola = QTreeWidget()
        self.cola.setHeaderLabels(["Qué", "De → A", "Estado", "Avance", "Detalle"])
        self.cola.setRootIsDecorated(False)
        self.cola.setColumnWidth(0, 220)
        self.cola.setColumnWidth(1, 330)
        self.cola.setColumnWidth(2, 100)
        self.cola.setColumnWidth(3, 180)
        av.addWidget(self.cola, 1)
        partir.addWidget(arriba)
        abajo = QWidget()
        bv = QVBoxLayout(abajo)
        bv.setContentsMargins(0, 0, 0, 0)
        bv.addLayout(piezas.fila(QLabel("<b>Historial</b>"), None,
                                 piezas.boton("🌐 Informe…", "ghost", self.informe, "Informe del historial (HTML)"),
                                 piezas.boton("✕ Vaciar el historial", "danger", self.vaciar_historial,
                                              "Borrar la lista de terminadas (los archivos no se tocan)"), estirar=False))
        self.m_h = TablaSimple(["Fecha", "Hora", "Qué", "De → A", "Tamaño", "Tiempo", "Estado"],
                               color=lambda f, c: {"hecha": "#16a34a", "errores": "#dc2626"}.get(f.get("estado")) if c == 6 else None,
                               tooltip=lambda f, c: "\n".join(((f.get("errores") or []) + (f.get("avisos") or []))[:12]) or None
                               if c == 2 else None)
        self.t_h, _p = piezas.tabla(self.m_h, self, columna_ancha=3)
        bv.addWidget(self.t_h, 1)
        partir.addWidget(abajo)
        partir.setSizes([340, 300])
        self.lay.addWidget(partir, 1)
        self.filas = {}
        self._pendientes = set()
        ctl.tarea_cambiada.connect(lambda t: self._pendientes.add(t.id))
        self._reloj = QTimer(self)
        self._reloj.setInterval(300)
        self._reloj.timeout.connect(self._refrescar)
        self._reloj.start()
        self.cargar_historial()
        self._sincronizar()

    def _refrescar(self):
        if not self._pendientes:
            return
        ids, self._pendientes = self._pendientes, set()
        terminada = False
        for t in self.ctl.cola.tareas:
            if t.id in ids:
                if t.id not in self.filas:
                    self._sincronizar()
                self._pintar(t)
                terminada |= t.estado in (HECHA, ERRORES)
        if terminada:
            self.cargar_historial()
        self._contar()

    def _sincronizar(self):
        tareas_ = self.ctl.cola.tareas
        for tid in list(self.filas):
            if not any(t.id == tid for t in tareas_):
                it, _b = self.filas.pop(tid)
                self.cola.takeTopLevelItem(self.cola.indexOfTopLevelItem(it))
        for t in tareas_:
            if t.id not in self.filas:
                it = QTreeWidgetItem([t.titulo, f"{t.desde}  →  {t.hacia}", "", "", ""])
                it.setData(0, Qt.UserRole, t.id)
                self.cola.insertTopLevelItem(0, it)
                barra = QProgressBar()
                barra.setRange(0, 1000)
                barra.setTextVisible(False)
                barra.setMaximumHeight(14)
                self.cola.setItemWidget(it, 3, barra)
                self.filas[t.id] = (it, barra)
                self._pintar(t)
        self._contar()

    def _pintar(self, t):
        if t.id not in self.filas:
            return
        it, barra = self.filas[t.id]
        it.setText(2, TEXTO.get(t.estado, t.estado))
        it.setForeground(2, QColor(COLOR_ESTADO.get(t.estado, "#2563eb")))
        if t.total:
            barra.setRange(0, 1000)
            barra.setValue(int(1000 * min(1.0, t.copiado / t.total)))
        elif t.estado == MARCHA:
            barra.setRange(0, 0)
        else:
            barra.setRange(0, 1000)
            barra.setValue(1000 if t.estado == HECHA else 0)
        partes = []
        if t.total:
            partes.append(f"{fmt.size(t.copiado)} de {fmt.size(t.total)}")
        if t.estado == MARCHA and t.velocidad:
            partes.append(f"{fmt.size(t.velocidad)}/s")
        if t.estado == MARCHA and t.queda is not None:
            partes.append(f"quedan {fmt.seconds(t.queda)}")
        if t.nota:
            partes.append(t.nota)
        elif t.estado == MARCHA and t.en_curso:
            partes.append(f"«{t.en_curso}»")
        if t.errores:
            partes.append(f"{len(t.errores)} con error: {t.errores[0]}")
        elif t.avisos:
            partes.append(t.avisos[0])
        it.setText(4, " · ".join(partes))
        it.setToolTip(4, "\n".join((t.errores or []) + (t.avisos or [])) or it.text(4))

    def _contar(self):
        activas = len(self.ctl.cola.activas())
        n = len(self.filas)
        self.l_cola.setText(f"<b>Cola</b> · {activas} activas" if activas else (f"<b>Cola</b> · {n}" if n else
                                                                                  "<b>Cola</b> · vacía (copia o mueve desde Explorar o Comparar)"))

    def _elegida(self):
        it = self.cola.currentItem()
        if it is None:
            self.avisar("Elige una transferencia de la cola.")
            return None
        tid = it.data(0, Qt.UserRole)
        return next((t for t in self.ctl.cola.tareas if t.id == tid), None)

    def _accion(self, clave):
        t = self._elegida()
        if t is None:
            return
        cola = self.ctl.cola
        if clave == "pausar" and t.estado in (ESPERA, MARCHA):
            cola.pausar(t)
        elif clave == "reanudar" and t.estado in (PAUSA, ERRORES, CANCELADA):
            cola.reanudar(t)
        elif clave == "descartar" and t.estado in (ERRORES, CANCELADA):
            if cola.descartar(t):
                self._sincronizar()
                self.cargar_historial()
            else:
                self.ctl.aviso("Todavía se está parando: inténtalo en un momento")
        elif clave == "cancelar" and t.estado in (ESPERA, MARCHA, PAUSA):
            if t.estado == MARCHA and not self.confirmar("Cancelar", "Se para. Lo ya copiado se queda en el destino y el "
                                                         "original no se toca."):
                return
            cola.cancelar(t)
        else:
            self.ctl.aviso(f"No se puede con una transferencia «{TEXTO.get(t.estado, t.estado)}»")

    def pausar_todas(self):
        for t in self.ctl.cola.activas():
            self.ctl.cola.pausar(t)

    def reanudar_todas(self):
        for t in list(self.ctl.cola.tareas):
            if t.estado == PAUSA:
                self.ctl.cola.reanudar(t)

    def quitar_terminadas(self):
        self.ctl.cola.quitar_terminadas()
        self._sincronizar()
        self.cargar_historial()

    def cargar_historial(self):
        filas = sorted(historial.leer(), key=lambda f: -float(f.get("fin", 0)))
        self.m_h.set_datos([[fmt.date(float(f.get("fin", 0))), fmt.hour(float(f.get("fin", 0))), f.get("titulo", ""),
                             f"{f.get('desde', '')} → {f.get('hacia', '')}", fmt.size(int(f.get("bytes", 0))),
                             fmt.seconds(float(f.get("segundos", 0))), f.get("estado_texto", "")] for f in filas], filas)
        piezas.refrescar_export(self.host)

    def informe(self):
        filas = historial.leer()
        if not filas:
            self.avisar("Todavía no hay transferencias terminadas.")
            return
        ruta = dialogo_guardar_archivo(self, "Guardar el informe", os.path.join(
            get_informes_folder(), f"MASys_transferencias_{time.strftime('%Y%m%d_%H%M')}.html"), "Página web (*.html)")
        if not ruta:
            return
        try:
            with open(ruta, "w", encoding="utf-8") as f:
                f.write(historial.informe(filas))
        except OSError as e:
            self.avisar(f"No se pudo guardar:\n\n{e}", QMessageBox.Warning)
            return
        os.startfile(ruta)

    def vaciar_historial(self):
        if self.confirmar("Vaciar el historial", "Se borra la lista de terminadas (los archivos no se tocan).", peligro=True):
            historial.vaciar()
            self.cargar_historial()

    def tablas_export(self):
        return [(f"{SECCION} · Historial de transferencias", self.m_h.HEADERS, self.m_h.filas())]


# ── 🔀 Comparar ────────────────────────────────────────────────────────────────
EN_LADO = {"a": (K.IGUAL, K.DISTINTO, K.SOLO_A), "b": (K.IGUAL, K.DISTINTO, K.SOLO_B)}


class CompararTab(_Tab):
    avance = pyqtSignal(object)

    def __init__(self, host, ctl):
        super().__init__(host, ctl)
        self.filas, self._parar, self._modo, self._total_borrar = [], threading.Event(), "", 0
        self.a = SelectorSitio("Carpeta A", ctl.ajustes, carpetas=True)
        self.b = SelectorSitio("Carpeta B", ctl.ajustes, carpetas=True)
        self.lay.addLayout(piezas.fila(self.a, self.b))
        self.b_comparar = piezas.boton("🔀 Comparar", "primary", self.comparar)
        self.b_ab = piezas.boton("➡️ Copiar de A a B", "ghost", lambda: self.copiar("ab"), "Copiar las marcadas de A a B")
        self.b_ba = piezas.boton("⬅️ Copiar de B a A", "ghost", lambda: self.copiar("ba"), "Copiar las marcadas de B a A")
        self.b_borrar_a = piezas.boton("✕ Borrar de A", "danger", lambda: self.borrar("a"),
                                       "Borrar definitivamente de A los archivos que se ven en la tabla")
        self.b_borrar_b = piezas.boton("✕ Borrar de B", "danger", lambda: self.borrar("b"),
                                       "Borrar definitivamente de B los archivos que se ven en la tabla")
        self.ver = QComboBox()
        for clave, texto in (("todo", "Ver: todo"), (K.SOLO_A, "Ver: solo en A"), (K.SOLO_B, "Ver: solo en B"),
                             (K.DISTINTO, "Ver: distinto"), (K.IGUAL, "Ver: igual")):
            self.ver.addItem(texto, clave)
        piezas.ajustar_combo(self.ver)
        self.ver.currentIndexChanged.connect(lambda _i: self.llenar())
        self.solo_tamano = QCheckBox("Solo tamaño")
        self.solo_tamano.setToolTip("Más rápido: no mira el contenido, solo el tamaño")
        self.lay.addLayout(piezas.fila(self.b_comparar, self.b_ab, self.b_ba, self.ver, self.solo_tamano, None,
                                       self.b_borrar_a, self.b_borrar_b, estirar=False))
        self.caja = QFrame()
        cv = QVBoxLayout(self.caja)
        cv.setContentsMargins(0, 0, 0, 0)
        self.p_titulo = QLabel("")
        self.p_titulo.setObjectName("fieldLabel")
        self.b_parar = piezas.boton("⏹ Parar", "danger", self.parar)
        cv.addLayout(piezas.fila(self.p_titulo, None, self.b_parar, estirar=False))
        self.prog = QProgressBar()
        self.prog.setTextVisible(False)
        self.prog.setMaximumHeight(10)
        cv.addWidget(self.prog)
        self.p_detalle = QLabel("")
        self.p_detalle.setObjectName("mutedInfoLabel")
        self.p_detalle.setWordWrap(True)
        cv.addWidget(self.p_detalle)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(90)
        cv.addWidget(self.log)
        self.caja.hide()
        self.lay.addWidget(self.caja)
        self.t = VistaComparar([560, 140])
        self.lay.addWidget(self.t, 1)
        self.aviso = piezas.nota("Lo que está solo en un lado sale marcado; lo distinto, sin marcar (nada se reemplaza sin "
                                 "querer). «Borrar de A/B» borra DEFINITIVAMENTE los archivos que se ven en la tabla.")
        self.lay.addWidget(self.aviso)
        self.a.cambiado.connect(lambda _s: self._botones())
        self.b.cambiado.connect(lambda _s: self._botones())
        self.avance.connect(self._avance)
        self._botones()

    def _botones(self):
        libre = not self._modo
        self.b_comparar.setEnabled(libre and self.a.sitio is not None and self.b.sitio is not None)
        hay = libre and bool(self.filas)
        for b in (self.b_ab, self.b_ba, self.b_borrar_a, self.b_borrar_b):
            b.setEnabled(hay)
        self.a.setEnabled(libre)
        self.b.setEnabled(libre)

    def _paso(self, texto):
        self.log.appendPlainText(f"{time.strftime('%H:%M:%S')}  {texto}")

    def _empezar(self, modo, titulo, paso):
        self._modo = modo
        self._parar.clear()
        self.p_titulo.setText("⏳ " + titulo)
        self.p_detalle.setText("")
        self.prog.setRange(0, 0)
        self.b_parar.show()
        self.log.clear()
        self._paso(paso)
        self.caja.show()
        self._botones()

    def _terminar(self, titulo, texto):
        self._modo = ""
        self.p_titulo.setText(titulo)
        self.prog.setRange(0, 1)
        self.prog.setValue(1)
        self.b_parar.hide()
        self._paso(texto)
        self._botones()

    def _avance(self, av):
        if self._modo == "comparar":
            partes = [f"{fmt.num(av.leidos)} leídos"] if av.leidos else []
            if av.comprobados:
                partes.append(f"{fmt.num(av.comprobados)} comprobados")
            if av.en_curso:
                partes.append(f"«{av.en_curso}»")
            self.p_detalle.setText(" · ".join(partes) or "Leyendo las carpetas…")
        elif self._modo == "borrar":
            self.prog.setRange(0, max(1, self._total_borrar))
            self.prog.setValue(av.comprobados)
            self.p_detalle.setText(f"{fmt.num(av.comprobados)} de {fmt.num(self._total_borrar)} borrados")

    def parar(self):
        if self._modo:
            self._parar.set()
            self.p_titulo.setText("⏳ Parando…")

    def _cuenta(self) -> str:
        cuenta = {}
        for f in self.filas:
            cuenta[f.estado] = cuenta.get(f.estado, 0) + 1
        return " · ".join(f"{K.TEXTO[e]} {cuenta[e]}" for e in (K.SOLO_A, K.SOLO_B, K.DISTINTO, K.IGUAL, K.ERROR)
                          if cuenta.get(e))

    def comparar(self):
        a, b = self.a.sitio, self.b.sitio
        if a is None or b is None or self._modo:
            return
        if a == b:
            self.avisar("A y B son la misma carpeta.")
            return
        self.filas = []
        self.t.modelo.vaciar()
        solo = self.solo_tamano.isChecked()
        self._empezar("comparar", "Comparando…", f"Comparar {a.texto()}  ↔  {b.texto()}")
        parar, senal = self._parar, self.avance

        def hacer():
            try:
                filas, aviso = K.comparar(a, b, solo, cancelar=parar.is_set, al_avance=senal.emit)
                return filas, aviso, K.sugerir_subcarpeta(filas)
            except Exception:
                if parar.is_set():
                    return None
                raise

        def fin(res):
            if res is None:
                self._terminar("Comparación parada", "Parado: sin resultado")
                return
            self.filas, aviso, sugerencia = res
            self.llenar()
            self._terminar("✅ Comparación terminada", "Terminado: " + (self._cuenta() or "carpetas vacías"))
            pista = self._pista(a, b, sugerencia)
            if pista:
                self._paso(pista)
                self.avisar(pista)
            if aviso:
                self._paso(aviso)

        def mal(texto):
            self._terminar("✕ No se pudo comparar", texto)
        tareas.lanzar(hacer, fin, mal, dueno=self)

    @staticmethod
    def _pista(a, b, sugerencia) -> str:
        if not sugerencia:
            return ""
        lado, prefijo, n = sugerencia
        base, letra = (b, "B") if lado == "b" else (a, "A")
        return (f"Ningún archivo coincide en la ruta, pero {fmt.num(n)} sí coinciden dentro de «{prefijo}» en {letra}: "
                f"elige como Carpeta {letra} «{K.sitio_de(base, prefijo).texto()}» y vuelve a comparar.")

    def llenar(self):
        self.t.modelo.poner(self.filas, self.ver.currentData())
        self._botones()
        piezas.refrescar_export(self.host)

    def copiar(self, sentido: str):
        marcadas = self.t.modelo.marcadas()
        origen, destino = (self.a.sitio, self.b.sitio) if sentido == "ab" else (self.b.sitio, self.a.sitio)
        propio = K.SOLO_A if sentido == "ab" else K.SOLO_B
        filas = [f for f in marcadas if f.estado in (propio, K.DISTINTO)]
        if not filas:
            self.avisar("Marca archivos que estén solo en el origen o que sean distintos.")
            return
        distintos = sum(1 for f in filas if f.estado == K.DISTINTO)
        if distintos and not self.confirmar("Reemplazar", f"{distintos} archivos distintos se reemplazarán en el destino "
                                            "por la versión del origen."):
            return
        grupos = {}
        for f in filas:
            carpeta = f.ruta.rsplit("/", 1)[0] if "/" in f.ruta else ""
            grupos.setdefault(carpeta, []).append(f)
        for carpeta, fs in grupos.items():
            self.ctl.cola.anadir("copiar", [Origen(K.sitio_de(origen, f.ruta), False) for f in fs], K.sitio_de(destino, carpeta))
        self.ctl.aviso(f"{len(filas)} archivos a Transferencias")

    def borrar(self, lado: str):
        if self._modo or not self.filas:
            return
        base = self.a.sitio if lado == "a" else self.b.sitio
        letra, otra = ("A", "B") if lado == "a" else ("B", "A")
        if base is None:
            return
        filas = [f for f in self.t.modelo.mostradas() if f.estado in EN_LADO[lado]]
        if not filas:
            self.avisar(f"Ninguno de los archivos que se ven está en {letra}.")
            return
        n = {e: sum(1 for f in filas if f.estado == e) for e in EN_LADO[lado]}
        solo = K.SOLO_A if lado == "a" else K.SOLO_B
        partes = []
        if n[K.IGUAL]:
            partes.append(f"{fmt.num(n[K.IGUAL])} iguales (siguen en {otra})")
        if n[K.DISTINTO]:
            partes.append(f"{fmt.num(n[K.DISTINTO])} distintos (en {otra} hay otra versión)")
        if n[solo]:
            partes.append(f"{fmt.num(n[solo])} solo en {letra} (no están en {otra}: se pierden)")
        if not self.confirmar(f"Borrar de {letra}", f"Se borrarán DEFINITIVAMENTE de {letra} ({base.texto()}) "
                              f"{fmt.num(len(filas))} archivos de los que se ven: {', '.join(partes)}. Las carpetas no se "
                              "tocan. No se puede deshacer.", peligro=True):
            return
        rutas_rel = [f.ruta for f in filas]
        self._total_borrar = len(rutas_rel)
        self._empezar("borrar", f"Borrando de {letra}…", f"Borrar de {letra} ({base.texto()}): {fmt.num(len(rutas_rel))} archivos")
        parar, senal = self._parar, self.avance

        def hecho(res):
            borradas, fallos, parado = res
            self.filas = K.tras_borrar(self.filas, lado, borradas)
            self.llenar()
            resumen = f"{fmt.num(len(borradas))} borrados de {letra}" + (f", {fmt.num(len(fallos))} no se pudieron" if fallos else "")
            self.historial(f"Comparar: borrar de {letra}", base.texto(), not fallos and not parado, resumen)
            self._terminar("Borrado parado" if parado else "✅ Borrado terminado", ("Parado: " if parado else "Terminado: ") + resumen)
            if fallos:
                self.avisar("Algunos no se pudieron borrar:\n" + "\n".join(f"{r}: {m}" for r, m in list(fallos.items())[:8]),
                            QMessageBox.Warning)

        def mal(texto):
            self.historial(f"Comparar: borrar de {letra}", base.texto(), False, texto)
            self._terminar("✕ No se pudo borrar", texto)
            self.avisar(texto, QMessageBox.Warning)
        tareas.lanzar(lambda: K.borrar(base, rutas_rel, cancelar=parar.is_set, al_avance=senal.emit), hecho, mal, dueno=self)

    def tablas_export(self):
        filas = self.t.modelo.mostradas()
        return [(f"{SECCION} · Comparación", ["Archivo", "Estado"], [[f.ruta, K.TEXTO[f.estado]] for f in filas])]


# ── 💽 Unidades ────────────────────────────────────────────────────────────────
class UnidadesTab(_Tab):
    def __init__(self, host, ctl):
        super().__init__(host, ctl)
        self.aviso_winfsp = QWidget()
        al = piezas.fila(QLabel("⚠️ Falta WinFsp: programa gratuito que Windows necesita para ver una nube como unidad."),
                         None, piezas.boton("📥 Descargar WinFsp", "primary",
                                            lambda: QDesktopServices.openUrl(QUrl(U.DESCARGA_WINFSP)), U.DESCARGA_WINFSP),
                         piezas.boton("🔄 Comprobar", "ghost", self.recargar), estirar=False)
        al.setContentsMargins(0, 0, 0, 0)
        self.aviso_winfsp.setLayout(al)
        self.lay.addWidget(self.aviso_winfsp)
        self.sitio = SelectorSitio("Nube o remoto", ctl.ajustes, carpetas=True, solo_conexiones=True)
        self.sitio.cambiado.connect(lambda _s: self._botones())
        self.letra = QComboBox()
        self.solo_lectura = QCheckBox("Solo lectura")
        self.b_poner = piezas.boton("💽 Poner como unidad", "primary", lambda: self.poner())
        self.lay.addLayout(piezas.fila(self.sitio, QLabel("Letra"), self.letra, self.solo_lectura, self.b_poner, estirar=False))
        self.b_abrir = piezas.boton("📂 Abrir en el Explorador", "ghost", self.abrir)
        self.b_quitar = piezas.boton("✕ Quitar la unidad", "danger", self.quitar)
        self.b_guardar = piezas.boton("⭐ Guardar para otra vez", "ghost", self.guardar)
        self.lay.addLayout(piezas.fila(self.b_abrir, self.b_quitar, self.b_guardar, None,
                                       piezas.boton("🔄 Actualizar", "primary", self.recargar), estirar=False))
        self.lay.addWidget(QLabel("<b>Puestas ahora</b>"))
        self.puestas = QTreeWidget()
        self.puestas.setHeaderLabels(["Letra", "Sitio", "Modo"])
        self.puestas.setRootIsDecorated(False)
        self.puestas.itemSelectionChanged.connect(self._botones)
        self.puestas.itemDoubleClicked.connect(lambda _it, _c: self.abrir())
        self.lay.addWidget(self.puestas, 1)
        self.lay.addWidget(QLabel("<b>Guardadas</b> (doble clic para ponerla; clic derecho para quitarla de la lista)"))
        self.guardadas = QTreeWidget()
        self.guardadas.setHeaderLabels(["Letra", "Sitio", "Modo"])
        self.guardadas.setRootIsDecorated(False)
        self.guardadas.itemDoubleClicked.connect(lambda it, _c: self._poner_guardada(it))
        self.guardadas.setContextMenuPolicy(Qt.CustomContextMenu)
        self.guardadas.customContextMenuRequested.connect(self._menu_guardada)
        self.lay.addWidget(self.guardadas, 1)
        self.lay.addWidget(piezas.nota("Las unidades se quitan solas al cerrar MASys; al quitarlas se espera a que suba lo "
                                       "pendiente."))
        self.recargar()

    def recargar(self):
        self.aviso_winfsp.setVisible(not U.winfsp())
        actual = self.letra.currentText()
        self.letra.clear()
        for x in reversed(U.letras_libres()):
            self.letra.addItem(f"{x}:")
        if actual and self.letra.findText(actual) >= 0:
            self.letra.setCurrentText(actual)
        self.puestas.clear()
        for u in self.ctl.unidades.activas():
            it = QTreeWidgetItem(self.puestas, [f"{u.letra}:", u.sitio.texto(), "Solo lectura" if u.solo_lectura else "Lectura y escritura"])
            it.setData(0, Qt.UserRole, u.letra)
        self.guardadas.clear()
        for g in self.ctl.ajustes.get("unidades_guardadas") or []:
            it = QTreeWidgetItem(self.guardadas, [f"{g['letra']}:", Sitio.de_clave(g["sitio"]).texto(),
                                                  "Solo lectura" if g.get("solo_lectura") else "Lectura y escritura"])
            it.setData(0, Qt.UserRole, g)
        self._botones()

    def _elegida(self):
        it = self.puestas.currentItem()
        if it is None or not it.isSelected():
            return None
        letra = it.data(0, Qt.UserRole)
        return next((u for u in self.ctl.unidades.activas() if u.letra == letra), None)

    def _botones(self):
        u = self._elegida()
        for b in (self.b_abrir, self.b_quitar, self.b_guardar):
            b.setEnabled(u is not None)
        self.b_poner.setEnabled(self.sitio.sitio is not None and self.letra.count() > 0 and U.winfsp())

    def poner(self, sitio=None, letra=None, solo_lectura=None):
        sitio = sitio or self.sitio.sitio
        letra = (letra or self.letra.currentText()).strip(":")
        ro = self.solo_lectura.isChecked() if solo_lectura is None else solo_lectura
        if sitio is None or not letra:
            return
        self.b_poner.setEnabled(False)
        self.ctl.aviso(f"Poniendo {letra}:…")

        def bien(u):
            self.recargar()
            self.historial("Poner unidad", f"{u.letra}: {sitio.texto()}", True)
            self.ctl.aviso(f"{u.letra}: lista en el Explorador")

        def mal(texto):
            self.recargar()
            self.historial("Poner unidad", f"{letra}: {sitio.texto()}", False, texto)
            self.avisar(texto, QMessageBox.Warning)
        tareas.lanzar(lambda: self.ctl.unidades.poner(sitio, letra, ro), bien, mal, dueno=self)

    def abrir(self):
        u = self._elegida()
        if u is not None:
            try:
                os.startfile(f"{u.letra}:\\")
            except OSError as e:
                self.avisar(str(e), QMessageBox.Warning)

    def quitar(self):
        u = self._elegida()
        if u is None:
            return
        self.ctl.aviso(f"Quitando {u.letra}: (antes sube lo pendiente)…")
        tareas.lanzar(lambda: self.ctl.unidades.quitar(u), lambda _r: (self.recargar(), self.historial("Quitar unidad", f"{u.letra}:", True)),
                      lambda texto: self.avisar(texto, QMessageBox.Warning), dueno=self)

    def guardar(self):
        u = self._elegida()
        if u is None:
            return
        g = [x for x in self.ctl.ajustes.get("unidades_guardadas") or [] if x.get("letra") != u.letra]
        g.append({"sitio": u.sitio.clave(), "letra": u.letra, "solo_lectura": u.solo_lectura})
        self.ctl.ajustes.set("unidades_guardadas", g)
        self.recargar()
        self.ctl.aviso("Guardada")

    def _poner_guardada(self, it):
        g = it.data(0, Qt.UserRole)
        self.poner(Sitio.de_clave(g["sitio"]), g["letra"], bool(g.get("solo_lectura")))

    def _menu_guardada(self, pos):
        it = self.guardadas.itemAt(pos)
        if it is None:
            return
        g = dict(it.data(0, Qt.UserRole))
        m = QMenu(self)
        m.addAction("💽 Poner como unidad", lambda: self.poner(Sitio.de_clave(g["sitio"]), g["letra"], bool(g.get("solo_lectura"))))
        m.addAction("✕ Quitar de guardadas", lambda: (self.ctl.ajustes.set(
            "unidades_guardadas", [x for x in self.ctl.ajustes.get("unidades_guardadas") or [] if x != g]), self.recargar()))
        m.exec_(self.guardadas.viewport().mapToGlobal(pos))


# ── ⚙️ Opciones ────────────────────────────────────────────────────────────────
class OpcionesTab(_Tab):
    def __init__(self, host, ctl):
        super().__init__(host, ctl)
        g, gl = piezas.grupo("🔄 Transferencias")
        f = QFormLayout()
        n = QSpinBox()
        n.setRange(1, 6)
        n.setValue(int(ctl.ajustes.get("a_la_vez") or 2))
        n.setMaximumWidth(120)

        def cambio(x):
            ctl.ajustes.set("a_la_vez", int(x))
            ctl.cola.a_la_vez = int(x)
        n.valueChanged.connect(cambio)
        f.addRow("A la vez", n)
        si = QComboBox()
        si.addItem("Reemplazar si es distinto", "reemplazar")
        si.addItem("Saltar los que ya existen", "saltar")
        si.setCurrentIndex(max(0, si.findData(ctl.ajustes.get("si_existe"))))
        si.activated.connect(lambda _i: ctl.ajustes.set("si_existe", si.currentData()))
        piezas.ajustar_combo(si)
        f.addRow("Si ya existe en el destino", si)
        gl.addLayout(f)
        self.lay.addWidget(g)
        g, gl = piezas.grupo("🗄️ Datos")
        gl.addWidget(piezas.nota("Conexiones (cifradas), ajustes, favoritos, unidades guardadas e historial en la carpeta "
                                 "NUBES, junto a multisys.db. Son independientes de los de MArchivos."))
        gl.addLayout(piezas.fila(piezas.boton("🧹 Vaciar la vista previa", "ghost", self._vaciar_vista,
                                              "Borrar los archivos bajados para verlos (también se vacía al cerrar)"),
                                 piezas.boton("✕ Quitar todos los favoritos", "danger", self._quitar_favoritos)))
        self.lay.addWidget(g)
        self.lay.addStretch(1)

    def _vaciar_vista(self):
        shutil.rmtree(rutas.vista_previa(), ignore_errors=True)
        self.ctl.aviso("Vista previa vaciada")

    def _quitar_favoritos(self):
        if self.confirmar("Quitar favoritos", "Se quitan todos los favoritos (los archivos no se tocan)."):
            self.ctl.ajustes.set("favoritos", [])
            self.ctl.aviso("Favoritos quitados")


# ── Sección ────────────────────────────────────────────────────────────────────
class NubesRemotosMixin:
    def crear_tab_nubes(self):
        tab = piezas.PaginaPerezosa(self._nubes_montar)
        self._nubes_lay = QVBoxLayout(tab)
        self._nubes_lay.setContentsMargins(10, 10, 10, 10)
        self._nubes_ctl = None
        self.registrar_export(SECCION, self._nubes_export)
        return tab

    def _nubes_montar(self):
        try:
            ctl = Control(self, Ajustes())
        except Exception as e:
            lb = QLabel(f"❌ No se pudieron abrir los ajustes de Nubes y remotos:\n\n{e}")
            lb.setWordWrap(True)
            self._nubes_lay.addWidget(lb)
            return
        self._nubes_ctl = ctl
        if not __import__("msys.domain.nubes.rclone_base", fromlist=["x"]).disponible():
            self._nubes_lay.addWidget(piezas.nota("⚠️ Falta rclone (msys\\tools\\rclone\\rclone.exe): las nubes y los "
                                                  "remotos no funcionarán hasta reinstalar MASys."))
        n = {}
        n["explorar"] = ExplorarTab(self, ctl)
        ctl.explorar = n["explorar"]
        n["conexiones"] = ConexionesTab(self, ctl)
        n["transferencias"] = TransferenciasTab(self, ctl)
        n["comparar"] = CompararTab(self, ctl)
        n["unidades"] = UnidadesTab(self, ctl)
        n["opciones"] = OpcionesTab(self, ctl)
        titulos = {"explorar": "📂 Explorar", "conexiones": "🔑 Conexiones", "transferencias": "🔄 Transferencias",
                   "comparar": "🔀 Comparar", "unidades": "💽 Unidades", "opciones": "⚙️ Opciones"}
        self.nub_tabs = piezas.pestanas()
        for k, w in n.items():
            self.nub_tabs.addTab(w, titulos[k])
        self.nub = n
        self.nub_tabs.currentChanged.connect(lambda _i: self._actualizar_barra_exportacion())
        self._nubes_lay.addWidget(self.nub_tabs, 1)
        ctl.ir_a.connect(lambda k: self.nub_tabs.setCurrentWidget(self.nub[k]) if k in self.nub else None)
        self._actualizar_barra_exportacion()

    def _nubes_export(self):
        tabs = getattr(self, "nub_tabs", None)
        w = tabs.currentWidget() if tabs is not None else None
        if w is None or not hasattr(w, "tablas_export"):
            return []
        return [s for s in w.tablas_export() if s and s[2]]

    def _nubes_cerrar(self):
        ctl = getattr(self, "_nubes_ctl", None)
        if ctl is not None:
            ctl.parar()
            tareas.esperar_todas(3000)

