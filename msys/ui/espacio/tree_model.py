# -*- coding: utf-8 -*-
# Copia propia del modelo del árbol de MASize pasada a PyQt5 para MASys 6.0.0 (no se propagan cambios).
"""Modelo del árbol de Carpetas: las carpetas salen del análisis y los archivos sueltos se leen al abrir cada carpeta
(así un disco entero no llena la memoria). Ordenable por cualquier columna; «% del padre» con barra."""
import os

from PyQt5.QtCore import QAbstractItemModel, QModelIndex, QRectF, QSize, Qt
from PyQt5.QtGui import QColor, QPainter
from PyQt5.QtWidgets import QStyle, QStyledItemDelegate

from msys.domain.espacio import fmt, kinds
from msys.domain.espacio.model import Dir
from msys.domain.espacio.walker import list_files
from . import tema as theme

COLS = ["Nombre", "Tamaño", "En disco", "% del padre", "Archivos", "Carpetas", "Modificado", "Hora", "Clase"]
C_NAME, C_SIZE, C_ALLOC, C_PCT, C_FILES, C_DIRS, C_DATE, C_HOUR, C_CLASS = range(9)


class Row:
    __slots__ = ("parent", "dir", "name", "size", "alloc", "files", "dirs", "mtime", "is_dir", "kids", "denied", "_cls", "pos")

    def __init__(self, parent: "Row | None", d: Dir | None = None, name: str = "", size: int = 0, alloc: int = 0,
                 mtime: float = 0.0):
        self.parent = parent
        self.dir = d
        self.is_dir = d is not None
        if d is not None:
            self.name, self.size, self.alloc, self.files, self.dirs, self.mtime = d.name, d.size, d.alloc, d.files, d.dirs, d.mtime
            self.denied = d.denied
        else:
            self.name, self.size, self.alloc, self.files, self.dirs, self.mtime = name, size, alloc, 0, 0, mtime
            self.denied = False
        self.kids: list[Row] | None = None
        self._cls = None
        self.pos = 0

    def path(self) -> str:
        if self.dir is not None:
            return self.dir.path()
        return os.path.join(self.parent.path(), self.name)

    def cls(self) -> tuple[str, str]:
        if self._cls is None:
            self._cls = kinds.classify(self.path())
        return self._cls

    def refresh(self):
        d = self.dir
        if d is not None:
            self.size, self.alloc, self.files, self.dirs, self.mtime = d.size, d.alloc, d.files, d.dirs, d.mtime


