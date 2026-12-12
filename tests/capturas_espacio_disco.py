# -*- coding: utf-8 -*-
"""6.0.0 · 💾 Espacio en disco (operativa de MASize): capturas en claro/oscuro, auditoría de textos recortados y
comprobaciones.

Crea su propia carpeta temporal con archivos grandes y repetidos, la analiza, recorre todas las pestañas (Aplicaciones
y Limpieza leen y miden este equipo, sin limpiar nada) y borra DE VERDAD una copia repetida dentro de esa carpeta.
Ajustes e historial en otra carpeta temporal (nada al proyecto). Las demás confirmaciones responden «No».

Uso (desde la carpeta de MASYS):  python tests/capturas_espacio_disco.py <salida> [--dark]
Debe terminar con «SIN TEXTOS RECORTADOS» y «COMPROBACIONES OK»."""
import os
import shutil
import sys
import tempfile
import time

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)
args = [a for a in sys.argv[1:] if not a.startswith("--")]
SALIDA = os.path.abspath(args[0]) if args else os.path.join(tempfile.gettempdir(), "msys_capturas_espacio")
OSCURO = "--dark" in sys.argv
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")

from PyQt5.QtCore import QThread, Qt  # noqa: E402
from PyQt5.QtGui import QFont, QFontMetrics  # noqa: E402
from PyQt5.QtWidgets import (QAbstractButton, QApplication, QCheckBox, QComboBox, QHeaderView, QLabel,  # noqa: E402
                             QMessageBox, QPushButton, QTabBar, QVBoxLayout, QWidget)

app = QApplication(sys.argv)
app.setStyle("Fusion")
app.setFont(QFont("Segoe UI", 9))
from msys.widgets.delegates import DARK_STYLESHEET, LIGHT_STYLESHEET  # noqa: E402
app.setStyleSheet(DARK_STYLESHEET if OSCURO else LIGHT_STYLESHEET)

from msys.domain.espacio import paths  # noqa: E402
from msys.ui.espacio_disco import EspacioDiscoMixin  # noqa: E402

BASE = tempfile.mkdtemp(prefix="msys_cap_esp_")
DATOS = os.path.join(BASE, "Datos")
paths.set_data_dir(os.path.join(BASE, "ajustes"))
problemas, avisos, historial, fallos = [], [], [], []
CONFIRMAR = {"si": False}


def preparar():
    for c in ("Fotos\\2025", "Videos", "Documentos\\Copias"):
        os.makedirs(os.path.join(DATOS, c))
    for ruta, mb in (("Videos\\viaje.mp4", 3), ("Fotos\\2025\\playa.jpg", 2), ("Documentos\\informe.pdf", 2)):
        with open(os.path.join(DATOS, ruta), "wb") as f:      # contenido distinto en cada uno: solo informe.pdf se repite
            f.write(os.urandom(mb << 20))
    shutil.copy2(os.path.join(DATOS, "Documentos\\informe.pdf"), os.path.join(DATOS, "Documentos\\Copias\\informe.pdf"))


class Host(QWidget, EspacioDiscoMixin):
    def __init__(self):
        super().__init__()
        self.current_theme = "dark" if OSCURO else "light"
        self._proveedores_export = {}

    def set_status(self, t):
        self.ultimo = t

    def _avisar(self, titulo, texto, icono=QMessageBox.Information):
        avisos.append(f"{titulo}: {texto[:200]}")

    def _confirmar_accion(self, titulo, texto, icono=QMessageBox.Question):
        return CONFIRMAR["si"]

    def _registrar_historial(self, seccion, accion, objetivo, exito, detalle="", backup_ruta=""):
        historial.append((accion, objetivo, exito, detalle))

    def registrar_export(self, nombre, proveedor):
        self._proveedores_export[nombre] = proveedor

    def _actualizar_barra_exportacion(self):
        pass


def esperar(cond=lambda: False, segundos=60):
    fin = time.time() + segundos
    while time.time() < fin and not cond():
        app.processEvents()
        time.sleep(0.03)
    for _ in range(15):
        app.processEvents()


def comprobar(cond, texto):
    if not cond:
        fallos.append(texto)


