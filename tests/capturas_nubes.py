# -*- coding: utf-8 -*-
"""6.1.0 · ☁️ Nubes y remotos (operativa de MArchivos escritorio): capturas en claro/oscuro, auditoría de textos
recortados y comprobaciones con carpetas locales temporales (sin nubes: necesitarían una cuenta).

Copia DE VERDAD con rclone por la cola de Transferencias (A\\sub → B), compara A con B y borra DE VERDAD de B el archivo
distinto. Todo en una carpeta temporal (NUBES de prueba incluida); las demás confirmaciones responden «No».

Uso (desde la carpeta de MASYS):  python tests/capturas_nubes.py <salida> [--dark]
Debe terminar con «SIN TEXTOS RECORTADOS» y «COMPROBACIONES OK»."""
import os
import shutil
import sys
import tempfile
import time

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)
args = [a for a in sys.argv[1:] if not a.startswith("--")]
SALIDA = os.path.abspath(args[0]) if args else os.path.join(tempfile.gettempdir(), "msys_capturas_nubes")
OSCURO = "--dark" in sys.argv
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")

from PyQt5.QtCore import Qt  # noqa: E402
from PyQt5.QtGui import QFont, QFontMetrics  # noqa: E402
from PyQt5.QtWidgets import (QAbstractButton, QApplication, QCheckBox, QComboBox, QHeaderView, QLabel,  # noqa: E402
                             QMessageBox, QPushButton, QTabBar, QVBoxLayout, QWidget)

app = QApplication(sys.argv)
app.setStyle("Fusion")
app.setFont(QFont("Segoe UI", 9))
from msys.widgets.delegates import DARK_STYLESHEET, LIGHT_STYLESHEET  # noqa: E402
app.setStyleSheet(DARK_STYLESHEET if OSCURO else LIGHT_STYLESHEET)

from msys.domain.nubes import comparar as K, rutas  # noqa: E402
from msys.domain.nubes.sitios import Sitio  # noqa: E402
from msys.domain.nubes.transferencias import ERRORES, HECHA, Origen  # noqa: E402
from msys.ui.nubes_remotos import NubesRemotosMixin  # noqa: E402

BASE = tempfile.mkdtemp(prefix="msys_cap_nub_")
A, B = os.path.join(BASE, "A"), os.path.join(BASE, "B")
rutas.usar_datos_de_prueba(BASE)
problemas, avisos, historial, fallos = [], [], [], []
CONFIRMAR = {"si": False}


def preparar():
    os.makedirs(os.path.join(A, "sub"))
    os.makedirs(B)
    for ruta, texto in ((os.path.join(A, "a.txt"), "igual"), (os.path.join(A, "b.txt"), "versión de A"),
                        (os.path.join(A, "sub", "c.txt"), "dentro"), (os.path.join(B, "a.txt"), "igual"),
                        (os.path.join(B, "b.txt"), "versión distinta de B")):
        with open(ruta, "w", encoding="utf-8") as f:
            f.write(texto)


class Host(QWidget, NubesRemotosMixin):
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
        if not texto or (isinstance(w, QLabel) and (w.wordWrap() or "\n" in texto or "<" in texto)):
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
    lay.addWidget(host.crear_tab_nubes())
    host.resize(1400, 800)
    host.show()
    esperar(lambda: hasattr(host, "nub_tabs"), 10)
    ctl, n = host._nubes_ctl, host.nub
    ex = n["explorar"]
    ex.izq.ir(Sitio(None, A))
    ex.der.ir(Sitio(None, B))
    esperar(lambda: ex.izq.tabla.topLevelItemCount() == 3 and ex.der.tabla.topLevelItemCount() == 2, 30)
    comprobar(ex.izq.tabla.topLevelItemCount() == 3, f"Explorar A: {ex.izq.tabla.topLevelItemCount()} elementos (esperados 3)")
    # Copia real por la cola: A\sub → B
    t = ctl.cola.anadir("copiar", [Origen(Sitio(None, os.path.join(A, "sub")), True)], Sitio(None, B))
    esperar(lambda: t.estado in (HECHA, ERRORES), 90)
    comprobar(t.estado == HECHA and os.path.isfile(os.path.join(B, "sub", "c.txt")),
              f"Transferencia: {t.estado} {t.errores[:2]}")
    # Comparar A con B
    cp = n["comparar"]
    cp.a.poner(Sitio(None, A), avisar=True)
    cp.b.poner(Sitio(None, B), avisar=True)
    cp.comparar()
    esperar(lambda: not cp._modo, 90)
    estados = {f.ruta: f.estado for f in cp.filas}
    comprobar(estados.get("a.txt") == K.IGUAL and estados.get("b.txt") == K.DISTINTO and estados.get("sub/c.txt") == K.IGUAL,
              f"Comparar: {estados}")
    for k in list(n):
        host.nub_tabs.setCurrentWidget(n[k])
        if k == "conexiones":
            n[k].anadir()
        esperar(segundos=0.5)
        for ancho in (1300, 1650):
            host.resize(ancho, 800)
            esperar(segundos=0.3)
            nombre = f"NUB_{k}_{ancho}{'_oscuro' if OSCURO else ''}"
            host.grab().save(os.path.join(SALIDA, nombre + ".png"))
            auditar(host, nombre)
        if k == "conexiones":
            n[k].cerrar_panel()
    # Borrar de B lo que se ve con «Ver: distinto» (b.txt), DE VERDAD
    host.nub_tabs.setCurrentWidget(cp)
    cp.ver.setCurrentIndex(cp.ver.findData(K.DISTINTO))
    comprobar(bool(host._nubes_export()), "exportación vacía en Comparar")
    CONFIRMAR["si"] = True
    cp.borrar("b")
    esperar(lambda: not cp._modo, 60)
    CONFIRMAR["si"] = False
    comprobar(not os.path.exists(os.path.join(B, "b.txt")) and os.path.exists(os.path.join(A, "b.txt"))
              and os.path.exists(os.path.join(B, "a.txt")), "Borrar de B: no quedó como se esperaba")
    comprobar(any(h[0] == "Comparar: borrar de B" and h[2] for h in historial), f"sin historial del borrado: {historial}")
    sueltas = [w for w in QApplication.topLevelWidgets() if id(w) not in antes and w is not host and w.isVisible()]
    comprobar(not sueltas, f"ventanas sueltas: {[type(w).__name__ for w in sueltas]}")
    comprobar(not os.path.exists(os.path.join(RAIZ, "NUBES")), "se creó NUBES en el proyecto")
    host._nubes_cerrar()
    host.close()
finally:
    rutas.usar_datos_de_prueba(None)
    shutil.rmtree(BASE, ignore_errors=True)

print("\n".join(problemas) if problemas else "SIN TEXTOS RECORTADOS")
print("\n".join("FALLO: " + f for f in fallos) if fallos else "COMPROBACIONES OK")
if avisos:
    print("AVISOS MOSTRADOS:\n  " + "\n  ".join(avisos))
print("historial:", historial)
print("capturas en", SALIDA)
