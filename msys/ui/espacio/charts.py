# -*- coding: utf-8 -*-
# Copia propia de los gráficos de MASize pasada a PyQt5 para MASys 6.0.0 (no se propagan cambios).
"""Gráficos dibujados a mano (sin librerías): mapa de cuadros proporcionales al tamaño (dos niveles, color por el tipo
de archivo que más ocupa) y gráfico de anillo con su leyenda."""
from PyQt5.QtCore import QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PyQt5.QtWidgets import QSizePolicy, QToolTip, QWidget

from msys.domain.espacio import fmt, kinds
from msys.domain.espacio.model import Dir
from . import tema as theme


# ------------------------------------------------------------------------------ mapa de cuadros
def squarify(values: list[float], x: float, y: float, w: float, h: float) -> list[QRectF]:
    """Algoritmo «squarified» (Bruls, Huizing y van Wijk): cuadros lo más cuadrados posible. values de mayor a menor."""
    out: list[QRectF] = []
    vals = [v for v in values]
    total = sum(vals)
    if total <= 0 or w <= 0 or h <= 0:
        return [QRectF(x, y, 0, 0) for _ in values]
    scale = w * h / total
    areas = [v * scale for v in vals]
    i = 0
    while i < len(areas):
        short = min(w, h)
        row = [areas[i]]
        j = i + 1

        def worst(r):
            s = sum(r)
            if s <= 0:
                return float("inf")
            mx, mn = max(r), min(r)
            return max(short * short * mx / (s * s), (s * s) / (short * short * max(mn, 1e-9)))
        while j < len(areas) and worst(row + [areas[j]]) <= worst(row):
            row.append(areas[j])
            j += 1
        s = sum(row)
        if w >= h:                         # columna a la izquierda
            cw = s / h if h else 0
            yy = y
            for a in row:
                ch = a / cw if cw else 0
                out.append(QRectF(x, yy, cw, ch))
                yy += ch
            x += cw
            w -= cw
        else:                              # fila arriba
            rh = s / w if w else 0
            xx = x
            for a in row:
                rw = a / rh if rh else 0
                out.append(QRectF(xx, y, rw, rh))
                xx += rw
            y += rh
            h -= rh
        i = j
    return out


class _Cell:
    __slots__ = ("rect", "label", "value", "color", "node", "files", "depth")

    def __init__(self, rect, label, value, color, node, files, depth):
        self.rect, self.label, self.value, self.color = rect, label, value, color
        self.node, self.files, self.depth = node, files, depth


def own_kind(d: Dir) -> int:
    """Tipo que más ocupa entre los archivos sueltos de la carpeta."""
    best, bi = -1, kinds.OTHER
    for i in range(kinds.N):
        v = d.kind[i] - sum(c.kind[i] for c in d.children)
        if v > best:
            best, bi = v, i
    return bi


