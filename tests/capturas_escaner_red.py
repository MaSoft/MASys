# -*- coding: utf-8 -*-
"""Capturas de la sección 📡 Escáner de red (5.8.0) en claro y en oscuro + auditoría de textos recortados.

La memoria va a una carpeta temporal (no se crea escaner_red.db en el proyecto). Con --escanear hace un escaneo
REAL de la red de este equipo (solo pregunta: ARP, ping, conexiones TCP; no cambia nada), puertos del router,
calidad y revisión de seguridad; las confirmaciones responden «No».

Uso (desde la carpeta de MASYS):  python tests/capturas_escaner_red.py <salida> [--dark] [--escanear]"""
import os
import shutil
import sys
import tempfile
import time

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)
args = [a for a in sys.argv[1:] if not a.startswith("--")]
SALIDA = os.path.abspath(args[0]) if args else os.path.join(tempfile.gettempdir(), "msys_capturas_escaner_red")
OSCURO = "--dark" in sys.argv
ESCANEAR = "--escanear" in sys.argv
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")

from PyQt5.QtCore import Qt  # noqa: E402
from PyQt5.QtGui import QFont, QFontMetrics  # noqa: E402
from PyQt5.QtWidgets import (QAbstractButton, QApplication, QCheckBox, QComboBox, QHeaderView, QLabel,  # noqa: E402
                             QMessageBox, QProgressBar, QPushButton, QTabBar, QVBoxLayout, QWidget)

app = QApplication(sys.argv)
app.setStyle("Fusion")
app.setFont(QFont("Segoe UI", 9))
from msys.widgets.delegates import DARK_STYLESHEET, LIGHT_STYLESHEET  # noqa: E402
app.setStyleSheet(DARK_STYLESHEET if OSCURO else LIGHT_STYLESHEET)

from msys.domain.escaner_red import paths  # noqa: E402
from msys.ui.escaner_red import EscanerRedMixin  # noqa: E402

DATOS = tempfile.mkdtemp(prefix="masys_capturas_escaner_")
paths.set_data_dir(DATOS)
avisos, problemas = [], []


class Host(QWidget, EscanerRedMixin):
    def __init__(self):
        super().__init__()
        self._proveedores_export = {}
        self.current_theme = "dark" if OSCURO else "light"
        self.progress_bar = QProgressBar()

    def set_status(self, t):
        print("   estado:", t)

    def _avisar(self, titulo, texto, icono=QMessageBox.Information):
        avisos.append(f"{titulo}: {texto[:200]}")

    def _confirmar_accion(self, titulo, texto, icono=QMessageBox.Question):
        return False

    def _registrar_historial(self, *a, **k):
        pass

    def registrar_export(self, nombre, proveedor):
        self._proveedores_export[nombre] = proveedor

    def _actualizar_barra_exportacion(self):
        pass


def esperar(cond, segundos):
    fin = time.time() + segundos
    while time.time() < fin and not cond():
        app.processEvents()
        time.sleep(0.03)
    for _ in range(10):
        app.processEvents()


