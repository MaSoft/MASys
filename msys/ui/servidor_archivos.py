# -*- coding: utf-8 -*-
"""Mixin de ShareInspector: pestañas de la operativa de MAPermisos dentro de 📂 Carpetas Compartidas (5.9.0).

Se añaden a las de siempre (Recursos compartidos, Permisos de carpetas, Análisis, Acceso de una cuenta, Copias):
- 🖧 Recursos y SMB: configuración de cada recurso (enumeración por acceso, archivos sin conexión, cifrado, cuota) con
  sus permisos de red (ver y editar), configuración SMB del servidor con avisos, espacios de nombres DFS y el acceso
  efectivo de una cuenta a cada recurso (el más restrictivo entre red y carpeta).
- 👥 Altas y bajas: copiar, sustituir o retirar los permisos de una cuenta en toda la carpeta leída.
- 🔎 Quién llega y matriz: cuentas con acceso a una carpeta (con los miembros de cada grupo) y matriz cuentas × carpetas.
- 🪪 Cuentas: estado de las cuentas con permisos (activa, desactivada, bloqueada, eliminada, inactiva…) y miembros.
- 🟢 Actividad: quién está conectado ahora y qué archivos tiene abiertos; cerrar una sesión o liberar un archivo.
- 📋 Auditoría: qué apunta Windows (y volver a dejarlo como estaba), tamaño del registro de Seguridad, carpetas
  vigiladas, eventos, sesiones de red y alertas de borrados o renombrados masivos.
- 🗺️ Unidades de red: las de este equipo (también de usuarios sin sesión), las de la directiva y las credenciales.

Las de carpetas trabajan sobre lo leído en «Permisos de carpetas» (self._perm_lec).
Motor: msys/domain/permisos.py y msys/domain/servidor_archivos (copia propia del de MAPermisos). El recolector y las
copias programadas son solo de la app MAPermisos. Todo cambio: confirmación con la lista exacta, copia previa cuando
aplica y entrada en el historial de reparaciones."""

import os
import time
from datetime import datetime, timedelta
from typing import List, Optional

from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtGui import QGuiApplication
from PyQt5.QtWidgets import (QCheckBox, QComboBox, QCompleter, QDialog, QFormLayout, QHBoxLayout, QInputDialog, QLabel,
                             QLineEdit, QMenu, QMessageBox, QScrollArea, QSpinBox, QSplitter, QVBoxLayout, QWidget)

from msys.core import tareas
from msys.core.utils import dialogo_elegir_carpeta
from msys.domain import permisos as perm
from msys.domain.servidor_archivos import actividad as act
from msys.domain.servidor_archivos import auditoria as aud
from msys.domain.servidor_archivos import compartidas as comp
from msys.domain.servidor_archivos import cuentas, fmt, historial, red
from msys.domain.servidor_archivos import unidades as uni
from msys.models.tabla_simple import TablaSimple
from msys.ui import piezas
from msys.ui.escaner_red_piezas import FiltroCombo, Progreso, busqueda, objeto_en, tabla_red

SECCION = "📂 Carpetas Compartidas"
T_SA = "📂 Carpetas Compartidas · Servidor de archivos"
COLOR_NIVEL = {"Crítico": "#dc2626", "Aviso": "#ca8a04", "Información": "#2563eb"}
COLOR_ORIGEN = {red.FUERA: "#dc2626", red.PROPIA: "#2563eb", red.LOCAL: "#16a34a"}
COLOR_ESTADO = {cuentas.ELIMINADA: "#dc2626", cuentas.DESACTIVADA: "#ca8a04", cuentas.BLOQUEADA: "#ca8a04",
                cuentas.INACTIVA: "#ca8a04", cuentas.NUNCA: "#6b7280", cuentas.ACTIVA: "#16a34a"}
DEFECTOS = {"actividad_segundos": 10, "resolver_nombres": True, "redes_propias": "", "auditoria_dias": 7,
            "auditoria_archivados": False, "alerta_borrados": 100, "alerta_minutos": 5, "inactiva_dias": 90}


