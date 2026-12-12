r"""Rutas del escáner de red de MASys (copia propia del motor de MAScanRed; no se propagan cambios en ningún sentido).

  escaner_red.db              memoria de las redes (perfiles, dispositivos, escaneos, alertas…), junto a multisys.db
  escaner_red_ajustes.json    ajustes del escáner
  INFORMES\                   informes HTML (la carpeta de informes de MASys)

La vigilancia programada (tarea de Windows) es solo de la app MAScanRed: aquí no existe.
"""
import os
from typing import Optional

from msys.config import app_base_dir

_data_override: Optional[str] = None


def set_data_dir(path: Optional[str]):
    """Solo para las pruebas: base de datos y ajustes en una carpeta temporal."""
    global _data_override
    _data_override = path


def data_dir() -> str:
    return _ensure(_data_override or app_base_dir())


def config_path() -> str:
    return os.path.join(data_dir(), "escaner_red_ajustes.json")


def base_datos() -> str:
    return os.path.join(data_dir(), "escaner_red.db")


def informes_dir() -> str:
    if _data_override:
        return _ensure(os.path.join(_data_override, "INFORMES"))
    from msys.core.utils import get_informes_folder
    return get_informes_folder()


def oui_path() -> str:
    """Registro de fabricantes del IEEE que ya trae MASys (el mismo formato que el de MAScanRed, más completo)."""
    from msys import config as _cfg
    return _cfg.ruta_recurso("msys", "datos", "oui_ieee.tsv.gz")


def _ensure(p: str) -> str:
    os.makedirs(p, exist_ok=True)
    return p
