# -*- coding: utf-8 -*-
"""6.2.0 · Subpestaña «🗂️ Grupos y bloqueados» de ⚙️ Procesos y 🛠️ Servicios (operativa de MAProcess y MAServ).

Grupos con nombre, descripción y color; acciones sobre todo el grupo o sobre un miembro; importar/exportar el CSV de
MAProcess/MAServ. 🔒 BLOQUEADOS siempre primero:
  · Servicios: bloquear = tipo de inicio Deshabilitado y detenerlo; quitar el bloqueo devuelve el tipo de inicio anterior.
  · Procesos: bloquear = finalizar ahora todas sus instancias; «Aplicar el bloqueo» vuelve a finalizar los que estén en
    marcha. Finalizarlos solos en cuanto arrancan es la VIGILANCIA de MAProcess y se queda solo en la app suelta (orden
    del usuario 25/11/2026), igual que las alertas y el relanzar.
No se bloquean procesos críticos o de Windows (como MAProcess) ni servicios críticos (MAServ permite los demás de Windows)."""

import os
import time
from typing import Dict, List, Optional

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor, QFont
from PyQt5.QtWidgets import (QDialog, QFormLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget,
                             QListWidgetItem, QMenu, QMessageBox, QPushButton, QSplitter, QVBoxLayout, QWidget)

from msys.core import tareas
from msys.core.utils import dialogo_abrir_archivo, dialogo_guardar_archivo, get_informes_folder
from msys.domain.grupos_proc_serv import COLORES, GruposDB, leer_csv
from msys.models.rows import STARTUP_LABELS, _CRITICAL_PROCESSES, _CRITICAL_SERVICES_LOWER, _is_windows_process
from msys.models.tabla_simple import TablaSimple
from msys.ui import piezas

BLOQ = "__BLOQUEADOS__"
ROJO, VERDE, AMBAR, GRIS = "#dc2626", "#16a34a", "#ca8a04", "#8a94a6"


def _sin_ayuda(d):
    d.setWindowFlags(d.windowFlags() & ~Qt.WindowContextHelpButtonHint)


# ── Adaptadores: lo que cambia entre procesos y servicios ─────────────────────
class _Procesos:
    clase, seccion, plural = "proceso", "⚙️ Procesos", "procesos"
    columnas = ["Proceso", "Instancias", "Estado", "Ruta"]
    acciones = [("✖ Finalizar todo", "kill"), ("⏸ Suspender todo", "suspend"), ("▶ Reanudar todo", "resume")]
    verbo = {"kill": "Finalizar", "suspend": "Suspender", "resume": "Reanudar"}
    nota_bloq = ("Bloquear un proceso lo finaliza ahora; «Aplicar el bloqueo» vuelve a finalizar los que estén en "
                 "marcha. Que se finalice solo en cuanto arranque es la vigilancia de MAProcess (solo en la app).")

    def __init__(self, host):
        self.host = host

    def leer(self) -> Dict[str, list]:
        """nombre en minúsculas → [ProcessRow, …] de lo que está en marcha."""
        d: Dict[str, list] = {}
        for r in self.host.process_manager.list_all_processes():
            d.setdefault(r.name.lower(), []).append(r)
        return d

    def fila(self, nombre, estado, bloqueado=False):
        filas = estado.get(nombre.lower(), [])
        if not filas:
            return [nombre, "0", "Bloqueado" if bloqueado else "No está en marcha", ""], (GRIS if not bloqueado else VERDE)
        texto = "⚠ En marcha (bloqueado)" if bloqueado else "En marcha"
        return [nombre, str(len(filas)), texto, filas[0].exe_path or ""], (ROJO if bloqueado else VERDE)

    def candidatos(self, estado) -> List[tuple]:
        return sorted(((fs[0].name, fs[0].exe_path or "") for fs in estado.values()), key=lambda x: x[0].lower())

    def protegido(self, nombre, estado) -> bool:
        if nombre.lower() in _CRITICAL_PROCESSES:
            return True
        return any(_is_windows_process(r) for r in estado.get(nombre.lower(), []))

    def actuar(self, accion, nombre, estado) -> List[str]:
        fallos = []
        metodo = {"kill": self.host.process_manager.kill_process, "suspend": self.host.process_manager.suspend_process,
                  "resume": self.host.process_manager.resume_process}[accion]
        for r in estado.get(nombre.lower(), []):
            ok, msg = metodo(r.pid)
            if not ok:
                fallos.append(f"{nombre} (PID {r.pid}): {msg}")
        return fallos

    def bloquear(self, db, nombre, estado) -> List[str]:
        db.bloquear(nombre)
        return self.actuar("kill", nombre, estado)

    def aplicar(self, db, estado) -> List[str]:
        fallos = []
        for n in db.nombres_bloqueados():
            fallos += self.actuar("kill", n, estado)
        return fallos

    def desbloquear(self, db, nombre) -> List[str]:
        db.desbloquear(nombre)
        return []