def auditar(raiz, nombre):
    for w in raiz.findChildren((QLabel, QAbstractButton)):
        if not w.isVisible() or w.width() <= 0:
            continue
        texto = w.text().replace("&", "")
        if not texto or (isinstance(w, QLabel) and (w.wordWrap() or "\n" in texto or texto.startswith("<") or "<" in texto)):
            continue
        fm = QFontMetrics(w.font())
        hay = w.contentsRect().width() - (12 if isinstance(w, QPushButton) else 0) - (24 if isinstance(w, QCheckBox) else 0)
        if fm.horizontalAdvance(texto) > hay + 1:
            problemas.append(f"{nombre}: '{texto[:60]}' necesita {fm.horizontalAdvance(texto)}px, tiene {hay}px")
    for c in raiz.findChildren(QComboBox):
        if c.isVisible() and c.currentText() and QFontMetrics(c.font()).horizontalAdvance(c.currentText()) > c.width() - 26:
            problemas.append(f"{nombre}: desplegable '{c.currentText()[:50]}' cortado ({c.width()}px)")
    for cab in raiz.findChildren(QHeaderView):
        if not cab.isVisible() or cab.orientation() != Qt.Horizontal or not cab.model():
            continue
        f = QFont(cab.font())
        f.setBold(True)
        fm = QFontMetrics(f)
        for i in range(cab.count()):
            texto = str(cab.model().headerData(i, Qt.Horizontal) or "")
            if texto and not cab.isSectionHidden(i) and fm.horizontalAdvance(texto) + 10 > cab.sectionSize(i):
                problemas.append(f"{nombre}: cabecera '{texto}' cortada ({cab.sectionSize(i)}px)")
    for b in raiz.findChildren(QTabBar):
        if b.isVisible():
            for i in range(b.count()):
                f = QFont(b.font())
                f.setWeight(QFont.DemiBold)
                if QFontMetrics(f).horizontalAdvance(b.tabText(i)) + 40 > b.tabRect(i).width():
                    problemas.append(f"{nombre}: pestaña '{b.tabText(i)}' cortada")


try:
    os.makedirs(SALIDA, exist_ok=True)
    preparar()
    antes = {id(w) for w in QApplication.topLevelWidgets()}
    host = Host()
    lay = QVBoxLayout(host)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.addWidget(host.crear_tab_espacio_disco())
    host.resize(1400, 800)
    host.show()
    esperar(lambda: hasattr(host, "esp_tabs"), 10)
    ctl = host._espacio_ctl
    ctl.cfg.set("method", "folders")
    ctl.analyze(DATOS)
    esperar(lambda: not ctl.busy, 60)
    comprobar(ctl.scan is not None and ctl.scan.root.size >= 9 << 20, f"análisis: {ctl.scan and ctl.scan.root.size}")
    e = host.esp
    e["grandes"].tam.setCurrentIndex(0)
    e["grandes"]._cambio()
    comprobar(e["grandes"].m.rowCount() == 4, f"Archivos grandes: {e['grandes'].m.rowCount()} filas (esperadas 4)")
    rep = e["repetidos"]
    rep.minimo.setCurrentIndex(1)
    rep.buscar()
    esperar(lambda: not rep._ocupado, 60)
    comprobar(len(rep.grupos) == 1, f"Repetidos: {len(rep.grupos)} grupos (esperado 1)")
    for k in list(e):
        host.esp_tabs.setCurrentWidget(e[k])
        esperar(segundos=0.5)
        if k == "aplicaciones":
            esperar(lambda: bool(e[k].apps), 90)
        if k == "limpieza":
            e[k].medir()
            esperar(lambda: not e[k]._ocupado, 120)
        for ancho in (1300, 1650):
            host.resize(ancho, 800)
            esperar(segundos=0.3)
            nombre = f"ESP_{k}_{ancho}{'_oscuro' if OSCURO else ''}"
            host.grab().save(os.path.join(SALIDA, nombre + ".png"))
            auditar(host, nombre)
    # Borrado real de la copia que sobra (definitivo, dentro de la carpeta de la prueba)
    host.esp_tabs.setCurrentWidget(rep)
    rep.marcar()
    comprobar(bool(host._espacio_export()), "exportación vacía en Repetidos")
    comprobar(len(rep._marcadas()) == 1, f"Repetidos: {len(rep._marcadas())} marcadas (esperada 1)")
    CONFIRMAR["si"] = True
    rep.borrar(False)
    CONFIRMAR["si"] = False
    quedan = [os.path.exists(os.path.join(DATOS, p)) for p in ("Documentos\\informe.pdf", "Documentos\\Copias\\informe.pdf")]
    comprobar(quedan.count(True) == 1, f"Repetidos: tras borrar quedan {quedan}")
    comprobar(any(h[0] == "Borrar definitivamente" and h[2] for h in historial), f"sin historial del borrado: {historial}")
    sueltas = [w for w in QApplication.topLevelWidgets() if id(w) not in antes and w is not host and w.isVisible()]
    comprobar(not sueltas, f"ventanas sueltas: {[type(w).__name__ for w in sueltas]}")
    comprobar(not os.path.exists(os.path.join(RAIZ, "espacio_ajustes.json")), "se creó espacio_ajustes.json en el proyecto")
    print("aplicaciones:", e["aplicaciones"].m.rowCount(), "· elementos de limpieza:", e["limpieza"].t.topLevelItemCount(),
          "· unidades:", e["unidades"].m.rowCount())
    host._espacio_cerrar()
    host.close()
finally:
    paths.set_data_dir(None)
    shutil.rmtree(BASE, ignore_errors=True)

print("\n".join(problemas) if problemas else "SIN TEXTOS RECORTADOS")
print("\n".join("FALLO: " + f for f in fallos) if fallos else "COMPROBACIONES OK")
if avisos:
    print("AVISOS MOSTRADOS:\n  " + "\n  ".join(avisos))
print("historial:", historial)
print("capturas en", SALIDA)
