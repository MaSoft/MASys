"""Archivos repetidos: mismo tamaño → mismo principio y final (64 KB) → mismo contenido entero (BLAKE2b).
Así solo se lee entero lo que de verdad puede estar repetido. Los vínculos al mismo archivo (mismo número de archivo)
no cuentan: borrar uno no libera nada."""
import hashlib
import logging
import os
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

log = logging.getLogger("msys.espacio")

EDGE = 64 * 1024
BLOCK = 1 << 20


class Group:
    __slots__ = ("size", "digest", "files")

    def __init__(self, size: int, digest: str, files: list[tuple[str, float]]):
        self.size = size
        self.digest = digest
        self.files = files            # (ruta, fecha)

    @property
    def wasted(self) -> int:
        return self.size * (len(self.files) - 1)


def _edges(path: str, size: int) -> bytes | None:
    try:
        with open(path, "rb") as f:
            a = f.read(EDGE)
            if size > 2 * EDGE:
                f.seek(size - EDGE)
                a += f.read(EDGE)
            elif size > EDGE:
                a += f.read()
        return hashlib.blake2b(a, digest_size=16).digest()
    except OSError:
        return None


def _full(path: str, stop: threading.Event, counter) -> bytes | None:
    h = hashlib.blake2b(digest_size=20)
    try:
        with open(path, "rb") as f:
            while True:
                if stop.is_set():
                    return None
                b = f.read(BLOCK)
                if not b:
                    break
                h.update(b)
                counter(len(b))
        return h.digest()
    except OSError:
        return None


def _file_id(path: str):
    try:
        st = os.stat(path)
        return (st.st_dev, st.st_ino) if st.st_ino else None
    except OSError:
        return None


def find(files: list[tuple[str, int, float]], same_name: bool = False, stop: threading.Event | None = None,
         progress=None, threads: int = 4) -> list[Group]:
    """files: (ruta, tamaño, fecha). progress(fase, hecho, total) con fase 1 = principio y final, 2 = contenido."""
    stop = stop or threading.Event()
    by: dict = defaultdict(list)
    for p, s, m in files:
        if s <= 0:
            continue
        key = (s, os.path.basename(p).lower()) if same_name else (s,)
        by[key].append((p, s, m))
    cands = [v for v in by.values() if len(v) > 1]
    # Fuera los vínculos al mismo archivo
    clean = []
    for v in cands:
        seen, keep = set(), []
        for item in v:
            fid = _file_id(item[0])
            if fid is not None and fid in seen:
                continue
            if fid is not None:
                seen.add(fid)
            keep.append(item)
        if len(keep) > 1:
            clean.append(keep)
    # Fase 1: principio y final
    flat = [(k, item) for k, v in enumerate(clean) for item in v]
    total1 = len(flat)
    done = [0]
    lock = threading.Lock()

    def edge_job(arg):
        k, (p, s, m) = arg
        if stop.is_set():
            return k, p, s, m, None
        d = _edges(p, s)
        with lock:
            done[0] += 1
            if progress and done[0] % 50 == 0:
                progress(1, done[0], total1)
        return k, p, s, m, d

    stage2: dict = defaultdict(list)
    with ThreadPoolExecutor(max_workers=threads) as ex:
        for k, p, s, m, d in ex.map(edge_job, flat):
            if d is not None:
                stage2[(k, d)].append((p, s, m))
    if stop.is_set():
        return []
    groups2 = [v for v in stage2.values() if len(v) > 1]
    # Fase 2: contenido entero (los de 128 KB o menos ya se han leído enteros)
    need = [(i, item) for i, v in enumerate(groups2) if v[0][1] > 2 * EDGE for item in v]
    total2 = sum(item[1] for _i, item in need)
    read = [0]

    def count(n):
        with lock:
            read[0] += n
            if progress and read[0] % (32 * BLOCK) < n:
                progress(2, read[0], total2)

    def full_job(arg):
        i, (p, s, m) = arg
        return i, p, s, m, _full(p, stop, count)

    stage3: dict = defaultdict(list)
    with ThreadPoolExecutor(max_workers=threads) as ex:
        for i, p, s, m, d in ex.map(full_job, need):
            if d is not None:
                stage3[(i, d)].append((p, s, m))
    if stop.is_set():
        return []
    out = []
    for i, v in enumerate(groups2):
        if v[0][1] <= 2 * EDGE:
            out.append(Group(v[0][1], "", [(p, m) for p, _s, m in v]))
    for (_i, d), v in stage3.items():
        if len(v) > 1:
            out.append(Group(v[0][1], d.hex(), [(p, m) for p, _s, m in v]))
    for g in out:
        g.files.sort(key=lambda x: (x[1], x[0].lower()))
    out.sort(key=lambda g: -g.wasted)
    if progress:
        progress(2, total2, total2)
    return out


def keep_index(g: Group, rule: str, folder: str = "") -> int:
    """Cuál se conserva: la más antigua, la más nueva o la que está en la carpeta preferida (si no hay, la más antigua)."""
    if rule == "newest":
        return max(range(len(g.files)), key=lambda i: (g.files[i][1], -len(g.files[i][0])))
    if rule == "folder" and folder:
        f = os.path.normcase(os.path.normpath(folder)).rstrip("\\") + "\\"
        for i, (p, _m) in enumerate(g.files):
            if os.path.normcase(p).startswith(f):
                return i
    return min(range(len(g.files)), key=lambda i: (g.files[i][1], len(g.files[i][0]), g.files[i][0].lower()))