def _iso_fecha(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%d/%m/%Y")
    except (TypeError, ValueError):
        return iso or ""


def _iso_hora(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%H:%M")
    except (TypeError, ValueError):
        return ""


def _duracion(segundos) -> str:
    s = int(segundos or 0)
    if s < 60:
        return f"{s} s"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m} min"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h} h {m:02d} min"
    d, h = divmod(h, 24)
    return f"{d} d {h} h"


def _si_no(v) -> str:
    return "" if v is None else ("Sí" if v else "No")


def _sin_ayuda(dlg):
    dlg.setWindowFlags(dlg.windowFlags() & ~Qt.WindowContextHelpButtonHint)


def _sugerir(campo: QLineEdit, nombres):
    c = QCompleter(sorted(set(n for n in nombres if n)), campo)
    c.setCaseSensitivity(Qt.CaseInsensitive)
    c.setFilterMode(Qt.MatchContains)
    campo.setCompleter(c)


def _campo_cuenta(ph: str = "Cuenta (DOMINIO\\usuario)") -> QLineEdit:
    e = QLineEdit()
    e.setPlaceholderText(ph)
    e.setClearButtonEnabled(True)
    e.setMinimumWidth(200)
    return e


class _Tab(QWidget):
    """Base: host (ventana de MASys), ajustes en host.settings (prefijo sa_), tarea en hilo y carga al enseñarse."""

    def __init__(self, host):
        super().__init__()
        self.host = host
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(10, 10, 10, 10)
        self.lay.setSpacing(8)
        self._mostrada = False
        self._tarea = None

    def cfg(self, clave: str):
        defecto = DEFECTOS[clave]
        v = self.host.settings.value("sa_" + clave, defecto)
        if isinstance(defecto, bool):
            return v in (True, "true", "1", 1)
        if isinstance(defecto, int):
            try:
                return int(v)
            except (TypeError, ValueError):
                return defecto
        return v or ""

    def poner(self, clave: str, valor):
        self.host.settings.setValue("sa_" + clave, valor)

    def avisar(self, texto: str, icono=QMessageBox.Information, titulo: str = SECCION):
        self.host._avisar(titulo, texto, icono)

    def confirmar(self, titulo: str, texto: str, peligro: bool = False) -> bool:
        return self.host._confirmar_accion(titulo, texto + "\n\n¿Continuar?",
                                           QMessageBox.Warning if peligro else QMessageBox.Question)

    def historial(self, accion: str, objetivo: str, exito: bool, detalle: str = ""):
        f = getattr(self.host, "_registrar_historial", None)
        if f:
            f(SECCION, accion, objetivo, exito, detalle)

    def lanzar(self, funcion, al_terminar, al_fallar=None, progreso: Optional[Progreso] = None):
        """funcion(t) en un hilo; t.progreso.emit(n, texto) para el avance y t.debe_parar() para parar."""
        if self._tarea is not None and self._tarea.isRunning():
            return None

        def trabajo():
            return funcion(t)
        t = tareas.Tarea(trabajo)
        if progreso is not None:
            t.progreso.connect(progreso.avanzar)
            progreso.parar.connect(t.parar)
        t.ok.connect(al_terminar)
        t.error.connect(al_fallar or (lambda m: self.avisar(m, QMessageBox.Warning)))
        self._tarea = t
        t.start()
        return t

    def showEvent(self, e):
        super().showEvent(e)
        if not self._mostrada:
            self._mostrada = True
            QTimer.singleShot(0, self.al_mostrar)

    def al_mostrar(self):
        pass

    def lectura(self):
        return getattr(self.host, "_perm_lec", None)

    def solo_lectura(self) -> bool:
        return bool(getattr(self.host, "_perm_viendo_copia", ""))

    def lectura_cambiada(self):
        pass

    def tablas_export(self):
        return []


# ── 🖧 Recursos y SMB ──────────────────────────────────────────────────────────
class RecursosTab(_Tab):
    def __init__(self, host):
        super().__init__(host)
        self.admin = QCheckBox("Administrativos")
        self.admin.setToolTip("Mostrar también C$, ADMIN$, IPC$…")
        self.admin.toggled.connect(lambda _on: self._pintar())
        self.b_conf = piezas.boton("⚙️ Configurar…", "ghost", self.configurar,
                                   "Enumeración por acceso, archivos sin conexión y cifrado del recurso elegido")
        self.b_red = piezas.boton("🌐 Permisos de red…", "ghost", self.editar_red, "Editar los permisos de red del recurso")
        self.b_perm = piezas.boton("📁 Permisos de la carpeta", "ghost", self.ir_permisos,
                                   "Leer los permisos NTFS de la carpeta en «Permisos de carpetas»")
        self.lay.addLayout(piezas.fila(self.admin, self.b_conf, self.b_red, self.b_perm, None,
                                       piezas.boton("🔄 Actualizar", "primary", self.cargar), estirar=False))
        self.progreso = Progreso()
        self.lay.addWidget(self.progreso)
        self.tabs = piezas.pestanas()
        # Recursos
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        self.m_rec = TablaSimple(["Recurso", "Carpeta", "Conectados", "Enumeración por acceso", "Archivos sin conexión",
                                  "Cifrado", "Cuota", "Descripción"],
                                 color=lambda r, c: "#8a94a6" if r.especial else None)
        self.t_rec, self.p_rec = tabla_red(self.m_rec, self, columna_ancha=1)
        self.t_rec.selectionModel().selectionChanged.connect(lambda *_a: self._ficha())
        self.t_rec.doubleClicked.connect(lambda _i: self.ir_permisos())
        self.t_rec.setContextMenuPolicy(Qt.CustomContextMenu)
        self.t_rec.customContextMenuRequested.connect(self._menu)
        derecha = QWidget()
        dv = QVBoxLayout(derecha)
        dv.setContentsMargins(0, 0, 0, 0)
        self.f_titulo = QLabel("Elige un recurso")
        self.f_titulo.setObjectName("fieldLabel")
        self.f_info = QLabel("")
        self.f_info.setObjectName("mutedInfoLabel")
        self.f_info.setWordWrap(True)
        self.m_red = TablaSimple(["Cuenta", "Permiso", "Nivel"],
                                 color=lambda f, c: "#dc2626" if c == 1 and f[1] == "Denegar" else None)
        self.t_red, _p = piezas.tabla(self.m_red, self, columna_ancha=0)
        dv.addWidget(self.f_titulo)
        dv.addWidget(self.f_info)
        dv.addWidget(QLabel("🌐 Permisos de red"))
        dv.addWidget(self.t_red, 1)
        derecha.setMinimumWidth(330)
        split.addWidget(self.t_rec)
        split.addWidget(derecha)
        split.setStretchFactor(0, 1)
        split.setSizes([900, 380])
        self.tabs.addTab(split, "📂 Recursos")
        # Servidor
        sv = QSplitter(Qt.Vertical)
        self.m_srv = TablaSimple(["Opción", "Valor", "Qué significa"])
        self.t_srv, _p = piezas.tabla(self.m_srv, self, columna_ancha=2)
        self.m_av = TablaSimple(["Nivel", "Tema", "Dónde", "Detalle", "Acción recomendada"],
                                color=lambda a, c: COLOR_NIVEL.get(a.nivel) if c == 0 else None)
        self.t_av, _p = piezas.tabla(self.m_av, self, columna_ancha=3)
        sv.addWidget(self.t_srv)
        sv.addWidget(self.t_av)
        self.tabs.addTab(sv, "🖥️ Servidor SMB y avisos")
        # DFS
        self.m_dfs = TablaSimple(["Espacio de nombres", "Carpeta", "Destino", "Estado"])
        self.t_dfs, _p = piezas.tabla(self.m_dfs, self, columna_ancha=2)
        w = QWidget()
        wv = QVBoxLayout(w)
        wv.setContentsMargins(0, 0, 0, 0)
        self.n_dfs = piezas.nota("")
        wv.addWidget(self.t_dfs, 1)
        wv.addWidget(self.n_dfs)
        self.tabs.addTab(w, "🗂️ DFS")
        # Acceso efectivo
        w = QWidget()
        wv = QVBoxLayout(w)
        wv.setContentsMargins(0, 6, 0, 0)
        self.cuenta = _campo_cuenta()
        self.cuenta.setMinimumWidth(280)
        self.cuenta.returnPressed.connect(self.acceso)
        wv.addLayout(piezas.fila(self.cuenta, piezas.boton("🧭 Consultar", "primary", self.acceso)))
        self.n_acc = piezas.nota("El acceso efectivo es el más restrictivo entre el permiso de red y el NTFS.")
        wv.addWidget(self.n_acc)
        self.m_acc = TablaSimple(["Recurso", "Carpeta", "Permiso de red", "Permiso NTFS", "Acceso efectivo",
                                  "Origen del acceso"], color=lambda a, c: None if a.mascara else "#8a94a6")
        self.t_acc, _p = piezas.tabla(self.m_acc, self, columna_ancha=5)
        wv.addWidget(self.t_acc, 1)
        self.tabs.addTab(w, "🧭 Acceso efectivo")
        self.tabs.currentChanged.connect(lambda _i: piezas.refrescar_export(self.host))
        self.lay.addWidget(self.tabs, 1)
        self.recursos, self.servidor = [], None
        self._botones()

    def al_mostrar(self):
        self.cargar()

    def cargar(self):
        self.progreso.empezar("Leyendo los recursos compartidos", 0, False)

        def trabajo(t):
            r = comp.listar()
            t.progreso.emit(0, "Configuración del servidor…")
            s = comp.config_servidor()
            t.progreso.emit(0, "Espacios de nombres DFS…")
            return r, s, comp.dfs()

        def hecho(res):
            self.progreso.terminar()
            self.recursos, self.servidor, (dfs, aviso_dfs) = res
            self._pintar()
            self._pintar_servidor()
            self.m_dfs.set_datos([[x["espacio"], x["carpeta"], x["destino"], x["estado"]] for x in dfs])
            self.n_dfs.setText(aviso_dfs or ("" if dfs else "Este servidor no tiene espacios de nombres DFS."))
            _sugerir(self.cuenta, [n for n, _t in (self.lectura().cuentas.values() if self.lectura() else [])])
            piezas.refrescar_export(self.host)

        def fallo(m):
            self.progreso.terminar()
            self.avisar(f"No se pudieron leer los recursos compartidos:\n\n{m}", QMessageBox.Warning)
        self.lanzar(trabajo, hecho, fallo, self.progreso)

    def _pintar(self):
        vis = [r for r in self.recursos if self.admin.isChecked() or not r.especial]
        self.m_rec.set_datos([[r.nombre, r.ruta, r.usuarios, _si_no(r.abe), r.cache, _si_no(r.cifrado), r.cuota,
                               r.descripcion] for r in vis], vis)
        if vis:
            self.t_rec.selectRow(0)
        self._ficha()

    def _pintar_servidor(self):
        s = self.servidor
        if s is None:
            return
        filas = [("SMB 1", _si_no(s.smb1), "Protocolo obsoleto e inseguro; se recomienda deshabilitarlo"),
                 ("SMB 2 y 3", _si_no(s.smb2), "El protocolo actual"),
                 ("Cifrar todo", _si_no(s.cifrado), "Cifra todas las conexiones del servidor"),
                 ("Rechazar sin cifrar", _si_no(s.rechazar_sin_cifrar), "Rechaza los equipos que no admiten cifrado"),
                 ("Firma obligatoria", _si_no(s.firma_obligatoria), "Impide la manipulación de los datos en tránsito"),
                 ("Auditar SMB 1", _si_no(s.auditar_smb1), "Registra los equipos que siguen usando SMB 1"),
                 ("Sesiones anónimas restringidas", _si_no(s.sesiones_nulas_restringidas),
                  "Bloquea el acceso sin credenciales"),
                 ("Recursos abiertos sin usuario", ", ".join(s.recursos_sesion_nula) or "Ninguno", "NullSessionShares"),
                 ("«Todos» incluye a los anónimos", _si_no(s.todos_incluye_anonimo), "Recomendado: No"),
                 ("Restringir anónimos", "" if s.restringir_anonimo is None else str(s.restringir_anonimo),
                  "RestrictAnonymous")]
        self.m_srv.set_datos([list(f) for f in filas])
        orden = {"Crítico": 0, "Aviso": 1, "Información": 2}
        avisos = sorted(comp.avisos(self.recursos, s), key=lambda a: orden.get(a.nivel, 3))
        self.m_av.set_datos([[a.nivel, a.tema, a.donde, a.detalle, a.que_hacer] for a in avisos], avisos)
        n = sum(1 for a in avisos if a.nivel in ("Crítico", "Aviso"))
        self.tabs.setTabText(1, f"🖥️ Servidor SMB y avisos · {n}" if n else "🖥️ Servidor SMB y avisos")

    def actual(self):
        return objeto_en(self.t_rec, self.p_rec, self.m_rec)

    def _botones(self):
        r = self.actual()
        carpeta = r is not None and r.tipo == "Carpeta" and not r.error
        self.b_conf.setEnabled(carpeta)
        self.b_red.setEnabled(carpeta)
        self.b_perm.setEnabled(r is not None and bool(r.ruta))

    def _ficha(self):
        r = self.actual()
        self._botones()
        if r is None:
            self.f_titulo.setText("Elige un recurso")
            self.f_info.setText("")
            self.m_red.set_datos([])
            return
        self.f_titulo.setText(r.unc)
        maximo = "" if r.maximo in (-1, 0xFFFFFFFF) else f" (máximo {r.maximo})"
        self.f_info.setText("\n".join(x for x in (r.ruta or "—", r.descripcion, f"Conectados ahora: {r.usuarios}{maximo}",
                                                   r.error) if x))
        d = r.descriptor
        filas = [["Todos", "Permitir", "Control total"]] if (d.sin_dacl and not r.error) else []
        filas += [[perm.nombre_de_sid(x.sid)[0] or x.sid, "Permitir" if x.permitir else "Denegar",
                   perm.nombre_nivel(x.mascara)] for x in d.entradas]
        self.m_red.set_datos(filas)

    def _menu(self, pos):
        r = objeto_en(self.t_rec, self.p_rec, self.m_rec, self.t_rec.indexAt(pos))
        if r is None:
            return
        m = QMenu(self.t_rec)
        m.addAction("📁 Permisos de la carpeta", self.ir_permisos)
        m.addAction("🌐 Permisos de red…", self.editar_red).setEnabled(r.tipo == "Carpeta" and not r.error)
        m.addAction("⚙️ Configurar…", self.configurar).setEnabled(r.tipo == "Carpeta")
        m.addSeparator()
        if r.ruta:
            m.addAction("📂 Mostrar en el Explorador", lambda: os.startfile(r.ruta) if os.path.isdir(r.ruta) else None)
        m.addAction("📋 Copiar ruta de red", lambda: QGuiApplication.clipboard().setText(r.unc))
        m.exec_(self.t_rec.viewport().mapToGlobal(pos))

    def ir_permisos(self):
        r = self.actual()
        if r is not None and r.ruta:
            self.host._sa_ir_permisos(r.ruta)

    def configurar(self):
        r = self.actual()
        if r is None or r.tipo != "Carpeta":
            return
        dlg = _ConfigDialog(self, r)
        if dlg.exec_() != QDialog.Accepted:
            return
        abe, cache, cifrado = dlg.valores()
        cambios = []
        if abe != bool(r.abe):
            cambios.append(f"Enumeración por acceso: {'Sí' if abe else 'No'}")
        if cache != dlg.cache_actual:
            cambios.append(f"Archivos sin conexión: {comp.CACHE.get(cache, cache)}")
        if cifrado != bool(r.cifrado):
            cambios.append(f"Cifrado: {'Sí' if cifrado else 'No'}")
        if not cambios or not self.confirmar("Configurar", f"{r.unc}\n\n" + "\n".join(cambios)):
            return
        try:
            comp.cambiar_config(r.nombre, abe if abe != r.abe else None, cache if cache != dlg.cache_actual else None,
                                cifrado if cifrado != r.cifrado else None)
        except ValueError as e:
            self.historial("Configurar recurso", r.unc, False, str(e))
            self.avisar(str(e), QMessageBox.Warning)
            return
        self.historial("Configurar recurso", r.unc, True, "; ".join(cambios))
        self.host.set_status("✅ Configuración guardada")
        self.cargar()

    def editar_red(self):
        r = self.actual()
        if r is None or r.tipo != "Carpeta" or r.error:
            return
        dlg = _EditorRed(self, r)
        if dlg.exec_() != QDialog.Accepted:
            return
        nuevo = dlg.desc
        antes = r.descriptor
        quitadas = [x for x in antes.entradas if x.clave() not in {y.clave() for y in nuevo.entradas}]
        puestas = [x for x in nuevo.entradas if x.clave() not in {y.clave() for y in antes.entradas}]
        lineas = ([f"✕ Quitar: {perm.nombre_de_sid(x.sid)[0] or x.sid} {perm.nombre_nivel(x.mascara)}" for x in quitadas]
                  + [f"+ Añadir: {perm.nombre_de_sid(x.sid)[0] or x.sid} {perm.nombre_nivel(x.mascara)}" for x in puestas])
        if not lineas or not self.confirmar("Permisos de red", f"{r.unc}\n\n" + "\n".join(lineas)
                                            + "\n\nAntes se guarda una copia en Copias de permisos."):
            return
        try:
            if r.ruta:
                perm.copia_previa(r.ruta, [""], "Permisos de red", recursos=[r.nombre])
            comp.aplicar_permisos_red(r.nombre, nuevo)
        except Exception as e:
            msg = getattr(e, "strerror", "") or str(e)
            self.historial("Permisos de red", r.unc, False, msg)
            self.avisar(f"No se pudo guardar: {msg}", QMessageBox.Warning)
            return
        self.historial("Permisos de red", r.unc, True, "; ".join(lineas))
        self.host.set_status("✅ Permisos de red guardados")
        self.cargar()

    def acceso(self):
        n = self.cuenta.text().strip()
        if not n:
            return
        recursos = [r for r in self.recursos if not r.especial]
        if not recursos:
            self.avisar("No hay recursos compartidos leídos: pulsa 🔄 Actualizar.")
            return
        self.progreso.empezar(f"Calculando el acceso de {n}", 0, False)

        def hecho(res):
            self.progreso.terminar()
            completo, filas, avisos = res
            self.m_acc.set_datos([[a.recurso, a.ruta, a.red, a.carpeta, a.real, a.por or a.aviso] for a in filas], filas)
            self.n_acc.setText(f"Acceso efectivo de {completo}. " + " ".join(avisos))
            piezas.refrescar_export(self.host)
        self.lanzar(lambda t: comp.acceso_cuenta(n, recursos), hecho,
                    lambda m: (self.progreso.terminar(), self.avisar(m, QMessageBox.Warning)))

    def tablas_export(self):
        i = self.tabs.currentIndex()
        m = [self.m_rec, self.m_srv, self.m_dfs, self.m_acc][i]
        t = ["Recursos compartidos", "Servidor SMB", "DFS", "Acceso efectivo"][i]
        out = [(f"{T_SA} · {t}", m.HEADERS, m.filas())]
        if i == 1:
            out.append((f"{T_SA} · Avisos", self.m_av.HEADERS, self.m_av.filas()))
        return out


class _ConfigDialog(QDialog):
    def __init__(self, padre, r):
        super().__init__(padre)
        _sin_ayuda(self)
        self.setWindowTitle(f"Configurar {r.nombre}")
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(r.unc))
        self.abe = QCheckBox("Enumeración basada en acceso: cada usuario ve solo lo que puede abrir")
        self.abe.setChecked(bool(r.abe))
        self.cifrado = QCheckBox("Cifrar las conexiones a este recurso")
        self.cifrado.setChecked(bool(r.cifrado))
        self.cache = QComboBox()
        for k, t in (("Manual", "Archivos sin conexión: manual (lo que elija cada usuario)"),
                     ("Documents", "Archivos sin conexión: automático"),
                     ("Programs", "Archivos sin conexión: optimizado para programas"),
                     ("None", "Archivos sin conexión: deshabilitado")):
            self.cache.addItem(t, k)
        inv = {v: k for k, v in comp.CACHE.items()}
        self.cache_actual = inv.get(r.cache, "Manual")
        self.cache.setCurrentIndex(max(0, self.cache.findData(self.cache_actual)))
        for w in (self.abe, self.cifrado, self.cache):
            lay.addWidget(w)
        lay.addLayout(piezas.fila(None, piezas.boton("Cancelar", "ghost", self.reject),
                                  piezas.boton("💾 Guardar", "primary", self.accept), estirar=False))

    def valores(self):
        return self.abe.isChecked(), self.cache.currentData(), self.cifrado.isChecked()


