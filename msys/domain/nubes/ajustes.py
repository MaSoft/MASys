"""Ajustes en DATA\\ajustes.json (patrón de MASize: se escribe entero a un temporal y se reemplaza de golpe)."""
import json
import logging
import os
import threading

from . import rutas

log = logging.getLogger("msys.nubes")

SERIE = {
    "tema": "sistema",                # sistema | claro | oscuro
    "a_la_vez": 2,                    # transferencias a la vez
    "si_existe": "reemplazar",        # reemplazar (si es distinto) | saltar
    "favoritos": [],                  # claves de Sitio
    "panel_izquierdo": "",
    "panel_derecho": "",
    "unidades_guardadas": [],         # [{"sitio": clave, "letra": "X", "solo_lectura": bool}]
    "columnas": {},                   # anchos por tabla
    "barra_estrecha": False,
    "ultima_carpeta": "",
    "geometria": "",
}


class Ajustes:
    def __init__(self, ruta: str | None = None):
        self.ruta = ruta or rutas.ajustes()
        self._cerrojo = threading.Lock()
        self._datos = {}
        try:
            with open(self.ruta, encoding="utf-8") as f:
                datos = json.load(f)
            self._datos = datos if isinstance(datos, dict) else {}
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            log.exception("Ajustes ilegibles: se usan los de serie")

    def get(self, clave: str):
        if clave in self._datos:
            return self._datos[clave]
        v = SERIE.get(clave)
        return json.loads(json.dumps(v)) if isinstance(v, (dict, list)) else v

    def set(self, clave: str, valor):
        with self._cerrojo:
            self._datos[clave] = valor
            tmp = self.ruta + ".tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self._datos, f, ensure_ascii=False, indent=1)
                os.replace(tmp, self.ruta)
            except OSError:
                log.exception("No se pudieron guardar los ajustes")
