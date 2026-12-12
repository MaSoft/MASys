r"""Rutas del espacio en disco de MASys (copia propia del motor de MASize; no se propagan cambios en ningún sentido).

  espacio_ajustes.json        ajustes (método de análisis, tamaño mínimo de los archivos grandes…), junto a multisys.db
  HISTORIAL_ESPACIO\          análisis guardados para comparar (uno por análisis, comprimidos)
"""
import os
from typing import Optional

from msys.config import app_base_dir

_data_override: Optional[str] = None


def set_data_dir(path: Optional[str]):
    """Solo para las pruebas: ajustes e historial en una carpeta temporal."""
    global _data_override
    _data_override = path


def data_dir() -> str:
    return _ensure(_data_override or app_base_dir())


def config_path() -> str:
    return os.path.join(data_dir(), "espacio_ajustes.json")


def history_dir() -> str:
    return _ensure(os.path.join(data_dir(), "HISTORIAL_ESPACIO"))


def _ensure(p: str) -> str:
    os.makedirs(p, exist_ok=True)
    return p