class _EditorRed(QDialog):
    def __init__(self, padre, r):
        super().__init__(padre)
        _sin_ayuda(self)
        self.setWindowTitle(f"Permisos de red · {r.nombre}")
        self.resize(560, 460)
        self.desc = perm.Descriptor.desde_sddl(r.descriptor.sddl() if r.sddl else "D:(A;;FA;;;WD)")
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(r.unc))
        self.m = TablaSimple(["Cuenta", "Permiso", "Nivel"])
        self.t, self.p = piezas.tabla(self.m, self, columna_ancha=0)
        lay.addWidget(self.t, 1)
        lay.addLayout(piezas.fila(piezas.boton("✕ Quitar la entrada seleccionada", "danger", self._quitar)))
        g, gl = piezas.grupo("➕ Añadir")
        self.cuenta = _campo_cuenta()
        self.tipo = piezas.combo(["Permitir", "Denegar"])
        self.nivel = QComboBox()
        for n, mk in (("Control total", perm.FULL), ("Cambiar", perm.MODIFY), ("Leer", perm.READ_EXEC)):
            self.nivel.addItem(n, mk)
        self.nivel.setCurrentIndex(1)
        gl.addLayout(piezas.fila(self.cuenta, self.tipo, self.nivel, piezas.boton("➕ Añadir", "ghost", self._anadir)))
        lay.addWidget(g)
        lay.addLayout(piezas.fila(None, piezas.boton("Cancelar", "ghost", self.reject),
                                  piezas.boton("💾 Guardar", "primary", self.accept), estirar=False))
        self._pintar()

    def _pintar(self):
        self.m.set_datos([[perm.nombre_de_sid(x.sid)[0] or x.sid, "Permitir" if x.permitir else "Denegar",
                           perm.nombre_nivel(x.mascara)] for x in self.desc.entradas], list(self.desc.entradas))

    def _quitar(self):
        x = objeto_en(self.t, self.p, self.m)
        if x is not None:
            self.desc.entradas = [y for y in self.desc.entradas if y.clave() != x.clave()]
            self._pintar()

    def _anadir(self):
        n = self.cuenta.text().strip()
        if not n:
            return
        try:
            sid, _nombre, _t = perm.resolver_cuenta(n)
        except ValueError as e:
            QMessageBox.warning(self, "Añadir", str(e))
            return
        nueva = perm.Entrada("A" if self.tipo.currentIndex() == 0 else "D", "", f"0x{int(self.nivel.currentData()):x}", sid)
        self.desc.entradas = perm.ordenar_canonico([x for x in self.desc.entradas if x.clave() != nueva.clave()] + [nueva])
        self.desc.sin_dacl = False
        self.cuenta.clear()
        self._pintar()


# ── 👥 Altas y bajas ───────────────────────────────────────────────────────────
ACCIONES = [(perm.ALTA_COPIAR, "Copiar permisos", "La cuenta B recibe los mismos permisos propios que tiene A"),
            (perm.ALTA_CAMBIAR, "Sustituir cuenta", "Lo que tiene A pasa a B y A se quita"),
            (perm.ALTA_QUITAR, "Retirar cuenta", "Se quitan los permisos propios de A")]


class AltasTab(_Tab):
    def __init__(self, host):
        super().__init__(host)
        self.accion = QComboBox()
        for i, (k, t, ayuda) in enumerate(ACCIONES):
            self.accion.addItem(t, k)
            self.accion.setItemData(i, ayuda, Qt.ToolTipRole)
        self.accion.currentIndexChanged.connect(lambda _i: self._accion())
        piezas.ajustar_combo(self.accion)
        self.origen = _campo_cuenta("Cuenta A (la que ya tiene los permisos)")
        self.lbl_dest = QLabel("→")
        self.destino = _campo_cuenta("Cuenta B (la que los recibe)")
        self.rama = QComboBox()
        self.rama.setEditable(True)
        self.rama.setInsertPolicy(QComboBox.NoInsert)
        self.rama.setToolTip("Dónde se aplica: toda la carpeta leída o una subcarpeta")
        self.rama.setMinimumWidth(180)
        self.propietario = QCheckBox("También el propietario")
        self.propietario.setChecked(True)
        self.propietario.setToolTip("Donde A es propietario, la propiedad pasa a B (sustituir) o a Administradores (retirar)")
        self.red = QCheckBox("También los permisos de red")
        self.red.setChecked(True)
        self.b_ver = piezas.boton("🔍 Ver cambios", "primary", self.planificar, "Calcular qué cambia, sin aplicar nada")
        self.b_aplicar = piezas.boton("✔️ Aplicar", "danger", self.aplicar, "Aplicar los cambios de la lista")
        self.lay.addLayout(piezas.fila(self.accion, self.origen, self.lbl_dest, self.destino, self.rama, estirar=True))
        self.lay.addLayout(piezas.fila(self.propietario, self.red, None, self.b_ver, self.b_aplicar, estirar=False))
        self.progreso = Progreso()
        self.lay.addWidget(self.progreso)
        self.titulo = QLabel("")
        self.titulo.setObjectName("fieldLabel")
        self.lay.addWidget(self.titulo)
        self.m = TablaSimple(["Elemento", "Tipo", "Cambios"])
        self.t, _p = piezas.tabla(self.m, self, columna_ancha=2)
        self.lay.addWidget(self.t, 1)
        self.lay.addWidget(piezas.nota("Trabaja sobre lo leído en «Permisos de carpetas». Solo se tocan los permisos "
                                       "PROPIOS (los heredados cambian solos). Antes de aplicar se guarda una copia."))
        self.plan, self._titulo = [], ""
        self._accion()
        self.lectura_cambiada()

    def _accion(self):
        quitar = self.accion.currentData() == perm.ALTA_QUITAR
        self.destino.setVisible(not quitar)
        self.lbl_dest.setVisible(not quitar)
        self.propietario.setEnabled(self.accion.currentData() != perm.ALTA_COPIAR)
        self._invalidar()

    def _invalidar(self):
        self.plan = []
        self.b_aplicar.setEnabled(False)

    def lectura_cambiada(self):
        lec = self.lectura()
        self.rama.clear()
        self.rama.addItem("Toda la carpeta", "")
        if lec is not None:
            for e in sorted((x for x in lec.elementos if x.carpeta and x.rel), key=lambda x: x.rel.lower()):
                self.rama.addItem(e.rel, e.rel)
            nombres = [n for n, _t in lec.cuentas.values()]
            _sugerir(self.origen, nombres)
            _sugerir(self.destino, nombres)
        self.m.set_datos([])
        self.titulo.setText("Elige la acción y las cuentas y pulsa 🔍 Ver cambios" if lec else
                            "Lee una carpeta en «Permisos de carpetas»")
        self._invalidar()

    def _rama(self) -> str:
        t = self.rama.currentText().strip()
        i = self.rama.findText(t, Qt.MatchFixedString)
        if i >= 0:
            return self.rama.itemData(i) or ""
        return t.strip("\\")

    def planificar(self):
        lec = self.lectura()
        if lec is None:
            self.avisar("Primero lee una carpeta en «Permisos de carpetas».")
            return
        if self.solo_lectura():
            self.avisar("Hay una copia abierta en solo lectura: lee la carpeta para poder modificarla.")
            return
        accion = self.accion.currentData()
        servidor = perm.servidor_de(lec.raiz)
        try:
            o_sid, o_nom, _t = perm.resolver_cuenta(self.origen.text(), servidor)
            d_sid, d_nom = "", ""
            if accion != perm.ALTA_QUITAR:
                d_sid, d_nom, d_tipo = perm.resolver_cuenta(self.destino.text(), servidor)
                lec.cuentas.setdefault(d_sid, (d_nom, d_tipo))
            plan = perm.planificar_masa(lec, accion, o_sid, d_sid, self._rama(), self.propietario.isChecked(),
                                        self.red.isChecked())
        except ValueError as e:
            self.avisar(str(e), QMessageBox.Warning)
            return
        self.plan = plan
        self.m.set_datos([[(f"\\\\{lec.equipo}\\{c.recurso}" if c.recurso else (c.rel or "(carpeta principal)")),
                           "Permisos de red" if c.recurso else ("Carpeta" if c.carpeta else "Archivo"),
                           " · ".join(c.detalle)] for c in plan], plan)
        self._titulo = {perm.ALTA_COPIAR: f"Copiar de {o_nom} a {d_nom}", perm.ALTA_CAMBIAR: f"Sustituir {o_nom} por {d_nom}",
                        perm.ALTA_QUITAR: f"Retirar {o_nom}"}[accion]
        self.titulo.setText(f"{self._titulo}: {len(plan)} cambios" if plan else
                            f"Nada que cambiar: {o_nom} no tiene permisos propios en la carpeta leída")
        self.b_aplicar.setEnabled(bool(plan))
        piezas.refrescar_export(self.host)

    def aplicar(self):
        lec = self.lectura()
        if not self.plan or lec is None:
            return
        n_red = sum(1 for c in self.plan if c.recurso)
        texto = f"{self._titulo}: {len(self.plan) - n_red} elementos" + (f" y {n_red} recursos compartidos" if n_red else "")
        if not self.confirmar("Aplicar", texto + ".\n\nAntes se guarda una copia del estado actual en Copias de permisos.",
                              peligro=self.accion.currentData() != perm.ALTA_COPIAR):
            return
        plan, titulo = list(self.plan), self._titulo
        rels = [c.rel for c in plan if not c.recurso]
        recursos = [c.recurso for c in plan if c.recurso]
        self.progreso.empezar(titulo, len(plan))
        self.b_aplicar.setEnabled(False)

        def trabajo(t):
            t.progreso.emit(0, "Guardando una copia del estado actual…")
            copia = perm.copia_previa(lec.raiz, rels, titulo, recursos=recursos)
            res = perm.aplicar_masa(lec, plan, lambda n, x: t.progreso.emit(int(n), str(x)), t.debe_parar)
            if recursos:
                lec.recursos, lec.aviso_recursos = perm.leer_recursos(lec.raiz)
            return res, copia

        def hecho(r):
            self.progreso.terminar()
            res, copia = r
            mal = [x for x in res if not x[1]]
            self.historial(titulo, lec.raiz, not mal, f"{len(res) - len(mal)} de {len(res)} aplicados; copia previa {copia}")
            msg = f"Aplicado en {len(res) - len(mal)} de {len(res)}. La copia previa está en Copias de permisos."
            if mal:
                msg += "\n\nErrores:\n" + "\n".join(f"· {a}: {b}" for a, _o, b in mal[:15])
            self.avisar(msg, QMessageBox.Warning if mal else QMessageBox.Information)
            self.plan = []
            if rels:
                self.host._perm_releer(rels)

        def fallo(m):
            self.progreso.terminar()
            self.historial(titulo, lec.raiz, False, m)
            self.avisar(f"No se ha aplicado ningún cambio:\n{m}", QMessageBox.Warning)
            self.b_aplicar.setEnabled(True)
        self.lanzar(trabajo, hecho, fallo, self.progreso)

    def tablas_export(self):
        return [(f"{T_SA} · Altas y bajas", self.m.HEADERS, self.m.filas())]


