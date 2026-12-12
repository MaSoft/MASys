# -*- coding: utf-8 -*-
# Copia propia de ui/modelo_comparar.py de MArchivos escritorio pasada a PyQt5 (MASys 6.1.0).
"""Tabla del resultado de Comparar con MODELO (1.1.2).

Por qué: con QTreeWidget cada fila era un objeto de Qt creado en el hilo de la ventana. Medido con la 1.1.1: 300 000 filas
= 37 s llenando y 23 s al cambiar «Ver», con la ventana en «No responde» todo ese rato (y ~1 GB por comparación). El
usuario la veía desaparecer y tenía que recuperarla desde el Administrador de tareas (23/11/2026). Con un modelo la vista
solo pide las filas que se ven: llenar, filtrar y ordenar es trabajar con una lista de Python (décimas de segundo).
Vista QTableView y no QTreeView: QTreeView recorre TODAS las filas al llenarse (2,2 s con 300 000, medido); QTableView solo
las visibles. Se le da el mismo aspecto que las tablas de comun.tabla() (sin rejilla ni números de fila, fila entera).

Mismo aspecto y comportamiento que antes: columnas «Archivo» y «Estado», icono de documento, color por estado, casilla en
«Solo en A», «Solo en B» (marcadas) y «Distinto» (sin marcar), ordenar pulsando la cabecera, selección múltiple. Como
antes, cada vez que se llena (comparar o cambiar «Ver») las casillas vuelven a su valor por defecto."""
from PyQt5.QtCore import QAbstractTableModel, QModelIndex, Qt
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import QAbstractItemView, QFrame, QHeaderView, QTableView

from msys.domain.nubes import comparar as K
from msys.ui.espacio import tema as theme

COLORES = {K.SOLO_A: "#2563EB", K.SOLO_B: "#7C3AED", K.DISTINTO: "#CA8A04", K.IGUAL: "#16A34A", K.ERROR: "#DC2626"}
CON_CASILLA = frozenset((K.SOLO_A, K.SOLO_B, K.DISTINTO))
COLUMNAS = ("Archivo", "Estado")
# QTreeView pide flags() de TODAS las filas al llenarse (300 000 filas = 600 000 llamadas): calculadas una sola vez, porque
# combinar enums de PyQt6 con «|» en cada llamada costaba más de 4 s (medido).
# ItemNeverHasChildren: así la vista no pregunta además rowCount() por cada fila (es una lista, no un árbol).
_FL_FILA = Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemNeverHasChildren
_FL_CASILLA = _FL_FILA | Qt.ItemIsUserCheckable
_FL_NADA = Qt.NoItemFlags


class ModeloComparar(QAbstractTableModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._todas = []            # todas las filas de la comparación (K.Fila)
        self._vista = []            # las que deja «Ver», en el orden de la cabecera
        self._marca = {}            # id(fila) → bool (solo las que tienen casilla)
        self._orden = (0, Qt.DescendingOrder)
        self._colores = {}
        self._icono = None
        self._tema()

    def _tema(self):
        self._colores = {e: QColor(theme.themed(c)) for e, c in COLORES.items()}
        self._icono = None
        if self._vista:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._vista) - 1, len(COLUMNAS) - 1))

    # ------------------------------------------------------------------ datos
    def poner(self, filas: list, ver: str):
        """Llena con las filas que deja «Ver» («todo» o un estado) y casillas por defecto."""
        self.beginResetModel()
        self._todas = filas
        self._vista = filas[:] if ver == "todo" else [f for f in filas if f.estado == ver]
        self._marca = {id(f): f.estado != K.DISTINTO for f in self._vista if f.estado in CON_CASILLA}
        self._ordenar()
        self.endResetModel()

    def vaciar(self):
        self.poner([], "todo")

    def mostradas(self) -> list:
        return list(self._vista)

    def marcadas(self) -> list:
        return [f for f in self._vista if self._marca.get(id(f))]

    def _clave(self, col: int):
        if col == 1:
            return lambda f: (K.TEXTO[f.estado].lower(), f.ruta.lower())
        return lambda f: f.ruta.lower()

    def _ordenar(self):
        col, orden = self._orden
        self._vista.sort(key=self._clave(col), reverse=orden == Qt.DescendingOrder)

    # ------------------------------------------------------------------ Qt
    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._vista)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(COLUMNAS)

    def headerData(self, seccion, orientacion, rol=Qt.DisplayRole):
        if orientacion == Qt.Horizontal and rol == Qt.DisplayRole and 0 <= seccion < len(COLUMNAS):
            return COLUMNAS[seccion]
        return None

    def data(self, indice, rol=Qt.DisplayRole):
        if not indice.isValid() or indice.row() >= len(self._vista):
            return None
        f = self._vista[indice.row()]
        col = indice.column()
        if rol == Qt.DisplayRole:
            return f.ruta if col == 0 else K.TEXTO[f.estado]
        if rol == Qt.ToolTipRole and col == 0:
            return f.ruta
        if rol == Qt.ForegroundRole and col == 1:
            return self._colores.get(f.estado)
        if rol == Qt.CheckStateRole and col == 0 and f.estado in CON_CASILLA:
            return Qt.Checked if self._marca.get(id(f)) else Qt.Unchecked
        return None

    def flags(self, indice):
        if not indice.isValid():
            return _FL_NADA
        if indice.column() == 0 and self._vista[indice.row()].estado in CON_CASILLA:
            return _FL_CASILLA
        return _FL_FILA

    def setData(self, indice, valor, rol=Qt.EditRole):
        if rol != Qt.CheckStateRole or not indice.isValid() or indice.column() != 0:
            return False
        f = self._vista[indice.row()]
        if f.estado not in CON_CASILLA:
            return False
        self._marca[id(f)] = int(valor) == int(Qt.Checked)
        self.dataChanged.emit(indice, indice, [Qt.CheckStateRole])
        return True

    def sort(self, col, orden=Qt.AscendingOrder):
        if col < 0:
            return
        self.layoutAboutToBeChanged.emit()
        self._orden = (col, orden)
        self._ordenar()
        self.layoutChanged.emit()


class VistaComparar(QTableView):
    """Mismo aspecto que las tablas de comun.tabla() (flatTree, columnas ajustables, ordenar) sobre ModeloComparar."""

    def __init__(self, anchos: list, parent=None):
        super().__init__(parent)
        self.modelo = ModeloComparar(self)
        self.setModel(self.modelo)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setFrameShape(QFrame.NoFrame)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setTextElideMode(Qt.ElideRight)
        vertical = self.verticalHeader()
        vertical.hide()
        vertical.setSectionResizeMode(QHeaderView.Fixed)
        vertical.setDefaultSectionSize(self.fontMetrics().height() + 9)     # mismo alto de fila que en la 1.1.1
        self.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.horizontalHeader().setHighlightSections(False)
        self.setSortingEnabled(True)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.horizontalHeader().setStretchLastSection(True)
        for i, w in enumerate(anchos):
            self.setColumnWidth(i, w)
        self.setAlternatingRowColors(True)

    def header(self) -> QHeaderView:
        """Lo que usan interactive_columns() y los iconos de la cabecera (escritos para QTreeView)."""
        return self.horizontalHeader()

    def expandAll(self):
        """Iconos de desplegar/plegar de la cabecera (header_expand_buttons): en una lista sin carpetas no hay nada que
        desplegar, igual que antes con QTreeWidget."""

    def collapseAll(self):
        pass

    def topLevelItemCount(self) -> int:
        """Lo que TarjetaTabla.terminar() usa para saber si mostrar la tabla o el estado vacío."""
        return self.modelo.rowCount()
