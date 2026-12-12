# -*- coding: utf-8 -*-
"""5.9.0 · Pestañas de MAPermisos en 📂 Carpetas Compartidas: capturas en claro/oscuro, auditoría de textos recortados
y comprobaciones.

Monta la sección SOLA sobre una carpeta temporal con permisos de ejemplo. Copias, eventos y auditoría van a carpetas
temporales (nada al proyecto). Lee de verdad (solo lectura) los recursos compartidos, la actividad, la directiva de
auditoría, las cuentas y las unidades de este equipo. Las confirmaciones responden «No», salvo un alta «Copiar
permisos» que se aplica DE VERDAD sobre la carpeta temporal creada aquí.

Uso (desde la carpeta de MASYS):  python tests/capturas_servidor_archivos.py <salida> [--dark]
Debe terminar con «SIN TEXTOS RECORTADOS» y «COMPROBACIONES OK»."""
import os
import shutil
import sys
import tempfile
import time

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)
args = [a for a in sys.argv[1:] if not a.startswith("--")]
SALIDA = os.path.abspath(args[0]) if args else os.path.join(tempfile.gettempdir(), "msys_capturas_servidor")
OSCURO = "--dark" in sys.argv
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")

from PyQt5.QtCore import QThread, Qt  # noqa: E402
from PyQt5.QtGui import QFont, QFontMetrics  # noqa: E402
from PyQt5.QtWidgets import (QAbstractButton, QApplication, QCheckBox, QComboBox, QHeaderView, QLabel,  # noqa: E402
                             QMessageBox, QProgressBar, QPushButton, QTabBar, QVBoxLayout, QWidget)

app = QApplication(sys.argv)
app.setStyle("Fusion")
app.setFont(QFont("Segoe UI", 9))
from msys.widgets.delegates import DARK_STYLESHEET, LIGHT_STYLESHEET  # noqa: E402
app.setStyleSheet(DARK_STYLESHEET if OSCURO else LIGHT_STYLESHEET)

from msys.domain import permisos as dom  # noqa: E402
from msys.domain.servidor_archivos import paths as sa_paths  # noqa: E402
from msys.ui.permisos import PermisosMixin  # noqa: E402
from msys.ui.servidor_archivos import ServidorArchivosMixin  # noqa: E402
from msys.ui.shares import CompartidasMixin  # noqa: E402

BASE = tempfile.mkdtemp(prefix="msys_cap_sa_")
DATOS = os.path.join(BASE, "Datos")
COPIAS = os.path.join(BASE, "copias")
os.makedirs(COPIAS)
dom.carpeta_copias = lambda: COPIAS
sa_paths.set_data_dir(BASE)
problemas, avisos, historial, fallos = [], [], [], []
CONFIRMAR = {"si": False}


def preparar():
    for c in ("Contabilidad\\2025", "RRHH\\Nominas", "Publico", "Proyectos"):
        os.makedirs(os.path.join(DATOS, c))
    r = lambda x: os.path.join(DATOS, x)  # noqa: E731
    dom.escribir(r("Publico"), dom.con_entrada_nueva(dom.leer_descriptor(r("Publico")), dom.TODOS, True, dom.MODIFY, "OICI"))
    d = dom.con_herencia(dom.leer_descriptor(r("RRHH")), False, True)
    dom.escribir(r("RRHH"), dom.con_entrada_nueva(d, dom.USUARIOS, True, dom.READ_EXEC, "OICI"))
    dom.escribir(r("Proyectos"), dom.con_entrada_nueva(dom.leer_descriptor(r("Proyectos")), dom.USUARIOS, True, dom.MODIFY, "OICI"))


class _Ajustes(dict):
    def value(self, k, defecto=None, **_kw):
        return self.get(k, defecto)

    def setValue(self, k, v):
        self[k] = v


class Host(QWidget, CompartidasMixin, PermisosMixin, ServidorArchivosMixin):
    def __init__(self):
        super().__init__()
        self.worker = None
        self.progress_bar = QProgressBar()
        self._proveedores_export = {}
        self.settings = _Ajustes()
        self.current_theme = "dark" if OSCURO else "light"

    def set_status(self, t):
        self.ultimo_estado = t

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

    def analizar(self):
        pass

    def browse_path(self):
        pass

    def parar_analisis(self):
        pass

    def ejecutar_como_otro_usuario(self):
        pass


def esperar(segundos=120):
    import gc
    fin = time.time() + segundos
    while time.time() < fin:
        for _ in range(20):
            app.processEvents()
        if not any(o.isRunning() for o in gc.get_objects() if isinstance(o, QThread)):
            for _ in range(10):
                app.processEvents()
            return
        time.sleep(0.05)


