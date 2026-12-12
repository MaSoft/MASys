"""Actividad en vivo del servidor: sesiones abiertas (quién, desde qué equipo e IP, desde cuándo, cuánto lleva sin
hacer nada), recursos a los que está conectado cada uno y archivos abiertos. También cerrar una sesión o un archivo
(el «este Excel lo tiene otro usuario»).

Se lee con PowerShell (Get-SmbSession / Get-SmbOpenFile, que dan la IP de cada archivo abierto) y, si no está
disponible, con la API de red de Windows (NetSessionEnum / NetFileEnum). Las conexiones a cada recurso, aunque no
tengan archivos abiertos, salen de NetConnectionEnum."""
import ctypes
import logging
import time
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import pywintypes
import win32net

from . import ps, red

log = logging.getLogger("msys.servidor_archivos")


@dataclass
class Sesion:
    id: str                  # SessionId de SMB (o «usuario@cliente» si se leyó con la API de red)
    usuario: str
    cliente: str             # IP o nombre tal como lo da Windows
    segundos: int            # conectado desde hace
    inactivo: int            # sin actividad desde hace
    abiertos: int
    dialecto: str = ""
    invitado: bool = False
    recursos: List[str] = field(default_factory=list)
    via: str = "ps"          # ps | api

    @property
    def inicio(self) -> float:
        return time.time() - self.segundos


@dataclass
class Abierto:
    id: str
    sesion: str
    usuario: str
    cliente: str
    ruta: str
    recurso: str = ""
    relativa: str = ""
    permisos: str = ""
    bloqueos: int = 0
    via: str = "ps"


@dataclass
class Foto:
    """Lo que hay en un momento."""
    hora: float
    sesiones: List[Sesion]
    abiertos: List[Abierto]
    aviso: str = ""


# ── Lectura ────────────────────────────────────────────────────────────────

_PS_FOTO = r"""
$s = @(Get-SmbSession | ForEach-Object { [pscustomobject]@{I=[string]$_.SessionId; U=[string]$_.ClientUserName;
  C=[string]$_.ClientComputerName; T=[int64]$_.SecondsExists; D=[int64]$_.SecondsIdle; N=[int64]$_.NumOpens;
  L=[string]$_.Dialect; G=[bool]$_.IsGuest} })
$f = @(Get-SmbOpenFile | ForEach-Object { [pscustomobject]@{I=[string]$_.FileId; S=[string]$_.SessionId;
  U=[string]$_.ClientUserName; C=[string]$_.ClientComputerName; P=[string]$_.Path; R=[string]$_.ShareRelativePath;
  H=[string]$_.ShareName; A=[string]$_.Permissions; B=[int]$_.Locks} })
[pscustomobject]@{S=$s; F=$f} | ConvertTo-Json -Depth 4 -Compress
"""


def _permisos_texto(mask) -> str:
    try:
        m = int(mask)
    except (TypeError, ValueError):
        return str(mask or "")
    partes = []
    if m & 0x1:
        partes.append("Lectura")
    if m & 0x2 or m & 0x4:
        partes.append("Escritura")
    if m & 0x10000:
        partes.append("Borrar")
    return ", ".join(partes) or f"0x{m:x}"


def foto() -> Foto:
    """Sesiones y archivos abiertos ahora mismo."""
    aviso = ""
    try:
        d = ps.run_json(_PS_FOTO, timeout=40) or {}
        sesiones = [Sesion(str(x.get("I", "")), x.get("U") or "", x.get("C") or "", int(x.get("T") or 0),
                           int(x.get("D") or 0), int(x.get("N") or 0), x.get("L") or "", bool(x.get("G")))
                    for x in ps.as_list(d.get("S")) if isinstance(x, dict)]
        abiertos = [Abierto(str(x.get("I", "")), str(x.get("S", "")), x.get("U") or "", x.get("C") or "",
                            x.get("P") or "", x.get("H") or "", x.get("R") or "", _permisos_texto(x.get("A")),
                            int(x.get("B") or 0)) for x in ps.as_list(d.get("F")) if isinstance(x, dict)]
    except ps.PsError as e:
        log.info("Get-SmbSession no disponible (%s): API de red", e)
        sesiones, abiertos, aviso = _foto_api()
    try:
        conexiones = conexiones_por_recurso()
    except OSError as e:
        conexiones, aviso = {}, aviso or f"No se pudieron leer las conexiones a cada recurso: {e}"
    rutas = rutas_recursos()
    for a in abiertos:
        if not a.recurso:
            a.recurso = recurso_de(a.ruta, rutas)
    for s in sesiones:
        u = _sin_dominio(s.usuario).lower()
        c = red.limpiar(s.cliente).lower()
        s.recursos = sorted({rec for rec, lista in conexiones.items()
                             for (uu, cc) in lista if _sin_dominio(uu).lower() == u and red.limpiar(cc).lower() == c},
                            key=str.lower)
    sesiones.sort(key=lambda s: (s.usuario.lower(), s.cliente.lower()))
    abiertos.sort(key=lambda a: (a.ruta.lower()))
    return Foto(time.time(), sesiones, abiertos, aviso)