# ── 🔎 Quién llega y matriz ───────────────────────────────────────────────────
class QuienTab(_Tab):
    def __init__(self, host):
        super().__init__(host)
        self.tabs = piezas.pestanas()
        # Quién llega
        w = QWidget()
        wv = QVBoxLayout(w)
        wv.setContentsMargins(0, 6, 0, 0)
        self.carpeta = QComboBox()
        self.carpeta.setEditable(True)
        self.carpeta.setInsertPolicy(QComboBox.NoInsert)
        self.carpeta.lineEdit().setPlaceholderText("Carpeta de la lectura actual")
        self.carpeta.setMinimumWidth(320)
        self.carpeta.activated.connect(lambda _i: self.quien())
        wv.addLayout(piezas.fila(self.carpeta, piezas.boton("🔎 Ver accesos", "primary", self.quien)))
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        self.m_q = TablaSimple(["Cuenta", "Tipo", "Permiso", "Nivel", "Se aplica a", "Origen"],
                               color=lambda f, c: "#dc2626" if c == 2 and f["permiso"] == "Denegar" else None)
        self.t_q, self.p_q = piezas.tabla(self.m_q, self, columna_ancha=4)
        self.t_q.selectionModel().selectionChanged.connect(lambda *_a: self._miembros())
        der = QWidget()
        dv = QVBoxLayout(der)
        dv.setContentsMargins(0, 0, 0, 0)
        self.l_m = QLabel("Elige un grupo para ver sus miembros")
        self.l_m.setObjectName("fieldLabel")
        self.m_m = TablaSimple(["Miembro", "Tipo", "Por el grupo", "Estado"],
                               color=lambda m, c: COLOR_ESTADO.get(m.estado) if c == 3 else None)
        self.t_m, _p = piezas.tabla(self.m_m, self, columna_ancha=0)
        dv.addWidget(self.l_m)
        dv.addWidget(self.t_m, 1)
        split.addWidget(self.t_q)
        split.addWidget(der)
        split.setSizes([800, 420])
        wv.addWidget(split, 1)
        self.tabs.addTab(w, "🔎 Quién llega a una carpeta")
        # Matriz
        w = QWidget()
        self.mv = QVBoxLayout(w)
        self.mv.setContentsMargins(0, 6, 0, 0)
        self.niveles = QSpinBox()
        self.niveles.setRange(0, 10)
        self.niveles.setValue(2)
        self.niveles.setToolTip("Niveles de subcarpetas que entran en la matriz")
        self.sin_admin = QCheckBox("Sin cuentas de administración")
        self.sin_admin.setChecked(True)
        self.mv.addLayout(piezas.fila(QLabel("Niveles de carpetas"), self.niveles, self.sin_admin,
                                      piezas.boton("🔢 Ver matriz", "primary", self.matriz)))
        self.l_mat = piezas.nota("Cuentas por carpetas con el nivel que figura (sin desplegar grupos).")
        self.mv.addWidget(self.l_mat)
        self.m_mat = TablaSimple(["Carpeta"])
        self.t_mat, _p = piezas.tabla(self.m_mat, self, columna_ancha=0)
        self.mv.addWidget(self.t_mat, 1)
        self.tabs.addTab(w, "🔢 Matriz")
        self.tabs.currentChanged.connect(lambda _i: piezas.refrescar_export(self.host))
        self.lay.addWidget(self.tabs, 1)
        self.lectura_cambiada()

    def lectura_cambiada(self):
        lec = self.lectura()
        self.carpeta.clear()
        if lec is not None:
            for e in sorted((x for x in lec.elementos if x.carpeta), key=lambda x: x.rel.lower()):
                self.carpeta.addItem(e.rel or "(carpeta principal)", e.rel)
        piezas.ajustar_combo(self.carpeta)
        self.m_q.set_datos([])
        self.m_m.set_datos([])

    def ir(self, rel: str):
        self.tabs.setCurrentIndex(0)
        i = self.carpeta.findData(rel)
        if i >= 0:
            self.carpeta.setCurrentIndex(i)
        self.quien()

    def quien(self):
        lec = self.lectura()
        if lec is None:
            self.avisar("Primero lee una carpeta en «Permisos de carpetas».")
            return
        texto = self.carpeta.currentText().strip()
        i = self.carpeta.findText(texto, Qt.MatchFixedString)
        rel = (self.carpeta.itemData(i) or "") if i >= 0 else ("" if texto in ("", "(carpeta principal)") else texto.strip("\\"))
        filas = perm.quien_llega(lec, rel)
        self.m_q.set_datos([[f["cuenta"], f["tipo"], f["permiso"], f["nivel"], f["aplica"], f["origen"]] for f in filas], filas)
        if not filas:
            self.avisar("Esa carpeta no está en la lectura actual o no se pudieron leer sus permisos.")
        piezas.refrescar_export(self.host)

    def _miembros(self):
        f = objeto_en(self.t_q, self.p_q, self.m_q)
        self.m_m.set_datos([])
        if f is None:
            return
        if f["tipo"] not in ("Grupo", "Grupo local", "Grupo de Windows"):
            self.l_m.setText(f"{f['cuenta']} no es un grupo")
            return
        self.l_m.setText(f"⏳ Miembros de {f['cuenta']}…")

        def hecho(r):
            lista, aviso = r
            self.m_m.set_datos([[m.nombre, m.tipo, m.via or "Directo", m.estado] for m in lista], lista)
            self.l_m.setText(f"Miembros de {f['cuenta']}" + (f" · {aviso}" if aviso else "")
                             + ("" if lista else " · el grupo está vacío"))
        self.lanzar(lambda t: cuentas.miembros(f["cuenta"], f["sid"]), hecho,
                    lambda m: self.l_m.setText(f"No se pudieron leer los miembros: {m}"))

    def matriz(self):
        lec = self.lectura()
        if lec is None:
            self.avisar("Primero lee una carpeta en «Permisos de carpetas».")
            return
        cuentas_, filas = perm.matriz(lec, self.niveles.value(), self.sin_admin.isChecked())
        nuevo = TablaSimple(["Carpeta"] + [c.split("\\")[-1] for c in cuentas_],
                            color=lambda fila, c: "#dc2626" if c and fila[c] == "Denegado" else None,
                            tooltip=lambda fila, c: cuentas_[c - 1] if c else None)
        datos = [[rel] + [d.get(c, "") for c in cuentas_] for rel, d in filas]
        vista, _p = piezas.tabla(nuevo, self, columna_ancha=0)
        nuevo.set_datos(datos)
        self.mv.replaceWidget(self.t_mat, vista)
        self.t_mat.hide()
        self.t_mat.deleteLater()
        self.t_mat, self.m_mat = vista, nuevo
        self.l_mat.setText(f"{len(filas)} carpetas · {len(cuentas_)} cuentas (sin desplegar grupos).")
        piezas.refrescar_export(self.host)

    def tablas_export(self):
        if self.tabs.currentIndex() == 1:
            return [(f"{T_SA} · Matriz", self.m_mat.HEADERS, self.m_mat.filas())]
        return [(f"{T_SA} · Quién llega", self.m_q.HEADERS, self.m_q.filas())]


