# -*- coding: utf-8 -*-
"""Mixin de ShareInspector: sección 📡 Escáner de red (categoría Red).

Operativa de MAScanRed integrada en MASys (5.8.0): motor = copia propia en msys/domain/escaner_red (no se propagan
cambios en ningún sentido; la app MAScanRed no se toca); interfaz rehecha en PyQt5 con las piezas de MASys.
🔍 Red Local sigue como estaba.

Pestañas: Resumen · Escáner (tabla o mapa + ficha) · Puertos · Dispositivos (memoria de la red) · Comparar ·
Conflictos de IP · Seguridad · Calidad · Alertas y presencia · Redes · Opciones.
La vigilancia programada (con la app cerrada) es solo de MAScanRed."""

import ipaddress
import json
import os
import time

from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtGui import QColor, QGuiApplication
from PyQt5.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMenu, QMessageBox,
                             QPlainTextEdit, QScrollArea, QSpinBox, QSplitter, QStackedWidget, QVBoxLayout, QWidget)

from msys.core import tareas
from msys.domain.escaner_red import acciones, informe_red, npcap_instalar
from msys.domain.escaner_red.config import Config
from msys.domain.escaner_red.memoria import nombre_dispositivo
from msys.domain.escaner_red.motor import calidad, clasificar, descubrir, npcap, puertos, riesgo, seguridad
from msys.models.tabla_simple import TablaSimple
from msys.ui import piezas
from msys.ui.escaner_red_piezas import (COLOR_CONEXION, COLOR_NIVEL, SECCION, Controlador, FichaEquipo, FiltroCombo,
                                        MapaRed, PresenciaGrid, Progreso, SerieChart, busqueda, fecha, fecha_hora,
                                        hora, menu_equipo, objeto_en, orden_ip, pedir_alias, presencia_por_horas,
                                        tabla_red, texto_conexion)

ORDEN_NIVEL = {"Crítico": 0, "Aviso": 1, "Información": 2, "Correcto": 3}


def _ms(v):
    return "—" if v is None or v < 0 else (f"{v:.1f}".replace(".", ",") + " ms")


class _Pestana(QWidget):
    """Base de cada pestaña: host (ventana de MASys), ctl (controlador) y la barra de una fila."""

    def __init__(self, host, ctl: Controlador):
        super().__init__()
        self.host, self.ctl = host, ctl
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(5, 5, 5, 5)
        self.lay.setSpacing(6)
        self.cargado = True

    def actualizar(self):
        pass

    def avisar(self, texto: str, icono=QMessageBox.Information):
        self.host._avisar(SECCION, texto, icono)

    def filas_export(self):
        return None


# ── Resumen ────────────────────────────────────────────────────────────────────
class ResumenTab(_Pestana):
    def __init__(self, host, ctl, ir):
        super().__init__(host, ctl)
        self.ir = ir
        self.lbl = QLabel("")
        self.lbl.setObjectName("sectionInfoLabel")
        self.lbl.setWordWrap(True)
        self.lay.addLayout(piezas.fila(piezas.boton("▶️ Escanear", "primary", lambda: ir("escaner", escanear=True)),
                                       piezas.boton("🌐 Informe de la red…", "ghost", self.informe,
                                                    "Informe completo de la red en HTML"),
                                       piezas.boton("✔️ Marcar alertas como leídas", "ghost", self._leidas),
                                       None, piezas.boton("🔄 Actualizar", "primary", self.actualizar), estirar=False))
        self.lay.addWidget(self.lbl)
        self.modelo = TablaSimple(["Nivel", "Tema", "Dónde", "Detalle", "Fecha", "Hora"],
                                  color=lambda f, c: COLOR_NIVEL.get(f[0]) if c == 0 else None)
        self.tabla, self.proxy = tabla_red(self.modelo, self, columna_ancha=3)
        self.tabla.doubleClicked.connect(lambda i: self._ir(objeto_en(self.tabla, self.proxy, self.modelo, i)))
        self.lay.addWidget(self.tabla, 1)
        self.lay.addWidget(piezas.nota("Doble clic en una fila para ir a su pestaña."))
        ctl.red_cambiada.connect(lambda _r: self.actualizar())
        ctl.datos_cambiados.connect(self.actualizar)
        self.actualizar()

    def actualizar(self):
        red, mem = self.ctl.red, self.ctl.mem
        if red is None:
            self.lbl.setText("Todavía no hay ninguna red guardada: pulsa «▶️ Escanear». La red se reconoce sola por la "
                             "MAC de su router y empieza a guardar su memoria.")
            self.modelo.set_datos([])
            return
        ult = mem.ultimo_escaneo(red.id)
        hace7 = time.time() - 7 * 86400
        disp = mem.dispositivos(red.id)
        primer = min((d["primera"] or time.time() for d in disp), default=time.time())
        nuevos = [d for d in disp if (d["primera"] or 0) >= hace7 and (d["primera"] or 0) > primer + 1]
        conf = mem.conflictos(red.id, int(self.ctl.cfg.get("conflictos_dias") or 7))
        graves = [c for c in conf if c["nivel"] in ("Crítico", "Aviso")]
        rev = mem.ultima_revision(red.id)
        seg = "sin revisar"
        if rev:
            crit = sum(1 for h in rev.get("hallazgos", []) if h["nivel"] == "Crítico")
            av = sum(1 for h in rev.get("hallazgos", []) if h["nivel"] == "Aviso")
            seg = f"{crit} críticos · {av} avisos"
        self.lbl.setText(
            f"🌐 <b>{red.nombre}</b>{'' if red.subred in red.nombre else f' ({red.subred})'} · 💻 Equipos en el último escaneo: <b>{ult['equipos'] if ult else '—'}"
            f"</b> · 🆕 Nuevos en 7 días: <b>{len(nuevos)}</b> · 🔔 Alertas sin leer: <b>{mem.nuevas(red.id)}</b> · "
            f"⚠️ Conflictos de IP: <b>{len(graves)}</b> · 🛡️ Seguridad: <b>{seg}</b> · 🕒 Último escaneo: "
            f"<b>{fecha_hora(ult.get('fin')) if ult and ult.get('fin') else 'nunca'}</b> · Npcap: "
            f"<b>{'instalado' if npcap.disponible() else 'no instalado'}</b>")
        filas = []
        for a in mem.alertas(red.id, solo_nuevas=True, limite=300):
            filas.append((a["nivel"], a["tipo"], a["ip"] or "—", a["texto"], a["momento"], "alertas"))
        for c in graves:
            filas.append((c["nivel"], c["tipo"], c["ip"], f"{c['equipos']} · {c['detalle']}", c.get("momento") or 0,
                          "conflictos"))
        if rev:
            for h in rev.get("hallazgos", []):
                if h["nivel"] in ("Crítico", "Aviso"):
                    filas.append((h["nivel"], h["que"], h.get("ip") or h.get("equipo") or "Red", h["detalle"],
                                  rev.get("momento", 0), "seguridad"))
        else:
            filas.append(("Información", "Seguridad sin revisar", red.nombre, "No se ha revisado la seguridad de esta red",
                          0, "seguridad"))
        if not npcap.disponible():
            filas.append(("Información", "Npcap no instalado", "Este equipo",
                          "Con Npcap las IP duplicadas y los servidores DHCP falsos se ven en el momento", 0, "opciones"))
        filas.sort(key=lambda f: (ORDEN_NIVEL.get(f[0], 9), -(f[4] or 0)))
        self.modelo.set_datos([[n, t, d, det, fecha(m), hora(m)] for n, t, d, det, m, _x in filas], filas)
        piezas.refrescar_export(self.host)

    def _ir(self, fila):
        if fila:
            self.ir(fila[5])

    def _leidas(self):
        if self.ctl.red is not None:
            self.ctl.mem.marcar_leidas(self.ctl.red.id)
            self.ctl.datos_cambiados.emit()

    def informe(self):
        if self.ctl.red is None:
            self.avisar("Primero escanea la red.")
            return
        try:
            ruta = informe_red.generar(self.ctl.mem, self.ctl.red.id, self.ctl.equipos_actuales())
        except OSError as e:
            self.avisar(f"No se pudo guardar el informe:\n\n{e}", QMessageBox.Warning)
            return
        if self.host._confirmar_accion("Informe", f"Informe guardado en:\n\n{ruta}\n\n¿Abrirlo?"):
            os.startfile(ruta)

    def filas_export(self):
        return ("Escáner de red · Para revisar", self.modelo.HEADERS, self.modelo.filas())


# ── Escáner ────────────────────────────────────────────────────────────────────
ESTADOS = ["Nuevo", "Conocido", "Crítico", "IP duplicada"]
COLOR_ESTADO = {"Nuevo": "#ea580c", "Conocido": "#16a34a", "Crítico": "#dc2626", "IP duplicada": "#dc2626"}