def auditar(raiz, nombre):
    for w in raiz.findChildren((QLabel, QAbstractButton)):
        if not w.isVisible() or w.width() <= 0:
            continue
        texto = w.text().replace("&", "")
        if not texto or (isinstance(w, QLabel) and (w.wordWrap() or "\n" in texto or texto.startswith("<"))):
            continue
        fm = QFontMetrics(w.font())
        hay = w.contentsRect().width() - (12 if isinstance(w, QPushButton) else 0) - (24 if isinstance(w, QCheckBox) else 0)
        if fm.horizontalAdvance(texto) > hay + 1:
            problemas.append(f"{nombre}: '{texto[:60]}' necesita {fm.horizontalAdvance(texto)}px, tiene {hay}px")
    for c in raiz.findChildren(QComboBox):
        if c.isVisible() and c.currentText() and not c.isEditable():
            if QFontMetrics(c.font()).horizontalAdvance(c.currentText()) > c.width() - 26:
                problemas.append(f"{nombre}: desplegable '{c.currentText()[:50]}' cortado ({c.width()}px)")
    for cab in raiz.findChildren(QHeaderView):
        if not cab.isVisible() or cab.orientation() != Qt.Horizontal or not cab.model():
            continue
        f = QFont(cab.font())
        f.setBold(True)
        fm = QFontMetrics(f)
        for i in range(cab.count()):
            texto = str(cab.model().headerData(i, Qt.Horizontal) or "")
            if texto and fm.horizontalAdvance(texto) + 10 > cab.sectionSize(i):
                problemas.append(f"{nombre}: cabecera '{texto}' cortada ({cab.sectionSize(i)}px)")
    for b in raiz.findChildren(QTabBar):
        if b.isVisible():
            for i in range(b.count()):
                f = QFont(b.font())
                f.setWeight(QFont.DemiBold)
                if QFontMetrics(f).horizontalAdvance(b.tabText(i)) + 40 > b.tabRect(i).width():
                    problemas.append(f"{nombre}: pestaña '{b.tabText(i)}' cortada")


os.makedirs(SALIDA, exist_ok=True)
host = Host()
lay = QVBoxLayout(host)
lay.setContentsMargins(0, 0, 0, 0)
lay.addWidget(host.crear_tab_escaner_red())
host.resize(1400, 800)
host.show()
esperar(lambda: hasattr(host, "esr_tabs"), 10)
ctl = host._escaner_red_ctl
try:
    if ESCANEAR:
        esc = host.esr["escaner"]
        host.esr_tabs.setCurrentWidget(esc)
        esc.escanear()
        esperar(lambda: not ctl.escaneando, 300)
        print("equipos:", esc.modelo.rowCount(), "· red:", ctl.red.nombre if ctl.red else None)
        router = next((e for e in ctl.equipos_actuales() if e.es_puerta), None)
        if router:
            p = host.esr["puertos"]
            p.objetivo.setText(router.ip)
            p.escanear()
            esperar(lambda: not p._tarea.isRunning(), 180)
            print("puertos abiertos del router:", p.modelo.rowCount())
            c = host.esr["calidad"]
            c.objetivo.setText(router.ip)
            c.medir()
            esperar(lambda: not c._tarea.isRunning(), 120)
            print("calidad:", c.modelo.filas())
        s = host.esr["seguridad"]
        s.revisar()
        esperar(lambda: not s._tarea.isRunning(), 400)
        print("hallazgos de seguridad:", s.modelo.rowCount())
    for ancho, alto in ((1300, 720), (1650, 900)):
        host.resize(ancho, alto)
        for i in range(host.esr_tabs.count()):
            host.esr_tabs.setCurrentIndex(i)
            w = host.esr_tabs.currentWidget()
            if i == 1 and w.modelo.rowCount():
                w.tabla.selectRow(0)
            esperar(lambda: False, 0.3)
            nombre = f"EscanerRed_{i:02d}_{ancho}{'_oscuro' if OSCURO else ''}"
            host.grab().save(os.path.join(SALIDA, nombre + ".png"))
            auditar(host, nombre)
            if i == 1:
                w.vista.setCurrentIndex(1)
                esperar(lambda: False, 0.3)
                host.grab().save(os.path.join(SALIDA, nombre + "_mapa.png"))
                w.vista.setCurrentIndex(0)
    exportado = sum(len(s[2]) for p in host._proveedores_export.values() for s in (p() or []))
    print("exportación de la pestaña visible:", exportado, "filas")
finally:
    host._escaner_red_cerrar()
    host.close()
    paths.set_data_dir(None)
    shutil.rmtree(DATOS, ignore_errors=True)

print("\n".join(problemas) if problemas else "SIN TEXTOS RECORTADOS")
if avisos:
    print("AVISOS MOSTRADOS:\n  " + "\n  ".join(avisos))
print("capturas en", SALIDA)