# ── 🪪 Cuentas ─────────────────────────────────────────────────────────────────
class CuentasTab(_Tab):
    def __init__(self, host):
        super().__init__(host)
        self.dias = QSpinBox()
        self.dias.setRange(7, 3650)
        self.dias.setSuffix(" días")
        self.dias.setValue(self.cfg("inactiva_dias"))
        self.dias.setToolTip("Sin entrar desde hace más de estos días = inactiva")
        self.dias.valueChanged.connect(lambda v: self.poner("inactiva_dias", int(v)))
        self.f_estado = FiltroCombo("Estado")
        self.f_estado.cambiado.connect(self._pintar)
        self.f_tipo = FiltroCombo("Tipo")
        self.f_tipo.cambiado.connect(self._pintar)
        self.buscar = busqueda()
        self.lay.addLayout(piezas.fila(piezas.boton("🔄 Comprobar", "primary", self.cargar,
                                                    "Comprobar el estado de las cuentas con permisos en la carpeta leída"),
                                       QLabel("Inactiva tras"), self.dias, self.f_estado, self.f_tipo, self.buscar,
                                       estirar=False))
        self.progreso = Progreso()
        self.lay.addWidget(self.progreso)
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        self.m = TablaSimple(["Cuenta", "Tipo", "Estado", "Último inicio", "Hora", "Días", "Carpetas", "Nivel más alto",
                              "Recursos", "Descripción"],
                             color=lambda c, col: COLOR_ESTADO.get(c.estado) if col == 2 else None,
                             tooltip=lambda c, col: "La contraseña no caduca nunca" if col == 0 and c.nunca_caduca else None)
        self.t, self.p = tabla_red(self.m, self, columna_ancha=9, busqueda=self.buscar)
        self.t.selectionModel().selectionChanged.connect(lambda *_a: self._grupo_elegido())
        der = QWidget()
        dv = QVBoxLayout(der)
        dv.setContentsMargins(0, 0, 0, 0)
        self.grupo = _campo_cuenta("Grupo")
        self.grupo.returnPressed.connect(self._grupo_escrito)
        dv.addLayout(piezas.fila(self.grupo, piezas.boton("👥 Miembros", "ghost", self._grupo_escrito), estirar=False))
        self.l_m = QLabel("Elige un grupo")
        self.l_m.setObjectName("fieldLabel")
        dv.addWidget(self.l_m)
        self.m_m = TablaSimple(["Miembro", "Tipo", "Por el grupo", "Estado"],
                               color=lambda m, c: COLOR_ESTADO.get(m.estado) if c == 3 else None)
        self.t_m, _p = piezas.tabla(self.m_m, self, columna_ancha=0)
        dv.addWidget(self.t_m, 1)
        der.setMinimumWidth(340)
        split.addWidget(self.t)
        split.addWidget(der)
        split.setStretchFactor(0, 1)
        split.setSizes([950, 380])
        self.lay.addWidget(split, 1)
        self.lista = []

    def lectura_cambiada(self):
        self.lista = []
        self.m.set_datos([])
        lec = self.lectura()
        if lec is not None:
            _sugerir(self.grupo, [n for n, t in lec.cuentas.values() if t in (2, 4, 5)])

    def al_mostrar(self):
        if self.lectura() is not None and not self.lista:
            self.cargar()

    def cargar(self):
        lec = self.lectura()
        if lec is None:
            self.avisar("Primero lee una carpeta en «Permisos de carpetas».")
            return
        dias = self.dias.value()
        self.progreso.empezar("Comprobando las cuentas", 0, False)

        def hecho(lista):
            self.progreso.terminar()
            self.lista = lista
            estados, tipos = {}, {}
            for c in lista:
                estados[c.estado or "Desconocido"] = estados.get(c.estado or "Desconocido", 0) + 1
                tipos[c.tipo or "Desconocido"] = tipos.get(c.tipo or "Desconocido", 0) + 1
            self.f_estado.cargar(estados, [cuentas.ACTIVA, cuentas.INACTIVA, cuentas.NUNCA, cuentas.DESACTIVADA,
                                           cuentas.BLOQUEADA, cuentas.ELIMINADA])
            self.f_tipo.cargar(tipos)
            self._pintar()
        self.lanzar(lambda t: cuentas.cuentas_de(lec, dias, lambda n, x: t.progreso.emit(int(n), str(x))), hecho,
                    lambda m: (self.progreso.terminar(), self.avisar(m, QMessageBox.Warning)), self.progreso)

    def _pintar(self):
        vis = [c for c in self.lista if self.f_estado.acepta(c.estado or "Desconocido")
               and self.f_tipo.acepta(c.tipo or "Desconocido")]
        self.m.set_datos([[c.nombre, c.tipo, c.estado, _iso_fecha(c.ultimo), _iso_hora(c.ultimo),
                           "" if c.dias is None else c.dias, c.carpetas, c.nivel, ", ".join(c.recursos),
                           c.descripcion or c.error] for c in vis], vis)
        piezas.refrescar_export(self.host)

    def _grupo_elegido(self):
        c = objeto_en(self.t, self.p, self.m)
        if c is not None and (c.tipo or "").startswith("Grupo"):
            self.grupo.setText(c.nombre)
            self._miembros(c.nombre, c.sid)

    def _grupo_escrito(self):
        n = self.grupo.text().strip()
        if n:
            self._miembros(n, "")

    def _miembros(self, nombre: str, sid: str):
        self.l_m.setText(f"⏳ Miembros de {nombre}…")
        self.m_m.set_datos([])

        def hecho(r):
            lista, aviso = r
            self.m_m.set_datos([[m.nombre, m.tipo, m.via or "Directo", m.estado] for m in lista], lista)
            self.l_m.setText(f"Miembros de {nombre}" + (f" · {aviso}" if aviso else "") + ("" if lista else " · vacío"))
        t = tareas.Tarea(lambda: cuentas.miembros(nombre, sid))
        t.ok.connect(hecho)
        t.error.connect(lambda m: self.l_m.setText(f"No se pudieron leer los miembros: {m}"))
        self._t_miembros = t
        t.start()

    def tablas_export(self):
        return [(f"{T_SA} · Cuentas", self.m.HEADERS, self.m.filas())]


