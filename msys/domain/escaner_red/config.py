"""Ajustes del escáner de red de MASys en escaner_red_ajustes.json (se escriben enteros y de golpe: archivo temporal + reemplazo)."""
import json
import logging
import os
import threading

from . import paths

log = logging.getLogger("msys.escaner_red")

DEFAULTS = {
    # Escáner
    "rango": "",                         # vacío = la red del adaptador principal
    "rangos_recientes": [],
    "profundo": True,                    # identificar (NetBIOS, mDNS, UPnP, SNMP, web, SMB) además de buscar
    "hilos": 128,
    "comunidad_snmp": "public",
    "usar_npcap": True,                  # si Npcap está instalado: ARP en bruto (IP duplicadas) y DHCP
    "vista_escaner": "tabla",            # tabla | mapa
    "vivo_segundos": 60,                 # 1.1.0: comprobar quién está conectado cada N segundos (0 = no)
    # Puertos
    "puertos_lista": "rapida",           # rapida | habitual | todos | personalizada
    "puertos_texto": "",
    "puertos_espera_ms": 700,
    "puertos_banner": True,
    # Calidad
    "calidad_pings": 20,
    "calidad_intervalo_ms": 250,
    # Conflictos
    "conflictos_dias": 7,
    # Acciones
    "ssh_usuario": "",
    "apagado_segundos": 30,
    # Interfaz
    "red_actual": 0,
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

    def recordar_rango(self, rango: str):
        """Últimos 10 rangos escaneados."""
        rec = [r for r in self.get("rangos_recientes") if r.strip() != rango.strip()]
        self.set("rangos_recientes", [rango] + rec[:9])

    def _save(self):
        tmp = self.path + ".tmp"
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        except OSError:
            log.exception("No se pudieron guardar los ajustes")
