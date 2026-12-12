"""Cola de transferencias. Todo manual: solo lo que el usuario manda.

Método de MaSync 1.3.0 (core/rclone_ops.py):
- Archivos sueltos de una misma carpeta: UNA llamada a rclone por lote («copy carpeta destino --files-from-raw lista
  --no-traverse»), no uno a uno. Carpetas: «copy carpeta destino/carpeta».
- Avance leído en vivo (--use-json-log --stats 1s).
- Al terminar se COMPRUEBA EL DESTINO de verdad («check --one-way --combined»: contenido si los dos sitios tienen una
  huella en común; si no, tamaño). Los mensajes de rclone solo explican el porqué.
- Mover = copiar + comprobar + quitar SOLO lo comprobado (decisión del usuario, 15/11/2026). Una carpeta solo se quita
  si TODO su contenido llegó igual; si no, el original se queda entero y se dice qué faltó.
- Pausar y Cancelar paran rclone; Reanudar y Reintentar vuelven a lanzar lo que faltaba (lo que ya está igual se salta).
- Ya existe en el destino: «reemplazar» si es distinto (lo de rclone) o «saltar» (--ignore-existing).
Dentro de una misma conexión rclone copia en el servidor sin pasar los datos por el equipo.
"""
import logging
import os
import tempfile
import threading
import time
from dataclasses import dataclass, field

from . import rclone_base as R
from . import rutas
from .sitios import Sitio

log = logging.getLogger("msys.nubes")

ESPERA, MARCHA, PAUSA, HECHA, ERRORES, CANCELADA = "espera", "marcha", "pausa", "hecha", "errores", "cancelada"
TEXTO = {ESPERA: "En espera", MARCHA: "En marcha", PAUSA: "En pausa", HECHA: "Hecha", ERRORES: "Con errores",
         CANCELADA: "Cancelada"}


@dataclass
class Origen:
    sitio: Sitio
    carpeta: bool
    tamano: int = -1
    hecho: bool = False


@dataclass
class Tarea:
    id: int
    operacion: str                       # copiar | mover
    origenes: list
    destino: Sitio
    saltar: bool = False
    estado: str = ESPERA
    copiado: int = 0
    total: int = 0
    velocidad: float = 0
    queda: float | None = None
    en_curso: str = ""
    nota: str = ""
    errores: list = field(default_factory=list)
    avisos: list = field(default_factory=list)
    inicio: float = 0
    fin: float = 0
    _op: object = None
    _base: int = 0
    _en_historial: bool = False          # ya apuntada en el historial en su estado actual (no repetirla al descartar)

    @property
    def titulo(self) -> str:
        n = len(self.origenes)
        que = self.origenes[0].sitio.nombre() if n == 1 else f"{n} elementos"
        return f"{'Mover' if self.operacion == 'mover' else 'Copiar'} {que}"

    @property
    def desde(self) -> str:
        if not self.origenes:
            return ""
        p = self.origenes[0].sitio.padre()
        return (p or self.origenes[0].sitio).texto()

    @property
    def hacia(self) -> str:
        return self.destino.texto()


def _lista(nombres) -> str:
    fd, ruta = tempfile.mkstemp(prefix="masys_nubes_lista_", suffix=".txt", dir=rutas.datos())
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        for n in nombres:
            f.write(n.replace("\\", "/") + "\n")
    return ruta


def _quitar(ruta: str):
    try:
        os.remove(ruta)
    except OSError:
        pass


def comprobar(origen: Sitio, destino: Sitio, nombres: list | None = None, cancelar=None) -> dict:
    """{ruta: estado} con «check --one-way --combined»: '=' igual, '+' falta en el destino, '*' distinto, '!' error."""
    fd, salida = tempfile.mkstemp(prefix="masys_nubes_check_", suffix=".txt", dir=rutas.datos())
    os.close(fd)
    lista = _lista(nombres) if nombres is not None else None
    try:
        args = ["check", origen.rclone(), destino.rclone(), "--one-way", "--combined", salida] + R.ARGS_RED
        if lista:
            args += ["--files-from-raw", lista]
        R.ejecutar(args, 24 * 3600, cancelar=cancelar)
        out = {}
        with open(salida, encoding="utf-8", errors="replace") as f:
            for linea in f:
                linea = linea.rstrip("\n")
                if len(linea) > 2 and linea[1] == " ":
                    out[linea[2:]] = linea[0]
        return out
    finally:
        _quitar(salida)
        if lista:
            _quitar(lista)