# ── 🟢 Actividad ───────────────────────────────────────────────────────────────
class ActividadTab(_Tab):
    def __init__(self, host):
        super().__init__(host)
        self.auto = QCheckBox("Automático")
        self.auto.setToolTip("Actualizar cada pocos segundos mientras esta pestaña está a la vista")
        self.auto.setChecked(self.cfg("actividad_segundos") > 0)
        self.auto.toggled.connect(lambda _on: self._programar())
        self.seg = QSpinBox()
        self.seg.setRange(5, 600)
        self.seg.setSuffix(" s")
        self.seg.setValue(max(5, self.cfg("actividad_segundos") or 10))
        self.seg.valueChanged.connect(lambda v: (self.poner("actividad_segundos", int(v)), self._programar()))
        self.nombres = QCheckBox("Nombre de cada IP")
        self.nombres.setChecked(self.cfg("resolver_nombres"))
        self.nombres.setToolTip("Buscar el nombre del equipo de cada IP")
        self.nombres.toggled.connect(lambda on: (self.poner("resolver_nombres", bool(on)), self._pintar()))
        self.propias = QLineEdit(self.cfg("redes_propias"))
        self.propias.setPlaceholderText("Redes propias: 10.8.0.0/24, …")
        self.propias.setToolTip("Redes que se consideran de la casa además de las privadas (VPN, otras sedes)")
        self.propias.setMinimumWidth(200)
        self.propias.setMaximumWidth(300)
        self.propias.editingFinished.connect(lambda: (self.poner("redes_propias", self.propias.text().strip()), self._pintar()))
        self.lay.addLayout(piezas.fila(piezas.boton("🔄 Actualizar", "primary", self.actualizar), self.auto, self.seg,
                                       self.nombres, self.propias,
                                       piezas.boton("✕ Cerrar sesión", "danger", self.cerrar_sesion,
                                                    "Desconectar la sesión elegida"),
                                       piezas.boton("✕ Cerrar archivo", "danger", self.cerrar_archivo,
                                                    "Liberar el archivo elegido"), estirar=False))
        self.resumen = QLabel("")
        self.resumen.setObjectName("sectionInfoLabel")
        self.resumen.setWordWrap(True)
        self.lay.addWidget(self.resumen)
        self.tabs = piezas.pestanas()
        self.m_s = TablaSimple(["Usuario", "Equipo", "IP", "Origen", "Desde", "Hora", "Conectado", "Sin actividad",
                                "Abiertos", "Recursos", "Protocolo"],
                               color=lambda f, c: COLOR_ORIGEN.get(f[1]) if c == 3 else None,
                               tooltip=lambda f, c: "Sesión de invitado" if c == 0 and f[0].invitado else None)
        self.t_s, self.p_s = tabla_red(self.m_s, self, columna_ancha=9)
        self.t_s.setContextMenuPolicy(Qt.CustomContextMenu)
        self.t_s.customContextMenuRequested.connect(self._menu_ses)
        self.tabs.addTab(self.t_s, "👤 Sesiones")
        self.m_a = TablaSimple(["Archivo", "Usuario", "Equipo", "IP", "Recurso", "Acceso", "Bloqueos"])
        self.t_a, self.p_a = tabla_red(self.m_a, self, columna_ancha=0)
        self.t_a.setContextMenuPolicy(Qt.CustomContextMenu)
        self.t_a.customContextMenuRequested.connect(self._menu_arc)
        self.tabs.addTab(self.t_a, "📄 Archivos abiertos")
        self.tabs.currentChanged.connect(lambda _i: piezas.refrescar_export(self.host))
        self.lay.addWidget(self.tabs, 1)
        self.foto = None
        self._ocupado = False
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.actualizar)

    def showEvent(self, e):
        super().showEvent(e)
        self.actualizar()
        self._programar()

    def hideEvent(self, e):
        super().hideEvent(e)
        self.timer.stop()

    def _programar(self):
        if self.auto.isChecked() and self.isVisible():
            self.timer.start(self.seg.value() * 1000)
        else:
            self.timer.stop()
        if not self.auto.isChecked():
            self.poner("actividad_segundos", 0)
        else:
            self.poner("actividad_segundos", self.seg.value())

    def actualizar(self):
        if self._ocupado:
            return
        self._ocupado = True

        def hecho(f):
            self._ocupado = False
            self.foto = f
            self._pintar()

        def fallo(m):
            self._ocupado = False
            self.resumen.setText(f"✕ {m}")
        t = tareas.Tarea(act.foto)
        t.ok.connect(hecho)
        t.error.connect(fallo)
        self._t_foto = t
        t.start()

    def _equipo_ip(self, cliente: str):
        ip = red.limpiar(cliente) if red.es_ip(cliente) else ""
        equipo = (red.nombre(cliente) if self.nombres.isChecked() else "") if ip else red.limpiar(cliente)
        return equipo, ip

    def _pintar(self):
        f = self.foto
        if f is None:
            return
        propias = self.propias.text().strip()
        r = act.resumen(f, propias)
        self.resumen.setText(f"👤 Sesiones: <b>{r['sesiones']}</b> · 👥 Usuarios: <b>{r['usuarios']}</b> · "
                             f"📄 Archivos abiertos: <b>{r['abiertos']}</b> · 🌍 Conexiones externas: "
                             f"<b>{r['fuera']}</b>" + (f" · {f.aviso}" if f.aviso else ""))
        filas, objs = [], []
        for s in f.sesiones:
            equipo, ip = self._equipo_ip(s.cliente)
            origen = red.origen(s.cliente, propias)
            ini = datetime.fromtimestamp(s.inicio).isoformat(timespec="seconds")
            filas.append([s.usuario, equipo, ip, origen, _iso_fecha(ini), _iso_hora(ini), _duracion(s.segundos),
                          _duracion(s.inactivo), s.abiertos, ", ".join(s.recursos), s.dialecto])
            objs.append((s, origen))
        self.m_s.set_datos(filas, objs)
        filas, objs = [], []
        for a in act.buscar_abiertos(f, ""):
            equipo, ip = self._equipo_ip(a.cliente)
            filas.append([a.ruta, a.usuario, equipo, ip, a.recurso, a.permisos, a.bloqueos])
            objs.append(a)
        self.m_a.set_datos(filas, objs)
        self.tabs.setTabText(1, f"📄 Archivos abiertos · {len(objs)}" if objs else "📄 Archivos abiertos")
        piezas.refrescar_export(self.host)
        if self.nombres.isChecked() and any(red.conocido(s.cliente) is None for s in f.sesiones if red.es_ip(s.cliente)):
            QTimer.singleShot(1500, lambda: self._pintar() if self.isVisible() else None)

    def _sesion(self):
        o = objeto_en(self.t_s, self.p_s, self.m_s)
        return o[0] if o else None

    def cerrar_sesion(self):
        s = self._sesion()
        if s is None:
            self.avisar("Elige una sesión en la lista.")
            self.tabs.setCurrentIndex(0)
            return
        n = len(act.archivos_de(self.foto, s))
        if not self.confirmar("Cerrar sesión", f"{s.usuario} desde {red.limpiar(s.cliente)}"
                              + (f": se cerrarán {n} archivos abiertos y se perderán los cambios que no haya guardado."
                                 if n else "."), peligro=True):
            return
        try:
            act.cerrar_sesion(s)
        except ValueError as e:
            self.historial("Cerrar sesión", f"{s.usuario}@{s.cliente}", False, str(e))
            self.avisar(str(e), QMessageBox.Warning)
            return
        self.historial("Cerrar sesión", f"{s.usuario}@{s.cliente}", True, f"{n} archivos abiertos")
        self.host.set_status("✅ Sesión cerrada")
        self.actualizar()

    def cerrar_archivo(self):
        a = objeto_en(self.t_a, self.p_a, self.m_a)
        if a is None:
            self.avisar("Elige un archivo en la pestaña 📄 Archivos abiertos.")
            self.tabs.setCurrentIndex(1)
            return
        if not self.confirmar("Cerrar archivo", f"{a.ruta}\n\nLo tiene {a.usuario}: se perderán los cambios que no haya "
                              "guardado.", peligro=True):
            return
        try:
            act.cerrar_archivo(a)
        except ValueError as e:
            self.historial("Cerrar archivo", a.ruta, False, str(e))
            self.avisar(str(e), QMessageBox.Warning)
            return
        self.historial("Cerrar archivo", a.ruta, True, a.usuario)
        self.host.set_status("✅ Archivo liberado")
        self.actualizar()

    def _menu_ses(self, pos):
        o = objeto_en(self.t_s, self.p_s, self.m_s, self.t_s.indexAt(pos))
        if o is None:
            return
        self.t_s.selectRow(self.t_s.indexAt(pos).row())
        s = o[0]
        m = QMenu(self.t_s)
        archivos = act.archivos_de(self.foto, s)
        sub = m.addMenu(f"📄 Archivos abiertos ({len(archivos)})")
        for a in archivos[:40]:
            sub.addAction(a.ruta, lambda a=a: QGuiApplication.clipboard().setText(a.ruta))
        sub.setEnabled(bool(archivos))
        m.addAction("📋 Copiar IP", lambda: QGuiApplication.clipboard().setText(red.limpiar(s.cliente)))
        m.addSeparator()
        m.addAction("✕ Cerrar sesión", self.cerrar_sesion)
        m.exec_(self.t_s.viewport().mapToGlobal(pos))

    def _menu_arc(self, pos):
        a = objeto_en(self.t_a, self.p_a, self.m_a, self.t_a.indexAt(pos))
        if a is None:
            return
        self.t_a.selectRow(self.t_a.indexAt(pos).row())
        m = QMenu(self.t_a)
        m.addAction("📋 Copiar ruta", lambda: QGuiApplication.clipboard().setText(a.ruta))
        m.addSeparator()
        m.addAction("✕ Cerrar archivo", self.cerrar_archivo)
        m.exec_(self.t_a.viewport().mapToGlobal(pos))

    def tablas_export(self):
        if self.tabs.currentIndex() == 1:
            return [(f"{T_SA} · Archivos abiertos", self.m_a.HEADERS, self.m_a.filas())]
        return [(f"{T_SA} · Sesiones", self.m_s.HEADERS, self.m_s.filas())]


