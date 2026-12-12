"""Ajustes del espacio en disco de MASys (espacio_ajustes.json) (se escriben enteros y de golpe: archivo temporal + reemplazo)."""
import json
import logging
import os
import threading

from . import paths

log = logging.getLogger("msys.espacio")

DEFAULTS = {
    # Análisis
    "method": "auto",                    # auto (tabla del disco si se puede, si no carpetas) | folders (solo carpetas)
    "threads": 8,                        # carpetas que se leen a la vez
    "big_min_mb": 1,                     # se apuntan los archivos desde este tamaño (para «Archivos grandes»)
    "save_history": True,                # guardar cada análisis para compararlo después
    "history_keep": 30,                  # análisis guardados como máximo por carpeta
    # Borrar
    "confirm_delete": True,
    "delete_mode": "trash",              # trash (a la Papelera) | delete (definitivo, con confirmación)
    # Archivos grandes y repetidos
    "big_view_min_mb": 100,
    "dup_min_mb": 1,
    "dup_same_name": False,
    "dup_keep": "oldest",                # oldest | newest | folder
    "dup_keep_folder": "",
    # Interfaz
    "side_panel": True,                  # Carpetas: panel de la derecha con el detalle y el gráfico
    "last_dir": "",
    "recent": [],                        # últimas carpetas analizadas
    "tree_widths": [],
}


class Config:
    def __init__(self, path: str | None = None):
        self.path = path or paths.config_path()
        self._lock = threading.Lock()
        self._data = {}
        self._load()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                self._data = json.load(f)
            if not isinstance(self._data, dict):
                self._data = {}
        except FileNotFoundError:
            self._data = {}
        except (OSError, ValueError):
            log.exception("Ajustes ilegibles: se usan los de serie")
            self._data = {}

    def get(self, key: str, default=None):
        if key in self._data:
            return self._data[key]
        if default is not None:
            return default
        v = DEFAULTS.get(key)
        return json.loads(json.dumps(v)) if isinstance(v, (dict, list)) else v

    def set(self, key: str, value):
        with self._lock:
            self._data[key] = value
            self._save()

    def remember_recent(self, folder: str):
        """Últimas 8 carpetas o unidades analizadas."""
        rec = [d for d in self.get("recent") if os.path.normcase(d) != os.path.normcase(folder)]
        self.set("recent", [folder] + rec[:7])

    def _save(self):
        tmp = self.path + ".tmp"
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        except OSError:
            log.exception("No se pudieron guardar los ajustes")