class TreeMap(QWidget):
    clicked = pyqtSignal(object)          # Dir (o None si son los archivos sueltos)
    opened = pyqtSignal(object)           # doble clic en una carpeta: entrar

    MAX_ITEMS = 60

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumSize(200, 160)
        self.node: Dir | None = None
        self.cells: list[_Cell] = []
        self.hover: _Cell | None = None
        self.selected: Dir | None = None
        theme.on_change(self.update)

    def sizeHint(self):
        return QSize(600, 400)

    def set_node(self, d: Dir | None):
        self.node = d
        self.selected = None
        self.hover = None
        self._layout()
        self.update()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._layout()

    def _items(self, d: Dir) -> list[tuple[str, int, Dir | None]]:
        items = [(c.name, c.size, c) for c in d.children if c.size > 0]
        items.sort(key=lambda t: -t[1])
        rest = items[self.MAX_ITEMS:]
        items = items[:self.MAX_ITEMS]
        loose = d.own_size + sum(t[1] for t in rest)
        if loose > 0:
            items.append(("Archivos sueltos" if not rest else "Archivos sueltos y carpetas pequeñas", loose, None))
            items.sort(key=lambda t: -t[1])
        return items

    def _layout(self):
        self.cells = []
        d = self.node
        if d is None or d.size <= 0:
            return
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        items = self._items(d)
        rects = squarify([t[1] for t in items], r.x(), r.y(), r.width(), r.height())
        for (label, value, node), rc in zip(items, rects):
            col = kinds.KINDS[(node.main_kind() if node is not None else own_kind(d))][3]
            self.cells.append(_Cell(rc, label, value, col, node, node is None, 0))
            # Segundo nivel dentro de las carpetas con sitio
            if node is not None and node.children and rc.width() > 70 and rc.height() > 50:
                inner = rc.adjusted(3, 20, -3, -3)
                sub = self._items(node)[:24]
                srects = squarify([t[1] for t in sub], inner.x(), inner.y(), inner.width(), inner.height())
                for (sl, sv, sn), sr in zip(sub, srects):
                    scol = kinds.KINDS[(sn.main_kind() if sn is not None else own_kind(node))][3]
                    self.cells.append(_Cell(sr, sl, sv, scol, sn if sn is not None else node, sn is None, 1))

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)
        p.fillRect(self.rect(), theme.qc("card"))
        if not self.cells:
            p.setPen(theme.qc("muted"))
            p.drawText(self.rect(), Qt.AlignCenter, "Sin datos")
            return
        f = QFont(self.font())
        f.setPointSizeF(8.5)
        p.setFont(f)
        fm = QFontMetrics(f)
        dark = theme.is_dark()
        for c in self.cells:
            rc = c.rect.adjusted(0.5, 0.5, -0.5, -0.5)
            if rc.width() < 1 or rc.height() < 1:
                continue
            base = theme.themed(c.color)
            leaf = c.depth == 0 and (c.files or c.node is None or not c.node.children or c.rect.width() <= 70
                                     or c.rect.height() <= 50)
            if c.depth == 0 and not leaf:
                fill = QColor(base)
                fill.setAlpha(70 if not dark else 110)
            else:
                fill = QColor(base)
                fill = fill.lighter(112) if not dark else fill.darker(105)
                if c.files:
                    fill.setAlpha(150)
            p.fillRect(rc, fill)
            pen = QPen(theme.qc("card"), 1.0 if c.depth else 2.0)
            p.setPen(pen)
            p.drawRect(rc)
            if self.hover is c or (self.selected is not None and c.node is self.selected and c.depth == 0 and not c.files):
                p.setPen(QPen(theme.qc("text"), 2))
                p.drawRect(rc.adjusted(1, 1, -1, -1))
            # Texto: nombre y tamaño si caben
            if c.depth == 0 and leaf:
                if rc.width() > 60 and rc.height() > 30:
                    p.setPen(QColor("#FFFFFF") if not dark else QColor("#E8EAED"))
                    t1 = fm.elidedText(c.label, Qt.ElideRight, int(rc.width() - 8))
                    p.drawText(QRectF(rc.x() + 4, rc.y() + 3, rc.width() - 8, 15), Qt.AlignLeft, t1)
                    p.drawText(QRectF(rc.x() + 4, rc.y() + 17, rc.width() - 8, 15), Qt.AlignLeft, fmt.size(c.value))
            elif c.depth == 0:
                txt_col = theme.qc("text")
                if rc.width() > 40 and rc.height() > 16:
                    p.setPen(txt_col)
                    t = fm.elidedText(f"{c.label} · {fmt.size(c.value)}", Qt.ElideRight, int(rc.width() - 8))
                    p.drawText(QRectF(rc.x() + 4, rc.y() + 2, rc.width() - 8, 16), Qt.AlignLeft | Qt.AlignVCenter, t)
            else:
                if rc.width() > 60 and rc.height() > 30:
                    p.setPen(QColor("#FFFFFF") if not dark else QColor("#E8EAED"))
                    t1 = fm.elidedText(c.label, Qt.ElideRight, int(rc.width() - 8))
                    p.drawText(QRectF(rc.x() + 4, rc.y() + 3, rc.width() - 8, 15), Qt.AlignLeft, t1)
                    p.drawText(QRectF(rc.x() + 4, rc.y() + 17, rc.width() - 8, 15), Qt.AlignLeft, fmt.size(c.value))

    def _cell_at(self, pos) -> _Cell | None:
        hit = None
        for c in self.cells:
            if c.rect.contains(QPointF(pos)):
                hit = c                      # el último (segundo nivel) gana
        return hit

    def mouseMoveEvent(self, e):
        c = self._cell_at(QPointF(e.pos()))
        if c is not self.hover:
            self.hover = c
            self.update()
        if c is not None:
            where = "" if c.depth == 0 else f" (en {c.node.parent.name if c.files and c.node.parent else self._top_of(c)})"
            share = fmt.pct(c.value, self.node.size) if self.node else ""
            QToolTip.showText(e.globalPos(), f"{c.label}{where}\n{fmt.size(c.value)} · {share}", self)

    def _top_of(self, c: _Cell) -> str:
        for t in self.cells:
            if t.depth == 0 and t.rect.contains(c.rect.center()):
                return t.label
        return ""

    def leaveEvent(self, _e):
        self.hover = None
        self.update()

    def mousePressEvent(self, e):
        c = self._cell_at(QPointF(e.pos()))
        if c is None:
            return
        node = None if (c.files and c.depth == 0) else c.node
        if c.depth == 1 and not c.files:
            node = c.node
        self.selected = node
        self.update()
        self.clicked.emit(node)

    def mouseDoubleClickEvent(self, e):
        c = self._cell_at(QPointF(e.pos()))
        if c is not None and c.node is not None and not (c.files and c.depth == 0):
            target = c.node if not c.files else c.node
            if target.children:
                self.opened.emit(target)