class Cola:
    """Cola en su propio hilo. al_cambiar(tarea) se llama desde ese hilo: la interfaz lo pasa al suyo."""

    def __init__(self, al_cambiar=None, a_la_vez: int = 2):
        self.al_cambiar = al_cambiar or (lambda t: None)
        self.a_la_vez = max(1, a_la_vez)
        self.tareas: list = []
        self._siguiente = 1
        self._cerrojo = threading.Lock()
        self._despertar = threading.Event()
        self._fin = False
        self._en_marcha = {}
        threading.Thread(target=self._bucle, daemon=True, name="cola").start()

    # ------------------------------------------------------------------------------ órdenes
    def anadir(self, operacion: str, origenes: list, destino: Sitio, saltar: bool = False) -> Tarea:
        with self._cerrojo:
            t = Tarea(self._siguiente, operacion, origenes, destino, saltar)
            self._siguiente += 1
            self.tareas.append(t)
        self._aviso(t)
        self._despertar.set()
        return t

    def pausar(self, t: Tarea):
        if t.estado in (ESPERA, MARCHA):
            marcha = t.estado == MARCHA
            t.estado = PAUSA
            if marcha and t._op is not None:
                t._op.cancelar()
            self._aviso(t)

    def reanudar(self, t: Tarea):
        if t.estado in (PAUSA, ERRORES, CANCELADA):
            t.errores, t.avisos, t.nota = [], [], ""
            t.estado = ESPERA
            t.fin = 0
            t._en_historial = False
            self._aviso(t)
            self._despertar.set()

    def cancelar(self, t: Tarea):
        if t.estado in (ESPERA, MARCHA, PAUSA):
            marcha = t.estado == MARCHA
            t.estado = CANCELADA
            t.fin = time.time()
            if marcha and t._op is not None:
                t._op.cancelar()
            self._aviso(t)

    def descartar(self, t: Tarea) -> bool:
        """Cancelada o con errores: sale de la cola y queda en el historial (1.1.0). En marcha, en espera o en pausa no."""
        if t.estado not in (CANCELADA, ERRORES):
            return False
        with self._cerrojo:
            if t not in self.tareas or t.id in self._en_marcha:
                return False
            self.tareas.remove(t)
        self._al_historial(t)
        return True

    def quitar_terminadas(self):
        """Hechas y canceladas fuera de la cola; las canceladas quedan también en el historial (1.1.0)."""
        with self._cerrojo:
            fuera = [t for t in self.tareas if t.estado in (HECHA, CANCELADA) and t.id not in self._en_marcha]
            self.tareas = [t for t in self.tareas if t not in fuera]
        for t in fuera:
            self._al_historial(t)

    @staticmethod
    def _al_historial(t: Tarea):
        if t._en_historial:
            return
        from . import historial
        historial.anadir(t)
        t._en_historial = True

    def activas(self) -> list:
        return [t for t in self.tareas if t.estado in (ESPERA, MARCHA, PAUSA)]

    def cerrar(self):
        self._fin = True
        for t in list(self._en_marcha.values()):
            if t._op is not None:
                t._op.cancelar()
        self._despertar.set()

    # ------------------------------------------------------------------------------ hilo
    def _aviso(self, t: Tarea):
        try:
            self.al_cambiar(t)
        except Exception:
            log.exception("Aviso de transferencia")

    def _bucle(self):
        while not self._fin:
            self._despertar.wait(0.5)
            self._despertar.clear()
            with self._cerrojo:
                libres = self.a_la_vez - len(self._en_marcha)
                listas = [t for t in self.tareas if t.estado == ESPERA and t.id not in self._en_marcha][:max(0, libres)]
                for t in listas:
                    t.estado = MARCHA
                    self._en_marcha[t.id] = t
            for t in listas:
                threading.Thread(target=self._hacer, args=(t,), daemon=True, name=f"tarea-{t.id}").start()

    def _sigue(self, t: Tarea) -> bool:
        return t.estado == MARCHA and not self._fin

    def _hacer(self, t: Tarea):
        try:
            if not t.inicio:
                t.inicio = time.time()
            self._aviso(t)
            if not t.total:
                self._medir(t)
            t._base = sum(max(0, o.tamano) for o in t.origenes if o.hecho)
            sueltos = [o for o in t.origenes if not o.carpeta and not o.hecho]
            por_carpeta = {}
            for o in sueltos:
                por_carpeta.setdefault((o.sitio.padre() or o.sitio).clave(), []).append(o)
            for clave, grupo in por_carpeta.items():
                if self._sigue(t):
                    self._lote(t, Sitio.de_clave(clave), grupo)
            for o in [o for o in t.origenes if o.carpeta and not o.hecho]:
                if self._sigue(t):
                    self._carpeta(t, o)
            if t.estado == MARCHA:
                t.estado = ERRORES if t.errores else HECHA
                t.fin = time.time()
                t.en_curso, t.nota, t.velocidad, t.queda = "", "", 0, None
                if t.estado == HECHA:
                    t.copiado = max(t.copiado, t.total)
                self._al_historial(t)
        except R.ErrorRclone as e:
            t.errores.append(e.texto)
            t.estado, t.fin = ERRORES, time.time()
            self._al_historial(t)
        except Exception as e:
            log.exception("Transferencia %s", t.id)
            t.errores.append(f"Algo ha fallado: {e}")
            t.estado, t.fin = ERRORES, time.time()
            self._al_historial(t)
        finally:
            with self._cerrojo:
                self._en_marcha.pop(t.id, None)
            t._op = None
            self._aviso(t)
            self._despertar.set()

    def _medir(self, t: Tarea):
        from .sitios import medir
        t.nota = "Midiendo…"
        self._aviso(t)
        for o in t.origenes:
            if o.carpeta and o.tamano < 0:
                try:
                    o.tamano = medir(o.sitio, cancelar=lambda: not self._sigue(t))[0]
                except (R.ErrorRclone, R.Cancelado):
                    o.tamano = 0
        t.total = sum(max(0, o.tamano) for o in t.origenes)
        t.nota = ""

    def _ejecutar(self, t: Tarea, args: list) -> R.Operacion:
        base = t._base

        def avance(copiado, _total, velocidad, en_curso):
            t.copiado = base + copiado
            t.velocidad = velocidad
            t.queda = (t.total - t.copiado) / velocidad if t.total and velocidad > 0 else None
            if en_curso:
                t.en_curso = en_curso
            self._aviso(t)
        op = R.Operacion(args, avance)
        t._op = op
        op.ejecutar()
        t._op = None
        return op

    def _extra(self, t: Tarea) -> list:
        return (["--ignore-existing"] if t.saltar else []) + R.ARGS_RED

    def _lote(self, t: Tarea, carpeta: Sitio, grupo: list):
        """Archivos sueltos de una misma carpeta en UNA llamada; se comprueba cada uno en el destino."""
        nombres = [o.sitio.nombre() for o in grupo]
        mismo = not carpeta.local and carpeta.conexion == t.destino.conexion
        t.nota = "Copia en el servidor" if mismo else ""
        t.en_curso = nombres[0] if len(nombres) == 1 else f"{len(nombres)} archivos"
        lista = _lista(nombres)
        try:
            op = self._ejecutar(t, ["copy", carpeta.rclone(), t.destino.rclone(), "--files-from-raw", lista,
                                    "--no-traverse"] + self._extra(t))
        finally:
            _quitar(lista)
        if op.cancelado or not self._sigue(t):
            return
        t.nota = "Comprobando lo copiado…"
        self._aviso(t)
        estado = comprobar(carpeta, t.destino, nombres, cancelar=lambda: not self._sigue(t))
        bien = []
        for o, n in zip(grupo, nombres):
            e = estado.get(n)
            if e == "=":
                bien.append(o)
            elif e == "*" and t.saltar:
                t.avisos.append(f"{n}: ya existía distinto en el destino; no se tocó")
            else:
                tecnico = op.errores.get(n) or op.error_general
                if tecnico:
                    motivo = R.en_llano(t.destino.conexion_texto(), tecnico, "copiar")
                else:
                    motivo = {"+": "no llegó al destino", "*": "llegó distinto", "!": "no se pudo leer"}.get(e, "no se pudo copiar")
                t.errores.append(f"{n}: {motivo}")
        if t.operacion == "mover" and bien:
            t.nota = "Quitando el original…"
            self._aviso(t)
            self._quitar_originales(t, carpeta, [o.sitio.nombre() for o in bien])
        for o in bien:
            o.hecho = True
            t._base += max(0, o.tamano)
        t.copiado = t._base
        t.nota = ""

    def _quitar_originales(self, t: Tarea, carpeta: Sitio, nombres: list):
        if carpeta.local:
            for n in nombres:
                try:
                    os.remove(os.path.join(carpeta.ruta, n))
                except OSError as e:
                    t.errores.append(f"{n}: copiado y comprobado, pero no se pudo quitar el original ({e.strerror or e})")
            return
        lista = _lista(nombres)
        try:
            r = R.ejecutar(["delete", carpeta.rclone(), "--files-from-raw", lista] + R.ARGS_RED, 3600)
            if r.returncode != 0:
                t.errores.append("Copiado y comprobado, pero no se pudo quitar el original: " +
                                 R.en_llano(carpeta.conexion, r.stderr, "quitarlo"))
        finally:
            _quitar(lista)

    def _carpeta(self, t: Tarea, o: Origen):
        destino = t.destino.hijo(o.sitio.nombre())
        mismo = not o.sitio.local and o.sitio.conexion == t.destino.conexion
        t.nota = "Copia en el servidor" if mismo else ""
        t.en_curso = o.sitio.nombre()
        op = self._ejecutar(t, ["copy", o.sitio.rclone(), destino.rclone(), "--create-empty-src-dirs"] + self._extra(t))
        if op.cancelado or not self._sigue(t):
            return
        t.nota = "Comprobando lo copiado…"
        self._aviso(t)
        estado = comprobar(o.sitio, destino, cancelar=lambda: not self._sigue(t))
        faltan = [p for p, e in estado.items() if e in ("+", "!")]
        distintos = [p for p, e in estado.items() if e == "*"]
        if faltan or (distintos and not t.saltar):
            for p in (faltan + distintos)[:20]:
                t.errores.append(f"{o.sitio.nombre()}/{p}: {'llegó distinto' if p in distintos else 'no llegó al destino'}")
            if len(faltan) + len(distintos) > 20:
                t.errores.append(f"… y {len(faltan) + len(distintos) - 20} más")
            if t.operacion == "mover":
                t.errores.append(f"«{o.sitio.nombre()}»: el original se queda entero porque no todo llegó igual")
            return
        if distintos:
            t.avisos.append(f"«{o.sitio.nombre()}»: {len(distintos)} ya existían distintos en el destino; no se tocaron")
            if t.operacion == "mover":
                t.errores.append(f"«{o.sitio.nombre()}»: el original se queda entero (hay archivos que no se copiaron)")
                return
        if t.operacion == "mover":
            t.nota = "Quitando el original…"
            self._aviso(t)
            if o.sitio.local:
                import shutil
                try:
                    shutil.rmtree(o.sitio.ruta)
                except OSError as e:
                    t.errores.append(f"«{o.sitio.nombre()}»: copiada y comprobada, pero no se pudo quitar el original ({e})")
            else:
                r = R.ejecutar(["purge", o.sitio.rclone()] + R.ARGS_RED, 3600)
                if r.returncode != 0:
                    t.errores.append(f"«{o.sitio.nombre()}»: copiada y comprobada, pero no se pudo quitar el original: " +
                                     R.en_llano(o.sitio.conexion, r.stderr, "quitarlo"))
        o.hecho = True
        t._base += max(0, o.tamano)
        t.copiado = t._base
        t.nota = ""