class EscanerTab(_Pestana):
    COLS = ["Estado", "Conexión", "Nombre", "IP", "MAC", "Fabricante", "Tipo", "Sistema", "Puertos", "Respuesta",
            "Encontrado por"]

    def __init__(self, host, ctl):
        super().__init__(host, ctl)
        self.rango = QComboBox()
        self.rango.setEditable(True)
        self.rango.setMinimumWidth(210)
        self.rango.setToolTip("Rango: 192.168.1.0/24 · 192.168.1.1-254 · 10.0.0.5 (varios, separados por comas)")
        self.rango.lineEdit().setPlaceholderText("192.168.1.0/24")
        self.rango.lineEdit().returnPressed.connect(self.escanear)
        self.b_esc = piezas.boton("▶️ Escanear", "primary", self.escanear, "Escanear el rango (Intro)")
        self.chk_prof = QCheckBox("Identificar")
        self.chk_prof.setChecked(bool(ctl.cfg.get("profundo")))
        self.chk_prof.setToolTip("Averiguar nombres, puertos, web y Windows de cada equipo (más lento). "
                                 "Sin marcar: solo quién está.")
        self.chk_prof.toggled.connect(lambda on: ctl.cfg.set("profundo", bool(on)))
        self.vista = piezas.combo(["📋 Tabla", "🗺️ Mapa"])
        self.vista.setCurrentIndex(1 if ctl.cfg.get("vista_escaner") == "mapa" else 0)
        self.vista.currentIndexChanged.connect(self._vista)
        self.f_tipo = FiltroCombo("Tipo")
        self.f_tipo.cambiado.connect(self._pintar)
        self.f_estado = FiltroCombo("Estado")
        self.f_estado.cambiado.connect(self._pintar)
        self.buscar = busqueda()
        self.b_ajustar = piezas.boton("🎯 Centrar", "ghost", lambda: self.mapa.ajustar(), "Ajustar el mapa a la ventana")
        self.lay.addLayout(piezas.fila(self.rango, self.b_esc, self.chk_prof, self.vista, self.f_tipo, self.f_estado,
                                       self.buscar, self.b_ajustar, estirar=False))
        self.progreso = Progreso()
        self.progreso.parar.connect(ctl.parar)
        self.lay.addWidget(self.progreso)
        self.lbl = QLabel("")
        self.lbl.setObjectName("countLabel")
        self.lay.addWidget(self.lbl)
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        self.pila = QStackedWidget()
        self.modelo = TablaSimple(self.COLS, color=self._color)
        self.tabla, self.proxy = tabla_red(self.modelo, self, columna_ancha=2, busqueda=self.buscar, orden=(3, True))
        self.tabla.selectionModel().selectionChanged.connect(lambda *_a: self._elegido())
        menu_equipo(self.tabla, self.proxy, self.modelo, ctl, lambda f: f["e"].ip)
        self.pila.addWidget(self.tabla)
        self.mapa = MapaRed()
        self.mapa.elegido.connect(lambda k: self._elegir_clave(k))
        self.mapa.menu.connect(self._menu_mapa)
        self.pila.addWidget(self.mapa)
        self.ficha = FichaEquipo(ctl)
        self.ficha.guardado.connect(self._pintar)
        split.addWidget(self.pila)
        split.addWidget(self.ficha)
        split.setStretchFactor(0, 1)
        split.setSizes([900, 420])
        self.lay.addWidget(split, 1)
        self.equipos = []
        self._vista(self.vista.currentIndex())
        ctl.escaneo_empieza.connect(self._empieza)
        ctl.escaneo_avanza.connect(self.progreso.avanzar)
        ctl.escaneo_terminado.connect(self._terminado)
        ctl.red_cambiada.connect(lambda _r: self.cargar())
        ctl.datos_cambiados.connect(self._pintar)
        ctl.conexion_cambiada.connect(self._pintar)
        self._cargar_rangos()
        self.cargar()

    def _color(self, f, c):
        if c == 0:
            return COLOR_ESTADO.get(f["estado"])
        if c == 1:
            return COLOR_CONEXION.get(self.ctl.estado_conexion(f["e"].clave))
        if c == 6:
            return clasificar.COLOR_TIPO.get(f["tipo"])
        return None

    def _cargar_rangos(self):
        actual = self.rango.currentText().strip()
        self.rango.clear()
        vistos = []
        try:
            adaptadores = descubrir.adaptadores_utiles()
        except OSError:
            adaptadores = []
        for a in adaptadores:
            r = descubrir.rango_de(a)
            if r not in vistos:
                vistos.append(r)
                self.rango.addItem(r)
                self.rango.setItemData(self.rango.count() - 1, f"{a.nombre} · {a.ip}", Qt.ToolTipRole)
        for r in self.ctl.cfg.get("rangos_recientes") or []:
            if r not in vistos:
                vistos.append(r)
                self.rango.addItem(r)
        if self.ctl.red is not None and self.ctl.red.rango:
            self.rango.setCurrentText(self.ctl.red.rango)
        elif actual:
            self.rango.setCurrentText(actual)
        piezas.ajustar_combo(self.rango)

    def _vista(self, i):
        self.ctl.cfg.set("vista_escaner", "mapa" if i == 1 else "tabla")
        self.pila.setCurrentIndex(i)
        self.b_ajustar.setVisible(i == 1)

    def escanear(self):
        texto = self.rango.currentText().strip()
        if not texto:
            ad = descubrir.adaptador_principal()
            if ad is None:
                self.avisar("No hay ningún adaptador de red conectado.", QMessageBox.Warning)
                return
            texto = descubrir.rango_de(ad)
            self.rango.setCurrentText(texto)
        try:
            descubrir.interpretar_rango(texto)
        except ValueError as e:
            self.avisar(f"Rango no válido:\n\n{e}", QMessageBox.Warning)
            return
        self.ctl.escanear(texto, self.chk_prof.isChecked())

    def _empieza(self, rango):
        self.progreso.empezar(f"Escaneando {rango}")
        self.b_esc.setEnabled(False)
        self.host.set_status(f"📡 Escaneando {rango}…")

    def _terminado(self, res):
        self.progreso.terminar()
        self.b_esc.setEnabled(True)
        self._cargar_rangos()
        if res is not None:
            self.cargar()
            dur = max(0, (res.fin or time.time()) - res.inicio)
            self.host.set_status(f"✅ {len(res.equipos)} equipos en {dur:.0f} s{' (parado)' if res.parado else ''}")

    def cargar(self):
        self.equipos = self.ctl.equipos_actuales()
        self._pintar()

    def _pintar(self):
        notas = self.ctl.anotaciones()
        red = self.ctl.red
        ult = self.ctl.mem.ultimo_escaneo(red.id) if red else None
        varios = bool(red) and len(self.ctl.mem.escaneos(red.id, 2)) > 1
        filas, tipos, estados = [], {}, {}
        for e in self.equipos:
            n = notas.get(e.clave, {})
            tipo = n.get("tipo_manual") or e.tipo or "Otro"
            if e.macs_extra:
                est = "IP duplicada"
            elif n.get("critico"):
                est = "Crítico"
            elif varios and ult and n.get("primera") and abs(n["primera"] - (ult.get("fin") or 0)) < 2:
                est = "Nuevo"
            else:
                est = "Conocido"
            tipos[tipo] = tipos.get(tipo, 0) + 1
            estados[est] = estados.get(est, 0) + 1
            filas.append({"e": e, "n": n, "tipo": tipo, "estado": est, "nombre": n.get("alias") or e.nombre or ""})
        self.f_tipo.cargar(tipos, clasificar.TIPOS)
        self.f_estado.cargar(estados, ESTADOS)
        sel = self._clave_sel()
        visibles = [f for f in filas if self.f_tipo.acepta(f["tipo"]) and self.f_estado.acepta(f["estado"])]
        datos, mapa = [], []
        for f in visibles:
            e = f["e"]
            pts = ", ".join(str(p) for p in e.puertos[:8]) + (" …" if len(e.puertos) > 8 else "")
            fab = e.fabricante or ("MAC privada" if e.mac_privada else "")
            datos.append([f["estado"], self.ctl.estado_conexion(e.clave) or "—", f["nombre"], e.ip, e.mac or "—", fab,
                          f["tipo"], e.so, pts, f"{e.ms} ms" if e.ms >= 0 else "—", ", ".join(e.metodos)])
            mapa.append({"clave": e.clave, "nombre": f["nombre"] or fab or f["tipo"], "ip": e.ip, "tipo": f["tipo"],
                         "nuevo": f["estado"] == "Nuevo", "critico": bool(f["n"].get("critico")) or bool(e.macs_extra),
                         "este": e.es_este, "puerta": e.es_puerta,
                         "detalle": "\n".join(x for x in (f["nombre"], f"{e.ip} · {e.mac}" if e.mac else e.ip, fab,
                                                         f["tipo"], e.so, f"Puertos: {pts}" if pts else "") if x)})
        self.modelo.set_datos(datos, visibles)
        self.mapa.cargar(mapa)
        self.mapa.poner_conexion(self.ctl.conexion)
        cuando = fecha_hora(ult.get("fin")) if ult and ult.get("fin") else ""
        self.lbl.setText((f"🌐 {red.nombre} · " if red else "") + f"{len(visibles)} de {len(filas)} equipos"
                         + (f" · último escaneo {cuando}" if cuando else " · sin escanear"))
        if sel:
            self._elegir_clave(sel, mover=False)
        piezas.refrescar_export(self.host)

    def _clave_sel(self) -> str:
        f = objeto_en(self.tabla, self.proxy, self.modelo)
        return f["e"].clave if f else ""

    def _elegido(self):
        clave = self._clave_sel()
        if clave:
            self.mapa.elegir(clave)
            self._mostrar(clave)

    def _elegir_clave(self, clave: str, mover: bool = True):
        for fila, f in enumerate(self.modelo.objetos()):
            if f["e"].clave == clave:
                idx = self.proxy.mapFromSource(self.modelo.index(fila, 0))
                if idx.isValid():
                    self.tabla.blockSignals(True)
                    self.tabla.selectionModel().blockSignals(True)
                    self.tabla.selectRow(idx.row())
                    self.tabla.selectionModel().blockSignals(False)
                    self.tabla.blockSignals(False)
                    if mover:
                        self.tabla.scrollTo(idx)
                break
        self.mapa.elegir(clave)
        self._mostrar(clave)

    def _mostrar(self, clave: str):
        e = next((x for x in self.equipos if x.clave == clave), None)
        disp = self.ctl.mem.dispositivo(self.ctl.red.id, clave) if self.ctl.red else None
        self.ficha.mostrar(e, disp)

    def _menu_mapa(self, clave, pos):
        e = next((x for x in self.equipos if x.clave == clave), None)
        actual = self.ctl.alias_de(clave)
        m = QMenu(self.mapa)
        m.addAction("✏️ Cambiar alias…" if actual else "✏️ Poner alias…",
                    lambda: pedir_alias(self.ctl, clave, actual, e.ip if e else ""))
        if actual:
            m.addAction("✕ Quitar alias", lambda: self.ctl.poner_alias(clave, ""))
        if e:
            m.addAction("📋 Copiar IP", lambda: QGuiApplication.clipboard().setText(e.ip))
        m.exec_(pos)

    def filas_export(self):
        return ("Escáner de red · Equipos", self.modelo.HEADERS, self.modelo.filas())