# ── 📋 Auditoría ───────────────────────────────────────────────────────────────
class AuditoriaTab(_Tab):
    def __init__(self, host):
        super().__init__(host)
        self.dias = QSpinBox()
        self.dias.setRange(1, 3650)
        self.dias.setSuffix(" días")
        self.dias.setValue(self.cfg("auditoria_dias"))
        self.dias.valueChanged.connect(lambda v: self.poner("auditoria_dias", int(v)))
        self.archivados = QCheckBox("También los archivados")
        self.archivados.setToolTip("Leer también los registros Archive-Security-*.evtx")
        self.archivados.setChecked(self.cfg("auditoria_archivados"))
        self.archivados.toggled.connect(lambda on: self.poner("auditoria_archivados", bool(on)))
        self.lay.addLayout(piezas.fila(piezas.boton("📥 Leer eventos", "primary", self.leer_eventos,
                                                    "Leer los eventos del registro de Seguridad"),
                                       QLabel("Últimos"), self.dias, self.archivados,
                                       piezas.boton("👁️ Vigilar carpeta…", "ghost", self.vigilar,
                                                    "Auditar las modificaciones y eliminaciones en una carpeta"),
                                       None, piezas.boton("🔄 Actualizar", "primary", self.estado), estirar=False))
        self.progreso = Progreso()
        self.lay.addWidget(self.progreso)
        self.tabs = piezas.pestanas()
        # Estado
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        self.cuerpo = QWidget()
        self.cuerpo_lay = QHBoxLayout(self.cuerpo)
        sc.setWidget(self.cuerpo)
        self.tabs.addTab(sc, "⚙️ Estado")
        # Carpetas vigiladas
        w = QWidget()
        wv = QVBoxLayout(w)
        wv.setContentsMargins(0, 6, 0, 0)
        self.m_c = TablaSimple(["Carpeta", "Desde", "Hora", "También lecturas"])
        self.t_c, self.p_c = piezas.tabla(self.m_c, self, columna_ancha=0)
        wv.addLayout(piezas.fila(piezas.boton("✕ Dejar de vigilar", "danger", self.dejar,
                                              "Quitar la vigilancia de la carpeta elegida y restaurar la que tenía")))
        wv.addWidget(self.t_c, 1)
        self.tabs.addTab(w, "👁️ Carpetas vigiladas")
        # Eventos
        w = QWidget()
        wv = QVBoxLayout(w)
        wv.setContentsMargins(0, 6, 0, 0)
        self.f_ev = FiltroCombo("Evento")
        self.f_ev.cambiado.connect(self._pintar_eventos)
        self.b_ev = busqueda()
        self.l_ev = QLabel("")
        self.l_ev.setObjectName("countLabel")
        wv.addLayout(piezas.fila(self.f_ev, self.b_ev, None, self.l_ev, estirar=False))
        self.m_e = TablaSimple(["Fecha", "Hora", "Evento", "Usuario", "IP", "Origen", "Equipo", "Recurso", "Objeto", "Acceso"],
                               color=lambda f, c: (COLOR_ORIGEN.get(f[1]) if c == 5 else
                                                   ("#dc2626" if c == 2 and f[0][2] == 4625 else None)))
        self.t_e, _p = tabla_red(self.m_e, self, columna_ancha=8, busqueda=self.b_ev)
        wv.addWidget(self.t_e, 1)
        self.tabs.addTab(w, "📜 Eventos")
        # Sesiones de red
        self.m_l = TablaSimple(["Usuario", "IP", "Origen", "Equipo", "Tipo", "Fecha", "Entrada", "Salida", "Duración"],
                               color=lambda f, c: COLOR_ORIGEN.get(f[1]) if c == 2 else None)
        self.t_l, _p = tabla_red(self.m_l, self, columna_ancha=3)
        self.tabs.addTab(self.t_l, "🔌 Sesiones de red")
        # Alertas
        w = QWidget()
        wv = QVBoxLayout(w)
        wv.setContentsMargins(0, 6, 0, 0)
        self.umbral = QSpinBox()
        self.umbral.setRange(5, 100000)
        self.umbral.setValue(self.cfg("alerta_borrados"))
        self.umbral.valueChanged.connect(lambda v: (self.poner("alerta_borrados", int(v)), self._pintar_alertas()))
        self.minutos = QSpinBox()
        self.minutos.setRange(1, 1440)
        self.minutos.setSuffix(" min")
        self.minutos.setValue(self.cfg("alerta_minutos"))
        self.minutos.valueChanged.connect(lambda v: (self.poner("alerta_minutos", int(v)), self._pintar_alertas()))
        wv.addLayout(piezas.fila(QLabel("Al menos"), self.umbral, QLabel("borrados o renombrados en"), self.minutos))
        self.m_al = TablaSimple(["Usuario", "IP", "Fecha", "Desde", "Hasta", "Elementos", "Carpetas", "Ejemplos"],
                                color=lambda a, c: "#dc2626" if c == 5 else None,
                                tooltip=lambda a, c: "\n".join(a.ejemplos) if c == 7 else
                                ("\n".join(a.carpetas) if c == 6 else None))
        self.t_al, _p = piezas.tabla(self.m_al, self, columna_ancha=7)
        wv.addWidget(self.t_al, 1)
        self.tabs.addTab(w, "⚠️ Alertas")
        self.tabs.currentChanged.connect(lambda _i: piezas.refrescar_export(self.host))
        self.lay.addWidget(self.tabs, 1)
        self.lay.addWidget(piezas.nota("Los cambios en la auditoría se guardan antes en BACKUPS\\AUDITORIA para poder volver "
                                       "a dejarla como estaba. Son independientes de los que se hagan desde MAPermisos."))
        self.filas = []
        self._bloquear = False

    def al_mostrar(self):
        self.estado()
        self.mostrar()

    # ── estado ──
    def estado(self):
        def trabajo(_t):
            try:
                d, err = aud.estado_directiva(), ""
            except OSError as e:
                d, err = None, f"No se pudo leer la directiva: {e.strerror or e}. Abre MASys como administrador."
            return d, err, aud.registro_seguridad(), aud.carpetas_vigiladas(), aud.hay_copia_directiva(), \
                aud.directiva_forzada_por_gpo(), aud.tamano_registro_anterior()
        t = tareas.Tarea(lambda: trabajo(None))
        t.ok.connect(self._pintar_estado)
        t.error.connect(lambda m: self.avisar(m, QMessageBox.Warning))
        self._t_estado = t
        t.start()

    def _pintar_estado(self, datos):
        directiva, error, r, vigiladas, hay_copia, gpo, anterior = datos
        while self.cuerpo_lay.count():
            it = self.cuerpo_lay.takeAt(0)
            if it.widget():
                it.widget().hide()
                it.widget().deleteLater()
        izq = QWidget()
        iv = QVBoxLayout(izq)
        iv.setContentsMargins(0, 0, 0, 0)
        g, gl = piezas.grupo("🛡️ Qué apunta Windows")
        for s in aud.SUBCATEGORIAS:
            b = directiva.get(s.clave, 0) if directiva else 0
            c = QCheckBox(f"{s.nombre} ({s.eventos})")
            c.setChecked(bool(b & 1))
            c.setEnabled(directiva is not None)
            c.setToolTip(f"{s.detalle} · {aud.texto_banderas(b)}" if directiva else s.detalle)
            c.toggled.connect(lambda on, k=s.clave, c=c: self._cambiar(k, on, c))
            gl.addWidget(c)
            n = QLabel(f"{s.detalle} · {aud.texto_banderas(b)}" if directiva else s.detalle)
            n.setObjectName("hintLabel")
            n.setWordWrap(True)
            gl.addWidget(n)
        iv.addWidget(g)
        g, gl = piezas.grupo("↩️ Configuración anterior")
        b = piezas.boton("↩️ Restaurar configuración", "ghost", self._restaurar)
        b.setEnabled(hay_copia)
        gl.addWidget(piezas.nota("Guardada antes del primer cambio hecho desde MASys" if hay_copia else
                                 "Sin cambios desde MASys"))
        gl.addLayout(piezas.fila(b))
        if gpo is not None:
            gl.addWidget(piezas.nota("⚠️ Una directiva de grupo puede volver a cambiarla" if gpo else
                                     "Sin auditoría forzada por directiva de grupo"))
        iv.addWidget(g)
        if error:
            iv.addWidget(piezas.nota(error))
        iv.addStretch(1)
        der = QWidget()
        dv = QVBoxLayout(der)
        dv.setContentsMargins(0, 0, 0, 0)
        g, gl = piezas.grupo("📒 Registro de Seguridad")
        f = QFormLayout()
        f.addRow("Tamaño", QLabel(f"{fmt.size(r.tamano)} usados de {fmt.size(r.tamano_max)}"))
        f.addRow("Cuando se llena", QLabel(r.retencion or "—"))
        f.addRow("Desde", QLabel(f"{_iso_fecha(r.primero)} {_iso_hora(r.primero)}" if r.primero else "—"))
        f.addRow("Archivados", QLabel(f"{r.archivados} ({fmt.size(r.archivados_bytes)})" if r.archivados else "Ninguno"))
        if anterior:
            f.addRow("Tamaño anterior", QLabel(fmt.size(anterior)))
        gl.addLayout(f)
        botones = [piezas.boton("✏️ Cambiar tamaño…", "ghost", self._tamano)]
        if anterior:
            botones.append(piezas.boton("↩️ Volver al anterior", "ghost", lambda: self._poner_tamano(anterior)))
        gl.addLayout(piezas.fila(*botones))
        if r.error:
            gl.addWidget(piezas.nota(r.error))
        dv.addWidget(g)
        g, gl = piezas.grupo("👁️ Carpetas vigiladas")
        gl.addWidget(QLabel(f"{len(vigiladas)} vigiladas desde MASys"))
        dv.addWidget(g)
        dv.addStretch(1)
        self.cuerpo_lay.addWidget(izq, 1)
        self.cuerpo_lay.addWidget(der, 1)
        filas = sorted(vigiladas.items(), key=lambda x: x[0].lower())
        self.m_c.set_datos([[ruta, _iso_fecha(i.get("desde", "")), _iso_hora(i.get("desde", "")),
                             "Sí" if i.get("lecturas") == "1" else "No"] for ruta, i in filas], [x[0] for x in filas])
        self.tabs.setTabText(1, f"👁️ Carpetas vigiladas · {len(filas)}" if filas else "👁️ Carpetas vigiladas")

    def _cambiar(self, clave: str, on: bool, casilla: QCheckBox):
        s = aud.POR_CLAVE[clave]
        extra = " Genera muchos eventos: úsalo solo para investigaciones concretas." if clave == "detallado" and on else ""
        if not self.confirmar("Auditoría", f"{'Activar' if on else 'Desactivar'} «{s.nombre}».{extra} La primera vez se "
                              "guarda cómo estaba para poder volver."):
            casilla.blockSignals(True)
            casilla.setChecked(not on)
            casilla.blockSignals(False)
            return
        try:
            res = aud.activar([clave]) if on else aud.desactivar([clave])
        except ValueError as e:
            res = [(s.nombre, False, str(e))]
        mal = [x for x in res if not x[1]]
        self.historial(f"Auditoría: {'activar' if on else 'desactivar'}", s.nombre, not mal,
                       "; ".join(f"{a}: {c}" for a, _b, c in mal))
        if mal:
            self.avisar("\n".join(f"{a}: {c}" for a, _b, c in mal), QMessageBox.Warning)
        if on and clave == "archivos" and not aud.carpetas_vigiladas():
            self.avisar("Ahora elige las carpetas que se auditan (👁️ Vigilar carpeta): sin ellas Windows no registra "
                        "ningún acceso.")
        self.estado()

    def _restaurar(self):
        if not self.confirmar("Restaurar configuración", "La auditoría vuelve a la configuración anterior al primer cambio "
                              "hecho desde MASys."):
            return
        try:
            msg = aud.dejar_como_estaba()
            self.historial("Auditoría: restaurar", "Directiva de auditoría", True, msg)
            self.host.set_status(f"✅ {msg}")
        except ValueError as e:
            self.historial("Auditoría: restaurar", "Directiva de auditoría", False, str(e))
            self.avisar(str(e), QMessageBox.Warning)
        self.estado()

    def _tamano(self):
        dlg = QInputDialog(self)
        _sin_ayuda(dlg)
        dlg.setWindowTitle("Tamaño del registro de Seguridad")
        dlg.setLabelText("Tamaño máximo (MB). A mayor tamaño, más días de historial.")
        dlg.setInputMode(QInputDialog.IntInput)
        dlg.setIntRange(20, 16384)
        dlg.setIntStep(64)
        dlg.setIntValue(max(20, aud.registro_seguridad().tamano_max >> 20))
        if dlg.exec_() == QDialog.Accepted:
            self._poner_tamano(dlg.intValue() << 20)

    def _poner_tamano(self, b: int):
        if not self.confirmar("Tamaño del registro", f"El registro de Seguridad pasará a {fmt.size(b)}. Se guarda el tamaño "
                              "actual para poder volver."):
            return
        try:
            aud.cambiar_tamano_registro(b)
            self.historial("Auditoría: tamaño del registro", "Security", True, fmt.size(b))
            self.host.set_status(f"✅ Registro de Seguridad: {fmt.size(b)}")
        except ValueError as e:
            self.historial("Auditoría: tamaño del registro", "Security", False, str(e))
            self.avisar(str(e), QMessageBox.Warning)
        self.estado()

    # ── carpetas vigiladas ──
    def vigilar(self):
        r = dialogo_elegir_carpeta(self, "Carpeta que se vigila", "")
        if not r:
            return
        r = os.path.normpath(r)
        caja = QMessageBox(self)
        _sin_ayuda(caja)
        caja.setWindowTitle("Vigilar carpeta")
        caja.setText(f"{r}\n\nSe registran modificaciones, eliminaciones, renombrados y cambios de permisos. Windows lo "
                     "aplica a todo su contenido.")
        b_si = caja.addButton("Vigilar", QMessageBox.AcceptRole)
        b_lect = caja.addButton("Vigilar también lecturas", QMessageBox.AcceptRole)
        caja.addButton("Cancelar", QMessageBox.RejectRole)
        caja.exec_()
        if caja.clickedButton() not in (b_si, b_lect):
            return
        lecturas = caja.clickedButton() is b_lect
        self.progreso.empezar(f"Vigilando {r}", 0, False)

        def hecho(_x):
            self.progreso.terminar()
            self.historial("Auditoría: vigilar carpeta", r, True, "con lecturas" if lecturas else "")
            self.host.set_status("✅ Carpeta vigilada")
            try:
                if not aud.estado_directiva().get("archivos", 0) & 1 and self.confirmar(
                        "Auditoría", "«Sistema de archivos» está desactivado: sin esa directiva no se registra ningún "
                        "acceso. ¿Activarlo?"):
                    res = aud.activar(["archivos"])
                    self.historial("Auditoría: activar", "Sistema de archivos", all(x[1] for x in res))
            except (OSError, ValueError):
                pass
            self.estado()

        def fallo(m):
            self.progreso.terminar()
            self.historial("Auditoría: vigilar carpeta", r, False, m)
            self.avisar(m, QMessageBox.Warning)
        self.lanzar(lambda t: aud.vigilar(r, lecturas), hecho, fallo)

    def dejar(self):
        ruta = objeto_en(self.t_c, self.p_c, self.m_c)
        if not ruta:
            self.avisar("Elige una carpeta en la lista.")
            return
        if not self.confirmar("Dejar de vigilar", f"{ruta}\n\nSe restaura la auditoría que tenía antes."):
            return
        self.progreso.empezar(f"Quitando la vigilancia de {ruta}", 0, False)

        def hecho(_x):
            self.progreso.terminar()
            self.historial("Auditoría: dejar de vigilar", ruta, True)
            self.estado()

        def fallo(m):
            self.progreso.terminar()
            self.historial("Auditoría: dejar de vigilar", ruta, False, m)
            self.avisar(m, QMessageBox.Warning)
        self.lanzar(lambda t: aud.dejar_de_vigilar(ruta), hecho, fallo)

    # ── eventos ──
    def leer_eventos(self):
        dias, arch = self.dias.value(), self.archivados.isChecked()
        self.progreso.empezar(f"Leyendo los eventos de los últimos {dias} días", 0, True)

        def hecho(r):
            self.progreso.terminar()
            leidos, nuevos, aviso = r
            self.host.set_status(f"✅ {leidos} eventos leídos, {nuevos} nuevos")
            if aviso:
                self.avisar(aviso)
            self.mostrar()
        self.lanzar(lambda t: aud.importar(dias, arch, lambda n, x: t.progreso.emit(int(n), str(x)), t.debe_parar),
                    hecho, lambda m: (self.progreso.terminar(), self.avisar(m, QMessageBox.Warning)), self.progreso)

    def mostrar(self):
        """Lo guardado en permisos_eventos.db de los días elegidos."""
        desde = (datetime.now() - timedelta(days=self.dias.value())).strftime("%Y-%m-%d")
        try:
            self.filas = [("", 0) + tuple(f) for f in historial.eventos(desde)]
        except Exception as e:
            self.l_ev.setText(f"No se pudo leer: {e}")
            return
        cuenta = {}
        for f in self.filas:
            n = aud.EVENTOS.get(f[2], str(f[2]))
            cuenta[n] = cuenta.get(n, 0) + 1
        self.f_ev.cargar(cuenta)
        self._pintar_eventos()
        self._pintar_sesiones()
        self._pintar_alertas()

    def _pintar_eventos(self):
        propias = self.cfg("redes_propias")
        filas, objs = [], []
        for f in self.filas:
            nombre = aud.EVENTOS.get(f[2], str(f[2]))
            if not self.f_ev.acepta(nombre):
                continue
            if len(filas) >= 20000:
                break
            origen = red.origen(f[5], propias) if f[5] else ""
            acceso = aud.texto_acceso(f[9]) if f[2] in (4663, 5145, 5140) else (f[11] if f[2] != 4625 else f"Fallo {f[9]}")
            filas.append([_iso_fecha(f[3]), _iso_hora(f[3]), nombre, f[4], f[5], origen, f[6], f[7], f[8], acceso])
            objs.append((f, origen))
        self.m_e.set_datos(filas, objs)
        self.l_ev.setText(f"{len(filas)} de {len(self.filas)} eventos" if self.filas else
                          "Sin eventos: activa la auditoría en ⚙️ Estado y pulsa 📥 Leer eventos")
        piezas.refrescar_export(self.host)

    def _pintar_sesiones(self):
        propias = self.cfg("redes_propias")
        filas, objs = [], []
        for s in aud.sesiones_logon(self.filas)[:20000]:
            origen = red.origen(s.ip, propias) if s.ip else ""
            filas.append([s.usuario, s.ip, origen, s.equipo, s.tipo, _iso_fecha(s.inicio), _iso_hora(s.inicio),
                          _iso_hora(s.fin) if s.fin else "", _duracion(s.segundos) if s.fin else ""])
            objs.append((s, origen))
        self.m_l.set_datos(filas, objs)

    def _pintar_alertas(self):
        lista = aud.alertas(self.filas, self.umbral.value(), self.minutos.value())
        self.m_al.set_datos([[a.usuario, a.ip, _iso_fecha(a.desde), _iso_hora(a.desde), _iso_hora(a.hasta), a.cuantos,
                              " · ".join(a.carpetas[:3]), " · ".join(a.ejemplos[:3])] for a in lista], lista)
        self.tabs.setTabText(4, f"⚠️ Alertas · {len(lista)}" if lista else "⚠️ Alertas")

    def tablas_export(self):
        i = self.tabs.currentIndex()
        if i == 0:
            return []
        m = [None, self.m_c, self.m_e, self.m_l, self.m_al][i]
        t = [None, "Carpetas vigiladas", "Eventos", "Sesiones de red", "Alertas"][i]
        return [(f"{T_SA} · Auditoría · {t}", m.HEADERS, m.filas())]


