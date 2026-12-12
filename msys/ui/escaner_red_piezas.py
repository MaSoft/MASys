# -*- coding: utf-8 -*-
"""Piezas de la sección 📡 Escáner de red (operativa de MAScanRed integrada en MASys, PyQt5 y estilo de MASys).

- Controlador: la memoria (msys/domain/escaner_red, copia propia del motor de MAScanRed), la red con la que se
  trabaja, el último escaneo (en segundo plano, se puede parar) y «conectado / desconectado» en vivo mientras la
  sección está a la vista.
- tabla_red(): QTableView como piezas.tabla, pero las IP se ordenan como números (192.168.1.2 antes que .10).
- FiltroCombo: desplegable «Todos» + cada valor con su recuento.
- Progreso: barra con texto y «⏹ Parar».
- MapaRed, PresenciaGrid y SerieChart: dibujados con QPainter, con los colores del tema de MASys.
- FichaEquipo: el panel de la derecha del Escáner y de Dispositivos.

La vigilancia programada (tarea de Windows que vigila con la app cerrada) es solo de la app MAScanRed."""

import ipaddress
import logging
import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional, Sequence, Set, Tuple

from PyQt5.QtCore import QObject, QPointF, QRectF, QRegExp, QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QBrush, QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPainterPath, QPen
from PyQt5.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu,
                             QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSizePolicy, QTableView,
                             QToolButton, QToolTip, QVBoxLayout, QWidget)

from msys.core import tareas
from msys.domain.escaner_red import acciones
from msys.domain.escaner_red.memoria import Memoria, Red, nombre_dispositivo
from msys.domain.escaner_red.motor import clasificar, descubrir, winnet
from msys.domain.escaner_red.motor.descubrir import Equipo, Resultado
from msys.models.table_models import _FechaAwareSortProxy
from msys.models.tabla_simple import TablaSimple
from msys.ui import piezas
from msys.widgets.delegates import _setup_header

log = logging.getLogger(__name__)

SECCION = "📡 Escáner de red"

EMOJI_TIPO = {"Router": "🌐", "Ordenador": "💻", "Servidor": "🗄️", "Impresora": "🖨️", "NAS": "💾", "Cámara": "📷",
              "Televisión": "📺", "Altavoz": "🔊", "Móvil o tableta": "📱", "Consola": "🎮", "Punto de acceso": "📶",
              "Domótica": "🏠", "Teléfono IP": "☎️", "Máquina virtual": "🧩", "Otro": "❔"}
COLOR_NIVEL = {"Crítico": "#dc2626", "Aviso": "#ca8a04", "Información": "#2563eb", "Correcto": "#16a34a"}
COLOR_CONEXION = {"Conectado": "#16a34a", "Desconectado": "#8a94a6"}


def fecha(ts) -> str:
    return time.strftime("%d/%m/%Y", time.localtime(ts)) if ts else ""


def hora(ts) -> str:
    return time.strftime("%H:%M", time.localtime(ts)) if ts else ""


def fecha_hora(ts) -> str:
    return time.strftime("%d/%m/%Y %H:%M", time.localtime(ts)) if ts else ""


# ── Tema (los dibujos siguen el claro/oscuro de MASys) ─────────────────────────
_CLARO = {"card": "#ffffff", "card2": "#eef1f6", "card3": "#dfe4ec", "border": "#d5dae3", "text": "#1a1a2e",
          "faint": "#8a94a6", "accent": "#3498db"}
_OSCURO = {"card": "#262837", "card2": "#2c2e40", "card3": "#3a3d55", "border": "#3d4057", "text": "#e6e8ef",
           "faint": "#8a94a6", "accent": "#3498db"}


def es_oscuro(w: QWidget) -> bool:
    ventana = w.window() if w is not None else None
    return getattr(ventana, "current_theme", "light") == "dark"


def color(w: QWidget, nombre: str) -> QColor:
    return QColor((_OSCURO if es_oscuro(w) else _CLARO)[nombre])


def _alpha(c: QColor, a: int) -> QColor:
    c = QColor(c)
    c.setAlpha(a)
    return c