def comprobar(cond, texto):
    if not cond:
        fallos.append(texto)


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
        if c.isVisible() and c.currentText() and not c.isEditable() and \
                QFontMetrics(c.font()).horizontalAdvance(c.currentText()) > c.width() - 26:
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
                if QFontMetrics(f).horizontalAdvance(b.tabText(i)) + 2 * 16 + 8 > b.tabRect(i).width():
                    problemas.append(f"{nombre}: pestaña '{b.tabText(i)}' cortada")


def captura(w, nombre):
    for _ in range(10):
        app.processEvents()
    w.grab().save(os.path.join(SALIDA, f"{nombre}{'_oscuro' if OSCURO else ''}.png"))
    auditar(w, nombre)


try:
    os.makedirs(SALIDA, exist_ok=True)
    preparar()
    antes = {id(w) for w in QApplication.topLevelWidgets()}
    host = Host()
    pagina = host.crear_tab_compartidas()
    lay = QVBoxLayout(host)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.addWidget(pagina)
    host.resize(1400, 780)
    host.show()
    host.perm_ruta.setText(DATOS)
    host._perm_leer()
    esperar()
    comprobar(host._perm_lec is not None, f"no se leyeron los permisos: {avisos}")
    tabs = host.compartidas_tabs
    sa = host._sa
    # Quién llega: Proyectos tiene Usuarios con Modificar
    sa["quien"].ir("Proyectos")
    comprobar(any(f["cuenta"].endswith("Usuarios") or f["cuenta"].endswith("Users") for f in sa["quien"].m_q.objetos()),
              "Quién llega: Usuarios no sale en Proyectos")
    sa["quien"].matriz()
    comprobar(sa["quien"].m_mat.rowCount() >= 4, "Matriz vacía")
    # Altas y bajas: copiar los permisos de Usuarios a Usuarios autentificados (DE VERDAD, en la carpeta temporal)
    alta = sa["altas"]
    alta.accion.setCurrentIndex(0)
    alta.origen.setText(dom.nombre_de_sid(dom.USUARIOS)[0])
    alta.destino.setText(dom.nombre_de_sid(dom.AUTENTICADOS)[0])
    alta.planificar()
    comprobar(len(alta.plan) >= 2, f"Altas: plan con {len(alta.plan)} cambios ({avisos[-1:] if avisos else ''})")
    for k in sa:
        tabs.setCurrentWidget(sa[k])
        esperar(180)
        for ancho in (1300, 1650):
            host.resize(ancho, 780)
            for i, sub in enumerate([sa[k]] if not hasattr(sa[k], "tabs") else list(range(sa[k].tabs.count()))):
                if hasattr(sa[k], "tabs"):
                    sa[k].tabs.setCurrentIndex(sub)
                    esperar(30)
                captura(host, f"SA_{k}_{i}_{ancho}")
    CONFIRMAR["si"] = True
    tabs.setCurrentWidget(alta)
    alta.aplicar()
    esperar(120)
    CONFIRMAR["si"] = False
    aut = dom.sid_canonico(dom.AUTENTICADOS)
    d = dom.leer_descriptor(os.path.join(DATOS, "Proyectos"))
    comprobar(any(dom.sid_canonico(x.sid) == aut for x in d.propias), "Altas: Usuarios autentificados no recibió el permiso")
    comprobar(any(h[0].startswith("Copiar de") and h[2] for h in historial), f"Altas: sin entrada en el historial {historial}")
    comprobar(any(f.endswith(dom.EXTENSION) for f in os.listdir(COPIAS)), "Altas: no se guardó la copia previa")
    # Exportación de la pestaña visible
    tabs.setCurrentWidget(sa["recursos"])
    sa["recursos"].tabs.setCurrentIndex(1)
    comprobar(bool(host._sa_export()), "Exportación vacía en Servidor SMB")
    sueltas = [w for w in QApplication.topLevelWidgets() if id(w) not in antes and w is not host and w.isVisible()]
    comprobar(not sueltas, f"ventanas sueltas: {[type(w).__name__ for w in sueltas]}")
    comprobar(not os.path.exists(os.path.join(RAIZ, "permisos_eventos.db")), "se creó permisos_eventos.db en el proyecto")
    print("recursos:", sa["recursos"].m_rec.rowCount(), "· sesiones:", sa["actividad"].m_s.rowCount(),
          "· cuentas:", sa["cuentas"].m.rowCount(), "· unidades:", sa["unidades"].m_u.rowCount(),
          "· eventos:", sa["auditoria"].m_e.rowCount())
    host.close()
finally:
    sa_paths.set_data_dir(None)
    shutil.rmtree(BASE, ignore_errors=True)

print("\n".join(problemas) if problemas else "SIN TEXTOS RECORTADOS")
print("\n".join("FALLO: " + f for f in fallos) if fallos else "COMPROBACIONES OK")
if avisos:
    print("AVISOS MOSTRADOS:\n  " + "\n  ".join(avisos))
print("historial:", historial)
print("capturas en", SALIDA)
