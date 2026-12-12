"""Memoria de las redes (escaner_red.db de MASys, SQLite).

- Perfil de red: se reconoce por la MAC del router; si el router cambia de MAC en la misma subred y con la misma IP de
  puerta de enlace, es la MISMA red con una alerta crítica (posible suplantación o router cambiado).
- Dispositivo: su MAC es su identidad (sin MAC, fuera de la red local: «IP:x.x.x.x»). Alias, notas, ubicación,
  crítico, IP fija y tipo a mano los pone el usuario y se conservan entre escaneos.
- Cada escaneo guarda qué se vio (IP, nombre, puertos, latencia…) para compararlos y para la línea de tiempo.
- Historial de IP por MAC (desde, hasta, veces) y de puertos abiertos.
- Alertas: equipo nuevo, cambio de IP, puerto nuevo, IP duplicada, MAC del router cambiada, equipo crítico caído…

Todas las fechas son segundos desde 1970 (time.time()); la interfaz las enseña como DD/MM/AAAA y HH:MM.
"""
import ipaddress
import json
import logging
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple

from . import paths
from .motor.descubrir import Equipo, Resultado

log = logging.getLogger("msys.escaner_red")

CRITICO, AVISO, INFO = "Crítico", "Aviso", "Información"
_ESQUEMA = """
CREATE TABLE IF NOT EXISTS redes (
    id INTEGER PRIMARY KEY, nombre TEXT NOT NULL, subred TEXT NOT NULL, puerta_ip TEXT DEFAULT '',
    puerta_mac TEXT DEFAULT '', dhcp_desde TEXT DEFAULT '', dhcp_hasta TEXT DEFAULT '', notas TEXT DEFAULT '',
    creada REAL NOT NULL, vista REAL NOT NULL, rango TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS dispositivos (
    id INTEGER PRIMARY KEY, red_id INTEGER NOT NULL REFERENCES redes(id) ON DELETE CASCADE, clave TEXT NOT NULL,
    mac TEXT DEFAULT '', alias TEXT DEFAULT '', notas TEXT DEFAULT '', ubicacion TEXT DEFAULT '',
    critico INTEGER DEFAULT 0, ip_fija INTEGER DEFAULT 0, conocido INTEGER DEFAULT 0, tipo_manual TEXT DEFAULT '',
    nombre TEXT DEFAULT '', fabricante TEXT DEFAULT '', tipo TEXT DEFAULT '', so TEXT DEFAULT '', modelo TEXT DEFAULT '',
    ultima_ip TEXT DEFAULT '', primera REAL, ultima REAL, mac_privada INTEGER DEFAULT 0, datos TEXT DEFAULT '{}',
    UNIQUE(red_id, clave));
CREATE TABLE IF NOT EXISTS escaneos (
    id INTEGER PRIMARY KEY, red_id INTEGER NOT NULL REFERENCES redes(id) ON DELETE CASCADE, inicio REAL NOT NULL,
    fin REAL, rango TEXT, equipos INTEGER, origen TEXT DEFAULT 'app', duplicadas TEXT DEFAULT '{}', npcap INTEGER DEFAULT 0,
    puerta_mac TEXT DEFAULT '', parado INTEGER DEFAULT 0, profundo INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS vistos (
    escaneo_id INTEGER NOT NULL REFERENCES escaneos(id) ON DELETE CASCADE, clave TEXT NOT NULL, ip TEXT NOT NULL,
    mac TEXT DEFAULT '', nombre TEXT DEFAULT '', tipo TEXT DEFAULT '', ms INTEGER DEFAULT -1, puertos TEXT DEFAULT '[]',
    datos TEXT DEFAULT '{}', PRIMARY KEY(escaneo_id, clave, ip));
CREATE TABLE IF NOT EXISTS ips (
    red_id INTEGER NOT NULL REFERENCES redes(id) ON DELETE CASCADE, clave TEXT NOT NULL, ip TEXT NOT NULL,
    desde REAL, hasta REAL, veces INTEGER DEFAULT 0, PRIMARY KEY(red_id, clave, ip));
CREATE TABLE IF NOT EXISTS puertos (
    red_id INTEGER NOT NULL REFERENCES redes(id) ON DELETE CASCADE, clave TEXT NOT NULL, puerto INTEGER NOT NULL,
    desde REAL, hasta REAL, PRIMARY KEY(red_id, clave, puerto));
CREATE TABLE IF NOT EXISTS presencia (
    red_id INTEGER NOT NULL REFERENCES redes(id) ON DELETE CASCADE, clave TEXT NOT NULL, momento REAL NOT NULL,
    ip TEXT DEFAULT '', origen TEXT DEFAULT 'app', PRIMARY KEY(red_id, clave, momento));
CREATE TABLE IF NOT EXISTS alertas (
    id INTEGER PRIMARY KEY, red_id INTEGER REFERENCES redes(id) ON DELETE CASCADE, momento REAL NOT NULL,
    nivel TEXT NOT NULL, tipo TEXT NOT NULL, texto TEXT NOT NULL, clave TEXT DEFAULT '', ip TEXT DEFAULT '',
    leida INTEGER DEFAULT 0, origen TEXT DEFAULT 'app', huella TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS calidad (
    red_id INTEGER NOT NULL REFERENCES redes(id) ON DELETE CASCADE, clave TEXT NOT NULL, momento REAL NOT NULL,
    ip TEXT, enviados INTEGER, recibidos INTEGER, media REAL, minimo REAL, maximo REAL, variacion REAL,
    PRIMARY KEY(red_id, clave, momento));
CREATE TABLE IF NOT EXISTS revisiones (
    red_id INTEGER NOT NULL REFERENCES redes(id) ON DELETE CASCADE, momento REAL NOT NULL, datos TEXT NOT NULL,
    PRIMARY KEY(red_id, momento));
CREATE TABLE IF NOT EXISTS importados (archivo TEXT PRIMARY KEY, tam INTEGER, momento REAL);
CREATE INDEX IF NOT EXISTS ix_vistos_clave ON vistos(clave);
CREATE INDEX IF NOT EXISTS ix_presencia ON presencia(red_id, clave, momento);
CREATE INDEX IF NOT EXISTS ix_alertas ON alertas(red_id, momento);
"""