# ── Controlador ────────────────────────────────────────────────────────────────
class Controlador(QObject):
    escaneo_empieza = pyqtSignal(str)
    escaneo_avanza = pyqtSignal(int, str)
    escaneo_terminado = pyqtSignal(object)          # Resultado o None si falló
    red_cambiada = pyqtSignal(object)               # Red o None
    datos_cambiados = pyqtSignal()                  # alias, anotaciones, alertas…
    alertas_nuevas = pyqtSignal(list)
    ir_a = pyqtSignal(str, str)                     # pestaña, IP
    conexion_cambiada = pyqtSignal()
    _vivo_hecho = pyqtSignal(object)

    def __init__(self, host, cfg, memoria: Optional[Memoria] = None):
        super().__init__()
        self.host = host
        self.cfg = cfg
        self.mem = memoria or Memoria()
        self.resultado: Optional[Resultado] = None
        self.escaneo_id: Optional[int] = None
        self.resultado_red: Optional[int] = None
        self._tarea: Optional[tareas.Tarea] = None
        self.error = ""
        self.red: Optional[Red] = None
        rid = int(cfg.get("red_actual") or 0)
        if rid:
            self.red = self.mem.red(rid)
        if self.red is None:
            redes = self.mem.redes()
            self.red = redes[0] if redes else None
        self.conexion: Dict[str, bool] = {}
        self._vivo_activo = False
        self._t_vivo = QTimer(self)
        self._t_vivo.timeout.connect(self.comprobar_conexion)
        self._vivo_hecho.connect(self._vivo_recibido)
        self.vista = None                         # widget de la sección: «en vivo» solo mientras se ve

    # ── red actual ──
    def usar_red(self, red_id: int):
        red = self.mem.red(red_id)
        if red is None:
            return
        self.red = red
        self.cfg.set("red_actual", red.id)
        if self.resultado_red != red.id:
            self.resultado, self.escaneo_id, self.resultado_red = None, None, None
        self.conexion = {}
        self.red_cambiada.emit(red)
        QTimer.singleShot(300, self.comprobar_conexion)

    def refrescar_red(self):
        if self.red is not None:
            self.red = self.mem.red(self.red.id)
        self.red_cambiada.emit(self.red)

    # ── escaneo ──
    @property
    def escaneando(self) -> bool:
        return self._tarea is not None and self._tarea.isRunning()

    def escanear(self, rango: str, profundo: Optional[bool] = None) -> bool:
        if self.escaneando:
            return False
        profundo = self.cfg.get("profundo") if profundo is None else profundo
        esc = descubrir.Escaner(rango, bool(profundo), self.cfg.get("comunidad_snmp") or "public",
                                int(self.cfg.get("hilos") or 128), bool(self.cfg.get("usar_npcap")))
        self.cfg.recordar_rango(rango)
        self.escaneo_empieza.emit(rango)

        def trabajo():
            res = esc.ejecutar(lambda n, x: t.progreso.emit(int(n), str(x)), t.debe_parar)
            red, eid, alertas = self.mem.guardar(res)
            return res, red, eid, alertas
        t = tareas.Tarea(trabajo)
        t.progreso.connect(self.escaneo_avanza.emit)
        t.ok.connect(self._hecho)
        t.error.connect(self._fallo)
        self._tarea = t
        t.start()
        return True

    def parar(self):
        if self._tarea is not None:
            self._tarea.parar()

    def _hecho(self, r):
        res, red, eid, alertas = r
        self.error = ""
        self.resultado, self.escaneo_id, self.resultado_red = res, eid, red.id
        cambia = self.red is None or self.red.id != red.id
        self.red = red
        self.cfg.set("red_actual", red.id)
        if cambia:
            self.red_cambiada.emit(red)
        self.escaneo_terminado.emit(res)
        self.datos_cambiados.emit()
        if alertas:
            self.alertas_nuevas.emit(alertas)
        QTimer.singleShot(300, self.comprobar_conexion)

    def _fallo(self, msg: str):
        self.error = msg
        self.escaneo_terminado.emit(None)
        self.host._avisar(SECCION, f"No se pudo completar el escaneo:\n\n{msg}")

    # ── equipos del último escaneo (de esta sesión o de la memoria) ──
    def equipos_actuales(self) -> List[Equipo]:
        if self.resultado is not None and self.red is not None and self.resultado_red == self.red.id:
            return list(self.resultado.equipos)
        if self.red is None:
            return []
        ult = self.mem.ultimo_escaneo(self.red.id)
        if not ult:
            return []
        salida = []
        disp = {d["clave"]: d for d in self.mem.dispositivos(self.red.id)}
        for v in self.mem.vistos(ult["id"]):
            d = v["datos"] or {}
            info = disp.get(v["clave"], {})
            salida.append(Equipo(ip=v["ip"], mac=v["mac"], ms=v["ms"], nombre=v["nombre"], tipo=v["tipo"],
                                 puertos=v["puertos"], nombres=d.get("nombres", {}), grupo=d.get("grupo", ""),
                                 web=d.get("web", {}), smb=d.get("smb", {}), upnp=d.get("upnp", {}),
                                 snmp=d.get("snmp", ""), servicios_mdns=d.get("servicios_mdns", []),
                                 metodos=d.get("metodos", []), ttl=d.get("ttl", 0), es_puerta=d.get("es_puerta", False),
                                 es_este=d.get("es_este", False), macs_extra=d.get("macs_extra", []),
                                 fabricante=info.get("fabricante", ""), so=info.get("so", ""),
                                 modelo=info.get("modelo", ""), mac_privada=bool(info.get("mac_privada"))))
        salida.sort(key=lambda e: orden_ip(e.ip))
        return salida

    def anotaciones(self) -> Dict[str, dict]:
        return self.mem.anotaciones(self.red.id) if self.red else {}

    def clave_por_ip(self, ip: str) -> str:
        ip = (ip or "").strip()
        if not ip:
            return ""
        for e in self.equipos_actuales():
            if e.ip == ip:
                return e.clave
        if self.red is not None:
            for d in self.mem.dispositivos(self.red.id):
                if d["ultima_ip"] == ip:
                    return d["clave"]
        return ""

    def alias_de(self, clave: str) -> str:
        return (self.anotaciones().get(clave) or {}).get("alias") or ""

    def poner_alias(self, clave: str, alias: str):
        if self.red is None or not clave:
            return
        self.mem.editar_dispositivo(self.red.id, clave, alias=(alias or "").strip())
        self.datos_cambiados.emit()

    # ── conectado / desconectado en vivo (solo con la sección a la vista) ──
    def aplicar_vivo(self):
        v = self.cfg.get("vivo_segundos")
        seg = 60 if v is None else int(v or 0)
        self._t_vivo.stop()
        if seg > 0:
            self._t_vivo.start(seg * 1000)
            QTimer.singleShot(1500, self.comprobar_conexion)
        elif self.conexion:
            self.conexion = {}
            self.conexion_cambiada.emit()

    def estado_conexion(self, clave: str) -> str:
        v = self.conexion.get(clave)
        return "" if v is None else ("Conectado" if v else "Desconectado")

    def comprobar_conexion(self):
        if self._vivo_activo or self.escaneando or self.red is None or not self._t_vivo.isActive():
            return
        if self.vista is not None and not self.vista.isVisible():
            return
        try:
            adaptadores = winnet.adaptadores()
        except OSError:
            adaptadores = []
        redes, propias = [], set()
        for a in adaptadores:
            try:
                redes.append(ipaddress.ip_network(a.red, strict=False))
                propias.add(a.ip)
            except ValueError:
                continue
        objetivos = []
        for d in self.mem.dispositivos(self.red.id):
            ip = d["ultima_ip"] or ""
            try:
                dir_ip = ipaddress.ip_address(ip)
            except ValueError:
                continue
            if any(dir_ip in r for r in redes):
                objetivos.append((d["clave"], ip, d["mac"] or "", ip in propias))
        if not objetivos:
            if self.conexion:
                self.conexion = {}
                self.conexion_cambiada.emit()
            return
        self._vivo_activo = True
        threading.Thread(target=self._vivo_trabajo, args=(self.red.id, objetivos), daemon=True).start()

    def _vivo_trabajo(self, red_id: int, objetivos: list):
        try:
            with ThreadPoolExecutor(max_workers=32) as ex:
                res = dict(zip([o[0] for o in objetivos], ex.map(_conectado, objetivos)))
        except Exception:
            log.exception("Comprobación de conexión")
            res = None
        self._vivo_hecho.emit((red_id, res))

    def _vivo_recibido(self, r):
        self._vivo_activo = False
        red_id, res = r
        if res is None or self.red is None or self.red.id != red_id:
            return
        if res != self.conexion:
            self.conexion = res
            self.conexion_cambiada.emit()

    def cerrar(self):
        self._t_vivo.stop()
        self.parar()
        try:
            self.mem.cerrar()
        except Exception:
            pass


def _mac_norm(m: str) -> str:
    return (m or "").replace("-", "").replace(":", "").lower()


def _conectado(objetivo) -> bool:
    """En la red local manda el ARP: si responde otra MAC en esa IP, el equipo no está ahí."""
    _clave, ip, mac, propio = objetivo
    if propio:
        return True
    try:
        m = winnet.arp(ip)
        if m:
            return not mac or _mac_norm(m) == _mac_norm(mac)
        if mac:
            return False
        return winnet.ping(ip, 700).ok
    except Exception:
        return False


# ── Tablas con orden de IP ─────────────────────────────────────────────────────
_RE_IP = re.compile(r"^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$")