# ── Puertos ────────────────────────────────────────────────────────────────────
LISTAS = [("rapida", "Los 60 más usados"), ("habitual", "Del 1 al 1024 y habituales"), ("todos", "Todos (1-65535)"),
          ("personalizada", "A medida")]


class PuertosTab(_Pestana):
    def __init__(self, host, ctl):
        super().__init__(host, ctl)
        self.objetivo = QLineEdit()
        self.objetivo.setPlaceholderText("IP o rango: 192.168.1.10 · 192.168.1.0/24")
        self.objetivo.setMinimumWidth(220)
        self.objetivo.returnPressed.connect(self.escanear)
        self.lista = QComboBox()
        for k, t in LISTAS:
            self.lista.addItem(t, k)
        self.lista.setCurrentIndex(max(0, self.lista.findData(ctl.cfg.get("puertos_lista"))))
        self.lista.currentIndexChanged.connect(self._lista)
        piezas.ajustar_combo(self.lista)
        self.propios = QLineEdit(ctl.cfg.get("puertos_texto") or "")
        self.propios.setPlaceholderText("22, 80, 8000-8100")
        self.propios.setFixedWidth(160)
        self.propios.editingFinished.connect(lambda: ctl.cfg.set("puertos_texto", self.propios.text().strip()))
        self.b_esc = piezas.boton("▶️ Escanear", "primary", self.escanear, "Escanear los puertos (Intro)")
        self.chk_ver = QCheckBox("Versión")
        self.chk_ver.setChecked(bool(ctl.cfg.get("puertos_banner")))
        self.chk_ver.setToolTip("Identificar el servicio y su versión (más lento)")
        self.chk_ver.toggled.connect(lambda on: ctl.cfg.set("puertos_banner", bool(on)))
        self.b_todos = piezas.boton("💻 Todos los equipos", "ghost", self._todos,
                                    "Escanear todos los equipos del último escaneo")
        self.f_serv = FiltroCombo("Servicio")
        self.f_serv.cambiado.connect(self._pintar)
        self.f_riesgo = FiltroCombo("Riesgo")
        self.f_riesgo.cambiado.connect(self._pintar)
        self.lay.addLayout(piezas.fila(self.objetivo, self.lista, self.propios, self.b_esc, self.chk_ver, self.b_todos,
                                       self.f_serv, self.f_riesgo, estirar=False))
        self.progreso = Progreso()
        self.progreso.parar.connect(lambda: self._tarea and self._tarea.parar())
        self.lay.addWidget(self.progreso)
        self.aviso = QLabel("")
        self.aviso.setStyleSheet("color: #dc2626; font-weight: 600;")
        self.b_riesgos = piezas.boton("Ver solo estos", "ghost", lambda: self.f_riesgo.poner(riesgo.PELIGRO))
        self.fila_aviso = QWidget()
        fa = piezas.fila(self.aviso, self.b_riesgos)
        fa.setContentsMargins(0, 0, 0, 0)
        self.fila_aviso.setLayout(fa)
        self.fila_aviso.hide()
        self.lay.addWidget(self.fila_aviso)
        self.modelo = TablaSimple(["Equipo", "IP", "Conexión", "Puerto", "Servicio", "Riesgo", "Versión o respuesta",
                                   "Tiempo"], color=self._color, tooltip=lambda f, c: f["motivo"] if c == 5 else None)
        self.tabla, self.proxy = tabla_red(self.modelo, self, columna_ancha=6, orden=(1, True))
        self.tabla.doubleClicked.connect(lambda i: self._abrir(objeto_en(self.tabla, self.proxy, self.modelo, i)))
        menu_equipo(self.tabla, self.proxy, self.modelo, ctl, lambda f: f["p"].ip)
        self.lay.addWidget(self.tabla, 1)
        self.lay.addWidget(piezas.nota("Doble clic = abrir (web, escritorio remoto, SSH, FTP o carpetas)."))
        self._tarea = None
        self._res = []
        self._lista()
        ctl.datos_cambiados.connect(self._pintar)
        ctl.conexion_cambiada.connect(self._pintar)

    def _color(self, f, c):
        if c == 5:
            return riesgo.COLOR.get(f["nivel"])
        if c == 2:
            return COLOR_CONEXION.get(self.ctl.estado_conexion(self.ctl.clave_por_ip(f["p"].ip)))
        return None

    def _lista(self, *_a):
        k = self.lista.currentData()
        self.ctl.cfg.set("puertos_lista", k)
        self.propios.setVisible(k == "personalizada")

    def ir(self, ip: str):
        self.objetivo.setText(ip)
        self.escanear()

    def _todos(self):
        ips = [e.ip for e in self.ctl.equipos_actuales() if not e.es_este]
        if not ips:
            self.avisar("Primero escanea la red en la pestaña Escáner.")
            return
        self.objetivo.setText(", ".join(ips))
        self.escanear()

    def escanear(self):
        if self._tarea is not None and self._tarea.isRunning():
            return
        try:
            ips = descubrir.interpretar_rango(self.objetivo.text())
        except ValueError as e:
            self.avisar(f"Objetivo no válido:\n\n{e}", QMessageBox.Warning)
            return
        lista = clasificar.puertos_lista(self.lista.currentData(), self.propios.text())
        if not lista:
            self.avisar("Escribe los puertos que se van a comprobar (por ejemplo 22, 80, 8000-8100).", QMessageBox.Warning)
            return
        total = len(ips) * len(lista)
        if total > 2_000_000:
            self.avisar(f"Son {total:,} comprobaciones. Reduce el rango o la lista.".replace(",", "."),
                        QMessageBox.Warning)
            return
        if total > 300_000 and not self.host._confirmar_accion(
                "Escaneo largo", f"Son {total:,} comprobaciones y puede tardar varios minutos. ¿Continuar?"
                .replace(",", ".")):
            return
        espera = int(self.ctl.cfg.get("puertos_espera_ms") or 700)
        versiones = self.chk_ver.isChecked()
        self.progreso.empezar(f"Escaneando {len(lista)} puertos en {len(ips)} equipos")
        self.b_esc.setEnabled(False)

        def trabajo():
            return puertos.escanear(ips, lista, espera, 600, versiones, lambda n, x: t.progreso.emit(int(n), str(x)),
                                    t.debe_parar)
        t = tareas.Tarea(trabajo)
        t.progreso.connect(self.progreso.avanzar)
        t.ok.connect(self._hecho)
        t.error.connect(self._fallo)
        self._tarea = t
        t.start()

    def _fallo(self, msg):
        self.progreso.terminar()
        self.b_esc.setEnabled(True)
        self.avisar(f"El escaneo de puertos falló:\n\n{msg}", QMessageBox.Warning)

    def _hecho(self, res):
        self.progreso.terminar()
        self.b_esc.setEnabled(True)
        self._res = res
        self._pintar()
        self.host.set_status(f"✅ {len(res)} puertos abiertos")

    def _pintar(self):
        notas = self.ctl.anotaciones()
        nombres = {e.ip: (notas.get(e.clave) or {}).get("alias") or e.nombre for e in self.ctl.equipos_actuales()}
        servicios, niveles, filas = {}, {}, []
        for p in self._res:
            s = p.servicio or "Desconocido"
            nivel, motivo = riesgo.evaluar(p.puerto, p.servicio, p.version)
            servicios[s] = servicios.get(s, 0) + 1
            niveles[nivel] = niveles.get(nivel, 0) + 1
            filas.append({"p": p, "s": s, "nivel": nivel, "motivo": motivo})
        self.f_serv.cargar(servicios)
        self.f_riesgo.cargar(niveles, riesgo.NIVELES)
        vis = [f for f in filas if self.f_serv.acepta(f["s"]) and self.f_riesgo.acepta(f["nivel"])]
        self.modelo.set_datos([[nombres.get(f["p"].ip, ""), f["p"].ip, texto_conexion(self.ctl, f["p"].ip),
                                f["p"].puerto, f["s"], f["nivel"], f["p"].version, f"{f['p'].ms} ms"] for f in vis], vis)
        partes = [f"{niveles[n]} {t}" for n, t in ((riesgo.PELIGRO, "de peligro"), (riesgo.ADVERTENCIA, "de advertencia"),
                                                   (riesgo.DESCONOCIDO, "no reconocidos")) if niveles.get(n)]
        if partes:
            self.aviso.setText("⚠️ Puertos con riesgo: " + ", ".join(partes))
            self.fila_aviso.show()
        else:
            self.fila_aviso.hide()
        piezas.refrescar_export(self.host)

    def _abrir(self, f):
        if not f:
            return
        p = f["p"]
        try:
            if p.puerto in (139, 445):
                acciones.carpetas(p.ip)
            elif p.puerto == 3389:
                acciones.escritorio_remoto(p.ip)
            elif p.puerto == 22:
                acciones.ssh(p.ip, self.ctl.cfg.get("ssh_usuario") or "")
            elif p.puerto == 21:
                acciones.ftp(p.ip)
            else:
                acciones.web(p.ip, p.puerto, ("cert_emisor" in (p.detalle or {})) or None)
        except (OSError, ValueError) as e:
            self.avisar(f"No se pudo abrir:\n\n{e}", QMessageBox.Warning)

    def filas_export(self):
        return ("Escáner de red · Puertos", self.modelo.HEADERS, self.modelo.filas())