def _sin_dominio(u: str) -> str:
    return (u or "").split("\\")[-1]


def rutas_recursos() -> List[Tuple[str, str]]:
    """[(nombre, carpeta)] de los recursos de carpeta, de la carpeta más larga a la más corta."""
    salida, reanudar = [], 0
    try:
        while True:
            filas, _t, reanudar = win32net.NetShareEnum(None, 2, reanudar)
            salida += [(f["netname"], (f.get("path") or "").rstrip("\\")) for f in filas
                       if (int(f.get("type") or 0) & 0xFF) == 0 and f.get("path")]
            if not reanudar:
                break
    except pywintypes.error:
        return []
    return sorted(salida, key=lambda x: -len(x[1]))


def recurso_de(ruta: str, rutas: List[Tuple[str, str]]) -> str:
    """Recurso compartido cuya carpeta contiene la ruta (el más concreto; los administrativos C$… al final)."""
    r = (ruta or "").lower()
    candidatos = [n for n, p in rutas if r == p.lower() or r.startswith(p.lower() + "\\") or (p.endswith(":") and r.startswith(p.lower()))]
    normales = [n for n in candidatos if not n.endswith("$")]
    return (normales or candidatos or [""])[0]


def _foto_api() -> Tuple[List[Sesion], List[Abierto], str]:
    sesiones, abiertos, aviso = [], [], ""
    try:
        for x in win32net.NetSessionEnum(502, None, None, None):
            cliente = red.limpiar(x.get("cname") or "")
            u = x.get("username") or ""
            sesiones.append(Sesion(f"{u}@{cliente}", u, cliente, int(x.get("time") or 0), int(x.get("idle_time") or 0),
                                   int(x.get("num_opens") or 0), x.get("cltype_name") or "",
                                   bool((x.get("user_flags") or 0) & 1), via="api"))
    except pywintypes.error as e:
        aviso = f"No se pudieron leer las sesiones: {e.strerror}"
    try:
        por_usuario: Dict[str, List[str]] = {}
        for s in sesiones:
            por_usuario.setdefault(s.usuario.lower(), []).append(s.cliente)
        for x in win32net.NetFileEnum(3, None, None, None):
            u = x.get("user_name") or ""
            clientes = por_usuario.get(u.lower(), [])
            cliente = clientes[0] if len(clientes) == 1 else ("varios" if clientes else "")
            abiertos.append(Abierto(str(x.get("id", "")), f"{u}@{cliente}", u, cliente, x.get("path_name") or "",
                                    permisos=_permisos_texto(x.get("permissions")), bloqueos=int(x.get("num_locks") or 0),
                                    via="api"))
    except pywintypes.error as e:
        aviso = aviso or f"No se pudieron leer los archivos abiertos: {e.strerror}"
    return sesiones, abiertos, aviso


# ── Conexiones por recurso (NetConnectionEnum, no está en pywin32) ─────────

class _CONNECTION_INFO_1(ctypes.Structure):
    _fields_ = [("id", wintypes.DWORD), ("type", wintypes.DWORD), ("num_opens", wintypes.DWORD),
                ("num_users", wintypes.DWORD), ("time", wintypes.DWORD), ("username", wintypes.LPWSTR),
                ("netname", wintypes.LPWSTR)]


_netapi = None


def _api():
    global _netapi
    if _netapi is None:
        n = ctypes.WinDLL("netapi32")
        n.NetConnectionEnum.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                        ctypes.POINTER(ctypes.c_void_p), wintypes.DWORD,
                                        ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
                                        ctypes.POINTER(wintypes.DWORD)]
        n.NetConnectionEnum.restype = wintypes.DWORD
        n.NetApiBufferFree.argtypes = [ctypes.c_void_p]
        n.NetApiBufferFree.restype = wintypes.DWORD
        _netapi = n
    return _netapi


