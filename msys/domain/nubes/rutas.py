r"""Rutas de Nubes y remotos en MASys (copia propia del motor de MArchivos escritorio; no se propagan cambios).

  NUBES\ajustes.json       ajustes, favoritos y unidades guardadas
  NUBES\rclone.conf        conexiones, CIFRADAS por rclone (clave en NUBES\clave.bin, protegida con DPAPI)
  NUBES\historial.json     transferencias terminadas
  NUBES\vista\             archivos bajados para la vista previa (se vacía al cerrar)
  NUBES\LOGS\rclone.log    lo que hace rclone (sin claves)
  msys\tools\rclone\rclone.exe   el rclone que usa MASys (no va a Git; se empaqueta al compilar)

Todo NUBES\ queda fuera de Git (son conexiones y datos reales de quien usa MASys).
"""
import os
from typing import Optional

from msys import config as _cfg

_datos_prueba: Optional[str] = None


def usar_datos_de_prueba(ruta: Optional[str]):
    """Solo para las pruebas: NUBES en una carpeta temporal (devolver con None al terminar)."""
    global _datos_prueba
    _datos_prueba = ruta


def rclone_exe() -> str:
    return _cfg.ruta_recurso("msys", "tools", "rclone", "rclone.exe")


def datos() -> str:
    return _crear(os.path.join(_datos_prueba, "NUBES") if _datos_prueba else os.path.join(_cfg.app_base_dir(), "NUBES"))


def logs() -> str:
    return _crear(os.path.join(datos(), "LOGS"))


def ajustes() -> str:
    return os.path.join(datos(), "ajustes.json")


def rclone_conf() -> str:
    return os.path.join(datos(), "rclone.conf")


def historial() -> str:
    return os.path.join(datos(), "historial.json")


def vista_previa() -> str:
    return _crear(os.path.join(datos(), "vista"))


def _crear(p: str) -> str:
    os.makedirs(p, exist_ok=True)
    return p