# ── Dispositivos ───────────────────────────────────────────────────────────────
class DispositivosTab(_Pestana):
    def __init__(self, host, ctl):
        super().__init__(host, ctl)
        self.buscar = busqueda()
        self.f_tipo = FiltroCombo("Tipo")
        self.f_tipo.cambiado.connect(self._pintar)
        self.f_estado = FiltroCombo("Estado")
        self.f_estado.cambiado.connect(self._pintar)
        self.lbl = QLabel("")
        self.lbl.setObjectName("countLabel")
        self.lay.addLayout(piezas.fila(self.buscar, self.f_tipo, self.f_estado, None, self.lbl,
                                       piezas.boton("🔄 Actualizar", "primary", self.actualizar), estirar=False))
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        self.modelo = TablaSimple(["Nombre", "IP", "MAC", "Fabricante", "Tipo", "Ubicación", "Estado", "Primera vez",
                                   "Última vez", "Hora", "IP distintas"], color=self._color)
        self.tabla, self.proxy = tabla_red(self.modelo, self, columna_ancha=0, busqueda=self.buscar, orden=(1, True))
        self.tabla.selectionModel().selectionChanged.connect(lambda *_a: self._elegido())
        menu_equipo(self.tabla, self.proxy, self.modelo, ctl, lambda f: f["d"]["ultima_ip"])
        self.ficha = FichaEquipo(ctl)
        self.ficha.guardado.connect(self.actualizar)
        split.addWidget(self.tabla)
        split.addWidget(self.ficha)
        split.setStretchFactor(0, 1)
        split.setSizes([900, 420])
        self.lay.addWidget(split, 1)
        self.disp, self._ahora, self._ips = [], set(), {}
        ctl.red_cambiada.connect(lambda _r: self.actualizar())
        ctl.datos_cambiados.connect(self.actualizar)
        ctl.conexion_cambiada.connect(self._pintar)
        self.actualizar()

    def _color(self, f, c):
        if c == 4:
            return clasificar.COLOR_TIPO.get(f["tipo"])
        if c == 6:
            if f["d"]["critico"] and f["est"] != "Conectado":
                return "#dc2626"
            return "#16a34a" if f["est"] == "Conectado" else "#8a94a6"
        return None

    def actualizar(self):
        red = self.ctl.red
        self.disp = self.ctl.mem.dispositivos(red.id) if red else []
        self._ahora, self._ips = set(), {}
        if red:
            ult = self.ctl.mem.ultimo_escaneo(red.id)
            if ult:
                self._ahora = {v["clave"] for v in self.ctl.mem.vistos(ult["id"])}
            for d in self.disp:
                self._ips[d["clave"]] = len(self.ctl.mem.historial_ip(red.id, d["clave"]))
        self._pintar()

    def _pintar(self):
        tipos, estados, filas = {}, {}, []
        for d in self.disp:
            tipo = d["tipo_manual"] or d["tipo"] or "Otro"
            vivo = self.ctl.estado_conexion(d["clave"])
            est = ("Conectado" if vivo == "Conectado" else "No conectado") if vivo else (
                "Conectado" if d["clave"] in self._ahora else "No conectado")
            marcas = [est] + (["Crítico"] if d["critico"] else []) + (["IP fija"] if d["ip_fija"] else [])
            tipos[tipo] = tipos.get(tipo, 0) + 1
            for m in marcas:
                estados[m] = estados.get(m, 0) + 1
            filas.append({"d": d, "tipo": tipo, "est": est, "marcas": marcas})
        self.f_tipo.cargar(tipos, clasificar.TIPOS)
        self.f_estado.cargar(estados, ["Conectado", "No conectado", "Crítico", "IP fija"])
        estado = self.f_estado.currentData()
        vis = [f for f in filas if self.f_tipo.acepta(f["tipo"]) and (estado is None or estado in f["marcas"])]
        datos = []
        for f in vis:
            d = f["d"]
            datos.append([nombre_dispositivo(d), d["ultima_ip"] or "", d["mac"] or "—",
                          d["fabricante"] or ("MAC privada" if d["mac_privada"] else ""), f["tipo"], d["ubicacion"],
                          f["est"] + (" · crítico" if d["critico"] else ""), fecha(d["primera"]), fecha(d["ultima"]),
                          hora(d["ultima"]), self._ips.get(d["clave"], 0)])
        self.modelo.set_datos(datos, vis)
        red = self.ctl.red
        self.lbl.setText((f"🌐 {red.nombre} · " if red else "") + f"{len(vis)} de {len(filas)} dispositivos")
        piezas.refrescar_export(self.host)

    def _elegido(self):
        f = objeto_en(self.tabla, self.proxy, self.modelo)
        if f is None:
            return
        d = f["d"]
        e = next((x for x in self.ctl.equipos_actuales() if x.clave == d["clave"]), None)
        self.ficha.mostrar(e, d)

    def filas_export(self):
        return ("Escáner de red · Dispositivos", self.modelo.HEADERS, self.modelo.filas())


# ── Comparar ───────────────────────────────────────────────────────────────────
ORDEN_CAMBIO = ["Nuevo", "Otra MAC en la misma IP", "Ya no está", "Cambio de IP", "Puertos abiertos", "Puertos cerrados",
                "Cambio de nombre"]
COLOR_CAMBIO = {"Nuevo": "#ea580c", "Otra MAC en la misma IP": "#dc2626", "Ya no está": "#8a94a6",
                "Cambio de IP": "#2563eb", "Puertos abiertos": "#ca8a04", "Puertos cerrados": "#16a34a",
                "Cambio de nombre": "#4a3aa7"}


def _txt_escaneo(e: dict) -> str:
    origen = " · vigilante" if e.get("origen") == "vigilante" else ""
    rapido = "" if e.get("profundo", 1) else " · rápido"
    return f"{fecha_hora(e['inicio'])} · {e['equipos']} equipos{rapido}{origen}"


class CompararTab(_Pestana):
    def __init__(self, host, ctl):
        super().__init__(host, ctl)
        self.antes = QComboBox()
        self.antes.activated.connect(lambda _i: self.comparar())
        self.despues = QComboBox()
        self.despues.activated.connect(lambda _i: self.comparar())
        self.f_cambio = FiltroCombo("Cambio")
        self.f_cambio.cambiado.connect(self._pintar)
        self.lay.addLayout(piezas.fila(QLabel("Antes"), self.antes, QLabel("Después"), self.despues, self.f_cambio, None,
                                       piezas.boton("🔄 Actualizar", "primary", self.actualizar), estirar=False))
        self.modelo = TablaSimple(["Cambio", "Nivel", "Equipo", "IP", "Conexión", "MAC", "Antes", "Después"],
                                  color=lambda f, c: COLOR_CAMBIO.get(f["cambio"]) if c == 0 else
                                  (COLOR_NIVEL.get(f["nivel"]) if c == 1 else None))
        self.tabla, self.proxy = tabla_red(self.modelo, self, columna_ancha=6)
        menu_equipo(self.tabla, self.proxy, self.modelo, ctl, lambda f: f["ip"])
        self.lay.addWidget(self.tabla, 1)
        self.nota = piezas.nota("")
        self.lay.addWidget(self.nota)
        self.filas = []
        ctl.red_cambiada.connect(lambda _r: self.actualizar())
        ctl.escaneo_terminado.connect(lambda _r: self.actualizar())
        ctl.datos_cambiados.connect(self._pintar)
        self.actualizar()

    def actualizar(self):
        red = self.ctl.red
        esc = self.ctl.mem.escaneos(red.id, 300) if red else []
        for combo in (self.antes, self.despues):
            combo.clear()
            for e in esc:
                combo.addItem(_txt_escaneo(e), e["id"])
            piezas.ajustar_combo(combo)
        if len(esc) >= 2:
            self.despues.setCurrentIndex(0)
            self.antes.setCurrentIndex(1)
        self.comparar()

    def comparar(self):
        a, b = self.antes.currentData(), self.despues.currentData()
        if a is None or b is None or a == b:
            self.filas = []
        else:
            if self.antes.currentIndex() < self.despues.currentIndex():
                a, b = b, a
            self.filas = self.ctl.mem.comparar(a, b)
        cuenta = {}
        for f in self.filas:
            cuenta[f["cambio"]] = cuenta.get(f["cambio"], 0) + 1
        self.f_cambio.cargar(cuenta, ORDEN_CAMBIO)
        self._pintar()

    def _pintar(self):
        notas = self.ctl.anotaciones()
        vis = [f for f in self.filas if self.f_cambio.acepta(f["cambio"])]
        self.modelo.set_datos([[f["cambio"], f["nivel"], (notas.get(f["clave"]) or {}).get("alias") or f["nombre"],
                                f["ip"], texto_conexion(self.ctl, f["ip"]), f["mac"] or "—", f["antes"], f["ahora"]]
                               for f in vis], vis)
        n = self.antes.count()
        self.nota.setText("Hacen falta al menos dos escaneos de la misma red." if n < 2 else
                          ("Los dos escaneos tienen los mismos equipos." if not self.filas else ""))
        piezas.refrescar_export(self.host)

    def filas_export(self):
        return ("Escáner de red · Comparación", self.modelo.HEADERS, self.modelo.filas())