def conexiones(recurso: str) -> List[Tuple[str, str, int, int]]:
    """[(usuario, equipo cliente, segundos conectado, abiertos)] conectados a ese recurso."""
    api = _api()
    salida = []
    reanudar = wintypes.DWORD(0)
    while True:
        buf = ctypes.c_void_p()
        leidos, total = wintypes.DWORD(0), wintypes.DWORD(0)
        r = api.NetConnectionEnum(None, recurso, 1, ctypes.byref(buf), 0xFFFFFFFF, ctypes.byref(leidos),
                                  ctypes.byref(total), ctypes.byref(reanudar))
        try:
            if r not in (0, 234):        # 234 = ERROR_MORE_DATA
                raise OSError(f"NetConnectionEnum {recurso}: error {r}")
            if buf.value:
                arr = ctypes.cast(buf, ctypes.POINTER(_CONNECTION_INFO_1 * leidos.value)).contents
                for c in arr:
                    salida.append((c.username or "", c.netname or "", int(c.time), int(c.num_opens)))
        finally:
            if buf.value:
                api.NetApiBufferFree(buf)
        if r != 234:
            break
    return salida


def conexiones_por_recurso() -> Dict[str, List[Tuple[str, str]]]:
    """{recurso: [(usuario, cliente)]} de los recursos de carpeta (sin los administrativos ni IPC$)."""
    salida: Dict[str, List[Tuple[str, str]]] = {}
    reanudar = 0
    nombres = []
    while True:
        filas, _t, reanudar = win32net.NetShareEnum(None, 1, reanudar)
        nombres += [f["netname"] for f in filas if (int(f.get("type") or 0) & 0xFF) == 0]
        if not reanudar:
            break
    for n in nombres:
        try:
            lista = conexiones(n)
        except OSError:
            continue
        if lista:
            salida[n] = [(u, c) for u, c, _t, _o in lista]
    return salida


# ── Cerrar ─────────────────────────────────────────────────────────────────

def cerrar_archivo(a: Abierto) -> None:
    """Cierra un archivo abierto por la red (el usuario pierde lo que no haya guardado)."""
    if a.via == "ps":
        try:
            ps.run(f"Close-SmbOpenFile -FileId {int(a.id)} -Force", timeout=30)
            return
        except (ps.PsError, ValueError) as e:
            raise ValueError(f"No se pudo cerrar {a.ruta}: {e}")
    try:
        win32net.NetFileClose(None, int(a.id))
    except pywintypes.error as e:
        if e.winerror != 2314:      # ya estaba cerrado
            raise ValueError(f"No se pudo cerrar {a.ruta}: {e.strerror}")


def cerrar_sesion(s: Sesion) -> None:
    """Cierra la sesión (y todos sus archivos). El equipo cliente vuelve a conectar solo si se usa otra vez."""
    if s.via == "ps":
        try:
            ps.run(f"Close-SmbSession -SessionId {int(s.id)} -Force", timeout=30)
            return
        except (ps.PsError, ValueError) as e:
            raise ValueError(f"No se pudo cerrar la sesión de {s.usuario}: {e}")
    try:
        win32net.NetSessionDel(None, "\\\\" + red.limpiar(s.cliente), s.usuario or None)
    except pywintypes.error as e:
        if e.winerror != 2312:      # ya no existe
            raise ValueError(f"No se pudo cerrar la sesión de {s.usuario}: {e.strerror}")


def archivos_de(foto_: Foto, sesion: Sesion) -> List[Abierto]:
    if sesion.via == "ps":
        return [a for a in foto_.abiertos if a.sesion == sesion.id]
    return [a for a in foto_.abiertos if a.usuario.lower() == sesion.usuario.lower()]


def buscar_abiertos(foto_: Foto, texto: str) -> List[Abierto]:
    t = (texto or "").lower().strip()
    if not t:
        return list(foto_.abiertos)
    return [a for a in foto_.abiertos if t in a.ruta.lower() or t in a.usuario.lower() or t in a.cliente.lower()]


def resumen(foto_: Foto, propias: str = "") -> Dict[str, int]:
    usuarios = {(s.usuario or "").lower() for s in foto_.sesiones}
    fuera = sum(1 for s in foto_.sesiones if red.origen(s.cliente, propias) == red.FUERA)
    return {"sesiones": len(foto_.sesiones), "usuarios": len(usuarios), "abiertos": len(foto_.abiertos), "fuera": fuera}


def uno(lista, clave) -> Optional[object]:
    return next((x for x in lista if clave(x)), None)