def orden_ip(ip: str) -> tuple:
    m = _RE_IP.match((ip or "").strip())
    return tuple(int(x) for x in m.groups()) if m else (999,)


class _ProxyRed(_FechaAwareSortProxy):
    """Orden de MASys (fechas, números) + IP como números."""

    def lessThan(self, left, right):
        modelo = self.sourceModel()
        if modelo is not None:
            a = str(modelo.data(left, Qt.DisplayRole) or "")
            b = str(modelo.data(right, Qt.DisplayRole) or "")
            ma, mb = _RE_IP.match(a), _RE_IP.match(b)
            if ma and mb:
                return orden_ip(a) < orden_ip(b)
            if a.endswith(" ms") and b.endswith(" ms"):
                try:
                    return float(a[:-3].replace(",", ".")) < float(b[:-3].replace(",", "."))
                except ValueError:
                    pass
        return super().lessThan(left, right)


def tabla_red(modelo: TablaSimple, padre, columna_ancha: int = 0, busqueda: Optional[QLineEdit] = None,
              orden: Tuple[int, bool] = (-1, True)):
    """Como piezas.tabla, con el orden de IP."""
    proxy = _ProxyRed(padre)
    proxy.setSourceModel(modelo)
    proxy.setFilterCaseSensitivity(Qt.CaseInsensitive)
    proxy.setFilterKeyColumn(-1)
    vista = QTableView()
    vista.setModel(proxy)
    vista.setAlternatingRowColors(True)
    vista.setSelectionBehavior(QTableView.SelectRows)
    vista.setSelectionMode(QTableView.SingleSelection)
    vista.verticalHeader().setVisible(False)
    vista.setSortingEnabled(True)
    columna, ascendente = orden
    vista.sortByColumn(columna, Qt.AscendingOrder if ascendente else Qt.DescendingOrder)
    vista.setWordWrap(False)
    _setup_header(vista, len(modelo.HEADERS), stretch_col=columna_ancha)
    ajustar = lambda: piezas._ancho_minimo_cabeceras(vista, modelo, columna_ancha)  # noqa: E731
    modelo.modelReset.connect(lambda: QTimer.singleShot(0, ajustar))
    vista.installEventFilter(piezas._AlMostrar(ajustar, vista))
    if busqueda is not None:
        busqueda.textChanged.connect(
            lambda t: proxy.setFilterRegExp(QRegExp(t, Qt.CaseInsensitive, QRegExp.FixedString)))
    return vista, proxy


def objeto_en(tabla: QTableView, proxy, modelo: TablaSimple, indice=None):
    if indice is None:
        sel = tabla.selectionModel()
        filas = sel.selectedRows() if sel is not None else []
        if not filas:
            return None
        indice = filas[0]
    if not indice.isValid():
        return None
    return modelo.objeto(proxy.mapToSource(indice).row())


def busqueda(texto: str = "🔍 Buscar…") -> QLineEdit:
    b = QLineEdit()
    b.setPlaceholderText(texto)
    b.setClearButtonEnabled(True)
    b.setMinimumWidth(160)
    return b


# ── Filtro desplegable con recuentos ───────────────────────────────────────────
class FiltroCombo(QComboBox):
    """«Tipo: todos (12)» + «Router (1)»… Cambiar = señal cambiado."""
    cambiado = pyqtSignal()

    def __init__(self, nombre: str):
        super().__init__()
        self.nombre = nombre
        self.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.currentIndexChanged.connect(lambda _i: self.cambiado.emit())
        self.cargar({})

    def cargar(self, cuentas: Dict[str, int], orden: Optional[Sequence[str]] = None):
        actual = self.currentData()
        self.blockSignals(True)
        self.clear()
        self.addItem(f"{self.nombre}: todos ({sum(cuentas.values())})", None)
        claves = [k for k in (orden or []) if k in cuentas] + sorted(k for k in cuentas if k not in (orden or []))
        for k in claves:
            self.addItem(f"{k} ({cuentas[k]})", k)
        i = self.findData(actual) if actual is not None else 0
        self.setCurrentIndex(max(0, i))
        piezas.ajustar_combo(self)
        self.blockSignals(False)
        if actual is not None and i < 0:
            self.cambiado.emit()

    def acepta(self, valor) -> bool:
        v = self.currentData()
        return v is None or v == valor

    def poner(self, valor):
        i = self.findData(valor)
        if i >= 0:
            self.setCurrentIndex(i)


# ── Progreso ───────────────────────────────────────────────────────────────────
class Progreso(QWidget):
    parar = pyqtSignal()

    def __init__(self):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self.texto = QLabel("")
        self.texto.setObjectName("mutedInfoLabel")
        self.barra = QProgressBar()
        self.barra.setRange(0, 100)
        self.barra.setTextVisible(True)
        self.barra.setFixedWidth(260)
        self.b_parar = piezas.boton("⏹ Parar", "danger", self.parar.emit)
        lay.addWidget(self.texto, 1)
        lay.addWidget(self.barra)
        lay.addWidget(self.b_parar)
        self.hide()

    def empezar(self, texto: str, total: int = 100, se_puede_parar: bool = True):
        """total = 0: barra en movimiento sin final conocido (el avance llega en número de elementos)."""
        self.texto.setText("⏳ " + texto)
        self.barra.setRange(0, max(0, int(total)))
        self.barra.setValue(0)
        self.b_parar.setEnabled(True)
        self.b_parar.setVisible(se_puede_parar)
        self.show()

    def avanzar(self, n: int, texto: str = ""):
        if self.barra.maximum() > 0:
            self.barra.setValue(max(0, min(self.barra.maximum(), int(n))))
        if texto:
            self.texto.setText("⏳ " + texto)

    def terminar(self):
        self.hide()


# ── Menú de equipo (alias y copiar IP) ─────────────────────────────────────────
def menu_equipo(tabla: QTableView, proxy, modelo: TablaSimple, ctl: Controlador, ip_de, extra=None):
    """Clic derecho en una fila de equipo. ip_de(objeto) -> IP; extra(menú, objeto) añade lo propio."""
    tabla.setContextMenuPolicy(Qt.CustomContextMenu)

    def abrir(pos):
        obj = objeto_en(tabla, proxy, modelo, tabla.indexAt(pos))
        if obj is None:
            return
        ip = ip_de(obj) or ""
        clave = ctl.clave_por_ip(ip)
        m = QMenu(tabla)
        if clave:
            actual = ctl.alias_de(clave)
            m.addAction("✏️ Cambiar alias…" if actual else "✏️ Poner alias…",
                        lambda: pedir_alias(ctl, clave, actual, ip))
            if actual:
                m.addAction("✕ Quitar alias", lambda: ctl.poner_alias(clave, ""))
        if ip:
            m.addAction("📋 Copiar IP", lambda: QGuiApplication.clipboard().setText(ip))
        if extra is not None:
            extra(m, obj)
        if m.actions():
            m.exec_(tabla.viewport().mapToGlobal(pos))
    tabla.customContextMenuRequested.connect(abrir)


