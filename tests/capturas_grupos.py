# -*- coding: utf-8 -*-
"""6.2.0 · «🗂️ Grupos y bloqueados» de Procesos y Servicios: capturas claro/oscuro, auditoría de textos recortados y
comprobaciones.

Procesos REALES: copia ping.exe a una carpeta temporal con un nombre propio, lo arranca, lo mete en un grupo, lo bloquea
(se finaliza DE VERDAD) y comprueba que «Aplicar el bloqueo» finaliza otra instancia. Servicios SIMULADOS (nunca se
tocan los del equipo): bloquear = Deshabilitado + detenido y quitar el bloqueo devuelve el tipo de inicio anterior.
Base de datos en una carpeta temporal. Exporta e importa el CSV del grupo.

Uso (desde la carpeta de MASYS):  python tests/capturas_grupos.py <salida> [--dark]
Debe terminar con «SIN TEXTOS RECORTADOS» y «COMPROBACIONES OK»."""
import os
import shutil
import subprocess
import sys
import tempfile
import time

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)
args = [a for a in sys.argv[1:] if not a.startswith("--")]
SALIDA = os.path.abspath(args[0]) if args else os.path.join(tempfile.gettempdir(), "msys_capturas_grupos")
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

from msys.collectors import ProcessManager  # noqa: E402
from msys.domain.grupos_proc_serv import GruposDB, leer_csv  # noqa: E402
from msys.models.rows import ServiceRow  # noqa: E402
from msys.ui import grupos_proc_serv as G  # noqa: E402

BASE = tempfile.mkdtemp(prefix="msys_cap_grp_")
EXE = "msys_prueba_bloqueo.exe"
avisos, historial, fallos, problemas = [], [], [], []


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



class ServiciosFalsos:
    def __init__(self):
        self.s = {"PruebaUno": ServiceRow("PruebaUno", "Servicio de prueba uno", "running", "auto"),
                  "PruebaDos": ServiceRow("PruebaDos", "Servicio de prueba dos", "stopped", "manual"),
                  "RpcSs": ServiceRow("RpcSs", "Llamada a procedimiento remoto (RPC)", "running", "auto")}

    def list_all_services(self):
        return [ServiceRow(r.name, r.display_name, r.status, r.startup_type) for r in self.s.values()]

    def set_startup_type(self, n, t):
        self.s[n].startup_type = t
        return True, "OK"

    def stop_service(self, n):
        self.s[n].status = "stopped"
        return True, "OK"

    def start_service(self, n):
        if self.s[n].startup_type == "disabled":
            return False, "deshabilitado"
        self.s[n].status = "running"
        return True, "OK"

    def restart_service(self, n):
        return self.start_service(n)


class Host(QWidget):
    def __init__(self):
        super().__init__()
        self.process_manager = ProcessManager()
        self.service_manager = ServiciosFalsos()

    def set_status(self, t):
        self.ultimo = t

    def _avisar(self, titulo, texto, icono=QMessageBox.Information):
        avisos.append(f"{titulo}: {texto[:200]}")

    def _confirmar_accion(self, titulo, texto, icono=QMessageBox.Question):
        return True

    def _registrar_historial(self, seccion, accion, objetivo, exito, detalle=""):
        historial.append((seccion, accion, exito, detalle))


def esperar(panel, segundos=30):
    fin = time.time() + segundos
    while time.time() < fin:
        app.processEvents()
        ocupados = [t for t in (getattr(panel, "_t_accion", None), getattr(panel, "_t_leer", None)) if t is not None and t.isRunning()]
        if not ocupados:
            break
        time.sleep(0.05)
    for _ in range(20):
        app.processEvents()


def comprobar(c, t):
    if not c:
        fallos.append(t)


def vivos():
    return [p for p in ProcessManager().list_all_processes() if p.name.lower() == EXE]


