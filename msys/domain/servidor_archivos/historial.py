"""Historial (DATA\\historial.db, SQLite): sesiones y archivos que trae el recolector y eventos de la auditoría.

Importar es idempotente: la misma sesión (id + inicio) o el mismo evento (registro + número) no se duplican, así que
se puede «Recuperar datos» cuantas veces se quiera. Una sesión que seguía abierta al recuperar se guarda «en curso» y
se completa en la siguiente recuperación."""
import csv
import glob
import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Tuple

from . import paths

_lock = threading.Lock()

ESQUEMA = """
CREATE TABLE IF NOT EXISTS sesiones (
    id TEXT NOT NULL, inicio TEXT NOT NULL, fin TEXT, segundos INTEGER, usuario TEXT, cliente TEXT,
    recursos TEXT, max_abiertos INTEGER, dialecto TEXT, archivos INTEGER, en_curso INTEGER DEFAULT 0,
    servidor TEXT, PRIMARY KEY (id, inicio));
CREATE INDEX IF NOT EXISTS ix_ses_inicio ON sesiones(inicio);
CREATE INDEX IF NOT EXISTS ix_ses_usuario ON sesiones(usuario);
CREATE TABLE IF NOT EXISTS archivos (
    sesion TEXT NOT NULL, ruta TEXT NOT NULL, primera TEXT NOT NULL, ultima TEXT, usuario TEXT, cliente TEXT,
    recurso TEXT, permisos TEXT, PRIMARY KEY (sesion, ruta, primera));
CREATE INDEX IF NOT EXISTS ix_arch_ruta ON archivos(ruta);
CREATE TABLE IF NOT EXISTS eventos (
    registro TEXT NOT NULL, numero INTEGER NOT NULL, evento INTEGER, fecha TEXT, usuario TEXT, ip TEXT,
    equipo TEXT, recurso TEXT, objeto TEXT, acceso TEXT, sesion_logon TEXT, tipo_logon TEXT, proceso TEXT,
    PRIMARY KEY (registro, numero));
CREATE INDEX IF NOT EXISTS ix_ev_fecha ON eventos(fecha);
CREATE TABLE IF NOT EXISTS importaciones (fecha TEXT, origen TEXT, sesiones INTEGER, archivos INTEGER, eventos INTEGER);
"""


@contextmanager
def conectar(ruta: Optional[str] = None):
    with _lock:
        con = sqlite3.connect(ruta or paths.historial_db(), timeout=30)
        try:
            con.executescript(ESQUEMA)
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()


# ── Importar lo del recolector ─────────────────────────────────────────────

@dataclass
class Resultado:
    sesiones: int = 0
    archivos: int = 0
    en_curso: int = 0
    ficheros: int = 0
    errores: List[str] = None

    def __post_init__(self):
        if self.errores is None:
            self.errores = []


def _leer_csv(ruta: str) -> List[Dict[str, str]]:
    with open(ruta, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f, delimiter=";"))


def _int(v, defecto: int = 0) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return defecto