class _Servicios:
    clase, seccion, plural = "servicio", "🛠️ Servicios", "servicios"
    columnas = ["Servicio", "Nombre visible", "Estado", "Inicio"]
    acciones = [("▶ Iniciar todo", "start"), ("■ Detener todo", "stop"), ("↺ Reiniciar todo", "restart")]
    verbo = {"start": "Iniciar", "stop": "Detener", "restart": "Reiniciar"}
    nota_bloq = ("Bloquear un servicio pone su tipo de inicio en Deshabilitado y lo detiene; al quitar el bloqueo vuelve "
                 "el tipo de inicio que tenía. «Aplicar el bloqueo» lo repite con los que alguien haya cambiado.")
    ESTADOS = {"running": "En marcha", "stopped": "Detenido", "paused": "En pausa"}

    def __init__(self, host):
        self.host = host

    def leer(self) -> Dict[str, list]:
        return {r.name.lower(): [r] for r in self.host.service_manager.list_all_services()}

    def fila(self, nombre, estado, bloqueado=False):
        r = (estado.get(nombre.lower()) or [None])[0]
        if r is None:
            return [nombre, "", "No existe en este equipo", ""], GRIS
        inicio = STARTUP_LABELS.get(r.startup_type, r.startup_type)
        texto = self.ESTADOS.get(r.status, r.status)
        if bloqueado:
            mal = r.status == "running" or r.startup_type != "disabled"
            return [r.name, r.display_name, ("⚠ " + texto) if mal else texto, inicio], (ROJO if mal else VERDE)
        return [r.name, r.display_name, texto, inicio], (VERDE if r.status == "running" else GRIS)

    def candidatos(self, estado) -> List[tuple]:
        return sorted(((fs[0].name, fs[0].display_name) for fs in estado.values()), key=lambda x: x[1].lower())

    def protegido(self, nombre, estado) -> bool:
        # Como MAServ: se pueden bloquear servicios de Windows (telemetría…), pero nunca los críticos
        return nombre.lower() in _CRITICAL_SERVICES_LOWER

    def actuar(self, accion, nombre, estado) -> List[str]:
        sm = self.host.service_manager
        r = (estado.get(nombre.lower()) or [None])[0]
        if r is None:
            return [f"{nombre}: no existe en este equipo"]
        if accion == "start" and r.status == "running" or accion == "stop" and r.status == "stopped" \
                or accion == "restart" and r.status != "running":
            return []
        ok, msg = {"start": sm.start_service, "stop": sm.stop_service, "restart": sm.restart_service}[accion](r.name)
        return [] if ok else [f"{nombre}: {msg}"]

    def bloquear(self, db, nombre, estado) -> List[str]:
        r = (estado.get(nombre.lower()) or [None])[0]
        if r is None:
            return [f"{nombre}: no existe en este equipo"]
        db.bloquear(r.name, r.startup_type if r.startup_type != "disabled" else "manual")
        return self._cerrar(r)

    def _cerrar(self, r) -> List[str]:
        fallos = []
        if r.startup_type != "disabled":
            ok, msg = self.host.service_manager.set_startup_type(r.name, "disabled")
            if not ok:
                fallos.append(f"{r.name}: no se pudo deshabilitar: {msg}")
        if r.status in ("running", "paused"):
            ok, msg = self.host.service_manager.stop_service(r.name)
            if not ok:
                fallos.append(f"{r.name}: no se pudo detener: {msg}")
        return fallos

    def aplicar(self, db, estado) -> List[str]:
        fallos = []
        for n in db.nombres_bloqueados():
            r = (estado.get(n.lower()) or [None])[0]
            if r is not None:
                fallos += self._cerrar(r)
        return fallos

    def desbloquear(self, db, nombre) -> List[str]:
        anterior = db.desbloquear(nombre) or "manual"
        ok, msg = self.host.service_manager.set_startup_type(nombre, anterior)
        return [] if ok else [f"{nombre}: no se pudo devolver el tipo de inicio «{anterior}»: {msg}"]


