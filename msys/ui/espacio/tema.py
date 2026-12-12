# -*- coding: utf-8 -*-
"""Colores para los dibujos del espacio en disco (mapa, anillo, barras y árbol), con el claro/oscuro de MASys.

Da las mismas funciones que usaban los gráficos de MASize (qc, c, themed, is_dark, chart_colors, chart_other,
on_change) para pasarlos a MASys sin rehacer su dibujo. La sección llama a poner_oscuro() al montarse y al enseñarse."""
from PyQt5.QtGui import QColor

_CLARO = {"bg": "#f5f6fa", "card": "#ffffff", "card2": "#f1f4f9", "card3": "#e5e9f0", "border": "#dde3ea",
          "text": "#1a1a2e", "muted": "#555b66", "faint": "#8a909a", "sel": "#d3e4fa", "primary2": "#2c5f8a",
          "success": "#16a34a", "warning": "#ca8a04", "danger": "#dc2626"}
_OSCURO = {"bg": "#1e1f29", "card": "#262837", "card2": "#2c2e40", "card3": "#3a3d55", "border": "#3d4057",
           "text": "#e6e8ef", "muted": "#a3a9b4", "faint": "#7b818c", "sel": "#1e4a73", "primary2": "#6aa3d8",
           "success": "#4ade80", "warning": "#facc15", "danger": "#f87171"}
CHART_LIGHT = ["#2A78D6", "#EB6834", "#1BAF7A", "#EDA100", "#E87BA4", "#008300", "#4A3AA7", "#E34948"]
CHART_DARK = ["#3987E5", "#D95926", "#199E70", "#C98500", "#D55181", "#008300", "#9085E9", "#E66767"]
CHART_OTHER = {False: "#9A9A96", True: "#77766F"}

_oscuro = False


def poner_oscuro(si: bool):
    global _oscuro
    _oscuro = bool(si)


def is_dark() -> bool:
    return _oscuro


def c(nombre: str) -> str:
    return (_OSCURO if _oscuro else _CLARO).get(nombre, "#8a909a")


def qc(nombre: str) -> QColor:
    return QColor(c(nombre))


def themed(hex_color: str) -> QColor:
    """Colores vivos pensados para fondo claro: en oscuro se apagan un poco."""
    q = QColor(hex_color)
    if not _oscuro:
        return q
    g = QColor("#7A7A7A")
    r = q.red() + (g.red() - q.red()) * 0.22
    gg = q.green() + (g.green() - q.green()) * 0.22
    b = q.blue() + (g.blue() - q.blue()) * 0.22
    return QColor(int(r * 0.82), int(gg * 0.82), int(b * 0.82))


def chart_colors() -> list:
    return CHART_DARK if _oscuro else CHART_LIGHT


def chart_other() -> str:
    return CHART_OTHER[_oscuro]


def on_change(_fn):
    """En MASys los dibujos se repintan al enseñarse: no hace falta avisar del cambio de tema."""