# ── 🗺️ Unidades de red ────────────────────────────────────────────────────────
class UnidadesTab(_Tab):
    def __init__(self, host):
        super().__init__(host)
        self.lay.addLayout(piezas.fila(None, piezas.boton("🔄 Actualizar", "primary", self.cargar), estirar=False))
        self.progreso = Progreso()
        self.lay.addWidget(self.progreso)
        self.aviso = piezas.nota("")
        self.lay.addWidget(self.aviso)
        self.tabs = piezas.pestanas()
        self.m_u = TablaSimple(["Letra", "Destino", "Usuario", "Origen", "Conecta como", "Apunta a este servidor"],
                               color=lambda f, c: "#2563eb" if c == 5 and f[5] else None)
        self.t_u, _p = piezas.tabla(self.m_u, self, columna_ancha=1)
        self.tabs.addTab(self.t_u, "💻 Este equipo")
        self.m_g = TablaSimple(["Letra", "Destino", "Para", "Directiva", "Conecta como"])
        self.t_g, _p = piezas.tabla(self.m_g, self, columna_ancha=1)
        self.tabs.addTab(self.t_g, "🏛️ Directiva de grupo")
        self.m_c = TablaSimple(["Destino", "Usuario", "Tipo", "Guardada", "Hora", "Ámbito"])
        self.t_c, _p = piezas.tabla(self.m_c, self, columna_ancha=0)
        self.tabs.addTab(self.t_c, "🔑 Credenciales")
        self.tabs.currentChanged.connect(lambda _i: piezas.refrescar_export(self.host))
        self.lay.addWidget(self.tabs, 1)
        self.lay.addWidget(piezas.nota("Incluye las unidades fijas de los perfiles sin la sesión abierta. Las credenciales "
                                       "son las del usuario que ejecuta MASys y nunca se muestran las contraseñas."))

    def al_mostrar(self):
        self.cargar()

    def cargar(self):
        self.progreso.empezar("Leyendo las unidades de red", 0, False)

        def trabajo(t):
            con = uni.conectadas()
            t.progreso.emit(0, "Unidades persistentes de cada perfil…")
            fijas, avisos = uni.fijas(True)
            eq = cuentas.equipo()
            gpo, aviso_gpo = (uni.directiva(eq.dns) if eq.en_dominio else ([], "El equipo no está en un dominio."))
            t.progreso.emit(0, "Credenciales…")
            cred, aviso_cred = uni.credenciales()
            return con, fijas, avisos, gpo, aviso_gpo, cred, aviso_cred

        def hecho(r):
            self.progreso.terminar()
            con, fijas, avisos, gpo, aviso_gpo, cred, aviso_cred = r
            filas, vistas = [], set()
            for u in fijas + con:
                k = (u.letra, u.destino.lower(), u.usuario.split("\\")[-1].lower())
                if k in vistas:
                    continue
                vistas.add(k)
                filas.append([u.letra, u.destino, u.usuario, u.origen, u.cuenta, "Sí" if uni.apunta_aqui(u.destino) else ""])
            self.m_u.set_datos(filas)
            self.m_g.set_datos([[u.letra, u.destino, u.usuario, u.detalle, u.cuenta] for u in gpo])
            self.m_c.set_datos([[c.destino, c.usuario, c.tipo, _iso_fecha(c.guardada), _iso_hora(c.guardada),
                                 c.persistencia] for c in cred])
            textos = list(avisos) + [x for x in (aviso_gpo if not gpo else "", aviso_cred if not cred else "") if x]
            self.aviso.setText(" · ".join(textos))
            piezas.refrescar_export(self.host)

        def fallo(m):
            self.progreso.terminar()
            self.avisar(m, QMessageBox.Warning)
        self.lanzar(trabajo, hecho, fallo, self.progreso)

    def tablas_export(self):
        i = self.tabs.currentIndex()
        m = [self.m_u, self.m_g, self.m_c][i]
        t = ["Unidades de este equipo", "Unidades por directiva", "Credenciales guardadas"][i]
        return [(f"{T_SA} · {t}", m.HEADERS, m.filas())]


# ── Mixin ──────────────────────────────────────────────────────────────────────
class ServidorArchivosMixin:
    def crear_pestanas_servidor(self, contenedor):
        """Se llama después de crear_pestanas_permisos (las de carpetas usan self._perm_lec)."""
        self._sa_contenedor = contenedor
        self._sa = {"recursos": RecursosTab(self), "altas": AltasTab(self), "quien": QuienTab(self),
                    "cuentas": CuentasTab(self), "actividad": ActividadTab(self), "auditoria": AuditoriaTab(self),
                    "unidades": UnidadesTab(self)}
        titulos = {"recursos": "🖧 Recursos y SMB", "altas": "👥 Altas y bajas", "quien": "🔎 Quién llega y matriz",
                   "cuentas": "🪪 Cuentas", "actividad": "🟢 Actividad", "auditoria": "📋 Auditoría",
                   "unidades": "🗺️ Unidades de red"}
        for k, w in self._sa.items():
            contenedor.addTab(w, titulos[k])
        self.registrar_export(T_SA, self._sa_export)

    def _sa_lectura_cambiada(self):
        for w in getattr(self, "_sa", {}).values():
            w.lectura_cambiada()

    def _sa_ir_permisos(self, ruta: str):
        """Lleva a «Permisos de carpetas» con esa carpeta y la lee."""
        cont = getattr(self, "_sa_contenedor", None)
        if cont is None:
            return
        for i in range(cont.count()):
            if cont.tabText(i).startswith("📁 Permisos de carpetas"):
                cont.setCurrentIndex(i)
                break
        self.perm_ruta.setText(ruta)
        self._perm_leer()

    def _sa_export(self) -> List:
        cont = getattr(self, "_sa_contenedor", None)
        w = cont.currentWidget() if cont is not None else None
        if w is None or w not in getattr(self, "_sa", {}).values():
            return []
        return [s for s in w.tablas_export() if s and s[2]]