def pedir_alias(ctl: Controlador, clave: str, actual: str, ip: str):
    from PyQt5.QtWidgets import QDialog, QInputDialog
    dlg = QInputDialog(ctl.host)
    dlg.setWindowFlags(dlg.windowFlags() & ~Qt.WindowContextHelpButtonHint)
    dlg.setWindowTitle("Alias del equipo")
    dlg.setLabelText(f"Nombre para reconocerlo{(' (' + ip + ')') if ip else ''}")
    dlg.setTextValue(actual)
    if dlg.exec_() == QDialog.Accepted:
        ctl.poner_alias(clave, dlg.textValue())


def texto_conexion(ctl: Controlador, ip: str) -> str:
    est = ctl.estado_conexion(ctl.clave_por_ip(ip)) if ip else ""
    return est or "—"


# ── Mapa de la red ─────────────────────────────────────────────────────────────
class MapaRed(QWidget):
    """El router en el centro y los equipos alrededor, agrupados por tipo. Rueda = zoom, arrastrar = mover,
    clic = elegir, clic derecho = alias. Nuevos con halo naranja, críticos con anillo rojo, punto verde/gris =
    conectado/desconectado."""
    elegido = pyqtSignal(str)
    menu = pyqtSignal(str, object)

    NODO = 40

    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self.setMinimumSize(420, 320)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.equipos: List[dict] = []
        self.sel = ""
        self.zoom = 1.0
        self.desplazamiento = QPointF(0, 0)
        self._arrastre: Optional[QPointF] = None
        self._movido = False
        self._pos: Dict[str, QPointF] = {}
        self.conexion: Dict[str, bool] = {}

    def cargar(self, equipos: List[dict]):
        self.equipos = equipos
        self._colocar()
        self.update()

    def poner_conexion(self, conexion: Dict[str, bool]):
        self.conexion = dict(conexion or {})
        self.update()

    def elegir(self, clave: str):
        self.sel = clave
        self.update()

    def ajustar(self):
        self.zoom = 1.0
        self.desplazamiento = QPointF(0, 0)
        self.update()

    def _colocar(self):
        self._pos = {}
        centro = [e for e in self.equipos if e.get("puerta")]
        resto = [e for e in self.equipos if not e.get("puerta")]
        orden_tipo = {t: i for i, t in enumerate(clasificar.COLOR_TIPO)}
        resto.sort(key=lambda e: (orden_tipo.get(e.get("tipo") or "Otro", 99), orden_ip(e["ip"])))
        for e in centro:
            self._pos[e["clave"]] = QPointF(0, 0)
        if not resto:
            return
        separacion, radio, i = 92.0, 170.0, 0
        while i < len(resto):
            cabe = max(6, int(2 * math.pi * radio / separacion))
            trozo = resto[i:i + cabe]
            n = len(trozo)
            giro = (0.5 if (i // max(cabe, 1)) % 2 else 0.0) * (2 * math.pi / max(n, 1))
            for k, e in enumerate(trozo):
                a = -math.pi / 2 + giro + 2 * math.pi * k / n
                self._pos[e["clave"]] = QPointF(radio * math.cos(a), radio * math.sin(a))
            i += cabe
            radio += 120.0

    def _a_pantalla(self, p: QPointF) -> QPointF:
        c = QPointF(self.width() / 2, self.height() / 2 + 10) + self.desplazamiento
        return c + p * self._escala()

    def _escala(self) -> float:
        if not self._pos:
            return self.zoom
        r = max((math.hypot(p.x(), p.y()) for p in self._pos.values()), default=0) + 70
        base = min(1.0, (min(self.width(), self.height() - 30) / 2) / max(r, 1))
        return max(0.35, base) * self.zoom

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), color(self, "card"))
        if not self.equipos:
            p.setPen(color(self, "faint"))
            p.drawText(self.rect(), Qt.AlignCenter, "Escanea la red para ver el mapa")
            return
        esc = self._escala()
        nodo = self.NODO * max(0.75, min(1.25, esc))
        centro_clave = next((e["clave"] for e in self.equipos if e.get("puerta")), None)
        centro = self._a_pantalla(QPointF(0, 0))
        p.setPen(QPen(color(self, "border"), 1.2))
        for e in self.equipos:
            if e["clave"] != centro_clave and e["clave"] in self._pos:
                p.drawLine(centro, self._a_pantalla(self._pos[e["clave"]]))
        if centro_clave is None:
            p.setBrush(color(self, "card2"))
            p.setPen(QPen(color(self, "border"), 1.5))
            p.drawEllipse(centro, nodo * 0.45, nodo * 0.45)
        fuente = QFont(self.font())
        fuente.setPointSizeF(max(7.0, 8.6 * min(1.15, esc + 0.1)))
        fm = QFontMetrics(fuente)
        emoji = QFont("Segoe UI Emoji")
        emoji.setPointSizeF(max(8.0, 11.0 * min(1.15, esc + 0.1)))
        for e in self.equipos:
            if e["clave"] not in self._pos:
                continue
            c = self._a_pantalla(self._pos[e["clave"]])
            tipo = e.get("tipo") or "Otro"
            r = nodo / 2 * (1.25 if e["clave"] == centro_clave else 1.0)
            if e.get("nuevo"):
                p.setPen(Qt.NoPen)
                p.setBrush(_alpha(QColor("#f59e0b"), 70))
                p.drawEllipse(c, r + 9, r + 9)
            if e["clave"] == self.sel:
                p.setPen(QPen(color(self, "accent"), 3))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(c, r + 5, r + 5)
            p.setPen(QPen(QColor("#dc2626"), 3) if e.get("critico") else Qt.NoPen)
            p.setBrush(QColor(clasificar.COLOR_TIPO.get(tipo, "#8a909a")))
            p.drawEllipse(c, r, r)
            p.setFont(emoji)
            p.setPen(QColor("#ffffff"))
            p.drawText(QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r), Qt.AlignCenter, EMOJI_TIPO.get(tipo, "❔"))
            vivo = self.conexion.get(e["clave"])
            if vivo is not None:
                p.setPen(QPen(color(self, "card"), 2))
                p.setBrush(QColor("#16a34a" if vivo else "#8a94a6"))
                p.drawEllipse(QPointF(c.x() + r * 0.72, c.y() - r * 0.72), 6, 6)
            nombre = e.get("nombre") or "Sin nombre"
            if e.get("este"):
                nombre += " (este equipo)"
            p.setFont(fuente)
            caja = QRectF(c.x() - 75, c.y() + r + 3, 150, fm.height())
            p.setPen(color(self, "text"))
            p.drawText(caja, Qt.AlignHCenter | Qt.AlignTop, fm.elidedText(nombre, Qt.ElideRight, 150))
            p.setPen(color(self, "faint"))
            p.drawText(caja.translated(0, fm.height()), Qt.AlignHCenter | Qt.AlignTop, e["ip"])
        self._leyenda(p)

    def _leyenda(self, p: QPainter):
        tipos: Dict[str, int] = {}
        for e in self.equipos:
            t = e.get("tipo") or "Otro"
            tipos[t] = tipos.get(t, 0) + 1
        f = QFont(self.font())
        f.setPointSizeF(8.5)
        p.setFont(f)
        fm = QFontMetrics(f)
        x, y = 14, 14
        filas = sorted(tipos.items(), key=lambda kv: -kv[1])
        extras = ([("Nuevo", "#f59e0b")] if any(e.get("nuevo") for e in self.equipos) else []) + \
                 ([("Crítico", "#dc2626")] if any(e.get("critico") for e in self.equipos) else [])
        vivos = [self.conexion.get(e["clave"]) for e in self.equipos]
        puntos = ([("Conectado", "#16a34a")] if True in vivos else []) + \
                 ([("Desconectado", "#8a94a6")] if False in vivos else [])
        alto = (len(filas) + len(extras) + len(puntos)) * (fm.height() + 3) + 12
        anchos = [fm.horizontalAdvance(f"{t}  {n}") for t, n in filas] + \
                 [fm.horizontalAdvance(t) for t, _c in extras + puntos]
        p.setPen(QPen(color(self, "border"), 1))
        p.setBrush(_alpha(color(self, "card"), 235))
        p.drawRoundedRect(QRectF(x - 6, y - 6, max(anchos or [60]) + 36, alto), 8, 8)
        yy = y
        for t, n in filas:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(clasificar.COLOR_TIPO.get(t, "#8a909a")))
            p.drawEllipse(QPointF(x + 6, yy + fm.height() / 2), 5, 5)
            p.setPen(color(self, "text"))
            p.drawText(QPointF(x + 18, yy + fm.ascent()), f"{t}  {n}")
            yy += fm.height() + 3
        for t, c in extras:
            p.setPen(QPen(QColor(c), 2.5))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(x + 6, yy + fm.height() / 2), 5, 5)
            p.setPen(color(self, "text"))
            p.drawText(QPointF(x + 18, yy + fm.ascent()), t)
            yy += fm.height() + 3
        for t, c in puntos:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(c))
            p.drawEllipse(QPointF(x + 6, yy + fm.height() / 2), 4, 4)
            p.setPen(color(self, "text"))
            p.drawText(QPointF(x + 18, yy + fm.ascent()), t)
            yy += fm.height() + 3

    def contextMenuEvent(self, ev):
        e = self._en(QPointF(ev.pos()))
        if e:
            self.sel = e["clave"]
            self.update()
            self.menu.emit(e["clave"], ev.globalPos())

    def _en(self, pos: QPointF) -> Optional[dict]:
        r = self.NODO * max(0.75, min(1.25, self._escala())) / 2 + 4
        for e in reversed(self.equipos):
            q = self._pos.get(e["clave"])
            if q is not None:
                c = self._a_pantalla(q)
                if math.hypot(c.x() - pos.x(), c.y() - pos.y()) <= r:
                    return e
        return None

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self._arrastre = QPointF(ev.pos())
            self._movido = False

    def mouseMoveEvent(self, ev):
        pos = QPointF(ev.pos())
        if self._arrastre is not None and ev.buttons() & Qt.LeftButton:
            d = pos - self._arrastre
            if abs(d.x()) + abs(d.y()) > 3:
                self._movido = True
            self.desplazamiento += d
            self._arrastre = pos
            self.update()
            return
        e = self._en(pos)
        self.setCursor(Qt.PointingHandCursor if e else Qt.ArrowCursor)
        if e:
            QToolTip.showText(ev.globalPos(), e.get("detalle") or e.get("nombre") or e["ip"], self)
        else:
            QToolTip.hideText()

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.LeftButton and not self._movido:
            e = self._en(QPointF(ev.pos()))
            if e:
                self.sel = e["clave"]
                self.update()
                self.elegido.emit(e["clave"])
        self._arrastre = None

    def wheelEvent(self, ev):
        paso = 1.12 if ev.angleDelta().y() > 0 else 1 / 1.12
        self.zoom = max(0.4, min(3.0, self.zoom * paso))
        self.update()