procs = []
try:
    os.makedirs(SALIDA, exist_ok=True)
    exe = os.path.join(BASE, EXE)
    shutil.copy(os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "System32", "PING.EXE"), exe)
    arrancar = lambda: procs.append(subprocess.Popen([exe, "-n", "120", "127.0.0.1"], stdout=subprocess.DEVNULL,  # noqa: E731
                                                     creationflags=subprocess.CREATE_NO_WINDOW))
    arrancar()
    time.sleep(1)
    host = Host()
    lay = QVBoxLayout(host)
    pp = G.PanelGrupos(host, "proceso", GruposDB("proceso", os.path.join(BASE, "p.db")))
    ps = G.PanelGrupos(host, "servicio", GruposDB("servicio", os.path.join(BASE, "s.db")))
    pest = G.piezas.pestanas()
    pest.addTab(pp, "⚙️ Procesos · Grupos")
    pest.addTab(ps, "🛠️ Servicios · Grupos")
    lay.addWidget(pest)
    host.resize(1400, 760)
    host.show()
    esperar(pp)
    comprobar(len(vivos()) == 1, f"no arrancó la prueba: {len(vivos())}")
    # ── Procesos: grupo, CSV, bloqueo real ──
    gid = pp.db.crear("Prueba", "Grupo de la prueba", G.COLORES[2])
    pp.db.anadir(gid, [EXE, "no_existe.exe"])
    pp._cargar_lista(gid)
    esperar(pp)
    filas = pp.modelo.filas()
    comprobar(any(f[0] == EXE and f[1] == "1" for f in filas), f"grupo: {filas}")
    csv_ruta = os.path.join(BASE, "grupo.csv")
    pp.db.exportar_csv(gid, csv_ruta)
    comprobar(leer_csv(csv_ruta, "proceso") == ("Prueba", "Grupo de la prueba", G.COLORES[2], ["msys_prueba_bloqueo.exe", "no_existe.exe"]),
              f"CSV: {leer_csv(csv_ruta, 'proceso')}")
    try:
        leer_csv(csv_ruta, "servicio")
        fallos.append("un CSV de procesos se aceptó como de servicios")
    except ValueError:
        pass
    pest.setCurrentWidget(pp)
    for ancho in (1300, 1650):
        host.resize(ancho, 760)
        esperar(pp, 1)
        n = f"GRP_proc_grupo_{ancho}{'_oscuro' if OSCURO else ''}"
        host.grab().save(os.path.join(SALIDA, n + ".png"))
        auditar(host, n)
    pp.bloquear(["explorer.exe"])  # protegido: no se bloquea
    esperar(pp)
    comprobar("explorer.exe" not in [n.lower() for n in pp.db.nombres_bloqueados()], "se bloqueó explorer.exe")
    pp.bloquear([EXE])
    esperar(pp)
    time.sleep(0.5)
    comprobar(EXE in pp.db.nombres_bloqueados() and not vivos(), f"bloquear no finalizó: {len(vivos())} vivos")
    arrancar()
    time.sleep(1)
    pp.aplicar_bloqueo()
    esperar(pp)
    time.sleep(0.5)
    comprobar(not vivos(), "Aplicar el bloqueo no finalizó la instancia nueva")
    esperar(pp)
    for ancho in (1300,):
        n = f"GRP_proc_bloqueados_{ancho}{'_oscuro' if OSCURO else ''}"
        host.grab().save(os.path.join(SALIDA, n + ".png"))
        auditar(host, n)
    # ── Servicios (simulados) ──
    pest.setCurrentWidget(ps)
    esperar(ps)
    sm = host.service_manager
    ps.bloquear(["RpcSs"])
    esperar(ps)
    comprobar(not ps.db.nombres_bloqueados() and sm.s["RpcSs"].status == "running", "se bloqueó un servicio crítico")
    ps.bloquear(["PruebaUno"])
    esperar(ps)
    comprobar(sm.s["PruebaUno"].startup_type == "disabled" and sm.s["PruebaUno"].status == "stopped",
              f"bloquear servicio: {sm.s['PruebaUno']}")
    sm.s["PruebaUno"].startup_type, sm.s["PruebaUno"].status = "auto", "running"  # alguien lo vuelve a poner
    ps.aplicar_bloqueo()
    esperar(ps)
    comprobar(sm.s["PruebaUno"].startup_type == "disabled" and sm.s["PruebaUno"].status == "stopped", "Aplicar el bloqueo (servicio)")
    n = f"GRP_serv_bloqueados_1300{'_oscuro' if OSCURO else ''}"
    host.resize(1300, 760)
    esperar(ps, 1)
    host.grab().save(os.path.join(SALIDA, n + ".png"))
    auditar(host, n)
    ps.tabla.selectRow(0)
    ps.quitar_bloqueo()
    esperar(ps)
    comprobar(sm.s["PruebaUno"].startup_type == "auto" and not ps.db.nombres_bloqueados(), f"quitar bloqueo: {sm.s['PruebaUno']}")
    g2 = ps.db.crear("Servicios de prueba")
    ps.db.anadir(g2, ["PruebaUno", "PruebaDos"])
    ps._cargar_lista(g2)
    ps.accion("start", ["PruebaUno", "PruebaDos"], "grupo")
    esperar(ps)
    comprobar(sm.s["PruebaUno"].status == "running" and sm.s["PruebaDos"].status == "running", "Iniciar todo")
    comprobar(bool(ps.tablas_export()), "exportación vacía")
    comprobar(not [h for h in historial if not h[2]], f"historial con fallos: {historial}")
    sueltas = [w for w in QApplication.topLevelWidgets() if w is not host and w.isVisible()]
    comprobar(not sueltas, f"ventanas sueltas: {[type(w).__name__ for w in sueltas]}")
    host.close()
finally:
    for p in procs:
        try:
            p.kill()
        except Exception:
            pass
    time.sleep(0.5)
    shutil.rmtree(BASE, ignore_errors=True)

print("\n".join(problemas) if problemas else "SIN TEXTOS RECORTADOS")
print("\n".join("FALLO: " + f for f in fallos) if fallos else "COMPROBACIONES OK")
if avisos:
    print("AVISOS MOSTRADOS:\n  " + "\n  ".join(avisos))
print("historial:", historial)
print("capturas en", SALIDA)