# ── Diálogos ──────────────────────────────────────────────────────────────────
class DialogoGrupo(QDialog):
    def __init__(self, padre, titulo, nombre="", descripcion="", color=COLORES[0]):
        super().__init__(padre)
        _sin_ayuda(self)
        self.setWindowTitle(titulo)
        self.setMinimumWidth(420)
        self.color = color if color in COLORES else COLORES[0]
        v = QVBoxLayout(self)
        f = QFormLayout()
        self.nombre = QLineEdit(nombre)
        self.descripcion = QLineEdit(descripcion)
        f.addRow("Nombre", self.nombre)
        f.addRow("Descripción", self.descripcion)
        colores = QHBoxLayout()
        self._botones = []
        for c in COLORES:
            b = QPushButton()
            b.setFixedSize(28, 28)
            b.setCheckable(True)
            b.setToolTip(c)
            b.clicked.connect(lambda _=False, c=c: self._elegir(c))
            colores.addWidget(b)
            self._botones.append((c, b))
        colores.addStretch(1)
        f.addRow("Color", colores)
        v.addLayout(f)
        self.aviso = piezas.nota("")
        v.addWidget(self.aviso)
        v.addLayout(piezas.fila(None, piezas.boton("Cancelar", "ghost", self.reject),
                                piezas.boton("💾 Guardar", "primary", self._ok), estirar=False))
        self._elegir(self.color)

    def _elegir(self, c):
        self.color = c
        for col, b in self._botones:
            b.setChecked(col == c)
            b.setStyleSheet(f"background:{col}; border-radius:14px; border:{'3px solid #f59e0b' if col == c else 'none'};")

    def _ok(self):
        if not self.nombre.text().strip():
            self.aviso.setText("Pon un nombre al grupo")
            return
        self.accept()


class DialogoMiembros(QDialog):
    """Lista de lo que hay en el equipo con buscador y selección múltiple, o un nombre escrito a mano."""

    def __init__(self, padre, titulo, clase, candidatos):
        super().__init__(padre)
        _sin_ayuda(self)
        self.setWindowTitle(titulo)
        self.resize(560, 560)
        v = QVBoxLayout(self)
        buscar = QLineEdit()
        buscar.setPlaceholderText("🔍 Buscar")
        buscar.setClearButtonEnabled(True)
        v.addWidget(buscar)
        self.lista = QListWidget()
        self.lista.setSelectionMode(QListWidget.ExtendedSelection)
        for nombre, extra in candidatos:
            it = QListWidgetItem(f"{nombre}  ·  {extra}" if extra and extra != nombre else nombre)
            it.setData(Qt.UserRole, nombre)
            it.setToolTip(extra or nombre)
            self.lista.addItem(it)
        self.lista.itemDoubleClicked.connect(lambda _it: self.accept())
        buscar.textChanged.connect(self._filtrar)
        v.addWidget(self.lista, 1)
        self.manual = QLineEdit()
        self.manual.setPlaceholderText("o escribe el nombre (p. ej. programa.exe)" if clase == "proceso" else
                                       "o escribe el nombre interno del servicio")
        v.addWidget(self.manual)
        v.addLayout(piezas.fila(None, piezas.boton("Cancelar", "ghost", self.reject),
                                piezas.boton("➕ Añadir", "primary", self.accept), estirar=False))

    def _filtrar(self, t):
        q = t.strip().lower()
        for i in range(self.lista.count()):
            it = self.lista.item(i)
            it.setHidden(bool(q) and q not in it.text().lower())

    def elegidos(self) -> List[str]:
        n = [it.data(Qt.UserRole) for it in self.lista.selectedItems() if not it.isHidden()]
        if self.manual.text().strip():
            n.append(self.manual.text().strip())
        return n