def importar_recolector(carpeta: Optional[str] = None, servidor: str = "") -> Resultado:
    """Importa sesiones_*.csv, archivos_*.csv y estado.json (sesiones en curso) de la carpeta de datos del recolector."""
    carpeta = carpeta or paths.recolector_datos_dir()
    res = Resultado()
    if not os.path.isdir(carpeta):
        res.errores.append(f"No existe la carpeta {carpeta}")
        return res
    if not servidor:
        from msys.domain import permisos
        servidor = permisos.equipo_local()
    with conectar() as con:
        for ruta in sorted(glob.glob(os.path.join(carpeta, "sesiones_*.csv"))):
            try:
                filas = _leer_csv(ruta)
            except (OSError, csv.Error, UnicodeDecodeError) as e:
                res.errores.append(f"{os.path.basename(ruta)}: {e}")
                continue
            res.ficheros += 1
            for f in filas:
                if not f.get("Id") or not f.get("Inicio"):
                    continue
                cur = con.execute(
                    "INSERT OR REPLACE INTO sesiones VALUES (?,?,?,?,?,?,?,?,?,?,0,?)",
                    (f["Id"], f["Inicio"], f.get("Fin") or "", _int(f.get("Segundos")), f.get("Usuario") or "",
                     f.get("Cliente") or "", f.get("Recursos") or "", _int(f.get("MaxAbiertos")),
                     f.get("Dialecto") or "", _int(f.get("Archivos")), servidor))
                res.sesiones += cur.rowcount > 0
        for ruta in sorted(glob.glob(os.path.join(carpeta, "archivos_*.csv"))):
            try:
                filas = _leer_csv(ruta)
            except (OSError, csv.Error, UnicodeDecodeError) as e:
                res.errores.append(f"{os.path.basename(ruta)}: {e}")
                continue
            res.ficheros += 1
            for f in filas:
                if not f.get("SesionId") or not f.get("Ruta"):
                    continue
                con.execute("INSERT OR REPLACE INTO archivos VALUES (?,?,?,?,?,?,?,?)",
                            (f["SesionId"], f["Ruta"], f.get("Primera") or "", f.get("Ultima") or "",
                             f.get("Usuario") or "", f.get("Cliente") or "", f.get("Recurso") or "",
                             f.get("Permisos") or ""))
                res.archivos += 1
        estado = os.path.join(carpeta, "estado.json")
        if os.path.isfile(estado):
            try:
                with open(estado, encoding="utf-8-sig") as fh:
                    d = json.load(fh)
                for s in d.get("Sesiones") or []:
                    if not isinstance(s, dict) or not s.get("Id") or not s.get("Inicio"):
                        continue
                    # Si ya se cerró en un CSV importado, no se pisa con «en curso»
                    ya = con.execute("SELECT en_curso FROM sesiones WHERE id=? AND inicio=?", (str(s["Id"]), s["Inicio"])).fetchone()
                    if ya is not None and ya[0] == 0:
                        continue
                    seg = _segundos(s.get("Inicio"), s.get("Ultima"))
                    rec = s.get("Recursos") or []
                    arch = s.get("Archivos") or []
                    con.execute("INSERT OR REPLACE INTO sesiones VALUES (?,?,?,?,?,?,?,?,?,?,1,?)",
                                (str(s["Id"]), s["Inicio"], s.get("Ultima") or "", seg, s.get("Usuario") or "",
                                 s.get("Cliente") or "", "|".join(rec if isinstance(rec, list) else [str(rec)]),
                                 _int(s.get("MaxAbiertos")), s.get("Dialecto") or "",
                                 len(arch) if isinstance(arch, list) else 0, d.get("Equipo") or servidor))
                    for a in (arch if isinstance(arch, list) else [arch]):
                        if isinstance(a, dict) and a.get("Ruta"):
                            con.execute("INSERT OR REPLACE INTO archivos VALUES (?,?,?,?,?,?,?,?)",
                                        (str(s["Id"]), a["Ruta"], a.get("Primera") or "", a.get("Ultima") or "",
                                         s.get("Usuario") or "", s.get("Cliente") or "", a.get("Recurso") or "",
                                         a.get("Permisos") or ""))
                    res.en_curso += 1
            except (OSError, ValueError) as e:
                res.errores.append(f"estado.json: {e}")
        con.execute("INSERT INTO importaciones VALUES (?,?,?,?,0)",
                    (datetime.now().isoformat(timespec="seconds"), carpeta, res.sesiones, res.archivos))
    return res