# ------------------------------------------------------------------------------ anillo
class Donut(QWidget):
    """Anillo con el total en el centro y leyenda a la derecha (o debajo si es estrecho)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.items: list[tuple[str, int, str]] = []       # (nombre, valor, color)
        self.center_title = ""
        self.center_text = ""
        self.setMinimumHeight(170)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        theme.on_change(self.update)

    def set_items(self, items: list[tuple[str, int, str]], title: str = "", text: str = ""):
        self.items = [i for i in items if i[1] > 0]
        self.center_title, self.center_text = title, text
        self.updateGeometry()
        self.update()

    def _legend_rows(self) -> int:
        return len(self.items)

    STACK_BELOW = 440            # más estrecho que esto: la leyenda va debajo del anillo

    def _stacked(self, w: int | None = None) -> bool:
        return (w if w is not None else self.width()) < self.STACK_BELOW

    def sizeHint(self):
        return QSize(300, self.heightForWidth(self.width() or 300))

    def minimumSizeHint(self):
        return QSize(220, self.heightForWidth(self.width() or 300))

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        if self._stacked(w):
            return 150 + 14 + 20 * self._legend_rows() + 6
        return max(170, 20 * self._legend_rows() + 20)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        h = self.heightForWidth(self.width())
        if self.minimumHeight() != h:
            self.setMinimumHeight(h)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        total = sum(v for _n, v, _c in self.items)
        stacked = self._stacked()
        if stacked:
            side = 150
            ring = QRectF((self.width() - side) / 2, 2, side, side)
        else:
            side = max(60, min(150, self.height() - 10, self.width() // 2 - 10))
            ring = QRectF(6, (self.height() - side) / 2, side, side)
        if total <= 0:
            p.setPen(QPen(theme.qc("card3"), 18))
            p.drawEllipse(ring.adjusted(9, 9, -9, -9))
            return
        start = 90 * 16
        for _n, v, col in self.items:
            span = -int(round(v / total * 360 * 16))
            pen = QPen(theme.themed(col), 18)
            pen.setCapStyle(Qt.FlatCap)
            p.setPen(pen)
            p.drawArc(ring.adjusted(9, 9, -9, -9), start, span)
            start += span
        # Centro
        f = QFont(self.font())
        f.setPointSizeF(10.5)
        f.setBold(True)
        p.setFont(f)
        p.setPen(theme.qc("text"))
        inner = ring.adjusted(22, 22, -22, -22)
        p.drawText(inner.adjusted(0, -8, 0, -8), Qt.AlignCenter, self.center_title)
        f.setBold(False)
        f.setPointSizeF(8.5)
        p.setFont(f)
        p.setPen(theme.qc("muted"))
        p.drawText(inner.adjusted(0, 22, 0, 22), Qt.AlignCenter, self.center_text)
        # Leyenda
        fm = QFontMetrics(f)
        if stacked:
            x0 = 4.0
            y = ring.bottom() + 14
        else:
            x0 = ring.right() + 14
            y = max(4.0, (self.height() - 20 * len(self.items)) / 2)
        wtxt = self.width() - x0 - 4
        for name, v, col in self.items:
            p.setPen(Qt.NoPen)
            p.setBrush(theme.themed(col))
            p.drawEllipse(QRectF(x0, y + 5, 10, 10))
            p.setPen(theme.qc("text"))
            right = f"{fmt.size(v)} · {fmt.pct(v, total)}"
            rw = fm.horizontalAdvance(right)
            p.drawText(QRectF(x0 + 16, y, max(10, wtxt - rw - 22), 20), Qt.AlignVCenter,
                       fm.elidedText(name, Qt.ElideRight, int(max(10, wtxt - rw - 24))))
            p.setPen(theme.qc("muted"))
            p.drawText(QRectF(x0, y, wtxt, 20), Qt.AlignVCenter | Qt.AlignRight, right)
            y += 20


class SplitBar(QWidget):
    """Barra de reparto (Sistema / Aplicaciones / Usuario…) con su leyenda debajo."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.items: list[tuple[str, int, str]] = []
        self.setMinimumHeight(16)
        theme.on_change(self.update)

    def set_items(self, items):
        self.items = [i for i in items if i[1] > 0]
        self.update()

    def sizeHint(self):
        return QSize(300, 14)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(0, 1, self.width(), 12)
        path = QPainterPath()
        path.addRoundedRect(r, 6, 6)
        p.setClipPath(path)
        p.fillRect(r, theme.qc("card3"))
        total = sum(v for _n, v, _c in self.items)
        x = 0.0
        for _n, v, col in self.items:
            w = r.width() * v / total if total else 0
            if col:                                   # sin color = hueco (lo libre de un disco)
                p.fillRect(QRectF(x, r.y(), w, r.height()), theme.themed(col))
            x += w
