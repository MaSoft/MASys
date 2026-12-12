"""Unidades: una nube o un remoto como letra de unidad en el Explorador mientras MASys está abierto
(rclone mount + WinFsp, como RCLONE.ps1).

Lo que falló en MaSync 1.2.0 con «rclone mount» (memoria error_masync_servicio_y_nube_causas_1_3_0) y cómo se evita:
- Tubería de errores sin leer (rclone se bloqueaba al llenarse): aquí se lee SIEMPRE en un hilo propio.
- Montaje en el hilo de la ventana (se congelaba): aquí se monta desde una tarea en segundo plano.
- Escrituras perdidas al desmontar (subidas pendientes de la caché): el montaje lleva su control remoto (--rc en
  127.0.0.1 con usuario y clave al azar) y, antes de quitar la unidad, se pregunta «vfs/stats» y se espera a que no
  quede ninguna subida en curso ni en cola.
WinFsp es aparte (gratuito, winfsp.dev): si no está, se avisa y no se monta nada."""
import base64
import ctypes
import json
import logging
import os
import secrets
import socket
import string
import threading
import time
import urllib.request
from dataclasses import dataclass, field

from . import rclone_base as R
from . import rutas
from .sitios import Sitio

DESCARGA_WINFSP = "https://winfsp.dev/rel/"


def winfsp() -> bool:
    for base in (os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                 os.environ.get("ProgramFiles", r"C:\Program Files")):
        if os.path.isfile(os.path.join(base, "WinFsp", "bin", "winfsp-x64.dll")):
            return True
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\WinFsp") as k:
            return os.path.isfile(os.path.join(winreg.QueryValueEx(k, "InstallDir")[0], "bin", "winfsp-x64.dll"))
    except OSError:
        return False


def letras_libres() -> list:
    try:
        mascara = ctypes.windll.kernel32.GetLogicalDrives()
    except Exception:
        mascara = 0
    return [l for i, l in enumerate(string.ascii_uppercase) if i >= 3 and not mascara >> i & 1]


@dataclass
class Unidad:
    sitio: Sitio
    letra: str
    solo_lectura: bool = False
    proceso: object = None
    _rc: tuple = None
    salida: list = field(default_factory=list)

    @property
    def viva(self) -> bool:
        return self.proceso is not None and self.proceso.poll() is None

    def pendientes(self) -> int:
        """Subidas en curso + en cola de la caché (0 si no se puede preguntar)."""
        if not self._rc or not self.viva:
            return 0
        url, auth = self._rc
        req = urllib.request.Request(url + "vfs/stats", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": auth})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                d = json.loads(r.read().decode("utf-8"))
        except Exception:
            return 0
        cache = d.get("diskCache") or {}
        return int(cache.get("uploadsInProgress", 0)) + int(cache.get("uploadsQueued", 0))


class Unidades:
    def __init__(self):
        self.puestas: list = []
        self._cerrojo = threading.Lock()

    def poner(self, sitio: Sitio, letra: str, solo_lectura: bool = False) -> Unidad:
        if sitio.local:
            raise R.ErrorRclone("Solo se ponen como unidad las nubes y los remotos")
        if not winfsp():
            raise R.ErrorRclone("Falta WinFsp (gratuito, de winfsp.dev) para poner una nube como unidad")
        letra = letra.strip(":").upper()
        if letra not in letras_libres():
            raise R.ErrorRclone(f"La letra {letra}: ya está en uso")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            puerto = s.getsockname()[1]
        usuario, clave = secrets.token_urlsafe(12), secrets.token_urlsafe(18)
        args = ["mount", sitio.rclone(), f"{letra}:", "--vfs-cache-mode", "writes", "--network-mode",
                "--volname", (sitio.nombre() or sitio.conexion)[:30], "--cache-dir", os.path.join(rutas.datos(), "cache_rclone"),
                "--dir-cache-time", "1m", "--rc", "--rc-addr", f"127.0.0.1:{puerto}", "--rc-user", usuario,
                "--rc-pass", clave] + R.ARGS_RED
        if solo_lectura:
            args.append("--read-only")
        p = R.arrancar(args)
        u = Unidad(sitio, letra, solo_lectura, p,
                   (f"http://127.0.0.1:{puerto}/", "Basic " + base64.b64encode(f"{usuario}:{clave}".encode()).decode()))
        threading.Thread(target=lambda: [u.salida.append(x) for x in p.stdout], daemon=True).start()   # leer SIEMPRE
        fin = time.monotonic() + 30
        while time.monotonic() < fin:
            if p.poll() is not None:
                raise R.ErrorRclone(R.en_llano(sitio.conexion, "".join(u.salida[-20:]), "poner la unidad"))
            if os.path.exists(f"{letra}:\\"):
                with self._cerrojo:
                    self.puestas.append(u)
                R.registrar(logging.INFO, f"Unidad {letra}: = {sitio.rclone()}")
                return u
            time.sleep(0.2)
        R.parar(p)
        raise R.ErrorRclone("La unidad no apareció a tiempo", R.ultimo_error("".join(u.salida[-20:])))

    def quitar(self, u: Unidad, al_esperar=None, espera_max: float = 600):
        """Espera a que suba lo pendiente (al_esperar(n) informa) y luego quita la unidad."""
        fin = time.monotonic() + espera_max
        while u.viva and time.monotonic() < fin:
            n = u.pendientes()
            if n == 0:
                break
            if al_esperar:
                al_esperar(n)
            time.sleep(1)
        if u.proceso is not None:
            R.parar(u.proceso)
        with self._cerrojo:
            if u in self.puestas:
                self.puestas.remove(u)
        R.registrar(logging.INFO, f"Unidad {u.letra}: quitada")

    def activas(self) -> list:
        with self._cerrojo:
            self.puestas = [u for u in self.puestas if u.viva]
            return list(self.puestas)

    def quitar_todas(self, al_esperar=None):
        for u in list(self.puestas):
            self.quitar(u, al_esperar)
