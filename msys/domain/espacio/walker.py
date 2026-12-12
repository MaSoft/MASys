"""Análisis carpeta a carpeta, con varias carpetas leídas a la vez (hilos: la lectura del disco suelta el GIL).

- No entra en uniones ni vínculos simbólicos (se contarían dos veces), pero sí en las carpetas de OneDrive.
- «En disco»: tamaño redondeado al clúster; comprimidos y dispersos, el real del sistema; archivos solo en la nube, 0.
- Rutas largas: se leen con el prefijo \\\\?\\ (más de 260 caracteres).
"""
import ctypes
import logging
import os
import queue
import shutil
import stat
import threading
import time
from ctypes import wintypes

from . import kinds
from .model import BigFile, Dir, Scan, finish_totals

log = logging.getLogger("msys.espacio")

REPARSE_SKIP = {0xA0000003, 0xA000000C}          # unión (punto de montaje) y vínculo simbólico
ATTR_COMPRESSED = 0x800
ATTR_SPARSE = 0x200
ATTR_OFFLINE = 0x1000
ATTR_RECALL_OPEN = 0x40000
ATTR_RECALL_ACCESS = 0x400000
CLOUD = ATTR_OFFLINE | ATTR_RECALL_OPEN | ATTR_RECALL_ACCESS

_k32 = ctypes.WinDLL("kernel32", use_last_error=True) if os.name == "nt" else None
if _k32:
    _k32.GetCompressedFileSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    _k32.GetCompressedFileSizeW.restype = wintypes.DWORD


def long_path(p: str) -> str:
    """Ruta con \\\\?\\ para leer carpetas de más de 260 caracteres."""
    if os.name != "nt" or p.startswith("\\\\?\\"):
        return p
    p = os.path.abspath(p)
    if p.startswith("\\\\"):
        return "\\\\?\\UNC\\" + p[2:]
    return "\\\\?\\" + p


def short_path(p: str) -> str:
    if p.startswith("\\\\?\\UNC\\"):
        return "\\\\" + p[8:]
    if p.startswith("\\\\?\\"):
        return p[4:]
    return p


def real_name(path: str) -> str:
    """Ruta con los nombres largos de verdad (los nombres cortos con «~1» pasan a los de verdad): la tabla de la
    unidad solo guarda los nombres largos."""
    p = os.path.abspath(path)
    if not _k32:
        return p
    try:
        buf = ctypes.create_unicode_buffer(32768)
        n = _k32.GetLongPathNameW(p, buf, 32768)
        if 0 < n < 32768:
            return buf.value
    except Exception:
        pass
    return p


def cluster_size(path: str) -> int:
    if not _k32:
        return 4096
    root = os.path.splitdrive(os.path.abspath(path))[0] + "\\"
    if root.startswith("\\\\") and not root.endswith("\\\\"):
        root = root.rstrip("\\") + "\\"
    spc, bps, free, total = wintypes.DWORD(), wintypes.DWORD(), wintypes.DWORD(), wintypes.DWORD()
    try:
        if _k32.GetDiskFreeSpaceW(root, ctypes.byref(spc), ctypes.byref(bps), ctypes.byref(free), ctypes.byref(total)):
            return max(512, spc.value * bps.value)
    except Exception:
        pass
    return 4096


def compressed_size(path: str) -> int | None:
    if not _k32:
        return None
    hi = wintypes.DWORD()
    lo = _k32.GetCompressedFileSizeW(path, ctypes.byref(hi))
    if lo == 0xFFFFFFFF and ctypes.get_last_error() != 0:
        return None
    return (hi.value << 32) + lo


def allocated(size: int, attrs: int, cluster: int, full_path: str | None = None) -> int:
    if size == 0 or attrs & CLOUD:
        return 0
    if attrs & (ATTR_COMPRESSED | ATTR_SPARSE) and full_path:
        real = compressed_size(full_path)
        if real is not None:
            return (real + cluster - 1) // cluster * cluster
    return (size + cluster - 1) // cluster * cluster


