"""Comparar dos carpetas de cualquier sitio con «rclone check --combined».

En rclone: «=» igual, «*» distinto, «+» está en A (origen) y falta en B, «-» está en B y falta en A, «!» no se pudo
leer. Nada se copia ni se borra solo: el usuario marca lo que quiere copiar o pulsa «Borrar de A/B» (1.1.0).

Avance (1.1.0): rclone da cada segundo «listed» (elementos leídos en los dos lados), «checks»/«totalChecks» (parejas ya
comparadas de las que hay en los dos lados: es lo que tarda, porque se calcula la huella) y «checking» (en curso)."""
import os
import tempfile
from dataclasses import dataclass

from . import rclone_base as R
from . import rutas
from .sitios import Sitio

SOLO_A, SOLO_B, DISTINTO, IGUAL, ERROR = "a", "b", "distinto", "igual", "error"
TEXTO = {SOLO_A: "Solo en A", SOLO_B: "Solo en B", DISTINTO: "Distinto", IGUAL: "Igual", ERROR: "No se pudo leer"}
_SIGNOS = {"=": IGUAL, "+": SOLO_A, "-": SOLO_B, "*": DISTINTO, "!": ERROR}
# Qué queda de una fila al borrar el archivo de un lado
TRAS_BORRAR = {"a": {IGUAL: SOLO_B, DISTINTO: SOLO_B, SOLO_A: None},
               "b": {IGUAL: SOLO_A, DISTINTO: SOLO_A, SOLO_B: None}}


@dataclass(slots=True)
class Fila:
    """slots (1.1.2): una comparación de 300 000 archivos son 300 000 filas en memoria."""
    ruta: str                 # relativa, con «/»
    estado: str


@dataclass
class Avance:
    leidos: int = 0           # elementos listados en A y B
    comprobados: int = 0
    total: int = 0            # parejas por comprobar conocidas hasta ahora (crece mientras se lista)
    en_curso: str = ""


def _avance(stats: dict, cuenta: str = "checks", total: str = "totalChecks") -> Avance:
    curso = stats.get("checking") or stats.get("transferring") or []
    nombre = curso[0] if curso and isinstance(curso[0], str) else (curso[0].get("name", "") if curso else "")
    return Avance(int(stats.get("listed", 0) or 0), int(stats.get(cuenta, 0) or 0), int(stats.get(total, 0) or 0), nombre)


def comparar(a: Sitio, b: Sitio, solo_tamano: bool = False, cancelar=None, al_avance=None) -> tuple:
    """(filas, aviso). aviso = texto si no hay huella en común y se comparó por tamaño.
    cancelar() → True para parar (lanza R.Cancelado). al_avance(Avance) desde el hilo de rclone."""
    fd, salida = tempfile.mkstemp(prefix="masys_nubes_comparar_", suffix=".txt", dir=rutas.datos())
    os.close(fd)
    try:
        args = ["check", a.rclone(), b.rclone(), "--combined", salida] + R.ARGS_RED
        if solo_tamano:
            args.append("--size-only")
        op = R.Operacion(args, al_stats=(lambda s: al_avance(_avance(s))) if al_avance else None)
        codigo = _ejecutar(op, cancelar)
        filas = []
        with open(salida, encoding="utf-8", errors="replace") as f:
            for linea in f:
                linea = linea.rstrip("\n")
                if len(linea) > 2 and linea[1] == " " and linea[0] in _SIGNOS:
                    filas.append(Fila(linea[2:], _SIGNOS[linea[0]]))
        tecnico = " | ".join([op.error_general] + list(op.errores.values())[:5] + op.resto[-5:])
        if codigo != 0 and not filas:
            quien = a.conexion_texto() if "directory not found" in tecnico.lower() else b.conexion_texto()
            raise R.ErrorRclone(R.en_llano(quien, tecnico, "comparar"))
        aviso = ""
        bajo = " ".join(op.avisos + op.resto).lower()
        if not solo_tamano and ("no common hash" in bajo or "not using a hash" in bajo):
            aviso = "Sin huella común entre los dos sitios: se ha comparado por tamaño"
        return filas, aviso
    finally:
        try:
            os.remove(salida)
        except OSError:
            pass


