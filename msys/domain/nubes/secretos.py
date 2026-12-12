"""Clave con la que rclone cifra DATA\\rclone.conf (en la APK la guarda AndroidKeyStore; aquí DPAPI de Windows).

Se crea al azar la primera vez y se guarda en DATA\\clave.bin protegida con DPAPI: solo este usuario de Windows en este
equipo puede leerla. Nunca va en claro a un archivo ni a la línea de órdenes: rclone la recibe por una variable de
entorno de su propio proceso."""
import ctypes
import ctypes.wintypes as wt
import os
import secrets

from . import rutas


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _entrada(datos: bytes):
    buf = ctypes.create_string_buffer(datos, len(datos))
    return _Blob(len(datos), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _salida(b: _Blob) -> bytes:
    try:
        return ctypes.string_at(b.pbData, b.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(b.pbData)


def proteger(datos: bytes) -> bytes:
    entrada, _buf = _entrada(datos)
    salida = _Blob()
    if not ctypes.windll.crypt32.CryptProtectData(ctypes.byref(entrada), "MASys", None, None, None, 0x01,
                                                  ctypes.byref(salida)):
        raise OSError("Windows no pudo proteger la clave de las conexiones")
    return _salida(salida)


def desproteger(datos: bytes) -> bytes:
    entrada, _buf = _entrada(datos)
    salida = _Blob()
    if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(entrada), None, None, None, None, 0x01,
                                                    ctypes.byref(salida)):
        raise OSError("Las conexiones son de otro usuario o de otro equipo: vuelve a darlas de alta")
    return _salida(salida)


_clave: str | None = None


def clave_conexiones() -> str:
    global _clave
    if _clave:
        return _clave
    ruta = os.path.join(rutas.datos(), "clave.bin")
    if os.path.exists(ruta):
        with open(ruta, "rb") as f:
            _clave = desproteger(f.read()).decode("ascii")
        return _clave
    nueva = secrets.token_urlsafe(32)
    tmp = ruta + ".tmp"
    with open(tmp, "wb") as f:
        f.write(proteger(nueva.encode("ascii")))
    os.replace(tmp, ruta)
    _clave = nueva
    return nueva


def olvidar():
    """Solo para las pruebas (cambian de carpeta DATA)."""
    global _clave
    _clave = None
