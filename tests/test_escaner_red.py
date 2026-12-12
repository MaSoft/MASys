# -*- coding: utf-8 -*-
"""5.8.0 · 📡 Escáner de red (operativa de MAScanRed integrada): motor copiado, memoria en una carpeta temporal,
orden de IP en las tablas, filtros, y la sección montada sin ventanas sueltas en claro y en oscuro.

    python -m unittest tests.test_escaner_red"""
import os
import shutil
import sys
import tempfile
import time
import unittest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")

from PyQt5.QtWidgets import QApplication, QMessageBox, QProgressBar, QVBoxLayout, QWidget  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)

from msys.domain.escaner_red import paths  # noqa: E402
from msys.domain.escaner_red.memoria import Memoria  # noqa: E402
from msys.domain.escaner_red.motor import clasificar, descubrir  # noqa: E402
from msys.domain.escaner_red.motor.descubrir import Equipo, Resultado  # noqa: E402


def _resultado(equipos, inicio=None):
    r = Resultado(rango="192.168.77.0/24", inicio=inicio or time.time())
    r.fin = r.inicio + 3
    r.equipos = equipos
    r.puerta_mac = "aa-bb-cc-00-00-01"
    return r


def _eq(ip, mac, nombre="", puerta=False, puertos=()):
    return Equipo(ip=ip, mac=mac, ms=2, nombre=nombre, tipo="Router" if puerta else "Ordenador",
                  puertos=list(puertos), es_puerta=puerta)


class TestMotor(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="masys_escaner_")
        paths.set_data_dir(self.tmp)

    def tearDown(self):
        paths.set_data_dir(None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_rutas_temporales_y_fabricantes_de_masys(self):
        self.assertTrue(paths.base_datos().startswith(self.tmp))
        self.assertTrue(paths.oui_path().endswith("oui_ieee.tsv.gz"))
        self.assertGreater(len(clasificar._cargar()), 30000)
        self.assertEqual(clasificar.fabricante("00:00:00:12:34:56"), "Xerox")

    def test_rango(self):
        self.assertEqual(len(descubrir.interpretar_rango("192.168.77.0/24")), 254)
        with self.assertRaises(ValueError):
            descubrir.interpretar_rango("no es un rango")

    def test_memoria_red_nueva_y_comparar(self):
        mem = Memoria()
        try:
            red, eid1, _al = mem.guardar(_resultado([_eq("192.168.77.1", "aa-bb-cc-00-00-01", "router", True),
                                                     _eq("192.168.77.10", "aa-bb-cc-00-00-10", "pc1")], time.time() - 60))
            red2, eid2, alertas = mem.guardar(_resultado([_eq("192.168.77.1", "aa-bb-cc-00-00-01", "router", True),
                                                          _eq("192.168.77.20", "aa-bb-cc-00-00-20", "pc2")]))
            self.assertEqual(red.id, red2.id, "la misma MAC de router = la misma red")
            self.assertEqual(len(mem.dispositivos(red.id)), 3)
            cambios = {c["cambio"] for c in mem.comparar(eid1, eid2)}
            self.assertIn("Nuevo", cambios)
            self.assertIn("Ya no está", cambios)
            self.assertTrue(any(a["tipo"] for a in alertas))
        finally:
            mem.cerrar()


class _Ajustes(dict):
    def value(self, k, d=None):
        return self.get(k, d)

    def setValue(self, k, v):
        self[k] = v


def _host(oscuro=False):
    from msys.ui.escaner_red import EscanerRedMixin

    class Host(QWidget, EscanerRedMixin):
        def __init__(self):
            super().__init__()
            self.avisos, self.historial = [], []
            self._proveedores_export = {}
            self.current_theme = "dark" if oscuro else "light"
            self.progress_bar = QProgressBar()

        def set_status(self, t):
            self.estado = t

        def _avisar(self, titulo, texto, icono=QMessageBox.Information):
            self.avisos.append(texto)

        def _confirmar_accion(self, titulo, texto, icono=QMessageBox.Question):
            return False

        def _registrar_historial(self, *a, **k):
            self.historial.append(a)

        def registrar_export(self, nombre, proveedor):
            self._proveedores_export[nombre] = proveedor

        def _actualizar_barra_exportacion(self):
            pass
    return Host()


class TestInterfaz(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="masys_escaner_ui_")
        paths.set_data_dir(self.tmp)

    def tearDown(self):
        paths.set_data_dir(None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_orden_ip_y_filtro(self):
        from msys.models.tabla_simple import TablaSimple
        from msys.ui.escaner_red_piezas import FiltroCombo, tabla_red
        m = TablaSimple(["IP"])
        vista, proxy = tabla_red(m, None, orden=(0, True))
        m.set_datos([["192.168.1.10"], ["192.168.1.2"], ["10.0.0.1"]])
        proxy.sort(0)
        self.assertEqual([proxy.index(i, 0).data() for i in range(3)], ["10.0.0.1", "192.168.1.2", "192.168.1.10"])
        f = FiltroCombo("Tipo")
        f.cargar({"Router": 1, "Ordenador": 3}, clasificar.TIPOS)
        self.assertTrue(f.acepta("Router"))
        f.poner("Ordenador")
        self.assertFalse(f.acepta("Router"))
        f.cargar({"Router": 1}, clasificar.TIPOS)        # el valor elegido desaparece → vuelve a «todos»
        self.assertTrue(f.acepta("Router"))

    def _montar(self, oscuro):
        mem = Memoria()
        mem.guardar(_resultado([_eq("192.168.77.1", "aa-bb-cc-00-00-01", "router", True, (80, 443)),
                                _eq("192.168.77.10", "aa-bb-cc-00-00-10", "pc1", puertos=(445, 3389))]))
        mem.cerrar()
        antes = {id(w) for w in QApplication.topLevelWidgets()}
        host = _host(oscuro)
        lay = QVBoxLayout(host)
        lay.addWidget(host.crear_tab_escaner_red())
        host.resize(1400, 800)
        host.show()
        for _ in range(20):
            app.processEvents()
        return host, antes

    def test_seccion_sin_ventanas_sueltas_y_datos(self):
        for oscuro in (False, True):
            host, antes = self._montar(oscuro)
            try:
                self.assertEqual(host.esr_tabs.count(), 11)
                for i in range(host.esr_tabs.count()):
                    host.esr_tabs.setCurrentIndex(i)
                    for _ in range(5):
                        app.processEvents()
                sueltas = [w for w in QApplication.topLevelWidgets()
                           if id(w) not in antes and w is not host and w.isVisible()]
                self.assertEqual(sueltas, [], f"ventanas sueltas: {[type(w).__name__ for w in sueltas]}")
                esc = host.esr["escaner"]
                self.assertEqual(esc.modelo.rowCount(), 2)
                self.assertEqual(host.esr["dispositivos"].modelo.rowCount(), 2)
                host.esr_tabs.setCurrentWidget(esc)
                self.assertEqual(len(host._escaner_red_export()[0][2]), 2)
                esc.tabla.selectRow(0)
                app.processEvents()
                self.assertTrue(esc.ficha.scroll.isVisible(), "la ficha del equipo elegido se ve")
                self.assertEqual(host.avisos, [])
            finally:
                host._escaner_red_cerrar()
                host.close()
                host.deleteLater()
                app.processEvents()


if __name__ == "__main__":
    unittest.main()