# ── Conflictos de IP ───────────────────────────────────────────────────────────
class ConflictosTab(_Pestana):
    def __init__(self, host, ctl):
        super().__init__(host, ctl)
        self.desde = QLineEdit()
        self.desde.setPlaceholderText("192.168.1.100")
        self.desde.setFixedWidth(130)
        self.hasta = QLineEdit()
        self.hasta.setPlaceholderText("192.168.1.200")
        self.hasta.setFixedWidth(130)
        self.f_nivel = FiltroCombo("Nivel")
        self.f_nivel.cambiado.connect(self._pintar)
        self.lay.addLayout(piezas.fila(QLabel("Rango DHCP"), self.desde, self.hasta,
                                       piezas.boton("💾 Guardar", "ghost", self._guardar_dhcp,
                                                    "Guardar el rango que reparte el servidor DHCP"),
                                       self.f_nivel, None, piezas.boton("🔄 Actualizar", "primary", self.actualizar),
                                       estirar=False))
        self.tabs = piezas.pestanas()
        self.modelo = TablaSimple(["Nivel", "Conflicto", "IP", "Equipos", "Detalle", "Fecha", "Hora"],
                                  color=lambda f, c: COLOR_NIVEL.get(f["nivel"]) if c == 0 else None)
        self.tabla, self.proxy = tabla_red(self.modelo, self, columna_ancha=4)
        self.tabs.addTab(self.tabla, "⚠️ Conflictos")
        self.modelo2 = TablaSimple(["IP", "Estado", "En el rango DHCP", "Última vez usada", "Recomendada"],
                                   color=lambda f, c: "#16a34a" if c == 4 and f["recomendada"] else None)
        self.tabla2, self.proxy2 = tabla_red(self.modelo2, self, columna_ancha=1, orden=(0, True))
        menu_equipo(self.tabla2, self.proxy2, self.modelo2, ctl, lambda f: f["ip"])
        self.tabs.addTab(self.tabla2, "✅ IP libres")
        self.tabs.currentChanged.connect(lambda _i: piezas.refrescar_export(self.host))
        self.lay.addWidget(self.tabs, 1)
        self.nota = piezas.nota("")
        self.lay.addWidget(self.nota)
        self.filas = []
        ctl.red_cambiada.connect(lambda _r: self.actualizar())
        ctl.datos_cambiados.connect(self.actualizar)
        self.actualizar()

    def actualizar(self):
        red = self.ctl.red
        self.desde.setText(red.dhcp_desde if red else "")
        self.hasta.setText(red.dhcp_hasta if red else "")
        dias = int(self.ctl.cfg.get("conflictos_dias") or 7)
        self.filas = self.ctl.mem.conflictos(red.id, dias) if red else []
        cuenta = {}
        for f in self.filas:
            cuenta[f["nivel"]] = cuenta.get(f["nivel"], 0) + 1
        self.f_nivel.cargar(cuenta, ["Crítico", "Aviso", "Información"])
        self._pintar()
        libres = self.ctl.mem.ip_libres(red.id) if red else []
        self.modelo2.set_datos([[f["ip"], f["estado"], f["dhcp"], fecha(f["ultima"]) or "Nunca",
                                 "Sí" if f["recomendada"] else "No"] for f in libres], libres)
        rec = sum(1 for f in libres if f["recomendada"])
        self.tabs.setTabText(1, f"✅ IP libres · {rec} recomendadas" if libres else "✅ IP libres")
        partes = [f"Se revisan los últimos {dias} días."]
        partes.append("Npcap instalado: las IP duplicadas se ven directamente." if npcap.disponible() else
                      "Sin Npcap, una IP duplicada se detecta por indicios (dos MAC para la misma IP en escaneos "
                      "distintos); con Npcap se ve en el momento.")
        if red and not (red.dhcp_desde and red.dhcp_hasta):
            partes.append("Indica el rango DHCP arriba para detectar IP fijas dentro de él y recomendar IP libres.")
        self.nota.setText(" ".join(partes))

    def _pintar(self):
        vis = [f for f in self.filas if self.f_nivel.acepta(f["nivel"])]
        self.modelo.set_datos([[f["nivel"], f["tipo"], f["ip"], f["equipos"], f["detalle"], fecha(f.get("momento")),
                                hora(f.get("momento"))] for f in vis], vis)
        self.tabs.setTabText(0, f"⚠️ Conflictos · {len(self.filas)}" if self.filas else "⚠️ Conflictos")
        piezas.refrescar_export(self.host)

    def _guardar_dhcp(self):
        red = self.ctl.red
        if red is None:
            self.avisar("Primero escanea la red.")
            return
        d, h = self.desde.text().strip(), self.hasta.text().strip()
        if bool(d) != bool(h):
            self.avisar("Escribe la primera y la última IP del rango (o deja las dos vacías).", QMessageBox.Warning)
            return
        try:
            if d:
                net = ipaddress.ip_network(red.subred, strict=False)
                for x in (d, h):
                    if ipaddress.IPv4Address(x) not in net:
                        raise ValueError(f"{x} no es de la red {red.subred}")
                if ipaddress.IPv4Address(d) > ipaddress.IPv4Address(h):
                    raise ValueError("La primera IP es mayor que la última")
        except ValueError as e:
            self.avisar(f"Rango DHCP no válido:\n\n{e}", QMessageBox.Warning)
            return
        self.ctl.mem.editar_red(red.id, dhcp_desde=d, dhcp_hasta=h)
        self.ctl.refrescar_red()
        self.actualizar()
        self.host.set_status("✅ Rango DHCP guardado")

    def filas_export(self):
        if self.tabs.currentIndex() == 1:
            return ("Escáner de red · IP libres", self.modelo2.HEADERS, self.modelo2.filas())
        return ("Escáner de red · Conflictos de IP", self.modelo.HEADERS, self.modelo.filas())


# ── Seguridad ──────────────────────────────────────────────────────────────────
class SeguridadTab(_Pestana):
    def __init__(self, host, ctl):
        super().__init__(host, ctl)
        self.b_rev = piezas.boton("🛡️ Revisar", "primary", self.revisar,
                                  "Revisar la red y los equipos del último escaneo (solo se pregunta, no se ataca nada)")
        self.f_nivel = FiltroCombo("Nivel")
        self.f_nivel.cambiado.connect(self._pintar)
        self.f_area = FiltroCombo("Área")
        self.f_area.cambiado.connect(self._pintar)
        self.lbl = QLabel("")
        self.lbl.setObjectName("countLabel")
        self.lay.addLayout(piezas.fila(self.b_rev, self.f_nivel, self.f_area, None, self.lbl, estirar=False))
        self.progreso = Progreso()
        self.progreso.parar.connect(lambda: self._tarea and self._tarea.parar())
        self.lay.addWidget(self.progreso)
        self.modelo = TablaSimple(["Nivel", "Área", "Hallazgo", "Equipo", "IP", "Conexión", "Detalle", "Recomendación"],
                                  color=lambda h, c: COLOR_NIVEL.get(h["nivel"]) if c == 0 else None)
        self.tabla, self.proxy = tabla_red(self.modelo, self, columna_ancha=6)
        menu_equipo(self.tabla, self.proxy, self.modelo, ctl, lambda h: h.get("ip", ""))
        self.lay.addWidget(self.tabla, 1)
        self.lay.addWidget(piezas.nota("Router (MAC cambiada, suplantación), servidores DHCP, UPnP y puertos abiertos a "
                                       "Internet, doble NAT, conflictos que ha visto Windows y, por equipo, Telnet, SMBv1, "
                                       "escritorio remoto sin NLA, FTP anónimo, paneles sin HTTPS y SNMP «public»."))
        self.hallazgos, self._momento, self._tarea = [], 0, None
        ctl.red_cambiada.connect(lambda _r: self.actualizar())
        ctl.datos_cambiados.connect(self._pintar)
        self.actualizar()

    def actualizar(self):
        red = self.ctl.red
        r = self.ctl.mem.ultima_revision(red.id) if red else None
        self.hallazgos = (r or {}).get("hallazgos", [])
        self._momento = (r or {}).get("momento", 0)
        self._pintar()

    def revisar(self):
        if self._tarea is not None and self._tarea.isRunning():
            return
        equipos = self.ctl.equipos_actuales()
        if not equipos:
            self.avisar("Primero escanea la red en la pestaña Escáner (con «Identificar» marcado).")
            return
        red = self.ctl.red
        ad = self.ctl.resultado.adaptador if self.ctl.resultado else descubrir.adaptador_principal()
        comunidad = self.ctl.cfg.get("comunidad_snmp") or "public"
        self.progreso.empezar("Revisando la seguridad")
        self.b_rev.setEnabled(False)

        def trabajo():
            av = lambda n, x: t.progreso.emit(int(n), str(x))  # noqa: E731
            r = seguridad.revisar_red(ad, equipos, red.puerta_mac if red else "",
                                      lambda n, x: av(n * 0.4, x), t.debe_parar)
            eq = seguridad.revisar_equipos([e for e in equipos if not e.es_este], comunidad,
                                           lambda n, x: av(40 + n * 0.6, x), t.debe_parar)
            return r["hallazgos"] + eq, r["info"]
        t = tareas.Tarea(trabajo)
        t.progreso.connect(self.progreso.avanzar)
        t.ok.connect(self._hecho)
        t.error.connect(self._fallo)
        self._tarea = t
        t.start()

    def _fallo(self, msg):
        self.progreso.terminar()
        self.b_rev.setEnabled(True)
        self.avisar(f"La revisión falló:\n\n{msg}", QMessageBox.Warning)

    def _hecho(self, r):
        self.progreso.terminar()
        self.b_rev.setEnabled(True)
        hallazgos, info = r
        notas = self.ctl.anotaciones()
        por_ip = {e.ip: (notas.get(e.clave) or {}).get("alias") for e in self.ctl.equipos_actuales()}
        for h in hallazgos:
            if h.get("ip") and por_ip.get(h["ip"]):
                h["equipo"] = por_ip[h["ip"]]
        self.hallazgos, self._momento = hallazgos, time.time()
        if self.ctl.red:
            self.ctl.mem.guardar_revision(self.ctl.red.id, {"hallazgos": hallazgos, "info": _a_json(info)})
            for h in hallazgos:
                if h["nivel"] == "Crítico":
                    self.ctl.mem.alerta_suelta(self.ctl.red.id, "Crítico", "Seguridad", f"{h['que']}: {h['detalle']}",
                                               "", h.get("ip", ""),
                                               huella=f"seg|{self.ctl.red.id}|{h['que']}|{h.get('ip')}|"
                                                      f"{int(time.time() // 86400)}")
            self.ctl.datos_cambiados.emit()
        self._pintar()
        self.host.set_status(f"✅ Revisión terminada: {sum(1 for h in hallazgos if h['nivel'] == 'Crítico')} críticos")

    def _pintar(self):
        n = {k: sum(1 for h in self.hallazgos if h["nivel"] == k) for k in ORDEN_NIVEL}
        self.f_nivel.cargar({k: v for k, v in n.items() if v}, list(ORDEN_NIVEL))
        areas = {}
        for h in self.hallazgos:
            areas[h["area"]] = areas.get(h["area"], 0) + 1
        self.f_area.cargar(areas)
        notas = self.ctl.anotaciones()
        alias_ip = {e.ip: (notas.get(e.clave) or {}).get("alias") for e in self.ctl.equipos_actuales()}
        vis = sorted([h for h in self.hallazgos if self.f_nivel.acepta(h["nivel"]) and self.f_area.acepta(h["area"])],
                     key=lambda h: ORDEN_NIVEL.get(h["nivel"], 9))
        self.modelo.set_datos([[h["nivel"], h["area"], h["que"], alias_ip.get(h.get("ip", "")) or h.get("equipo", ""),
                                h.get("ip", ""), texto_conexion(self.ctl, h.get("ip", "")) if h.get("ip") else "",
                                h["detalle"], h.get("consejo", "")] for h in vis], vis)
        self.lbl.setText(f"🔴 Críticos: {n['Crítico']} · 🟡 Avisos: {n['Aviso']} · 🟢 Correctos: {n['Correcto']} · "
                         f"última revisión: {fecha_hora(self._momento) or 'nunca'}")
        piezas.refrescar_export(self.host)

    def filas_export(self):
        return ("Escáner de red · Seguridad", self.modelo.HEADERS, self.modelo.filas())