@dataclass
class Red:
    id: int
    nombre: str
    subred: str
    puerta_ip: str
    puerta_mac: str
    dhcp_desde: str
    dhcp_hasta: str
    notas: str
    creada: float
    vista: float
    rango: str

    def en_dhcp(self, ip: str) -> bool:
        if not (self.dhcp_desde and self.dhcp_hasta):
            return False
        try:
            a, b, x = (int(ipaddress.IPv4Address(v)) for v in (self.dhcp_desde, self.dhcp_hasta, ip))
        except ValueError:
            return False
        return min(a, b) <= x <= max(a, b)


class Memoria:
    def __init__(self, ruta: Optional[str] = None):
        self.ruta = ruta or paths.base_datos()
        self._lock = threading.RLock()
        self.db = sqlite3.connect(self.ruta, check_same_thread=False, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(_ESQUEMA)
        self._migrar()
        self.db.commit()

    def _migrar(self):
        """Columnas añadidas después de crear la base (una base antigua se completa sin perder nada)."""
        nuevas = {"escaneos": [("profundo", "INTEGER DEFAULT 1")]}
        for tabla, columnas in nuevas.items():
            hay = {r[1] for r in self.db.execute(f"PRAGMA table_info({tabla})")}
            for nombre, tipo in columnas:
                if nombre not in hay:
                    self.db.execute(f"ALTER TABLE {tabla} ADD COLUMN {nombre} {tipo}")

    def cerrar(self):
        with self._lock:
            self.db.close()

    # ── redes ──────────────────────────────────────────────────────────────
    def redes(self) -> List[Red]:
        with self._lock:
            return [Red(**dict(r)) for r in self.db.execute("SELECT * FROM redes ORDER BY vista DESC")]

    def red(self, red_id: int) -> Optional[Red]:
        with self._lock:
            r = self.db.execute("SELECT * FROM redes WHERE id=?", (red_id,)).fetchone()
        return Red(**dict(r)) if r else None

    def buscar_red(self, subred: str, puerta_ip: str, puerta_mac: str) -> Tuple[Optional[Red], bool]:
        """(perfil, mac_del_router_cambiada). Primero por la MAC del router; después por subred + IP del router."""
        with self._lock:
            if puerta_mac:
                r = self.db.execute("SELECT * FROM redes WHERE puerta_mac=? AND subred=?", (puerta_mac, subred)).fetchone()
                if r:
                    return Red(**dict(r)), False
            r = self.db.execute("SELECT * FROM redes WHERE subred=? AND puerta_ip=? ORDER BY vista DESC",
                                (subred, puerta_ip or "")).fetchone()
            if r:
                red = Red(**dict(r))
                cambiada = bool(puerta_mac and red.puerta_mac and red.puerta_mac != puerta_mac)
                return red, cambiada
        return None, False

    def crear_red(self, nombre: str, subred: str, puerta_ip: str, puerta_mac: str, rango: str = "") -> Red:
        ahora = time.time()
        with self._lock:
            cur = self.db.execute("INSERT INTO redes(nombre, subred, puerta_ip, puerta_mac, creada, vista, rango) "
                                  "VALUES(?,?,?,?,?,?,?)", (nombre, subred, puerta_ip, puerta_mac, ahora, ahora, rango))
            self.db.commit()
            return self.red(cur.lastrowid)

    def editar_red(self, red_id: int, **campos):
        permitidos = {"nombre", "notas", "dhcp_desde", "dhcp_hasta", "rango"}
        sets = {k: v for k, v in campos.items() if k in permitidos}
        if not sets:
            return
        with self._lock:
            self.db.execute(f"UPDATE redes SET {', '.join(k + '=?' for k in sets)} WHERE id=?", (*sets.values(), red_id))
            self.db.commit()

    def quitar_red(self, red_id: int):
        with self._lock:
            self.db.execute("DELETE FROM redes WHERE id=?", (red_id,))
            self.db.commit()

    # ── guardar un escaneo ─────────────────────────────────────────────────
    def guardar(self, res: Resultado, nombre_red: str = "", origen: str = "app") -> Tuple[Red, int, List[dict]]:
        """Guarda el resultado en el perfil de su red (lo crea si no existe). Devuelve (red, id del escaneo, alertas
        nuevas)."""
        ad = res.adaptador
        subred = _subred(ad.ip, ad.prefijo) if ad else _subred_de_rango(res.rango)
        puerta_ip = ad.puerta if ad else ""
        red, mac_cambiada = self.buscar_red(subred, puerta_ip, res.puerta_mac)
        alertas: List[dict] = []
        primera_vez = red is None
        if red is None:
            red = self.crear_red(nombre_red or _nombre_por_defecto(subred, res), subred, puerta_ip, res.puerta_mac,
                                 res.rango)
        ahora = res.fin or time.time()
        with self._lock:
            if mac_cambiada:
                alertas.append(self._alerta(red.id, ahora, CRITICO, "Router",
                                            f"La MAC del router {puerta_ip} ha cambiado: antes {red.puerta_mac}, ahora "
                                            f"{res.puerta_mac}. Si no se ha cambiado el router, puede ser una suplantación.",
                                            res.puerta_mac, puerta_ip, origen))
                self.db.execute("UPDATE redes SET puerta_mac=? WHERE id=?", (res.puerta_mac, red.id))
            elif res.puerta_mac and not red.puerta_mac:
                self.db.execute("UPDATE redes SET puerta_mac=? WHERE id=?", (res.puerta_mac, red.id))
            self.db.execute("UPDATE redes SET vista=?, rango=COALESCE(NULLIF(?, ''), rango) WHERE id=?",
                            (ahora, res.rango, red.id))
            cur = self.db.execute(
                "INSERT INTO escaneos(red_id, inicio, fin, rango, equipos, origen, duplicadas, npcap, puerta_mac, parado, "
                "profundo) VALUES(?,?,?,?,?,?,?,?,?,?,?)", (red.id, res.inicio, ahora, res.rango, len(res.equipos),
                                                            origen, json.dumps(res.duplicadas), int(res.npcap),
                                                            res.puerta_mac, int(res.parado), int(res.profundo)))
            esc_id = cur.lastrowid
            previos = {r["clave"]: r for r in self.db.execute("SELECT * FROM dispositivos WHERE red_id=?", (red.id,))}
            hubo_antes = not primera_vez and self.db.execute(
                "SELECT COUNT(*) FROM escaneos WHERE red_id=? AND id<>?", (red.id, esc_id)).fetchone()[0] > 0
            for e in res.equipos:
                alertas += self._guardar_equipo(red, esc_id, e, previos.get(e.clave), ahora, hubo_antes, origen,
                                                res.profundo)
            for ip, macs in res.duplicadas.items():
                alertas.append(self._alerta(red.id, ahora, CRITICO, "IP duplicada",
                                            f"La IP {ip} la usan a la vez {len(macs)} equipos: {', '.join(macs)}",
                                            macs[0], ip, origen, huella=f"dup|{red.id}|{ip}|{'|'.join(macs)}|{int(ahora // 3600)}"))
            if hubo_antes and not res.parado:
                vistos = {e.clave for e in res.equipos}
                for clave, d in previos.items():
                    if d["critico"] and clave not in vistos:
                        alertas.append(self._alerta(red.id, ahora, CRITICO, "Equipo crítico caído",
                                                    f"{_nombre_disp(d)} ({d['ultima_ip']}) no ha respondido",
                                                    clave, d["ultima_ip"], origen))
            self.db.commit()
        return self.red(red.id), esc_id, [a for a in alertas if a]

    def _guardar_equipo(self, red: Red, esc_id: int, e: Equipo, previo, ahora: float, hubo_antes: bool,
                        origen: str, profundo: bool = True) -> List[dict]:
        alertas = []
        clave = e.clave
        datos = json.dumps({"nombres": e.nombres, "grupo": e.grupo, "web": e.web, "smb": e.smb, "upnp": e.upnp,
                            "snmp": e.snmp, "servicios_mdns": e.servicios_mdns, "metodos": e.metodos, "ttl": e.ttl,
                            "es_puerta": e.es_puerta, "es_este": e.es_este, "macs_extra": e.macs_extra},
                           ensure_ascii=False)
        if previo is None:
            self.db.execute(
                "INSERT INTO dispositivos(red_id, clave, mac, nombre, fabricante, tipo, so, modelo, ultima_ip, primera, "
                "ultima, mac_privada, datos) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (red.id, clave, e.mac, e.nombre, e.fabricante, e.tipo, e.so, e.modelo, e.ip, ahora, ahora,
                 int(e.mac_privada), datos))
            if hubo_antes:
                alertas.append(self._alerta(red.id, ahora, AVISO, "Equipo nuevo",
                                            f"Equipo nuevo en la red: {e.nombre or e.fabricante or 'sin nombre'} "
                                            f"({e.ip}, {e.mac or 'sin MAC'})", clave, e.ip, origen))
        else:
            # lo averiguado ahora pisa lo anterior solo si trae algo
            self.db.execute(
                "UPDATE dispositivos SET mac=COALESCE(NULLIF(?,''),mac), nombre=COALESCE(NULLIF(?,''),nombre), "
                "fabricante=COALESCE(NULLIF(?,''),fabricante), tipo=COALESCE(NULLIF(?,''),tipo), "
                "so=COALESCE(NULLIF(?,''),so), modelo=COALESCE(NULLIF(?,''),modelo), ultima_ip=?, ultima=?, datos=? "
                "WHERE id=?", (e.mac, e.nombre, e.fabricante, e.tipo if e.tipo != "Otro" else "", e.so, e.modelo, e.ip,
                               ahora, datos, previo["id"]))
            if previo["ultima_ip"] and previo["ultima_ip"] != e.ip:
                nivel = CRITICO if previo["ip_fija"] else INFO
                alertas.append(self._alerta(red.id, ahora, nivel, "Cambio de IP",
                                            f"{_nombre_disp(previo) or e.nombre or e.mac} ha pasado de {previo['ultima_ip']} "
                                            f"a {e.ip}", clave, e.ip, origen))
        self.db.execute("INSERT OR REPLACE INTO vistos(escaneo_id, clave, ip, mac, nombre, tipo, ms, puertos, datos) "
                        "VALUES(?,?,?,?,?,?,?,?,?)", (esc_id, clave, e.ip, e.mac, e.nombre, e.tipo, e.ms,
                                                      json.dumps(e.puertos), datos))
        self.db.execute("INSERT INTO ips(red_id, clave, ip, desde, hasta, veces) VALUES(?,?,?,?,?,1) "
                        "ON CONFLICT(red_id, clave, ip) DO UPDATE SET hasta=excluded.hasta, veces=veces+1",
                        (red.id, clave, e.ip, ahora, ahora))
        self.db.execute("INSERT OR IGNORE INTO presencia(red_id, clave, momento, ip, origen) VALUES(?,?,?,?,?)",
                        (red.id, clave, ahora, e.ip, origen))
        if not profundo:                     # escaneo rápido: no se miraron puertos
            return alertas
        conocidos = {r[0] for r in self.db.execute("SELECT puerto FROM puertos WHERE red_id=? AND clave=?",
                                                   (red.id, clave))}
        for p in e.puertos:
            self.db.execute("INSERT INTO puertos(red_id, clave, puerto, desde, hasta) VALUES(?,?,?,?,?) "
                            "ON CONFLICT(red_id, clave, puerto) DO UPDATE SET hasta=excluded.hasta",
                            (red.id, clave, p, ahora, ahora))
            if previo is not None and conocidos and p not in conocidos:
                alertas.append(self._alerta(red.id, ahora, AVISO, "Puerto nuevo",
                                            f"{_nombre_disp(previo) or e.ip} tiene abierto el puerto {p} por primera vez",
                                            clave, e.ip, origen))
        return alertas

    def _alerta(self, red_id, momento, nivel, tipo, texto, clave="", ip="", origen="app", huella="") -> Optional[dict]:
        huella = huella or f"{red_id}|{tipo}|{clave}|{ip}|{texto}|{int(momento)}"
        try:
            self.db.execute("INSERT INTO alertas(red_id, momento, nivel, tipo, texto, clave, ip, origen, huella) "
                            "VALUES(?,?,?,?,?,?,?,?,?)", (red_id, momento, nivel, tipo, texto, clave, ip, origen, huella))
        except sqlite3.IntegrityError:
            return None
        return {"nivel": nivel, "tipo": tipo, "texto": texto, "ip": ip, "clave": clave, "momento": momento}

    # ── dispositivos ───────────────────────────────────────────────────────
    def dispositivos(self, red_id: int) -> List[dict]:
        with self._lock:
            filas = [dict(r) for r in self.db.execute("SELECT * FROM dispositivos WHERE red_id=? ORDER BY ultima DESC",
                                                     (red_id,))]
        for f in filas:
            f["datos"] = _json(f.get("datos"), {})
        return filas

    def dispositivo(self, red_id: int, clave: str) -> Optional[dict]:
        with self._lock:
            r = self.db.execute("SELECT * FROM dispositivos WHERE red_id=? AND clave=?", (red_id, clave)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["datos"] = _json(d.get("datos"), {})
        return d

    def editar_dispositivo(self, red_id: int, clave: str, **campos):
        permitidos = {"alias", "notas", "ubicacion", "critico", "ip_fija", "conocido", "tipo_manual"}
        sets = {k: v for k, v in campos.items() if k in permitidos}
        if not sets:
            return
        with self._lock:
            self.db.execute(f"UPDATE dispositivos SET {', '.join(k + '=?' for k in sets)} WHERE red_id=? AND clave=?",
                            (*sets.values(), red_id, clave))
            self.db.commit()

    def olvidar_dispositivo(self, red_id: int, clave: str):
        with self._lock:
            for t in ("dispositivos", "ips", "puertos", "presencia", "calidad"):
                self.db.execute(f"DELETE FROM {t} WHERE red_id=? AND clave=?", (red_id, clave))
            self.db.commit()

    def anotaciones(self, red_id: int) -> Dict[str, dict]:
        """Alias, tipo a mano, crítico… de cada dispositivo (para pintar un escaneo nuevo con lo que sabe la memoria)."""
        with self._lock:
            return {r["clave"]: dict(r) for r in self.db.execute(
                "SELECT clave, alias, notas, ubicacion, critico, ip_fija, conocido, tipo_manual, primera FROM dispositivos "
                "WHERE red_id=?", (red_id,))}

    def historial_ip(self, red_id: int, clave: str) -> List[dict]:
        with self._lock:
            return [dict(r) for r in self.db.execute("SELECT ip, desde, hasta, veces FROM ips WHERE red_id=? AND clave=? "
                                                     "ORDER BY hasta DESC", (red_id, clave))]

    def historial_puertos(self, red_id: int, clave: str) -> List[dict]:
        with self._lock:
            return [dict(r) for r in self.db.execute("SELECT puerto, desde, hasta FROM puertos WHERE red_id=? AND "
                                                     "clave=? ORDER BY puerto", (red_id, clave))]

    def presencia(self, red_id: int, clave: Optional[str] = None, desde: float = 0) -> List[Tuple[str, float, str]]:
        with self._lock:
            if clave:
                q = self.db.execute("SELECT clave, momento, ip FROM presencia WHERE red_id=? AND clave=? AND momento>=? "
                                    "ORDER BY momento", (red_id, clave, desde))
            else:
                q = self.db.execute("SELECT clave, momento, ip FROM presencia WHERE red_id=? AND momento>=? "
                                    "ORDER BY momento", (red_id, desde))
            return [tuple(r) for r in q]

    def momentos_observados(self, red_id: int, desde: float = 0) -> List[float]:
        """Cuándo se miró la red (escaneos y pasadas del vigilante): sin esto no se sabe si un equipo «no estaba» o
        si «no se miró»."""
        with self._lock:
            return [r[0] for r in self.db.execute(
                "SELECT DISTINCT momento FROM presencia WHERE red_id=? AND momento>=? UNION "
                "SELECT fin FROM escaneos WHERE red_id=? AND fin>=? ORDER BY 1", (red_id, desde, red_id, desde))]

    # ── escaneos y comparación ─────────────────────────────────────────────
    def escaneos(self, red_id: int, limite: int = 500) -> List[dict]:
        with self._lock:
            filas = [dict(r) for r in self.db.execute("SELECT * FROM escaneos WHERE red_id=? ORDER BY inicio DESC "
                                                     "LIMIT ?", (red_id, limite))]
        for f in filas:
            f["duplicadas"] = _json(f.get("duplicadas"), {})
        return filas

    def vistos(self, escaneo_id: int) -> List[dict]:
        with self._lock:
            filas = [dict(r) for r in self.db.execute("SELECT * FROM vistos WHERE escaneo_id=?", (escaneo_id,))]
        for f in filas:
            f["puertos"] = _json(f.get("puertos"), [])
            f["datos"] = _json(f.get("datos"), {})
        return filas

    def ultimo_escaneo(self, red_id: int) -> Optional[dict]:
        e = self.escaneos(red_id, 1)
        return e[0] if e else None

    def comparar(self, id_antes: int, id_despues: int) -> List[dict]:
        """Diferencias entre dos escaneos: filas {cambio, nivel, clave, nombre, ip, antes, ahora}. Los puertos solo se
        comparan si los dos escaneos los miraron."""
        with self._lock:
            prof = {r[0]: r[1] for r in self.db.execute("SELECT id, profundo FROM escaneos WHERE id IN (?,?)",
                                                        (id_antes, id_despues))}
        con_puertos = bool(prof.get(id_antes)) and bool(prof.get(id_despues))
        a = {}
        for v in self.vistos(id_antes):
            a.setdefault(v["clave"], v)
        b = {}
        for v in self.vistos(id_despues):
            b.setdefault(v["clave"], v)
        ip_a = {v["ip"]: v for v in a.values()}
        salida = []

        def fila(cambio, nivel, v, antes="", ahora=""):
            salida.append({"cambio": cambio, "nivel": nivel, "clave": v["clave"], "nombre": v.get("nombre", ""),
                           "ip": v["ip"], "mac": v.get("mac", ""), "antes": antes, "ahora": ahora})
        for k, v in b.items():
            if k not in a:
                otro = ip_a.get(v["ip"])
                if otro is not None and otro["clave"] not in b and otro.get("mac") and v.get("mac"):
                    fila("Otra MAC en la misma IP", AVISO, v, otro.get("mac", ""), v.get("mac", ""))
                else:
                    fila("Nuevo", AVISO, v, "", v["ip"])
                continue
            o = a[k]
            if o["ip"] != v["ip"]:
                fila("Cambio de IP", INFO, v, o["ip"], v["ip"])
            if (o.get("nombre") or "") != (v.get("nombre") or "") and o.get("nombre") and v.get("nombre"):
                fila("Cambio de nombre", INFO, v, o["nombre"], v["nombre"])
            pa, pb = (set(o["puertos"]), set(v["puertos"])) if con_puertos else (set(), set())
            if pb - pa:
                fila("Puertos abiertos", AVISO, v, "", ", ".join(map(str, sorted(pb - pa))))
            if pa - pb:
                fila("Puertos cerrados", INFO, v, ", ".join(map(str, sorted(pa - pb))), "")
        for k, v in a.items():
            if k not in b:
                fila("Ya no está", INFO, v, v["ip"], "")
        orden = {"Nuevo": 0, "Otra MAC en la misma IP": 1, "Ya no está": 2, "Cambio de IP": 3, "Puertos abiertos": 4,
                 "Puertos cerrados": 5, "Cambio de nombre": 6}
        return sorted(salida, key=lambda f: (orden.get(f["cambio"], 9), _ip_orden(f["ip"])))

    # ── conflictos de IP ───────────────────────────────────────────────────
    def conflictos(self, red_id: int, dias: int = 7) -> List[dict]:
        """IP duplicadas (vistas a la vez), IP que han cambiado de dueño en pocos días e IP fijas dentro del rango
        DHCP. Filas {nivel, tipo, ip, equipos, detalle, momento}."""
        red = self.red(red_id)
        if red is None:
            return []
        salida = []
        desde = time.time() - dias * 86400
        with self._lock:
            for r in self.db.execute("SELECT inicio, duplicadas FROM escaneos WHERE red_id=? AND inicio>=? ORDER BY inicio DESC",
                                     (red_id, desde)):
                for ip, macs in _json(r["duplicadas"], {}).items():
                    if not any(f["ip"] == ip and f["tipo"] == "IP duplicada" for f in salida):
                        salida.append({"nivel": CRITICO, "tipo": "IP duplicada", "ip": ip, "equipos": ", ".join(macs),
                                       "detalle": "Varios equipos respondieron a la vez por esta IP", "momento": r["inicio"]})
            for r in self.db.execute("SELECT momento, texto, ip FROM alertas WHERE red_id=? AND tipo='IP duplicada' AND "
                                     "origen='vigilante' AND momento>=?", (red_id, desde)):
                if not any(f["ip"] == r["ip"] and f["tipo"] == "IP duplicada" for f in salida):
                    salida.append({"nivel": CRITICO, "tipo": "IP duplicada", "ip": r["ip"], "equipos": "",
                                   "detalle": r["texto"], "momento": r["momento"]})
            filas = list(self.db.execute(
                "SELECT i.ip, i.clave, i.desde, i.hasta, d.alias, d.nombre, d.mac FROM ips i LEFT JOIN dispositivos d "
                "ON d.red_id=i.red_id AND d.clave=i.clave WHERE i.red_id=? AND i.hasta>=?", (red_id, desde)))
        por_ip: Dict[str, list] = {}
        for f in filas:
            por_ip.setdefault(f["ip"], []).append(f)
        for ip, lista in por_ip.items():
            macs = {f["clave"] for f in lista}
            if len(macs) < 2 or any(x["ip"] == ip and x["tipo"] == "IP duplicada" for x in salida):
                continue
            lista.sort(key=lambda f: f["desde"])
            # se solapan en el tiempo = estuvieron a la vez (no es una IP que pasó de uno a otro)
            solape = any(lista[i]["hasta"] > lista[i + 1]["desde"] for i in range(len(lista) - 1))
            nombres = ", ".join((f["alias"] or f["nombre"] or f["mac"] or f["clave"]) for f in lista)
            salida.append({"nivel": AVISO if solape else INFO,
                           "tipo": "Posible IP duplicada" if solape else "IP que ha cambiado de equipo",
                           "ip": ip, "equipos": nombres,
                           "detalle": ("Equipos distintos con esta IP en escaneos que se solapan" if solape else
                                       f"En los últimos {dias} días la han tenido {len(macs)} equipos"),
                           "momento": max(f["hasta"] for f in lista)})
        if red.dhcp_desde and red.dhcp_hasta:
            for d in self.dispositivos(red_id):
                ip = d["ultima_ip"]
                if not ip or not red.en_dhcp(ip):
                    continue
                if d["ip_fija"]:
                    salida.append({"nivel": CRITICO, "tipo": "IP fija dentro del rango DHCP", "ip": ip,
                                   "equipos": _nombre_disp(d), "momento": d["ultima"],
                                   "detalle": "El servidor DHCP puede dar esta IP a otro equipo"})
                elif self._parece_fija(red_id, d):
                    salida.append({"nivel": AVISO, "tipo": "Probable IP fija dentro del rango DHCP", "ip": ip,
                                   "equipos": _nombre_disp(d), "momento": d["ultima"],
                                   "detalle": "Siempre la misma IP y es de un tipo que suele llevarla fija"})
        orden = {CRITICO: 0, AVISO: 1, INFO: 2}
        return sorted(salida, key=lambda f: (orden.get(f["nivel"], 3), _ip_orden(f["ip"])))

    def _parece_fija(self, red_id: int, d: dict) -> bool:
        tipo = d.get("tipo_manual") or d.get("tipo")
        if tipo not in ("Impresora", "NAS", "Cámara", "Servidor", "Router", "Punto de acceso", "Teléfono IP"):
            return False
        with self._lock:
            n = self.db.execute("SELECT COUNT(*) FROM ips WHERE red_id=? AND clave=?", (red_id, d["clave"])).fetchone()[0]
        return n == 1 and (d["ultima"] or 0) - (d["primera"] or 0) > 3 * 86400

    def ip_libres(self, red_id: int, limite: int = 4096) -> List[dict]:
        """IP de la subred: libres ahora y nunca usadas (las más seguras para dar fija), fuera del rango DHCP."""
        red = self.red(red_id)
        if red is None:
            return []
        try:
            net = ipaddress.ip_network(red.subred, strict=False)
        except ValueError:
            return []
        with self._lock:
            usadas = {r[0]: r[1] for r in self.db.execute("SELECT ip, MAX(hasta) FROM ips WHERE red_id=? GROUP BY ip",
                                                          (red_id,))}
            ult = self.ultimo_escaneo(red_id)
            ahora = {v["ip"] for v in self.vistos(ult["id"])} if ult else set()
        salida = []
        con_rango = bool(red.dhcp_desde and red.dhcp_hasta)
        for h in list(net.hosts())[:limite]:
            ip = str(h)
            if ip in ahora or ip == red.puerta_ip:
                continue
            en_dhcp = red.en_dhcp(ip)
            estado = "Usada antes" if ip in usadas else "Nunca usada"
            # Sin el rango DHCP no se recomienda ninguna: podría darla el servidor DHCP a otro equipo
            salida.append({"ip": ip, "estado": estado, "dhcp": ("Sí" if en_dhcp else "No") if con_rango else "Sin indicar",
                           "ultima": usadas.get(ip, 0),
                           "recomendada": con_rango and estado == "Nunca usada" and not en_dhcp})
        return salida

    # ── alertas ────────────────────────────────────────────────────────────
    def alertas(self, red_id: Optional[int] = None, solo_nuevas: bool = False, limite: int = 2000) -> List[dict]:
        q = "SELECT a.*, r.nombre AS red FROM alertas a LEFT JOIN redes r ON r.id=a.red_id WHERE 1=1"
        args: list = []
        if red_id is not None:
            q += " AND a.red_id=?"
            args.append(red_id)
        if solo_nuevas:
            q += " AND a.leida=0"
        q += " ORDER BY a.momento DESC LIMIT ?"
        args.append(limite)
        with self._lock:
            return [dict(r) for r in self.db.execute(q, args)]

    def marcar_leidas(self, red_id: Optional[int] = None):
        with self._lock:
            if red_id is None:
                self.db.execute("UPDATE alertas SET leida=1")
            else:
                self.db.execute("UPDATE alertas SET leida=1 WHERE red_id=?", (red_id,))
            self.db.commit()

    def nuevas(self, red_id: Optional[int] = None) -> int:
        with self._lock:
            if red_id is None:
                return self.db.execute("SELECT COUNT(*) FROM alertas WHERE leida=0").fetchone()[0]
            return self.db.execute("SELECT COUNT(*) FROM alertas WHERE leida=0 AND red_id=?", (red_id,)).fetchone()[0]

    def alerta_suelta(self, red_id: int, nivel: str, tipo: str, texto: str, clave: str = "", ip: str = "",
                      origen: str = "app", momento: Optional[float] = None, huella: str = "") -> Optional[dict]:
        with self._lock:
            a = self._alerta(red_id, momento or time.time(), nivel, tipo, texto, clave, ip, origen, huella)
            self.db.commit()
            return a

    # ── calidad y revisiones ───────────────────────────────────────────────
    def guardar_calidad(self, red_id: int, clave: str, ip: str, m: dict):
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO calidad VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (red_id, clave, time.time(), ip, m["enviados"], m["recibidos"], m["media"], m["minimo"],
                             m["maximo"], m["variacion"]))
            self.db.commit()

    def calidad(self, red_id: int, clave: Optional[str] = None) -> List[dict]:
        with self._lock:
            if clave:
                return [dict(r) for r in self.db.execute("SELECT * FROM calidad WHERE red_id=? AND clave=? ORDER BY "
                                                         "momento DESC", (red_id, clave))]
            return [dict(r) for r in self.db.execute("SELECT * FROM calidad WHERE red_id=? ORDER BY momento DESC",
                                                     (red_id,))]

    def guardar_revision(self, red_id: int, datos: dict):
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO revisiones VALUES(?,?,?)",
                            (red_id, time.time(), json.dumps(datos, ensure_ascii=False)))
            self.db.commit()

    def ultima_revision(self, red_id: int) -> Optional[dict]:
        with self._lock:
            r = self.db.execute("SELECT momento, datos FROM revisiones WHERE red_id=? ORDER BY momento DESC LIMIT 1",
                                (red_id,)).fetchone()
        if not r:
            return None
        d = _json(r["datos"], {})
        d["momento"] = r["momento"]
        return d

    # ── vigilante ──────────────────────────────────────────────────────────
    def ya_importado(self, archivo: str, tam: int) -> bool:
        with self._lock:
            r = self.db.execute("SELECT tam FROM importados WHERE archivo=?", (archivo,)).fetchone()
        return bool(r) and r[0] == tam

    def marcar_importado(self, archivo: str, tam: int):
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO importados VALUES(?,?,?)", (archivo, tam, time.time()))
            self.db.commit()

    def presencia_vigilante(self, red_id: int, filas: Iterable[Tuple[str, float, str]]) -> int:
        """Observaciones del vigilante (clave, momento, ip). Idempotente."""
        n = 0
        with self._lock:
            for clave, momento, ip in filas:
                cur = self.db.execute("INSERT OR IGNORE INTO presencia(red_id, clave, momento, ip, origen) "
                                      "VALUES(?,?,?,?,'vigilante')", (red_id, clave, momento, ip))
                if cur.rowcount:
                    n += 1
                    self.db.execute("INSERT INTO ips(red_id, clave, ip, desde, hasta, veces) VALUES(?,?,?,?,?,1) "
                                    "ON CONFLICT(red_id, clave, ip) DO UPDATE SET hasta=MAX(hasta, excluded.hasta), "
                                    "desde=MIN(desde, excluded.desde), veces=veces+1", (red_id, clave, ip, momento, momento))
                    self.db.execute("UPDATE dispositivos SET ultima=MAX(COALESCE(ultima,0), ?), "
                                    "ultima_ip=CASE WHEN ?>=COALESCE(ultima,0) THEN ? ELSE ultima_ip END "
                                    "WHERE red_id=? AND clave=?", (momento, momento, ip, red_id, clave))
            self.db.commit()
        return n

    def alta_minima(self, red_id: int, clave: str, mac: str, ip: str, momento: float, fabricante: str = "",
                    mac_privada: bool = False):
        """Dispositivo visto solo por el vigilante (sin escaneo completo): se da de alta con lo poco que se sabe."""
        with self._lock:
            self.db.execute("INSERT OR IGNORE INTO dispositivos(red_id, clave, mac, fabricante, ultima_ip, primera, ultima, "
                            "mac_privada) VALUES(?,?,?,?,?,?,?,?)",
                            (red_id, clave, mac, fabricante, ip, momento, momento, int(mac_privada)))
            self.db.commit()