def _ejecutar(op: R.Operacion, cancelar) -> int:
    """Ejecuta la operación vigilando cancelar() desde otro hilo (Operacion.ejecutar bloquea hasta que rclone acaba)."""
    import threading
    hecho = threading.Event()

    def vigilar():
        while not hecho.wait(0.2):
            if cancelar is not None and cancelar():
                op.cancelar()
                return
    threading.Thread(target=vigilar, daemon=True, name="vigilar-cancelar").start()
    try:
        codigo = op.ejecutar()
    finally:
        hecho.set()
    if op.cancelado:
        raise R.Cancelado()
    return codigo


def borrar(base: Sitio, rutas_rel: list, cancelar=None, al_avance=None) -> tuple:
    """Borra DEFINITIVAMENTE de la carpeta `base` los archivos `rutas_rel` (relativas, con «/»), en UNA llamada a rclone
    («delete --files-from-raw»; vale igual para este equipo, un remoto o una nube). Las carpetas no se tocan.
    Devuelve (borradas: set, fallos: {ruta: texto}, parado: bool). Lo que ya no existía no cuenta como fallo ni como
    borrado. Si se para a medias, lo ya borrado viene en `borradas` (rclone lo dice archivo a archivo)."""
    if not rutas_rel:
        return set(), {}, False
    total = len(rutas_rel)
    fd, lista = tempfile.mkstemp(prefix="masys_nubes_borrar_", suffix=".txt", dir=rutas.datos())
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        for r in rutas_rel:
            f.write(r.replace("\\", "/") + "\n")
    try:
        args = ["delete", base.rclone(), "--files-from-raw", lista] + ([] if base.local else R.ARGS_RED)
        op = R.Operacion(args, al_stats=(lambda s: al_avance(Avance(0, int(s.get("deletes", 0) or 0), total)))
                         if al_avance else None)
        parado = False
        codigo = 0
        try:
            codigo = _ejecutar(op, cancelar)
        except R.Cancelado:
            parado = True
        pedidas = set(rutas_rel)
        borradas = {r for r in op.borrados if r in pedidas}
        fallos = {r: R.en_llano(base.conexion_texto(), m, "borrar") for r, m in op.errores.items() if r in pedidas}
        if codigo != 0 and not parado and not borradas and not fallos:
            raise R.ErrorRclone(R.en_llano(base.conexion_texto(), op.error_general or " | ".join(op.resto[-5:]), "borrar"))
        return borradas, fallos, parado
    finally:
        try:
            os.remove(lista)
        except OSError:
            pass


def tras_borrar(filas: list, lado: str, borradas: set) -> list:
    """Filas nuevas tras borrar `borradas` del lado «a» o «b»: lo igual o distinto pasa a estar solo en el otro lado y lo
    que solo estaba en ese lado desaparece."""
    cambio = TRAS_BORRAR[lado]
    out = []
    for f in filas:
        if f.ruta in borradas and f.estado in cambio:
            nuevo = cambio[f.estado]
            if nuevo is not None:
                out.append(Fila(f.ruta, nuevo))
        else:
            out.append(f)
    return out


def sugerir_subcarpeta(filas: list, muestra: int = 50000):
    """Ningún archivo coincide en la ruta pero sí quitando 1-3 carpetas del principio en un lado: la copia está dentro de
    una subcarpeta (por ejemplo: A = raíz de «Copia 1», copia en «Copia 2 › Disco antiguo/…»).
    Devuelve (lado, prefijo, coincidencias) — lado «a» o «b» = dónde sobra el prefijo — o None."""
    if any(f.estado in (IGUAL, DISTINTO) for f in filas):
        return None
    solo_a = [f.ruta for f in filas if f.estado == SOLO_A]
    solo_b = [f.ruta for f in filas if f.estado == SOLO_B]
    if not solo_a or not solo_b:
        return None
    cuenta = {}
    for lado, propias, otras in (("b", solo_b, set(solo_a)), ("a", solo_a, set(solo_b))):
        for ruta in propias[:muestra]:
            partes = ruta.split("/")
            for k in range(1, min(4, len(partes))):
                if "/".join(partes[k:]) in otras:
                    clave = (lado, "/".join(partes[:k]))
                    cuenta[clave] = cuenta.get(clave, 0) + 1
    if not cuenta:
        return None
    (lado, prefijo), n = max(cuenta.items(), key=lambda kv: kv[1])
    menor = min(len(solo_a), len(solo_b), muestra)
    if n < min(3, menor):                     # una o dos coincidencias sueltas no prueban nada
        return None
    return lado, prefijo, n


def sitio_de(base: Sitio, relativa: str) -> Sitio:
    s = base
    for parte in [p for p in relativa.split("/") if p]:
        s = s.hijo(parte)
    return s