def _a_json(info: dict) -> dict:
    salida = {}
    for k, v in (info or {}).items():
        try:
            json.dumps(v)
            salida[k] = v
        except (TypeError, ValueError):
            salida[k] = str(v)
    return salida


# ── Calidad ────────────────────────────────────────────────────────────────────
NOTAS_CAL = ["Buena", "Regular", "Mala", "Sin respuesta"]
COLOR_CAL = {"Buena": "#16a34a", "Regular": "#ca8a04", "Mala": "#dc2626", "Sin respuesta": "#8a94a6"}


class CalidadTab(_Pestana):
    def __init__(self, host, ctl):
        super().__init__(host, ctl)
        self.objetivo = QLineEdit()
        self.objetivo.setPlaceholderText("Vacío = todos los del último escaneo")
        self.objetivo.setMinimumWidth(220)
        self.objetivo.returnPressed.connect(self.medir)
        self.b_med = piezas.boton("📈 Medir", "primary", self.medir, "Medir la calidad de la conexión")
        self.f_nota = FiltroCombo("Valoración")
        self.f_nota.cambiado.connect(self._pintar)
        self.lay.addLayout(piezas.fila(self.objetivo, self.b_med, self.f_nota, estirar=True))
        self.progreso = Progreso()
        self.progreso.parar.connect(lambda: self._tarea and self._tarea.parar())
        self.lay.addWidget(self.progreso)
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        self.modelo = TablaSimple(["Equipo", "IP", "Conexión", "Valoración", "Media", "Mínima", "Máxima", "Variación",
                                   "Pérdida", "Fecha", "Hora"],
                                  color=lambda f, c: COLOR_CAL.get(f["nota"]) if c == 3 else None)
        self.tabla, self.proxy = tabla_red(self.modelo, self, columna_ancha=0, orden=(1, True))
        self.tabla.selectionModel().selectionChanged.connect(lambda *_a: self._elegido())
        menu_equipo(self.tabla, self.proxy, self.modelo, ctl, lambda f: f["ip"])
        der = QWidget()
        dl = QVBoxLayout(der)
        dl.setContentsMargins(0, 0, 0, 0)
        self.titulo = QLabel("Elige un equipo")
        self.titulo.setObjectName("fieldLabel")
        dl.addWidget(self.titulo)
        self.grafica = SerieChart()
        dl.addWidget(self.grafica, 1)
        split.addWidget(self.tabla)
        split.addWidget(der)
        split.setStretchFactor(0, 1)
        split.setSizes([900, 380])
        self.lay.addWidget(split, 1)
        self.resultados, self._tarea = {}, None
        ctl.red_cambiada.connect(lambda _r: self.actualizar())
        ctl.datos_cambiados.connect(self._pintar)
        ctl.conexion_cambiada.connect(self._pintar)
        self.actualizar()

    def ir(self, ip: str):
        self.objetivo.setText(ip)
        self.medir()

    def actualizar(self):
        self.resultados = {}
        red = self.ctl.red
        if red:
            for m in self.ctl.mem.calidad(red.id):
                if m["ip"] not in self.resultados:
                    self.resultados[m["ip"]] = {
                        "enviados": m["enviados"], "recibidos": m["recibidos"],
                        "perdida": 100.0 * (m["enviados"] - m["recibidos"]) / max(1, m["enviados"]),
                        "media": m["media"], "minimo": m["minimo"], "maximo": m["maximo"], "variacion": m["variacion"],
                        "serie": [], "momento": m["momento"], "clave": m["clave"]}
        self._pintar()

    def medir(self):
        if self._tarea is not None and self._tarea.isRunning():
            return
        texto = self.objetivo.text().strip()
        equipos = self.ctl.equipos_actuales()
        if texto:
            try:
                ips = descubrir.interpretar_rango(texto)
            except ValueError as e:
                self.avisar(f"Objetivo no válido:\n\n{e}", QMessageBox.Warning)
                return
        else:
            ips = [e.ip for e in equipos if not e.es_este]
        if not ips:
            self.avisar("Primero escanea la red o escribe una IP.")
            return
        if len(ips) > 256:
            self.avisar("Mide como máximo 256 equipos a la vez.", QMessageBox.Warning)
            return
        n = int(self.ctl.cfg.get("calidad_pings") or 20)
        intervalo = int(self.ctl.cfg.get("calidad_intervalo_ms") or 250)
        claves = {e.ip: e.clave for e in equipos}
        self.progreso.empezar(f"Midiendo {len(ips)} equipos ({n} pings cada uno)")
        self.b_med.setEnabled(False)

        def trabajo():
            return calidad.medir_varios(ips, n, intervalo, lambda a, x: t.progreso.emit(int(a), str(x)),
                                        t.debe_parar), claves
        t = tareas.Tarea(trabajo)
        t.progreso.connect(self.progreso.avanzar)
        t.ok.connect(self._hecho)
        t.error.connect(self._fallo)
        self._tarea = t
        t.start()

    def _fallo(self, msg):
        self.progreso.terminar()
        self.b_med.setEnabled(True)
        self.avisar(f"La medición falló:\n\n{msg}", QMessageBox.Warning)

    def _hecho(self, r):
        self.progreso.terminar()
        self.b_med.setEnabled(True)
        res, claves = r
        ahora = time.time()
        for ip, m in res.items():
            m["momento"], m["clave"] = ahora, claves.get(ip, f"IP:{ip}")
            self.resultados[ip] = m
            if self.ctl.red and m["enviados"]:
                self.ctl.mem.guardar_calidad(self.ctl.red.id, m["clave"], ip, m)
        self._pintar()
        malas = sum(1 for m in res.values() if calidad.nota(m) in ("Mala", "Sin respuesta"))
        self.host.set_status(f"✅ Medición terminada: {malas} con problemas" if malas else
                             "✅ Medición terminada: todo correcto")

    def _pintar(self):
        notas = self.ctl.anotaciones()
        nombres = {e.ip: (notas.get(e.clave) or {}).get("alias") or e.nombre for e in self.ctl.equipos_actuales()}
        cuenta, filas = {}, []
        for ip, m in self.resultados.items():
            k = calidad.nota(m)
            cuenta[k] = cuenta.get(k, 0) + 1
            filas.append({"ip": ip, "m": m, "nota": k})
        self.f_nota.cargar(cuenta, NOTAS_CAL)
        vis = [f for f in filas if self.f_nota.acepta(f["nota"])]
        self.modelo.set_datos([[nombres.get(f["ip"], ""), f["ip"], texto_conexion(self.ctl, f["ip"]), f["nota"],
                                _ms(f["m"]["media"]), _ms(f["m"]["minimo"]), _ms(f["m"]["maximo"]),
                                _ms(f["m"]["variacion"]), f"{f['m']['perdida']:.0f} %", fecha(f["m"].get("momento")),
                                hora(f["m"].get("momento"))] for f in vis], vis)
        piezas.refrescar_export(self.host)

    def _elegido(self):
        f = objeto_en(self.tabla, self.proxy, self.modelo)
        if f is None:
            return
        m = f["m"]
        self.titulo.setText(f"📈 {f['ip']}")
        self.grafica.cargar(m.get("serie") or [], m["enviados"] if m.get("serie") else 0)

    def filas_export(self):
        return ("Escáner de red · Calidad", self.modelo.HEADERS, self.modelo.filas())