# ── utilidades ───────────────────────────────────────────────────────────────

def _json(v, defecto):
    try:
        return json.loads(v) if v else defecto
    except (TypeError, ValueError):
        return defecto


def _subred(ip: str, prefijo: int) -> str:
    try:
        return str(ipaddress.ip_network(f"{ip}/{prefijo}", strict=False))
    except ValueError:
        return ip


def _subred_de_rango(rango: str) -> str:
    primera = (rango or "").replace(";", ",").split(",")[0].strip()
    if "/" in primera:
        return _subred(*primera.split("/", 1)) if primera.split("/", 1)[1].isdigit() else primera
    ip = primera.split("-")[0].strip()
    return _subred(ip, 24)


def _nombre_por_defecto(subred: str, res: Resultado) -> str:
    ad = res.adaptador
    base = subred
    if ad and ad.tipo == "Wi-Fi":
        return f"Wi-Fi {base}"
    return f"Red {base}"


def _nombre_disp(d) -> str:
    try:
        return d["alias"] or d["nombre"] or d["fabricante"] or d["mac"] or ""
    except (KeyError, IndexError, TypeError):
        return ""


def nombre_dispositivo(d: dict) -> str:
    return _nombre_disp(d)


def _ip_orden(ip: str):
    try:
        return int(ipaddress.IPv4Address(ip))
    except ValueError:
        return 1 << 33