def _segundos(a: str, b: str) -> int:
    try:
        return max(0, int((datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds()))
    except (TypeError, ValueError):
        return 0


# ── Consultas ──────────────────────────────────────────────────────────────

@dataclass
class FilaSesion:
    id: str
    inicio: str
    fin: str
    segundos: int
    usuario: str
    cliente: str
    recursos: str
    max_abiertos: int
    archivos: int
    en_curso: bool


def sesiones(desde: str = "", hasta: str = "", texto: str = "", limite: int = 20000) -> List[FilaSesion]:
    """Sesiones entre dos fechas ISO (incluidas) que contengan el texto en usuario, cliente o recursos."""
    sql = "SELECT id, inicio, fin, segundos, usuario, cliente, recursos, max_abiertos, archivos, en_curso FROM sesiones WHERE 1=1"
    args: list = []
    if desde:
        sql += " AND COALESCE(NULLIF(fin,''), inicio) >= ?"
        args.append(desde)
    if hasta:
        sql += " AND inicio <= ?"
        args.append(hasta + "T23:59:59" if len(hasta) == 10 else hasta)
    if texto:
        sql += " AND (usuario LIKE ? OR cliente LIKE ? OR recursos LIKE ?)"
        args += [f"%{texto}%"] * 3
    sql += " ORDER BY inicio DESC LIMIT ?"
    args.append(limite)
    with conectar() as con:
        return [FilaSesion(r[0], r[1], r[2] or "", r[3] or 0, r[4] or "", r[5] or "", r[6] or "", r[7] or 0, r[8] or 0,
                           bool(r[9])) for r in con.execute(sql, args)]


def archivos_de(sesion: str) -> List[Tuple[str, str, str, str, str]]:
    """[(ruta, recurso, primera, ultima, permisos)] de una sesión."""
    with conectar() as con:
        return list(con.execute("SELECT ruta, recurso, primera, ultima, permisos FROM archivos WHERE sesion=? ORDER BY primera",
                                (sesion,)))


def quien_abrio(texto: str, limite: int = 5000) -> List[Tuple[str, str, str, str, str]]:
    """[(ruta, usuario, cliente, primera, ultima)] de los archivos cuyo nombre o ruta contiene el texto."""
    with conectar() as con:
        return list(con.execute("SELECT ruta, usuario, cliente, primera, ultima FROM archivos WHERE ruta LIKE ? "
                                "ORDER BY primera DESC LIMIT ?", (f"%{texto}%", limite)))


def por_usuario(desde: str = "", hasta: str = "") -> List[Tuple[str, int, int, str, int]]:
    """[(usuario, sesiones, segundos totales, última vez, equipos distintos)]."""
    sql = ("SELECT usuario, COUNT(*), SUM(segundos), MAX(COALESCE(NULLIF(fin,''), inicio)), COUNT(DISTINCT cliente) "
           "FROM sesiones WHERE 1=1")
    args: list = []
    if desde:
        sql += " AND COALESCE(NULLIF(fin,''), inicio) >= ?"
        args.append(desde)
    if hasta:
        sql += " AND inicio <= ?"
        args.append(hasta + "T23:59:59" if len(hasta) == 10 else hasta)
    sql += " GROUP BY usuario ORDER BY 2 DESC"
    with conectar() as con:
        return [(r[0] or "", r[1] or 0, r[2] or 0, r[3] or "", r[4] or 0) for r in con.execute(sql, args)]


def rango() -> Tuple[str, str]:
    """(primera, última) fecha con sesiones; («», «») si no hay."""
    with conectar() as con:
        r = con.execute("SELECT MIN(inicio), MAX(COALESCE(NULLIF(fin,''), inicio)) FROM sesiones").fetchone()
    return (r[0] or "", r[1] or "") if r else ("", "")


def contar() -> Dict[str, int]:
    with conectar() as con:
        return {"sesiones": con.execute("SELECT COUNT(*) FROM sesiones").fetchone()[0],
                "archivos": con.execute("SELECT COUNT(*) FROM archivos").fetchone()[0],
                "eventos": con.execute("SELECT COUNT(*) FROM eventos").fetchone()[0]}


def vaciar(sesiones_: bool = True, eventos_: bool = True) -> None:
    with conectar() as con:
        if sesiones_:
            con.execute("DELETE FROM sesiones")
            con.execute("DELETE FROM archivos")
        if eventos_:
            con.execute("DELETE FROM eventos")


# ── Eventos de la auditoría ────────────────────────────────────────────────

def guardar_eventos(filas: Iterable[Tuple]) -> int:
    """filas = (registro, numero, evento, fecha, usuario, ip, equipo, recurso, objeto, acceso, sesion_logon,
    tipo_logon, proceso). Devuelve cuántas eran nuevas."""
    n = 0
    with conectar() as con:
        for f in filas:
            cur = con.execute("INSERT OR IGNORE INTO eventos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", f)
            n += cur.rowcount > 0
        if n:
            con.execute("INSERT INTO importaciones VALUES (?,?,0,0,?)",
                        (datetime.now().isoformat(timespec="seconds"), "auditoría", n))
    return n


def eventos(desde: str = "", hasta: str = "", ids: Iterable[int] = (), texto: str = "",
            limite: int = 50000) -> List[Tuple]:
    sql = ("SELECT evento, fecha, usuario, ip, equipo, recurso, objeto, acceso, sesion_logon, tipo_logon, proceso "
           "FROM eventos WHERE 1=1")
    args: list = []
    ids = list(ids)
    if ids:
        sql += f" AND evento IN ({','.join('?' * len(ids))})"
        args += ids
    if desde:
        sql += " AND fecha >= ?"
        args.append(desde)
    if hasta:
        sql += " AND fecha <= ?"
        args.append(hasta + "T23:59:59" if len(hasta) == 10 else hasta)
    if texto:
        sql += " AND (usuario LIKE ? OR ip LIKE ? OR equipo LIKE ? OR recurso LIKE ? OR objeto LIKE ?)"
        args += [f"%{texto}%"] * 5
    sql += " ORDER BY fecha DESC LIMIT ?"
    args.append(limite)
    with conectar() as con:
        return list(con.execute(sql, args))