# ── Alertas y presencia ────────────────────────────────────────────────────────
class AlertasTab(_Pestana):
    def __init__(self, host, ctl):
        super().__init__(host, ctl)
        self.f_nivel = FiltroCombo("Nivel")
        self.f_nivel.cambiado.connect(self._pintar)
        self.solo_nuevas = QCheckBox("Solo sin leer")
        self.solo_nuevas.toggled.connect(lambda _on: self.actualizar())
        self.periodo = piezas.combo(["24 horas", "3 días", "7 días"])
        self.periodo.setCurrentIndex(2)
        self.periodo.currentIndexChanged.connect(lambda _i: self._presencia())
        self.lay.addLayout(piezas.fila(self.f_nivel, self.solo_nuevas,
                                       piezas.boton("✔️ Marcar como leídas", "ghost", self._leidas),
                                       QLabel("Presencia:"), self.periodo, None,
                                       piezas.boton("🔄 Actualizar", "primary", self.actualizar), estirar=False))
        self.tabs = piezas.pestanas()
        self.modelo = TablaSimple(["Fecha", "Hora", "Nivel", "Tipo", "Equipo", "Detalle", "Leída"],
                                  color=lambda a, c: COLOR_NIVEL.get(a["nivel"]) if c == 2 else None)
        self.tabla, self.proxy = tabla_red(self.modelo, self, columna_ancha=5)
        menu_equipo(self.tabla, self.proxy, self.modelo, ctl, lambda a: a.get("ip") or "")
        self.tabs.addTab(self.tabla, "🔔 Alertas")
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        self.grid = PresenciaGrid()
        sc.setWidget(self.grid)
        self.tabs.addTab(sc, "🟩 Presencia por horas")
        self.tabs.currentChanged.connect(lambda _i: piezas.refrescar_export(self.host))
        self.lay.addWidget(self.tabs, 1)
        self.lay.addWidget(piezas.nota("Las alertas y la presencia salen de los escaneos hechos desde MASys. Para vigilar "
                                       "la red con la aplicación cerrada está el vigilante de MAScanRed."))
        self.alertas = []
        ctl.red_cambiada.connect(lambda _r: self.actualizar())
        ctl.datos_cambiados.connect(self.actualizar)
        self.actualizar()

    def actualizar(self):
        red = self.ctl.red
        self.alertas = self.ctl.mem.alertas(red.id, solo_nuevas=self.solo_nuevas.isChecked()) if red else []
        cuenta = {}
        for a in self.alertas:
            cuenta[a["nivel"]] = cuenta.get(a["nivel"], 0) + 1
        self.f_nivel.cargar(cuenta, ["Crítico", "Aviso", "Información"])
        self._pintar()
        self._presencia()

    def _pintar(self):
        notas = self.ctl.anotaciones()
        vis = [a for a in self.alertas if self.f_nivel.acepta(a["nivel"])]
        self.modelo.set_datos([[fecha(a["momento"]), hora(a["momento"]), a["nivel"], a["tipo"],
                                (notas.get(a.get("clave") or "") or {}).get("alias") or a.get("ip") or "—", a["texto"],
                                "Sí" if a.get("leida") else "No"] for a in vis], vis)
        n = sum(1 for a in self.alertas if not a.get("leida"))
        self.tabs.setTabText(0, f"🔔 Alertas · {n} sin leer" if n else "🔔 Alertas")
        piezas.refrescar_export(self.host)

    def _presencia(self):
        red = self.ctl.red
        horas = (24, 72, 168)[self.periodo.currentIndex()]
        ahora = int(time.time())
        inicio = ahora - ahora % 3600 - (horas - 1) * 3600
        if red is None:
            self.grid.cargar([], set(), inicio, horas)
            return
        por_clave = {}
        for clave, m, _ip in self.ctl.mem.presencia(red.id, None, inicio):
            por_clave.setdefault(clave, []).append(m)
        disp = {d["clave"]: d for d in self.ctl.mem.dispositivos(red.id)}
        filas = [(k, nombre_dispositivo(disp[k]) if k in disp else k, presencia_por_horas(v, inicio, horas))
                 for k, v in por_clave.items()]
        filas.sort(key=lambda f: f[1].lower())
        miradas = presencia_por_horas(self.ctl.mem.momentos_observados(red.id, inicio), inicio, horas)
        self.grid.cargar(filas, miradas, inicio, horas)

    def _leidas(self):
        if self.ctl.red is not None:
            self.ctl.mem.marcar_leidas(self.ctl.red.id)
            self.ctl.datos_cambiados.emit()

    def filas_export(self):
        if self.tabs.currentIndex() != 0:
            return None
        return ("Escáner de red · Alertas", self.modelo.HEADERS, self.modelo.filas())


# ── Redes ──────────────────────────────────────────────────────────────────────
class RedesTab(_Pestana):
    def __init__(self, host, ctl):
        super().__init__(host, ctl)
        self.lay.addLayout(piezas.fila(piezas.boton("✔️ Usar esta red", "primary", self._usar,
                                                    "Trabajar con la red elegida (también con doble clic)"),
                                       None, piezas.boton("🔄 Actualizar", "primary", self.actualizar), estirar=False))
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        self.modelo = TablaSimple(["Nombre", "Subred", "Router", "MAC del router", "Equipos", "Escaneos", "Primera vez",
                                   "Última vez"],
                                  color=lambda r, c: "#2563eb" if c == 0 and self.ctl.red and r.id == self.ctl.red.id
                                  else None)
        self.tabla, self.proxy = tabla_red(self.modelo, self, columna_ancha=0)
        self.tabla.selectionModel().selectionChanged.connect(lambda *_a: self._elegido())
        self.tabla.doubleClicked.connect(lambda _i: self._usar())
        g, gl = piezas.grupo("Red elegida")
        f = QFormLayout()
        self.e_nombre = QLineEdit()
        self.e_nombre.setPlaceholderText("Oficina central, cliente…")
        f.addRow("Nombre", self.e_nombre)
        self.e_info = QLabel("")
        self.e_info.setWordWrap(True)
        self.e_info.setObjectName("mutedInfoLabel")
        f.addRow("Datos", self.e_info)
        self.e_notas = QPlainTextEdit()
        self.e_notas.setPlaceholderText("Notas de la red (contacto, ubicación del router…; contraseñas NO)")
        self.e_notas.setFixedHeight(110)
        f.addRow("Notas", self.e_notas)
        gl.addLayout(f)
        self.b_quitar = piezas.boton("✕ Quitar", "danger", self._quitar, "Quitar la red y toda su memoria")
        self.b_guardar = piezas.boton("💾 Guardar", "primary", self._guardar, "Guardar el nombre y las notas")
        gl.addLayout(piezas.fila(self.b_quitar, None, self.b_guardar, estirar=False))
        der = QWidget()
        dl = QVBoxLayout(der)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.addWidget(g)
        dl.addStretch(1)
        der.setMinimumWidth(340)
        split.addWidget(self.tabla)
        split.addWidget(der)
        split.setStretchFactor(0, 1)
        split.setSizes([900, 380])
        self.lay.addWidget(split, 1)
        self.lay.addWidget(piezas.nota("Cada red se reconoce sola por la MAC de su router y guarda su propia memoria."))
        self._editable(False)
        ctl.red_cambiada.connect(lambda _r: self.actualizar())
        ctl.escaneo_terminado.connect(lambda _r: self.actualizar())
        self.actualizar()

    def _editable(self, si: bool):
        for x in (self.e_nombre, self.e_notas, self.b_quitar, self.b_guardar):
            x.setEnabled(si)

    def actualizar(self):
        redes = self.ctl.mem.redes()
        actual = self.ctl.red.id if self.ctl.red else None
        datos = []
        for r in redes:
            datos.append([r.nombre + ("  (en uso)" if r.id == actual else ""), r.subred, r.puerta_ip or "—",
                          r.puerta_mac or "—", len(self.ctl.mem.dispositivos(r.id)),
                          len(self.ctl.mem.escaneos(r.id, 100000)), fecha(r.creada), fecha(r.vista)])
        self.modelo.set_datos(datos, redes)
        self._editable(False)
        piezas.refrescar_export(self.host)

    def _sel(self):
        return objeto_en(self.tabla, self.proxy, self.modelo)

    def _elegido(self):
        r = self._sel()
        self._editable(r is not None)
        if r is None:
            return
        self.e_nombre.setText(r.nombre)
        self.e_notas.setPlainText(r.notas)
        self.e_info.setText(f"{r.subred} · router {r.puerta_ip or '—'} ({r.puerta_mac or 'sin MAC'})"
                            + (f"\nRango DHCP {r.dhcp_desde} – {r.dhcp_hasta}" if r.dhcp_desde else ""))

    def _usar(self):
        r = self._sel()
        if r is not None:
            self.ctl.usar_red(r.id)
            self.host.set_status(f"✅ Trabajando con {self.ctl.red.nombre}")

    def _guardar(self):
        r = self._sel()
        nombre = self.e_nombre.text().strip()
        if r is None:
            return
        if not nombre:
            self.avisar("Escribe un nombre para la red.", QMessageBox.Warning)
            return
        self.ctl.mem.editar_red(r.id, nombre=nombre, notas=self.e_notas.toPlainText().strip())
        self.ctl.refrescar_red()
        self.actualizar()
        self.host.set_status("✅ Red guardada")

    def _quitar(self):
        r = self._sel()
        if r is None:
            return
        if not self.host._confirmar_accion(
                "Quitar la red", f"Se borrará «{r.nombre}» con toda su memoria: dispositivos, anotaciones, escaneos, "
                "alertas, presencia y mediciones. No se puede deshacer.\n\n¿Continuar?", QMessageBox.Warning):
            return
        self.ctl.mem.quitar_red(r.id)
        if self.ctl.red and self.ctl.red.id == r.id:
            redes = self.ctl.mem.redes()
            if redes:
                self.ctl.usar_red(redes[0].id)
            else:
                self.ctl.red = None
                self.ctl.cfg.set("red_actual", 0)
                self.ctl.red_cambiada.emit(None)
        self.actualizar()
        self.ctl.datos_cambiados.emit()

    def filas_export(self):
        return ("Escáner de red · Redes", self.modelo.HEADERS, self.modelo.filas())