# ── Panel ─────────────────────────────────────────────────────────────────────
class PanelGrupos(QWidget):
    def __init__(self, host, clase: str, db: Optional[GruposDB] = None):
        super().__init__()
        self.host = host
        self.a = _Procesos(host) if clase == "proceso" else _Servicios(host)
        self.db = db or GruposDB(clase)
        self.estado: Dict[str, list] = {}
        self._actual = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        lay.addLayout(piezas.fila(piezas.boton("➕ Nuevo grupo", "primary", self.nuevo),
                                  piezas.boton("✏️ Editar grupo", "ghost", self.editar),
                                  piezas.boton("✕ Eliminar grupo", "danger", self.eliminar),
                                  piezas.boton("📥 Importar CSV…", "ghost", self.importar,
                                               f"Grupos exportados desde MASys o {'MAProcess' if clase == 'proceso' else 'MAServ'}"),
                                  piezas.boton("📤 Exportar CSV…", "ghost", self.exportar), None,
                                  piezas.boton("🔄 Actualizar estados", "primary", self.actualizar), estirar=False))
        partir = QSplitter(Qt.Horizontal)
        partir.setChildrenCollapsible(False)
        self.lista = QListWidget()
        self.lista.setMinimumWidth(220)
        self.lista.currentItemChanged.connect(lambda *_: self._elegir())
        self.lista.setContextMenuPolicy(Qt.CustomContextMenu)
        self.lista.customContextMenuRequested.connect(self._menu_grupo)
        partir.addWidget(self.lista)
        der = QWidget()
        dv = QVBoxLayout(der)
        dv.setContentsMargins(0, 0, 0, 0)
        self.titulo = QLabel("")
        self.titulo.setObjectName("headerTitle")
        self.descripcion = QLabel("")
        self.descripcion.setObjectName("mutedInfoLabel")
        self.descripcion.setWordWrap(True)
        dv.addWidget(self.titulo)
        dv.addWidget(self.descripcion)
        self.b_anadir = piezas.boton(f"➕ Añadir {clase}…", "primary", self.anadir)
        self.b_quitar = piezas.boton("✂ Quitar del grupo", "ghost", self.quitar)
        self.b_acciones = [piezas.boton(t, "ghost", lambda _=False, k=k: self.accion_grupo(k)) for t, k in self.a.acciones]
        self.b_bloq_anadir = piezas.boton("🔒 Añadir bloqueo…", "danger", self.anadir_bloqueo)
        self.b_bloq_quitar = piezas.boton("🔓 Quitar bloqueo", "ghost", self.quitar_bloqueo)
        self.b_bloq_aplicar = piezas.boton("🔒 Aplicar el bloqueo", "ghost", self.aplicar_bloqueo,
                                           "Volver a aplicar el bloqueo a los que estén en marcha o habilitados")
        dv.addLayout(piezas.fila(self.b_anadir, self.b_quitar, *self.b_acciones, self.b_bloq_anadir, self.b_bloq_quitar,
                                 self.b_bloq_aplicar, None, estirar=False))
        self.modelo = TablaSimple(self.a.columnas, color=lambda f, c: f[1] if c == 2 else None)
        self.tabla, _p = piezas.tabla(self.modelo, self, columna_ancha=3, seleccion_multiple=True)
        self.tabla.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tabla.customContextMenuRequested.connect(self._menu_miembro)
        dv.addWidget(self.tabla, 1)
        self.nota = piezas.nota("")
        dv.addWidget(self.nota)
        partir.addWidget(der)
        partir.setSizes([240, 900])
        lay.addWidget(partir, 1)
        self._cargar_lista()
        self._ya_leido = False

    def showEvent(self, e):
        super().showEvent(e)
        if not self._ya_leido:
            self._ya_leido = True
            self.actualizar()

    # ── datos ──
    def actualizar(self):
        self.host.set_status(f"🔄 Leyendo el estado de los {self.a.plural}…")
        tareas.lanzar(self, "_t_leer", self.a.leer, al_terminar=self._leido,
                      al_fallar=lambda m: self.host._avisar(self.a.seccion, f"No se pudo leer el estado:\n\n{m}",
                                                            QMessageBox.Warning), com=self.a.clase == "servicio")

    def _leido(self, estado):
        self.estado = estado or {}
        self._pintar()
        self.host.set_status(f"✅ Estados de {self.a.plural} al día ({time.strftime('%H:%M:%S')})")

    def _cargar_lista(self, elegir=None):
        actual = elegir if elegir is not None else self._actual
        self.lista.blockSignals(True)
        self.lista.clear()
        nb = len(self.db.nombres_bloqueados())
        it = QListWidgetItem(f"🔒 BLOQUEADOS ({nb})" if nb else "🔒 BLOQUEADOS")
        it.setData(Qt.UserRole, BLOQ)
        f = QFont(it.font())
        f.setBold(True)
        it.setFont(f)
        it.setForeground(QColor(ROJO))
        self.lista.addItem(it)
        marcar = it
        for g in self.db.grupos():
            gi = QListWidgetItem(f"●  {g.nombre}  ({len(g.miembros)})")
            gi.setForeground(QColor(g.color))
            gi.setData(Qt.UserRole, g.id)
            gi.setToolTip(g.descripcion or g.nombre)
            self.lista.addItem(gi)
            if g.id == actual:
                marcar = gi
        self.lista.blockSignals(False)
        self.lista.setCurrentItem(marcar)
        self._elegir()

    def _elegir(self):
        it = self.lista.currentItem()
        self._actual = it.data(Qt.UserRole) if it is not None else None
        self._pintar()

    def _grupo(self):
        return self.db.grupo(self._actual) if isinstance(self._actual, int) else None

    def _pintar(self):
        bloq = self._actual == BLOQ
        g = self._grupo()
        for b in (self.b_anadir, self.b_quitar, *self.b_acciones):
            b.setVisible(not bloq)
            b.setEnabled(g is not None)
        for b in (self.b_bloq_anadir, self.b_bloq_quitar, self.b_bloq_aplicar):
            b.setVisible(bloq)
        if bloq:
            nombres = self.db.nombres_bloqueados()
            self.titulo.setText("🔒 BLOQUEADOS")
            self.descripcion.setText(f"1 {self.a.clase} bloqueado" if len(nombres) == 1 else f"{len(nombres)} {self.a.plural} bloqueados"
                                     if nombres else f"Ningún {self.a.clase} bloqueado")
            self.nota.setText(self.a.nota_bloq)
        else:
            nombres = g.miembros if g else []
            self.titulo.setText(f"●  {g.nombre}" if g else "Crea un grupo con «➕ Nuevo grupo»")
            self.titulo.setStyleSheet(f"color:{g.color};" if g else "")
            self.descripcion.setText((g.descripcion or "Sin descripción") if g else "")
            self.nota.setText("Las acciones de grupo actúan sobre todos los miembros; clic derecho para uno solo.")
        if bloq:
            self.titulo.setStyleSheet(f"color:{ROJO};")
        filas, objs = [], []
        for n in nombres:
            fila, color = self.a.fila(n, self.estado, bloq)
            filas.append(fila)
            objs.append((n, color))
        self.modelo.set_datos(filas, objs)

    def _elegidos(self) -> List[str]:
        sel = self.tabla.selectionModel().selectedRows() if self.tabla.selectionModel() else []
        proxy = self.tabla.model()
        return [self.modelo.objeto(proxy.mapToSource(i).row())[0] for i in sel]

    # ── grupos ──
    def nuevo(self):
        d = DialogoGrupo(self, "Nuevo grupo")
        if d.exec_() == QDialog.Accepted:
            try:
                gid = self.db.crear(d.nombre.text(), d.descripcion.text(), d.color)
            except ValueError as e:
                self.host._avisar(self.a.seccion, str(e), QMessageBox.Warning)
                return
            self._cargar_lista(gid)

    def editar(self):
        g = self._grupo()
        if g is None:
            self.host._avisar(self.a.seccion, "Elige un grupo de la lista (BLOQUEADOS no se edita).")
            return
        d = DialogoGrupo(self, f"Editar «{g.nombre}»", g.nombre, g.descripcion, g.color)
        if d.exec_() == QDialog.Accepted:
            try:
                self.db.cambiar(g.id, d.nombre.text(), d.descripcion.text(), d.color)
            except ValueError as e:
                self.host._avisar(self.a.seccion, str(e), QMessageBox.Warning)
            self._cargar_lista()

    def eliminar(self):
        g = self._grupo()
        if g is None:
            self.host._avisar(self.a.seccion, "Elige un grupo de la lista (BLOQUEADOS no se elimina).")
            return
        if self.host._confirmar_accion("Eliminar grupo", f"Se elimina el grupo «{g.nombre}» ({len(g.miembros)} "
                                       f"{self.a.plural}). Los {self.a.plural} no se tocan.\n\n¿Continuar?",
                                       QMessageBox.Warning):
            self.db.eliminar(g.id)
            self._cargar_lista(BLOQ)

    def exportar(self):
        g = self._grupo()
        if g is None:
            self.host._avisar(self.a.seccion, "Elige el grupo que quieres exportar.")
            return
        seguro = "".join(c if c.isalnum() or c in " _-" else "_" for c in g.nombre)
        ruta = dialogo_guardar_archivo(self, "Exportar grupo", os.path.join(get_informes_folder(), f"grupo_{seguro}.csv"),
                                       "CSV (*.csv)")
        if not ruta:
            return
        try:
            n = self.db.exportar_csv(g.id, ruta)
        except (OSError, ValueError) as e:
            self.host._avisar(self.a.seccion, f"No se pudo exportar:\n\n{e}", QMessageBox.Warning)
            return
        self.host.set_status(f"✅ Grupo «{g.nombre}» exportado ({n} {self.a.plural})")

    def importar(self):
        ruta = dialogo_abrir_archivo(self, "Importar grupo", get_informes_folder(), "CSV (*.csv)")
        if not ruta:
            return
        try:
            nombre, desc, color, miembros = leer_csv(ruta, self.a.clase)
        except (OSError, ValueError, UnicodeDecodeError) as e:
            self.host._avisar(self.a.seccion, f"{os.path.basename(ruta)}\n\n{e}", QMessageBox.Warning)
            return
        existente = next((g for g in self.db.grupos() if g.nombre.lower() == nombre.lower()), None)
        faltan = [m for m in miembros if m.lower() not in self.estado] if self.estado else []
        texto = f"Grupo «{nombre}» con {len(miembros)} {self.a.plural}."
        if faltan:
            texto += f"\n\n{len(faltan)} no están {'en marcha' if self.a.clase == 'proceso' else 'en este equipo'} ahora: " \
                     + ", ".join(faltan[:10]) + ("…" if len(faltan) > 10 else "")
        if existente:
            texto += "\n\nYa hay un grupo con ese nombre: se actualizan sus datos y se añaden los del CSV."
        if not self.host._confirmar_accion("Importar grupo", texto + "\n\n¿Continuar?"):
            return
        try:
            if existente:
                self.db.cambiar(existente.id, nombre, desc, color)
                gid = existente.id
            else:
                gid = self.db.crear(nombre, desc, color)
            self.db.anadir(gid, miembros)
        except ValueError as e:
            self.host._avisar(self.a.seccion, str(e), QMessageBox.Warning)
            return
        self._cargar_lista(gid)
        self.host.set_status(f"✅ Grupo «{nombre}» importado ({len(miembros)} {self.a.plural})")

    # ── miembros ──
    def _pedir(self, titulo) -> List[str]:
        d = DialogoMiembros(self, titulo, self.a.clase, self.a.candidatos(self.estado))
        return d.elegidos() if d.exec_() == QDialog.Accepted else []

    def anadir(self):
        g = self._grupo()
        if g is not None:
            self.anadir_a(g.id, self._pedir(f"Añadir a «{g.nombre}»"))

    def anadir_a(self, gid, nombres):
        if nombres:
            n = self.db.anadir(gid, nombres)
            self._cargar_lista(gid)
            self.host.set_status(f"✅ {n} añadidos al grupo")

    def anadir_a_grupo(self, nombres: List[str]):
        """Desde el clic derecho de la lista de Procesos/Servicios: elegir grupo (o crear uno)."""
        grupos = self.db.grupos()
        nuevo = "➕ Grupo nuevo…"
        opciones = [g.nombre for g in grupos] + [nuevo]
        d = QInputDialog(self)
        _sin_ayuda(d)
        d.setWindowTitle("Añadir a grupo")
        d.setLabelText(f"Grupo para: {', '.join(nombres)}")
        d.setComboBoxItems(opciones)
        d.setComboBoxEditable(False)
        if d.exec_() != QDialog.Accepted:
            return
        if d.textValue() == nuevo:
            dg = DialogoGrupo(self, "Nuevo grupo")
            if dg.exec_() != QDialog.Accepted:
                return
            try:
                gid = self.db.crear(dg.nombre.text(), dg.descripcion.text(), dg.color)
            except ValueError as e:
                self.host._avisar(self.a.seccion, str(e), QMessageBox.Warning)
                return
        else:
            gid = next(g.id for g in grupos if g.nombre == d.textValue())
        self.anadir_a(gid, nombres)

    def quitar(self):
        g, el = self._grupo(), self._elegidos()
        if g is None or not el:
            self.host._avisar(self.a.seccion, f"Elige los {self.a.plural} que quieres quitar del grupo.")
            return
        self.db.quitar(g.id, el)
        self._cargar_lista()

    def renombrar(self, nombre):
        g = self._grupo()
        if g is None:
            return
        nuevo, ok = QInputDialog.getText(self, "Cambiar el nombre en el grupo", "Nombre nuevo", text=nombre)
        if ok and nuevo.strip() and nuevo.strip() != nombre:
            try:
                self.db.renombrar_miembro(g.id, nombre, nuevo)
            except ValueError as e:
                self.host._avisar(self.a.seccion, str(e), QMessageBox.Warning)
            self._cargar_lista()

    # ── acciones (en segundo plano: detener servicios puede tardar) ──
    def _en_fondo(self, titulo, objetivo, trabajo, refrescar_lista=False):
        self.host.set_status(f"🔄 {titulo}…")

        def hecho(fallos):
            self.host._registrar_historial(self.a.seccion, titulo, objetivo, not fallos, "; ".join(fallos[:5]))
            if refrescar_lista:
                self._cargar_lista()
            self.actualizar()
            if fallos:
                self.host._avisar(self.a.seccion, f"{titulo}: algunos fallaron\n\n" + "\n".join(fallos[:10]),
                                  QMessageBox.Warning)
            else:
                self.host.set_status(f"✅ {titulo}: hecho")

        tareas.lanzar(self, "_t_accion", trabajo, al_terminar=hecho,
                      al_fallar=lambda m: self.host._avisar(self.a.seccion, f"{titulo}:\n\n{m}", QMessageBox.Warning),
                      com=self.a.clase == "servicio")

    def _ocupado(self) -> bool:
        t = getattr(self, "_t_accion", None)
        if t is not None and t.isRunning():
            self.host._avisar(self.a.seccion, "Todavía se está haciendo la acción anterior.")
            return True
        return False

    def accion_grupo(self, accion):
        g = self._grupo()
        if g is None or not g.miembros or self._ocupado():
            return
        self.accion(accion, g.miembros, f"grupo «{g.nombre}»")

    def accion(self, accion, nombres, objetivo):
        verbo = self.a.verbo[accion]
        criticos = [n for n in nombres if accion in ("kill", "stop", "restart") and self.a.protegido(n, self.estado)]
        texto = f"¿{verbo} {objetivo} ({len(nombres)} {self.a.plural})?"
        if criticos:
            texto += "\n\n⚠ Son del sistema y pueden dejar el equipo inestable: " + ", ".join(criticos)
        if self._ocupado() or not self.host._confirmar_accion(f"{verbo} {self.a.plural}", texto,
                                                             QMessageBox.Warning if criticos else QMessageBox.Question):
            return
        estado = dict(self.estado)
        self._en_fondo(f"{verbo} {objetivo}", ", ".join(nombres[:10]),
                       lambda: self._todos(lambda n, e=self._fresco(estado): self.a.actuar(accion, n, e), nombres))

    def _fresco(self, estado):
        """Lo que haya en marcha AHORA (la lista leída puede tener minutos)."""
        try:
            return self.a.leer()
        except Exception:
            return estado

    @staticmethod
    def _todos(f, nombres):
        fallos = []
        for n in nombres:
            fallos += f(n)
        return fallos

    # ── bloqueados ──
    def bloquear(self, nombres: List[str]):
        if self._ocupado():
            return
        ya = {n.lower() for n in self.db.nombres_bloqueados()}
        nombres = [n for n in nombres if n.lower() not in ya]
        protegidos = [n for n in nombres if self.a.protegido(n, self.estado)]
        nombres = [n for n in nombres if n not in protegidos]
        if protegidos:
            self.host._avisar(self.a.seccion, f"No se bloquean por ser {self.a.plural} críticos{' o de Windows' if self.a.clase == 'proceso' else ''} (el equipo "
                              "quedaría inestable):\n\n" + "\n".join(protegidos), QMessageBox.Warning)
        if not nombres:
            return
        que = ("se finalizan ahora todas sus instancias" if self.a.clase == "proceso" else
               "su tipo de inicio pasa a Deshabilitado y se detienen")
        if not self.host._confirmar_accion("Añadir bloqueo", f"{', '.join(nombres)}: {que}.\n\n¿Continuar?",
                                           QMessageBox.Warning):
            return
        self._actual = BLOQ
        self._en_fondo("Añadir bloqueo", ", ".join(nombres),
                       lambda: self._todos(lambda n, e=self._fresco(self.estado): self.a.bloquear(self.db, n, e), nombres),
                       refrescar_lista=True)

    def anadir_bloqueo(self):
        self.bloquear(self._pedir("Añadir bloqueo"))

    def quitar_bloqueo(self):
        el = self._elegidos()
        if not el:
            self.host._avisar(self.a.seccion, f"Elige los {self.a.plural} a los que quieres quitar el bloqueo.")
            return
        extra = " Vuelve el tipo de inicio que tenía." if self.a.clase == "servicio" else ""
        if self._ocupado() or not self.host._confirmar_accion("Quitar bloqueo", f"¿Dejar de bloquear {', '.join(el)}?{extra}"):
            return
        self._en_fondo("Quitar bloqueo", ", ".join(el), lambda: self._todos(lambda n: self.a.desbloquear(self.db, n), el),
                       refrescar_lista=True)

    def aplicar_bloqueo(self):
        if not self.db.nombres_bloqueados() or self._ocupado():
            return
        self._en_fondo("Aplicar el bloqueo", "BLOQUEADOS", lambda: self.a.aplicar(self.db, self._fresco(self.estado)))

    # ── menús ──
    def _menu_grupo(self, pos):
        it = self.lista.itemAt(pos)
        if it is None or it.data(Qt.UserRole) == BLOQ:
            return
        m = QMenu(self)
        m.addAction("✏️ Editar grupo", self.editar)
        m.addAction("📤 Exportar CSV…", self.exportar)
        m.addSeparator()
        m.addAction("✕ Eliminar grupo", self.eliminar)
        m.exec_(self.lista.viewport().mapToGlobal(pos))

    def _menu_miembro(self, pos):
        el = self._elegidos()
        if not el:
            return
        m = QMenu(self)
        if self._actual == BLOQ:
            m.addAction("🔓 Quitar bloqueo", self.quitar_bloqueo)
        else:
            for t, k in self.a.acciones:
                m.addAction(t.replace(" todo", ""), lambda k=k: self.accion(k, el, ", ".join(el[:3]) + ("…" if len(el) > 3 else "")))
            m.addSeparator()
            m.addAction("🔒 Añadir bloqueo", lambda: self.bloquear(el))
            if len(el) == 1:
                m.addAction("✏️ Cambiar el nombre en el grupo", lambda: self.renombrar(el[0]))
            m.addAction("✂ Quitar del grupo", self.quitar)
        m.exec_(self.tabla.viewport().mapToGlobal(pos))

    def tablas_export(self):
        titulo = "BLOQUEADOS" if self._actual == BLOQ else (self._grupo().nombre if self._grupo() else "")
        return [(f"{self.a.seccion} · {titulo}", self.modelo.HEADERS, self.modelo.filas())] if titulo else []


def envolver(host, lista: QWidget, clase: str, titulo_lista: str):
    """Pone la pestaña existente y «🗂️ Grupos y bloqueados» como subpestañas. Devuelve (contenedor, panel)."""
    cont = QWidget()
    v = QVBoxLayout(cont)
    v.setContentsMargins(0, 0, 0, 0)
    pest = piezas.pestanas()
    pest.addTab(lista, titulo_lista)
    panel = PanelGrupos(host, clase)
    pest.addTab(panel, "🗂️ Grupos y bloqueados")
    v.addWidget(pest)
    cont.pestanas = pest
    return cont, panel