class Walker:
    """walk(path) -> Scan. progress(files, bytes, dirs, ruta) se llama desde los hilos cada ~0,2 s."""

    def __init__(self, threads: int = 8, big_min: int = 1 << 20, progress=None, stop: threading.Event | None = None):
        self.threads = max(1, min(32, int(threads)))
        self.big_min = max(0, int(big_min))
        self.progress = progress
        self.stop = stop or threading.Event()
        self._lock = threading.Lock()
        self._files = 0
        self._bytes = 0
        self._dirs = 0
        self._last = 0.0
        self._current = ""

    def walk(self, path: str) -> Scan:
        path = real_name(os.path.abspath(path))
        scan = Scan(path, "folders")
        scan.big_min = self.big_min
        scan.cluster = cluster = cluster_size(path)
        try:
            du = shutil.disk_usage(path)
            scan.disk_total, scan.disk_free = du.total, du.free
        except OSError:
            pass
        name = path if os.path.dirname(path) == path else path
        root = Dir(name, None)
        try:
            root.mtime = os.stat(path).st_mtime
        except OSError:
            pass
        scan.root = root
        q: queue.Queue = queue.Queue()
        q.put((root, long_path(path)))
        locals_: list[tuple[dict, list, list, int]] = []

        def worker():
            ext: dict[str, list[int]] = {}
            big: list[BigFile] = []
            kfiles = [0] * kinds.N
            denied = 0
            while True:
                try:
                    item = q.get(timeout=0.1)
                except queue.Empty:
                    if self.stop.is_set() or q.unfinished_tasks == 0:
                        break
                    continue
                if item is None:
                    q.task_done()
                    break
                d, p = item
                try:
                    if not self.stop.is_set():
                        denied += self._read_dir(d, p, q, cluster, ext, big, kfiles)
                finally:
                    q.task_done()
            with self._lock:
                locals_.append((ext, big, kfiles, denied))

        ts = [threading.Thread(target=worker, daemon=True, name=f"espacio-walk-{i}") for i in range(self.threads)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        # Unir lo de cada hilo
        for ext, big, kfiles, denied in locals_:
            for e, (n, b) in ext.items():
                cur = scan.ext.setdefault(e, [0, 0])
                cur[0] += n
                cur[1] += b
            scan.big.extend(big)
            for i in range(kinds.N):
                scan.kind_files[i] += kfiles[i]
            scan.denied += denied
        scan.big.sort(key=lambda b: -b.size)
        finish_totals(root)
        scan.stopped = self.stop.is_set()
        scan.finished = time.time()
        self._emit(True)
        return scan

    def _read_dir(self, d: Dir, p: str, q: queue.Queue, cluster: int, ext: dict, big: list, kfiles: list) -> int:
        nfiles = nbytes = 0
        try:
            it = os.scandir(p)
        except (PermissionError, FileNotFoundError, NotADirectoryError, OSError):
            d.denied = True
            return 1
        kb = d.kind
        mt = d.mtime
        with it:
            for e in it:
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                attrs = getattr(st, "st_file_attributes", 0)
                if stat.S_ISDIR(st.st_mode):
                    if getattr(st, "st_reparse_tag", 0) in REPARSE_SKIP:
                        continue
                    c = Dir(e.name, d)
                    c.mtime = st.st_mtime
                    d.children.append(c)
                    q.put((c, os.path.join(p, e.name)))
                    continue
                if getattr(st, "st_reparse_tag", 0) == 0xA000000C:          # vínculo simbólico a un archivo
                    continue
                size = st.st_size
                al = allocated(size, attrs, cluster, os.path.join(p, e.name) if attrs & (ATTR_COMPRESSED | ATTR_SPARSE) else None)
                d.own_size += size
                d.own_alloc += al
                d.own_files += 1
                if st.st_mtime > mt:
                    mt = st.st_mtime
                name = e.name
                k = kinds.kind_of(name)
                kb[k] += size
                kfiles[k] += 1
                x = kinds.ext_of(name)
                cur = ext.get(x)
                if cur is None:
                    ext[x] = [1, size]
                else:
                    cur[0] += 1
                    cur[1] += size
                if size >= self.big_min:
                    big.append(BigFile(d, name, size, al, st.st_mtime))
                nfiles += 1
                nbytes += size
        d.mtime = mt
        with self._lock:
            self._files += nfiles
            self._bytes += nbytes
            self._dirs += 1
            self._current = p
        self._emit()
        return 0

    def _emit(self, force: bool = False):
        if not self.progress:
            return
        now = time.monotonic()
        if not force and now - self._last < 0.2:
            return
        self._last = now
        try:
            self.progress(self._files, self._bytes, self._dirs, short_path(self._current))
        except Exception:
            log.exception("Aviso de avance")


def list_files(path: str, cluster: int) -> list[tuple[str, int, int, float, int]]:
    """Archivos sueltos de una carpeta (nombre, tamaño, en disco, fecha, atributos), para el árbol y el mapa."""
    out = []
    try:
        with os.scandir(long_path(path)) as it:
            for e in it:
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISDIR(st.st_mode) or getattr(st, "st_reparse_tag", 0) == 0xA000000C:
                    continue
                attrs = getattr(st, "st_file_attributes", 0)
                al = allocated(st.st_size, attrs, cluster, os.path.join(long_path(path), e.name) if attrs & (ATTR_COMPRESSED | ATTR_SPARSE) else None)
                out.append((e.name, st.st_size, al, st.st_mtime, attrs))
    except OSError:
        pass
    return out


def collect_files(path: str, min_size: int, threads: int = 8, stop: threading.Event | None = None,
                  progress=None) -> list[tuple[str, int, float]]:
    """Todos los archivos desde min_size (ruta, tamaño, fecha) — para Repetidos. Sin archivos solo en la nube
    (leerlos los descargaría)."""
    stop = stop or threading.Event()
    out: list[tuple[str, int, float]] = []
    lock = threading.Lock()
    q: queue.Queue = queue.Queue()
    q.put(long_path(os.path.abspath(path)))
    count = [0, time.monotonic()]

    def worker():
        mine = []
        while True:
            try:
                p = q.get(timeout=0.1)
            except queue.Empty:
                if stop.is_set() or q.unfinished_tasks == 0:
                    break
                continue
            try:
                if stop.is_set():
                    continue
                with os.scandir(p) as it:
                    for e in it:
                        try:
                            st = e.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if stat.S_ISDIR(st.st_mode):
                            if getattr(st, "st_reparse_tag", 0) not in REPARSE_SKIP:
                                q.put(os.path.join(p, e.name))
                            continue
                        attrs = getattr(st, "st_file_attributes", 0)
                        if st.st_size >= min_size and st.st_size > 0 and not attrs & CLOUD and \
                                getattr(st, "st_reparse_tag", 0) != 0xA000000C:
                            mine.append((short_path(os.path.join(p, e.name)), st.st_size, st.st_mtime))
            except OSError:
                pass
            finally:
                q.task_done()
                if progress:
                    with lock:
                        count[0] += 1
                        if time.monotonic() - count[1] > 0.25:
                            count[1] = time.monotonic()
                            try:
                                progress(count[0], short_path(p))
                            except Exception:
                                pass
        with lock:
            out.extend(mine)

    ts = [threading.Thread(target=worker, daemon=True) for _ in range(max(1, threads))]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    return out
