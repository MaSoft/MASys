"""Historial de análisis: cada análisis terminado se guarda (carpetas de hasta 8 niveles y 1 MB o más) para comparar
después qué ha crecido. DATA\\historial\\indice.json lleva la lista; cada análisis va en su .json.gz."""
import gzip
import json
import logging
import os
import time
import uuid

from . import paths
from .model import Scan

log = logging.getLogger("msys.espacio")
MAX_DEPTH = 8
MIN_SIZE = 1 << 20


def _index_path() -> str:
    return os.path.join(paths.history_dir(), "indice.json")


def entries() -> list[dict]:
    try:
        with open(_index_path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        log.exception("Historial ilegible")
        return []


def _write_index(data: list[dict]):
    p = _index_path()
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def snapshot(scan: Scan) -> dict:
    dirs = {}
    root = scan.root
    stack = [(root, root.path(), 0)]
    while stack:
        n, p, depth = stack.pop()
        if n is not root and n.size < MIN_SIZE:
            continue
        dirs[p] = [n.size, n.files]
        if depth < MAX_DEPTH:
            for c in n.children:
                stack.append((c, os.path.join(p, c.name), depth + 1))
    return {"root": root.path(), "method": scan.method, "when": scan.finished or time.time(), "size": root.size,
            "alloc": root.alloc, "files": root.files, "dirs": root.dirs, "disk_total": scan.disk_total,
            "disk_free": scan.disk_free, "folders": dirs}


def save(scan: Scan, keep: int = 30) -> dict | None:
    if scan.root is None or scan.stopped:
        return None
    snap = snapshot(scan)
    sid = time.strftime("%Y%m%d_%H%M%S", time.localtime(snap["when"])) + "_" + uuid.uuid4().hex[:6]
    try:
        with gzip.open(os.path.join(paths.history_dir(), sid + ".json.gz"), "wt", encoding="utf-8") as f:
            json.dump(snap, f, ensure_ascii=False)
        meta = {k: snap[k] for k in ("root", "method", "when", "size", "alloc", "files", "dirs", "disk_total", "disk_free")}
        meta["id"] = sid
        data = entries()
        data.append(meta)
        # Como mucho `keep` por carpeta: fuera los más viejos
        same = sorted([e for e in data if os.path.normcase(e["root"]) == os.path.normcase(meta["root"])], key=lambda e: e["when"])
        for old in same[:-keep] if keep > 0 else []:
            remove(old["id"], data)
        _write_index([e for e in data if e.get("id")])
        return meta
    except OSError:
        log.exception("No se pudo guardar el análisis en el historial")
        return None


def remove(sid: str, data: list[dict] | None = None):
    own = data is None
    data = entries() if own else data
    try:
        os.remove(os.path.join(paths.history_dir(), sid + ".json.gz"))
    except OSError:
        pass
    for e in data:
        if e.get("id") == sid:
            e["id"] = ""
    if own:
        _write_index([e for e in data if e.get("id")])


def load(sid: str) -> dict | None:
    try:
        with gzip.open(os.path.join(paths.history_dir(), sid + ".json.gz"), "rt", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        log.exception("Análisis del historial ilegible: %s", sid)
        return None


def compare(old: dict, new: dict) -> list[tuple[str, int, int, int, int, int]]:
    """(carpeta, antes, ahora, diferencia, archivos antes, archivos ahora), de la que más crece a la que más baja."""
    a, b = old.get("folders", {}), new.get("folders", {})
    rows = []
    for p in set(a) | set(b):
        s0, f0 = a.get(p, [0, 0])
        s1, f1 = b.get(p, [0, 0])
        if s0 != s1 or f0 != f1:
            rows.append((p, s0, s1, s1 - s0, f0, f1))
    rows.sort(key=lambda r: -r[3])
    return rows
