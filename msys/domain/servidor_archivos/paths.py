r"""Rutas de la operativa de MAPermisos dentro de MASys (copia propia de su motor; no se propagan cambios).

  permisos_eventos.db          eventos de auditoría leídos del registro de Seguridad (junto a multisys.db)
  BACKUPS\AUDITORIA\           cómo estaba la directiva de auditoría, el tamaño del registro y las SACL de las carpetas
                               vigiladas antes de cambiarlas desde MASys (para poder dejarlas como estaban)

El recolector (tarea programada que apunta sesiones y archivos con la app cerrada) es solo de la app MAPermisos.
"""
import os
from typing import Optional

from msys.config import app_base_dir

_data_override: Optional[str] = None


def set_data_dir(path: Optional[str]):
    """Solo para las pruebas: datos en una carpeta temporal."""
    global _data_override
    _data_override = path


def _base() -> str:
    return _data_override or app_base_dir()


def auditoria_dir() -> str:
    return _ensure(os.path.join(_base(), "BACKUPS", "AUDITORIA"))


def historial_db() -> str:
    return os.path.join(_ensure(_base()), "permisos_eventos.db")


def recolector_datos_dir() -> str:
    """Carpeta de datos del recolector de MAPermisos (solo se lee si existe; MASys no lo instala)."""
    return os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "MAPermisos", "Recolector", "Datos")


def _ensure(p: str) -> str:
    os.makedirs(p, exist_ok=True)
    return p