# ── Opciones ───────────────────────────────────────────────────────────────────
class OpcionesTab(_Pestana):
    def __init__(self, host, ctl):
        super().__init__(host, ctl)
        cfg = ctl.cfg
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        cuerpo = QWidget()
        v = QVBoxLayout(cuerpo)
        v.setSpacing(10)

        def spin(clave, lo, hi, sufijo, paso=1):
            s = QSpinBox()
            s.setRange(lo, hi)
            s.setSingleStep(paso)
            s.setSuffix(sufijo)
            s.setValue(int(cfg.get(clave)))
            s.setMaximumWidth(160)
            s.valueChanged.connect(lambda x: cfg.set(clave, int(x)))
            return s

        def casilla(clave, texto):
            c = QCheckBox(texto)
            c.setChecked(bool(cfg.get(clave)))
            c.toggled.connect(lambda on: cfg.set(clave, bool(on)))
            return c

        def texto(clave, ph):
            e = QLineEdit(cfg.get(clave) or "")
            e.setPlaceholderText(ph)
            e.setMaximumWidth(260)
            e.editingFinished.connect(lambda: cfg.set(clave, e.text().strip()))
            return e

        g, gl = piezas.grupo("📡 Escáner")
        f = QFormLayout()
        f.addRow("Conexiones a la vez", spin("hilos", 16, 512, "", 16))
        f.addRow("Comunidad SNMP", texto("comunidad_snmp", "public"))
        f.addRow("", casilla("usar_npcap", "Usar Npcap si está instalado (IP duplicadas y DHCP en bruto)"))
        self.vivo = spin("vivo_segundos", 0, 3600, " s", 10)
        self.vivo.setToolTip("0 = no comprobar. Solo mientras esta sección está a la vista.")
        self.vivo.valueChanged.connect(lambda _x: ctl.aplicar_vivo())
        f.addRow("Conectados en vivo cada", self.vivo)
        gl.addLayout(f)
        v.addWidget(g)
        g, gl = piezas.grupo("🔌 Puertos y 📈 calidad")
        f = QFormLayout()
        f.addRow("Espera por puerto", spin("puertos_espera_ms", 100, 5000, " ms", 100))
        f.addRow("Pings por equipo", spin("calidad_pings", 5, 200, ""))
        f.addRow("Entre pings", spin("calidad_intervalo_ms", 50, 2000, " ms", 50))
        f.addRow("Conflictos de IP: últimos", spin("conflictos_dias", 1, 365, " días"))
        gl.addLayout(f)
        v.addWidget(g)
        g, gl = piezas.grupo("🖥️ Acciones sobre equipos")
        f = QFormLayout()
        f.addRow("Usuario SSH", texto("ssh_usuario", "administrador"))
        f.addRow("Aviso antes de apagar", spin("apagado_segundos", 0, 600, " s", 10))
        gl.addLayout(f)
        v.addWidget(g)
        g, gl = piezas.grupo("🧰 Npcap")
        self.lbl_npcap = QLabel("")
        self.lbl_npcap.setWordWrap(True)
        gl.addWidget(self.lbl_npcap)
        gl.addWidget(piezas.nota("Npcap no se reparte con MASys (su licencia no lo permite): se descarga de npcap.com, se "
                                 "comprueba su firma y se abre su instalador, que aceptas tú."))
        self.b_npcap = piezas.boton("📥 Instalar Npcap…", "ghost", self._instalar_npcap)
        gl.addLayout(piezas.fila(self.b_npcap))
        v.addWidget(g)
        g, gl = piezas.grupo("🗄️ Datos")
        gl.addWidget(piezas.nota("La memoria de las redes está en escaner_red.db, junto a multisys.db. Es independiente de "
                                 "la de MAScanRed."))
        gl.addLayout(piezas.fila(piezas.boton("✕ Borrar las alertas leídas", "danger", self._borrar_alertas,
                                              "La memoria de las redes no se toca")))
        v.addWidget(g)
        v.addStretch(1)
        sc.setWidget(cuerpo)
        self.lay.addWidget(sc, 1)
        self._estado_npcap()

    def _estado_npcap(self):
        npcap.recargar()
        si = npcap.disponible()
        self.lbl_npcap.setText(("✅ " if si else "ℹ️ ") + npcap.estado())
        self.b_npcap.setVisible(not si)

    def _instalar_npcap(self):
        if not self.host._confirmar_accion(
                "Instalar Npcap", "Se descargará el instalador oficial de npcap.com, se comprobará que está firmado por "
                "Nmap Software LLC y se abrirá para que lo instales (pide administrador).\n\n¿Continuar?"):
            return
        self.b_npcap.setEnabled(False)
        self.host.set_status("📥 Descargando Npcap…")

        def hecho(estado):
            self.b_npcap.setEnabled(True)
            self._estado_npcap()
            self.host._registrar_historial(SECCION, "Instalar Npcap", "npcap.com", True, str(estado))
            self.host.set_status(f"✅ {estado}")

        def fallo(msg):
            self.b_npcap.setEnabled(True)
            self.host._registrar_historial(SECCION, "Instalar Npcap", "npcap.com", False, msg)
            self.avisar(f"No se pudo instalar Npcap:\n\n{msg}", QMessageBox.Warning)
        tareas.lanzar(self, "_t_npcap", npcap_instalar.instalar, al_terminar=hecho, al_fallar=fallo)

    def _borrar_alertas(self):
        mem = self.ctl.mem
        n = sum(1 for a in mem.alertas() if a["leida"])
        if not n:
            self.avisar("No hay alertas leídas.")
            return
        if not self.host._confirmar_accion("Borrar las alertas leídas", f"Se borrarán {n} alertas ya leídas.\n\n"
                                           "¿Continuar?", QMessageBox.Warning):
            return
        with mem._lock:
            mem.db.execute("DELETE FROM alertas WHERE leida=1")
            mem.db.commit()
        self.ctl.datos_cambiados.emit()
        self.host.set_status(f"✅ {n} alertas leídas borradas")


# ── Sección ────────────────────────────────────────────────────────────────────
class EscanerRedMixin:
    def crear_tab_escaner_red(self):
        tab = piezas.PaginaPerezosa(self._escaner_red_montar)
        self._escaner_red_lay = QVBoxLayout(tab)
        self._escaner_red_lay.setContentsMargins(10, 10, 10, 10)
        self._escaner_red_ctl = None
        self.registrar_export(SECCION, self._escaner_red_export)
        return tab

    def _escaner_red_montar(self):
        """La base de datos y las pestañas se crean la primera vez que se abre la sección."""
        try:
            cfg = Config()
            ctl = Controlador(self, cfg)
        except Exception as e:  # base de datos ilegible o sin permisos: se dice en la propia sección
            lbl = QLabel(f"❌ No se pudo abrir la memoria del escáner de red:\n\n{e}")
            lbl.setWordWrap(True)
            self._escaner_red_lay.addWidget(lbl)
            return
        self._escaner_red_ctl = ctl
        self.esr_tabs = piezas.pestanas()
        self.esr = {}
        self.esr["resumen"] = ResumenTab(self, ctl, self._escaner_red_ir)
        self.esr["escaner"] = EscanerTab(self, ctl)
        self.esr["puertos"] = PuertosTab(self, ctl)
        self.esr["dispositivos"] = DispositivosTab(self, ctl)
        self.esr["comparar"] = CompararTab(self, ctl)
        self.esr["conflictos"] = ConflictosTab(self, ctl)
        self.esr["seguridad"] = SeguridadTab(self, ctl)
        self.esr["calidad"] = CalidadTab(self, ctl)
        self.esr["alertas"] = AlertasTab(self, ctl)
        self.esr["redes"] = RedesTab(self, ctl)
        self.esr["opciones"] = OpcionesTab(self, ctl)
        titulos = {"resumen": "📊 Resumen", "escaner": "📡 Escáner", "puertos": "🔌 Puertos",
                   "dispositivos": "💻 Dispositivos", "comparar": "🔀 Comparar", "conflictos": "⚠️ Conflictos de IP",
                   "seguridad": "🛡️ Seguridad", "calidad": "📈 Calidad", "alertas": "🔔 Alertas",
                   "redes": "🌐 Redes", "opciones": "⚙️ Opciones"}
        for k, w in self.esr.items():
            self.esr_tabs.addTab(w, titulos[k])
        self.esr_tabs.currentChanged.connect(lambda _i: self._actualizar_barra_exportacion())
        self._escaner_red_lay.addWidget(self.esr_tabs, 1)
        ctl.vista = self.esr_tabs
        ctl.ir_a.connect(self._escaner_red_ir_ip)
        ctl.alertas_nuevas.connect(self._escaner_red_alertas)
        ctl.aplicar_vivo()
        self._actualizar_barra_exportacion()

    def _escaner_red_ir(self, clave: str, escanear: bool = False):
        w = self.esr.get(clave)
        if w is not None:
            self.esr_tabs.setCurrentWidget(w)
            if escanear and clave == "escaner":
                w.escanear()

    def _escaner_red_ir_ip(self, pagina: str, ip: str):
        self._escaner_red_ir(pagina)
        w = self.esr.get(pagina)
        if w is not None and hasattr(w, "ir"):
            w.ir(ip)

    def _escaner_red_alertas(self, alertas: list):
        crit = sum(1 for a in alertas if a.get("nivel") == "Crítico")
        self.set_status(f"🔔 {len(alertas)} alertas nuevas en la red" + (f" ({crit} críticas)" if crit else ""))

    def _escaner_red_export(self):
        tabs = getattr(self, "esr_tabs", None)
        w = tabs.currentWidget() if tabs is not None else None
        datos = w.filas_export() if w is not None and hasattr(w, "filas_export") else None
        return [datos] if datos else []

    def _escaner_red_cerrar(self):
        ctl = getattr(self, "_escaner_red_ctl", None)
        if ctl is not None:
            ctl.cerrar()