class TreeModel(QAbstractItemModel):
    def __init__(self, cluster: int = 4096, parent=None):
        super().__init__(parent)
        self.root: Row | None = None
        self.cluster = cluster
        self.sort_col = C_SIZE
        self.sort_desc = True
        self.show_files = True

    # ------------------------------------------------------------------------------ datos
    def set_root(self, d: Dir | None, cluster: int = 4096):
        self.beginResetModel()
        self.cluster = cluster
        self.root = Row(None, d) if d is not None else None
        self.endResetModel()

    def reload(self):
        """Tras borrar: se rehace (los archivos se vuelven a leer al abrir)."""
        self.beginResetModel()
        if self.root is not None:
            self.root = Row(None, self.root.dir)
        self.endResetModel()

    def _key(self, r: Row):
        c = self.sort_col
        if c == C_NAME:
            return (not r.is_dir, r.name.lower()) if not self.sort_desc else (r.is_dir, r.name.lower())
        if c in (C_SIZE, C_PCT):
            return r.size
        if c == C_ALLOC:
            return r.alloc
        if c == C_FILES:
            return r.files
        if c == C_DIRS:
            return r.dirs
        if c in (C_DATE, C_HOUR):
            return r.mtime
        if c == C_CLASS:
            return kinds.CLASSES[r.cls()[0]][0] if r.is_dir else ""
        return r.size

    def _children(self, r: Row) -> list[Row]:
        if r.kids is None:
            kids = [Row(r, c) for c in r.dir.children] if r.dir is not None else []
            if self.show_files and r.dir is not None and r.dir.own_files:
                for name, size, alloc, mtime, _attrs in list_files(r.dir.path(), self.cluster):
                    kids.append(Row(r, None, name, size, alloc, mtime))
            kids.sort(key=self._key, reverse=self.sort_desc)
            for i, k in enumerate(kids):
                k.pos = i
            r.kids = kids
        return r.kids

    def row_of(self, index: QModelIndex) -> Row | None:
        if not index.isValid():
            return None
        return index.internalPointer()

    # ------------------------------------------------------------------------------ QAbstractItemModel
    def index(self, row, col, parent=QModelIndex()):
        if self.root is None:
            return QModelIndex()
        if not parent.isValid():
            return self.createIndex(row, col, self.root) if row == 0 else QModelIndex()
        pr = parent.internalPointer()
        kids = self._children(pr)
        if 0 <= row < len(kids):
            return self.createIndex(row, col, kids[row])
        return QModelIndex()

    def parent(self, index=QModelIndex()):
        if not index.isValid():
            return QModelIndex()
        r: Row = index.internalPointer()
        p = r.parent
        if p is None:
            return QModelIndex()
        if p.parent is None:
            return self.createIndex(0, 0, p)
        return self.createIndex(p.pos, 0, p)

    def rowCount(self, parent=QModelIndex()):
        if self.root is None:
            return 0
        if not parent.isValid():
            return 1
        if parent.column() > 0:
            return 0
        r: Row = parent.internalPointer()
        if not r.is_dir:
            return 0
        return len(self._children(r))

    def hasChildren(self, parent=QModelIndex()):
        if not parent.isValid():
            return self.root is not None
        r: Row = parent.internalPointer()
        if not r.is_dir:
            return False
        if r.kids is not None:
            return bool(r.kids)
        return bool(r.dir.children) or (self.show_files and r.dir.own_files > 0)

    def columnCount(self, parent=QModelIndex()):
        return len(COLS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal:
            if role == Qt.DisplayRole:
                return COLS[section]
            if role == Qt.TextAlignmentRole and section not in (C_NAME, C_CLASS):
                return int(Qt.AlignRight | Qt.AlignVCenter)
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        r: Row = index.internalPointer()
        c = index.column()
        if role == Qt.DisplayRole:
            if c == C_NAME:
                return ("📁 " if r.is_dir else "📄 ") + r.name
            if c == C_SIZE:
                return fmt.size(r.size)
            if c == C_ALLOC:
                return fmt.size(r.alloc)
            if c == C_PCT:
                return self.pct_text(r)
            if c == C_FILES:
                return fmt.num(r.files) if r.is_dir else ""
            if c == C_DIRS:
                return fmt.num(r.dirs) if r.is_dir else ""
            if c == C_DATE:
                return fmt.date(r.mtime)
            if c == C_HOUR:
                return fmt.hour(r.mtime)
            if c == C_CLASS:
                cls = r.cls()[0]
                return kinds.CLASSES[cls][0] if cls != "other" else ""
        elif role == Qt.TextAlignmentRole:
            if c not in (C_NAME, C_CLASS, C_PCT):
                return int(Qt.AlignRight | Qt.AlignVCenter)
        elif role == Qt.ForegroundRole:
            if c == C_CLASS:
                cls = r.cls()[0]
                return theme.themed(kinds.CLASSES[cls][1])
            if r.denied and c == C_NAME:
                return theme.qc("danger")
            if c in (C_ALLOC, C_DATE, C_HOUR, C_FILES, C_DIRS):
                return theme.qc("muted")
        elif role == Qt.ToolTipRole:
            if c == C_NAME:
                tip = r.path()
                if r.denied:
                    tip += "\nSin permiso para leerla (analiza como administrador)"
                return tip
            if c == C_CLASS:
                return r.cls()[1] or None
        elif role == Qt.UserRole:
            return self.pct_value(r)
        return None

    def pct_value(self, r: Row) -> float:
        p = r.parent
        if p is None:
            return 1.0
        return (r.size / p.size) if p.size else 0.0

    def pct_text(self, r: Row) -> str:
        v = self.pct_value(r) * 100
        return (f"{v:.1f}" if v < 10 else f"{v:.0f}").replace(".", ",") + " %"

    def flags(self, index):
        return Qt.ItemIsEnabled | Qt.ItemIsSelectable

    def sort(self, column, order=Qt.AscendingOrder):
        self.layoutAboutToBeChanged.emit()
        old = self.persistentIndexList()
        keep = [(i.internalPointer(), i.column()) for i in old]
        self.sort_col = column
        self.sort_desc = order == Qt.DescendingOrder
        stack = [self.root] if self.root else []
        while stack:
            r = stack.pop()
            if r.kids is not None:
                r.kids.sort(key=self._key, reverse=self.sort_desc)
                for i, k in enumerate(r.kids):
                    k.pos = i
                stack.extend(k for k in r.kids if k.is_dir)
        new = []
        for obj, col in keep:
            new.append(self.index_of(obj, col))
        self.changePersistentIndexList(old, new)
        self.layoutChanged.emit()

    def index_of(self, r: Row | None, col: int = 0) -> QModelIndex:
        if r is None:
            return QModelIndex()
        if r.parent is None:
            return self.createIndex(0, col, r)
        self._children(r.parent)
        return self.createIndex(r.pos, col, r)

    def row_for_dir(self, d: Dir) -> Row | None:
        """Fila de una carpeta del análisis (abre las de arriba en el modelo)."""
        if self.root is None or d is None:
            return None
        chain = []
        n = d
        while n is not None:
            chain.append(n)
            n = n.parent
        chain.reverse()
        if chain[0] is not self.root.dir:
            return None
        r = self.root
        for n in chain[1:]:
            r = next((k for k in self._children(r) if k.dir is n), None)
            if r is None:
                return None
        return r


class PercentDelegate(QStyledItemDelegate):
    """«% del padre»: barra de color con el número encima."""

    def paint(self, p: QPainter, opt, index):
        self.initStyleOption(opt, index)
        style = opt.widget.style() if opt.widget else None
        if opt.state & QStyle.State_Selected:
            p.fillRect(opt.rect, theme.qc("sel"))
        v = index.data(Qt.UserRole) or 0.0
        r = QRectF(opt.rect).adjusted(6, 6, -6, -6)
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(theme.qc("card3"))
        p.drawRoundedRect(r, 3, 3)
        if v > 0:
            col = QColor(theme.themed("#2A78D6"))
            p.setBrush(col)
            p.drawRoundedRect(QRectF(r.x(), r.y(), max(2.0, r.width() * min(1.0, v)), r.height()), 3, 3)
        p.setPen(theme.qc("text") if v < 0.55 else QColor("#FFFFFF"))
        p.drawText(r.adjusted(4, 0, -4, 0), Qt.AlignCenter, index.data() or "")
        p.restore()

    def sizeHint(self, opt, index):
        return QSize(110, 22)