# ── Presencia por horas ────────────────────────────────────────────────────────
class PresenciaGrid(QWidget):
    """Filas = equipos, columnas = horas. Verde = conectado; gris = se miró y no estaba; rayado = no se miró."""
    elegido = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.filas: List[Tuple[str, str, Set[int]]] = []
        self.miradas: Set[int] = set()
        self.inicio = 0
        self.horas = 24
        self.alto_fila = 22
        self.izq = 190
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)

    def cargar(self, filas, miradas: Set[int], inicio: int, horas: int):
        self.filas, self.miradas, self.inicio, self.horas = filas, miradas, inicio, horas
        self.setMinimumHeight(40 + max(1, len(filas)) * self.alto_fila + 8)
        self.updateGeometry()
        self.update()

    def sizeHint(self):
        return QSize(800, 40 + max(1, len(self.filas)) * self.alto_fila + 8)

    def _celda(self) -> float:
        return max(4.0, (self.width() - self.izq - 12) / max(1, self.horas))

    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), color(self, "card"))
        f = QFont(self.font())
        f.setPointSizeF(8.5)
        p.setFont(f)
        fm = QFontMetrics(f)
        w = self._celda()
        top = 34
        dia_anterior = None
        for h in range(self.horas):
            lt = time.localtime(self.inicio + h * 3600)
            x = self.izq + h * w
            if lt.tm_yday != dia_anterior:
                dia_anterior = lt.tm_yday
                p.setPen(QPen(color(self, "border"), 1))
                p.drawLine(QPointF(x, 4), QPointF(x, top + len(self.filas) * self.alto_fila))
                p.setPen(color(self, "text"))
                p.drawText(QPointF(x + 3, 14), time.strftime("%d/%m", lt))
            if w >= 14 or lt.tm_hour % 6 == 0:
                p.setPen(color(self, "faint"))
                p.drawText(QRectF(x, 16, max(w, 18), 14), Qt.AlignLeft, f"{lt.tm_hour:02d}")
        verde = QColor("#16a34a")
        vacio = _alpha(color(self, "card3"), 160)
        rayado = QBrush(_alpha(color(self, "faint"), 70), Qt.BDiagPattern)
        for i, (_clave, nombre, horas) in enumerate(self.filas):
            y = top + i * self.alto_fila
            if i % 2:
                p.fillRect(QRectF(0, y, self.width(), self.alto_fila), _alpha(color(self, "card2"), 140))
            p.setPen(color(self, "text"))
            p.drawText(QRectF(8, y, self.izq - 14, self.alto_fila), Qt.AlignVCenter,
                       fm.elidedText(nombre, Qt.ElideRight, self.izq - 14))
            for h in range(self.horas):
                r = QRectF(self.izq + h * w + 0.5, y + 4, max(1.0, w - 1), self.alto_fila - 8)
                if h in horas:
                    p.fillRect(r, verde)
                elif h in self.miradas:
                    p.fillRect(r, vacio)
                else:
                    p.fillRect(r, rayado)
        if not self.filas:
            p.setPen(color(self, "faint"))
            p.drawText(self.rect(), Qt.AlignCenter, "Sin datos de presencia")

    def mouseMoveEvent(self, ev):
        i = int((ev.pos().y() - 34) // self.alto_fila)
        h = int((ev.pos().x() - self.izq) // self._celda())
        if 0 <= i < len(self.filas) and 0 <= h < self.horas:
            t = self.inicio + h * 3600
            estado = "Conectado" if h in self.filas[i][2] else "No estaba" if h in self.miradas else "No se miró"
            QToolTip.showText(ev.globalPos(), f"{self.filas[i][1]}\n{time.strftime('%d/%m/%Y %H:00', time.localtime(t))}"
                                              f" · {estado}", self)
        else:
            QToolTip.hideText()

    def mouseReleaseEvent(self, ev):
        i = int((ev.pos().y() - 34) // self.alto_fila)
        if 0 <= i < len(self.filas):
            self.elegido.emit(self.filas[i][0])


def presencia_por_horas(momentos: Sequence[float], inicio: int, horas: int) -> Set[int]:
    salida = set()
    for m in momentos:
        h = int((m - inicio) // 3600)
        if 0 <= h < horas:
            salida.add(h)
    return salida


# ── Gráfica de latencia ────────────────────────────────────────────────────────
class SerieChart(QWidget):
    """Latencia de cada ping (ms) y cuántos se perdieron."""

    def __init__(self):
        super().__init__()
        self.serie: List[float] = []
        self.perdidos = 0
        self.setMinimumHeight(150)

    def cargar(self, serie: Sequence[float], enviados: int):
        self.serie = list(serie)
        self.perdidos = max(0, enviados - len(serie))
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), color(self, "card"))
        r = QRectF(40, 12, self.width() - 52, self.height() - 34)
        f = QFont(self.font())
        f.setPointSizeF(8)
        p.setFont(f)
        if not self.serie:
            p.setPen(color(self, "faint"))
            p.drawText(self.rect(), Qt.AlignCenter, "Elige un equipo medido en esta sesión")
            return
        mx = max(max(self.serie), 1.0) * 1.15
        for k in range(5):
            y = r.bottom() - r.height() * k / 4
            p.setPen(QPen(color(self, "border"), 1))
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            p.setPen(color(self, "faint"))
            p.drawText(QRectF(0, y - 8, 36, 16), Qt.AlignRight | Qt.AlignVCenter, f"{mx * k / 4:.0f}")
        n = len(self.serie)
        camino = QPainterPath()
        for i, v in enumerate(self.serie):
            x = r.left() + (r.width() * i / max(1, n - 1) if n > 1 else r.width() / 2)
            y = r.bottom() - r.height() * v / mx
            if i == 0:
                camino.moveTo(x, y)
            else:
                camino.lineTo(x, y)
        p.setPen(QPen(color(self, "accent"), 2))
        p.setBrush(Qt.NoBrush)
        p.drawPath(camino)
        p.setPen(color(self, "faint"))
        p.drawText(QRectF(r.left(), r.bottom() + 4, r.width(), 16), Qt.AlignLeft,
                   f"{n} respuestas · ms" + (f" · {self.perdidos} perdidos" if self.perdidos else ""))


# ── Ficha del equipo ───────────────────────────────────────────────────────────
def _valor(texto: str) -> QLabel:
    lb = QLabel(texto or "—")
    lb.setWordWrap(True)
    lb.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return lb


def _form(titulo: str):
    g, lay = piezas.grupo(titulo)
    f = QFormLayout()
    f.setLabelAlignment(Qt.AlignRight | Qt.AlignTop)
    f.setHorizontalSpacing(10)
    f.setVerticalSpacing(6)
    lay.addLayout(f)
    return g, lay, f


class FichaEquipo(QWidget):
    """Panel de la derecha: acciones, todo lo averiguado, anotaciones (alias, ubicación, tipo, crítico, IP fija,
    notas), historial de IP y de puertos y presencia de los últimos 7 días."""
    guardado = pyqtSignal()

    def __init__(self, ctl: Controlador):
        super().__init__()
        self.ctl = ctl
        self.equipo: Optional[Equipo] = None
        self.disp: Optional[dict] = None
        self.setMinimumWidth(380)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        lay.addWidget(self.scroll)
        self.vacio = QLabel("Elige un equipo para ver su ficha")
        self.vacio.setObjectName("hintLabel")
        self.vacio.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.vacio)
        self.scroll.hide()

    def mostrar(self, equipo: Optional[Equipo], disp: Optional[dict] = None):
        self.equipo, self.disp = equipo, disp
        if equipo is None and disp is None:
            self.scroll.hide()
            self.vacio.show()
            return
        self.vacio.hide()
        self.scroll.show()
        viejo = self.scroll.takeWidget()
        if viejo is not None:
            viejo.hide()
            viejo.deleteLater()
        cuerpo = QWidget()
        v = QVBoxLayout(cuerpo)
        v.setContentsMargins(4, 4, 8, 8)
        v.setSpacing(10)
        self._cabecera(v)
        self._acciones(v)
        self._datos(v)
        self._anotar(v)
        self._historial(v)
        v.addStretch(1)
        self.scroll.setWidget(cuerpo)

    def _ip(self) -> str:
        return self.equipo.ip if self.equipo else (self.disp or {}).get("ultima_ip", "")

    def _mac(self) -> str:
        return self.equipo.mac if self.equipo and self.equipo.mac else (self.disp or {}).get("mac", "")

    def _clave(self) -> str:
        return self.equipo.clave if self.equipo else (self.disp or {}).get("clave", "")

    def _tipo(self) -> str:
        d = self.disp or {}
        return d.get("tipo_manual") or (self.equipo.tipo if self.equipo else d.get("tipo")) or "Otro"

    def _nombre(self) -> str:
        d = self.disp or {}
        return d.get("alias") or (self.equipo.nombre if self.equipo else "") or nombre_dispositivo(d) or "Sin nombre"

    def _cabecera(self, v):
        tipo = self._tipo()
        t = QLabel(f"{EMOJI_TIPO.get(tipo, '❔')} {self._nombre()}")
        t.setObjectName("headerTitle")
        t.setWordWrap(True)
        t.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(t)
        s = QLabel(" · ".join(x for x in (self._ip(), self._mac(), tipo) if x))
        s.setObjectName("mutedInfoLabel")
        s.setWordWrap(True)
        s.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(s)
        d = self.disp or {}
        marcas = [m for m, si in (("Crítico", d.get("critico")), ("IP fija", d.get("ip_fija")),
                                  ("Puerta de enlace", self.equipo and self.equipo.es_puerta),
                                  ("Este equipo", self.equipo and self.equipo.es_este),
                                  ("IP duplicada", self.equipo and self.equipo.macs_extra)) if si]
        if marcas:
            m = QLabel(" · ".join(marcas))
            grave = "IP duplicada" in marcas or "Crítico" in marcas
            m.setStyleSheet(f"color: {'#dc2626' if grave else '#2563eb'}; font-weight: 600;")
            v.addWidget(m)

    def _acciones(self, v):
        ip, mac = self._ip(), self._mac()
        puertos = set(self.equipo.puertos) if self.equipo else set()
        sabe = bool(self.equipo and (self.equipo.puertos or self.equipo.web))
        fila = QHBoxLayout()
        fila.setSpacing(4)

        def accion(texto, ayuda, fn, activo=True):
            b = QPushButton(texto)
            b.setObjectName("ghost")
            b.setToolTip(ayuda)
            b.setEnabled(bool(ip) and activo)
            b.clicked.connect(lambda _=False: self._hacer(fn))
            fila.addWidget(b)
        accion("📂", "Abrir sus carpetas compartidas", lambda: acciones.carpetas(ip),
               not sabe or bool(puertos & {139, 445}))
        web_p = next((p for p in (443, 80, 8443, 8080, 5001, 5000, 8000, 8006, 9443) if p in puertos), 80)
        accion("🌐", f"Abrir su página web (puerto {web_p})", lambda: acciones.web(ip, web_p),
               not sabe or bool(self.equipo.web) or web_p in puertos)
        accion("🖥️", "Escritorio remoto", lambda: acciones.escritorio_remoto(ip), not sabe or 3389 in puertos)
        accion("⌨️", "Conectar por SSH", lambda: acciones.ssh(ip, self.ctl.cfg.get("ssh_usuario") or ""),
               not sabe or 22 in puertos)
        accion("📁", "Abrir por FTP", lambda: acciones.ftp(ip), not sabe or 21 in puertos)
        accion("📶", "Ping continuo en una consola", lambda: acciones.ping_continuo(ip))
        accion("🧭", "Traza de la ruta (tracert)", lambda: acciones.traza(ip))
        accion("🔌", "Escanear sus puertos", lambda: self.ctl.ir_a.emit("puertos", ip))
        accion("📈", "Medir la calidad de la conexión", lambda: self.ctl.ir_a.emit("calidad", ip))
        fila.addStretch(1)
        enc = QPushButton("⚡")
        enc.setObjectName("ghost")
        enc.setToolTip("Encender (Wake-on-LAN)")
        enc.setEnabled(bool(mac))
        enc.clicked.connect(lambda _=False: self._encender())
        fila.addWidget(enc)
        mas = QToolButton()
        mas.setText("⋯")
        mas.setToolTip("Más acciones")
        mas.setPopupMode(QToolButton.InstantPopup)
        m = QMenu(mas)
        m.addAction("📋 Copiar la IP", lambda: QGuiApplication.clipboard().setText(ip))
        a = m.addAction("📋 Copiar la MAC", lambda: QGuiApplication.clipboard().setText(mac))
        a.setEnabled(bool(mac))
        m.addAction("📋 Copiar el nombre", lambda: QGuiApplication.clipboard().setText(self._nombre()))
        m.addSeparator()
        m.addAction("🔄 Reiniciar el equipo…", lambda: self._apagar(True))
        m.addAction("⏻ Apagar el equipo…", lambda: self._apagar(False))
        m.addAction("✕ Cancelar un apagado pendiente", lambda: self._hacer(lambda: acciones.cancelar_apagado(ip)))
        mas.setMenu(m)
        fila.addWidget(mas)
        v.addLayout(fila)

    def _datos(self, v):
        e = self.equipo
        d = self.disp or {}
        datos = d.get("datos") or {}
        g, _lay, f = _form("Datos")

        def fila(etq, txt):
            if txt:
                f.addRow(etq, _valor(txt))
        fab = (e.fabricante if e else "") or d.get("fabricante", "")
        if (e and e.mac_privada) or d.get("mac_privada"):
            fab = fab or "MAC privada (aleatoria)"
        fila("Fabricante", fab)
        fila("Modelo", (e.modelo if e else "") or d.get("modelo", ""))
        fila("Sistema", (e.so if e else "") or d.get("so", ""))
        fila("Dominio o grupo", (e.grupo if e else "") or datos.get("grupo", ""))
        nombres = (e.nombres if e else None) or datos.get("nombres") or {}
        if nombres:
            fila("Nombres", "\n".join(f"{k}: {n}" for k, n in nombres.items() if n))
        if e:
            fila("Encontrado por", ", ".join(e.metodos))
            if e.ms >= 0:
                fila("Respuesta", f"{e.ms} ms" + (f" · TTL {e.ttl}" if e.ttl else ""))
            if e.puertos:
                fila("Puertos", "\n".join(f"{p}  {clasificar.servicio(p)}".rstrip() for p in e.puertos))
            for p, w in sorted(e.web.items(), key=lambda kv: int(kv[0])):
                partes = [w.get("titulo", ""), w.get("server", "")]
                if w.get("cert_para") or w.get("cert_emisor"):
                    partes.append("Certificado: " + " · ".join(
                        x for x in (w.get("cert_para"), w.get("cert_emisor"),
                                    "autofirmado" if w.get("cert_autofirmado") == "sí" else "") if x))
                fila(f"Web {p}", "\n".join(x for x in partes if x))
            if e.smb:
                fila("SMB", " · ".join(x for x in (f"versión {e.smb['smb']}" if e.smb.get("smb") else "",
                                                  f"firma {e.smb['firma']}" if e.smb.get("firma") else "",
                                                  e.smb.get("nombre_dns", "")) if x))
            if e.servicios_mdns:
                fila("Anuncia", ", ".join(s.lstrip("_") for s in e.servicios_mdns))
            fila("SNMP", e.snmp)
            if e.upnp.get("modelo") or e.upnp.get("nombre"):
                fila("UPnP", " · ".join(x for x in (e.upnp.get("nombre"), e.upnp.get("fabricante"),
                                                   e.upnp.get("modelo")) if x))
            if e.macs_extra:
                fila("Otras MAC", ", ".join(e.macs_extra))
        if d:
            fila("Primera vez", fecha_hora(d.get("primera")))
            fila("Última vez", fecha_hora(d.get("ultima")))
        v.addWidget(g)

    def _anotar(self, v):
        if not self.ctl.red or not self._clave():
            return
        d = self.disp or self.ctl.mem.dispositivo(self.ctl.red.id, self._clave()) or {}
        if not d:
            return
        g, lay, f = _form("Anotaciones")
        self.e_alias = QLineEdit(d.get("alias", ""))
        self.e_alias.setPlaceholderText(self.equipo.nombre if self.equipo and self.equipo.nombre
                                        else "Nombre para reconocerlo")
        f.addRow("Alias", self.e_alias)
        self.e_ubic = QLineEdit(d.get("ubicacion", ""))
        self.e_ubic.setPlaceholderText("Despacho, planta, armario…")
        f.addRow("Ubicación", self.e_ubic)
        self.e_tipo = QComboBox()
        self.e_tipo.addItem("Automático", "")
        for t in clasificar.TIPOS:
            self.e_tipo.addItem(f"{EMOJI_TIPO.get(t, '❔')} {t}", t)
        self.e_tipo.setCurrentIndex(max(0, self.e_tipo.findData(d.get("tipo_manual", ""))))
        f.addRow("Tipo", self.e_tipo)
        self.e_crit = QCheckBox("Avisar si deja de responder")
        self.e_crit.setChecked(bool(d.get("critico")))
        f.addRow("Crítico", self.e_crit)
        self.e_fija = QCheckBox("Tiene la IP puesta a mano")
        self.e_fija.setChecked(bool(d.get("ip_fija")))
        self.e_fija.setToolTip("Aviso si cambia o si está dentro del rango DHCP")
        f.addRow("IP fija", self.e_fija)
        self.e_notas = QPlainTextEdit(d.get("notas", ""))
        self.e_notas.setPlaceholderText("Notas")
        self.e_notas.setFixedHeight(70)
        f.addRow("Notas", self.e_notas)
        lay.addLayout(piezas.fila(piezas.boton("✕ Olvidar", "danger", self._olvidar,
                                               "Quitar este equipo de la memoria de la red"), None,
                                  piezas.boton("💾 Guardar", "primary", self._guardar, "Guardar las anotaciones"),
                                  estirar=False))
        v.addWidget(g)

    def _historial(self, v):
        if not self.ctl.red or not self._clave():
            return
        rid, clave = self.ctl.red.id, self._clave()
        ips = self.ctl.mem.historial_ip(rid, clave)
        if ips:
            g, _lay, f = _form("Historial de IP")
            for r in ips[:12]:
                f.addRow(r["ip"], _valor(f"{fecha(r['desde']) or '—'} → {fecha(r['hasta']) or '—'} · {r['veces']} veces"))
            v.addWidget(g)
        pts = self.ctl.mem.historial_puertos(rid, clave)
        if pts:
            g, _lay, f = _form("Puertos vistos")
            for r in pts[:30]:
                f.addRow(str(r["puerto"]), _valor(f"{clasificar.servicio(r['puerto']) or 'Puerto'} · último "
                                                  f"{fecha(r['hasta']) or '—'}"))
            v.addWidget(g)
        horas = 7 * 24
        ahora = int(time.time())
        inicio = ahora - ahora % 3600 - (horas - 1) * 3600
        momentos = [m for _c, m, _ip in self.ctl.mem.presencia(rid, clave, inicio)]
        if momentos:
            miradas = presencia_por_horas(self.ctl.mem.momentos_observados(rid, inicio), inicio, horas)
            g, lay = piezas.grupo("Presencia (últimos 7 días)")
            grid = PresenciaGrid()
            grid.izq = 8
            grid.cargar([(clave, "", presencia_por_horas(momentos, inicio, horas))], miradas, inicio, horas)
            lay.addWidget(grid)
            v.addWidget(g)

    def _hacer(self, fn):
        try:
            fn()
        except (OSError, ValueError) as e:
            self.ctl.host._avisar(SECCION, f"No se pudo completar:\n\n{e}")

    def _encender(self):
        red = self.ctl.red
        ad = self.ctl.resultado.adaptador if self.ctl.resultado else None
        pref = int(red.subred.split("/")[1]) if red and "/" in red.subred else 24
        try:
            acciones.encender(self._mac(), self._ip(), pref, ad.ip if ad else "")
        except (OSError, ValueError) as e:
            self.ctl.host._avisar(SECCION, f"No se pudo enviar la señal de encendido:\n\n{e}")
            return
        self.ctl.host.set_status(f"⚡ Señal de encendido enviada a {self._mac()}")

    def _apagar(self, reiniciar: bool):
        verbo = "Reiniciar" if reiniciar else "Apagar"
        seg = int(self.ctl.cfg.get("apagado_segundos") or 30)
        if not self.ctl.host._confirmar_accion(
                f"{verbo} {self._nombre()}",
                f"Se enviará la orden a {self._ip()} con un aviso de {seg} s en su pantalla. Hace falta una cuenta "
                "con permisos de administrador en ese equipo.\n\n¿Continuar?"):
            return
        try:
            acciones.apagar(self._ip(), reiniciar, seg)
        except (OSError, ValueError) as e:
            self.ctl.host._avisar(SECCION, f"No se pudo {verbo.lower()}:\n\n{e}")
            self.ctl.host._registrar_historial(SECCION, verbo, self._ip(), False, str(e))
            return
        self.ctl.host._registrar_historial(SECCION, verbo, self._ip(), True, f"aviso de {seg} s")
        self.ctl.host.set_status(f"✅ Orden enviada a {self._ip()}")

    def _guardar(self):
        if not self.ctl.red:
            return
        self.ctl.mem.editar_dispositivo(self.ctl.red.id, self._clave(), alias=self.e_alias.text().strip(),
                                        ubicacion=self.e_ubic.text().strip(), notas=self.e_notas.toPlainText().strip(),
                                        tipo_manual=self.e_tipo.currentData() or "",
                                        critico=int(self.e_crit.isChecked()), ip_fija=int(self.e_fija.isChecked()))
        self.disp = self.ctl.mem.dispositivo(self.ctl.red.id, self._clave())
        self.guardado.emit()
        self.ctl.datos_cambiados.emit()
        self.ctl.host.set_status("✅ Anotaciones guardadas")

    def _olvidar(self):
        if not self.ctl.red:
            return
        if not self.ctl.host._confirmar_accion(
                "Olvidar el equipo", f"Se quitará {self._nombre()} de la memoria de esta red: alias, notas, historial "
                "de IP, puertos y presencia. Si vuelve a aparecer, será un equipo nuevo.\n\n¿Continuar?"):
            return
        self.ctl.mem.olvidar_dispositivo(self.ctl.red.id, self._clave())
        self.mostrar(None)
        self.ctl.datos_cambiados.emit()
