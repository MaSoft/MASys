"""Resultado de un análisis: árbol de CARPETAS (los archivos sueltos no se guardan, se leen al abrir una carpeta),
con totales por carpeta, reparto por tipo de archivo, archivos grandes y estadísticas por extensión.

Así un disco con millones de archivos cabe en memoria: solo hay un objeto por carpeta."""
import os
import time
from array import array

from . import kinds


class Dir:
    __slots__ = ("name", "parent", "children", "size", "alloc", "files", "dirs", "mtime", "kind", "own_size",
                 "own_alloc", "own_files", "denied", "__weakref__")

    def __init__(self, name: str, parent: "Dir | None"):
        self.name = name
        self.parent = parent
        self.children: list[Dir] = []
        self.size = 0           # bytes (con subcarpetas)
        self.alloc = 0          # ocupado en el disco (con subcarpetas)
        self.files = 0          # archivos (con subcarpetas)
        self.dirs = 0           # carpetas dentro (con subcarpetas)
        self.mtime = 0.0        # último cambio de algo de dentro
        self.kind = array("q", bytes(8 * kinds.N))      # bytes por tipo de archivo (con subcarpetas)
        self.own_size = 0       # archivos de esta carpeta (sin subcarpetas)
        self.own_alloc = 0
        self.own_files = 0
        self.denied = False     # no se pudo leer (sin permiso)

    def path(self) -> str:
        parts = []
        n = self
        while n is not None:
            parts.append(n.name)
            n = n.parent
        parts.reverse()
        root = parts[0]
        if len(parts) == 1:
            return root
        return os.path.join(root, *parts[1:])

    def depth(self) -> int:
        d, n = 0, self.parent
        while n is not None:
            d += 1
            n = n.parent
        return d

    def main_kind(self) -> int:
        k = self.kind
        best, bi = -1, kinds.OTHER
        for i in range(kinds.N):
            if k[i] > best:
                best, bi = k[i], i
        return bi

    def __repr__(self):
        return f"<Dir {self.name} {self.size}>"


class BigFile:
    __slots__ = ("dir", "name", "size", "alloc", "mtime", "kind")

    def __init__(self, d: Dir, name: str, size: int, alloc: int, mtime: float):
        self.dir = d
        self.name = name
        self.size = size
        self.alloc = alloc
        self.mtime = mtime
        self.kind = kinds.kind_of(name)

    def path(self) -> str:
        return os.path.join(self.dir.path(), self.name)


class Scan:
    """Un análisis terminado (o parado)."""

    def __init__(self, root_path: str, method: str):
        self.root_path = root_path
        self.method = method                     # "mft" (tabla del disco) | "folders" (carpeta a carpeta)
        self.root: Dir | None = None
        self.big: list[BigFile] = []
        self.ext: dict[str, list[int]] = {}      # extensión -> [archivos, bytes]
        self.kind_files = [0] * kinds.N          # archivos por tipo
        self.big_min = 0
        self.started = time.time()
        self.finished = 0.0
        self.stopped = False
        self.denied = 0                          # carpetas sin permiso
        self.cluster = 4096
        self.disk_total = 0
        self.disk_free = 0

    @property
    def seconds(self) -> float:
        return max(0.0, (self.finished or time.time()) - self.started)

    def find(self, path: str) -> Dir | None:
        """Carpeta del árbol por su ruta (None si no está)."""
        if self.root is None:
            return None
        from .walker import real_name
        rp = os.path.normcase(os.path.normpath(self.root.path()))
        p = os.path.normcase(os.path.normpath(real_name(path) if os.path.exists(path) else path))
        if p == rp:
            return self.root
        if not p.startswith(rp.rstrip("\\") + "\\"):
            return None
        rest = p[len(rp.rstrip("\\")) + 1:].split("\\")
        n = self.root
        for part in rest:
            n = next((c for c in n.children if c.name.lower() == part), None)
            if n is None:
                return None
        return n


def finish_totals(root: Dir):
    """Suma de abajo arriba (sin recursión: hay árboles muy hondos)."""
    order: list[Dir] = []
    stack = [root]
    while stack:
        n = stack.pop()
        order.append(n)
        stack.extend(n.children)
    for n in reversed(order):
        size, alloc, files, dirs, mt = n.own_size, n.own_alloc, n.own_files, len(n.children), n.mtime
        k = n.kind
        for c in n.children:
            size += c.size
            alloc += c.alloc
            files += c.files
            dirs += c.dirs
            if c.mtime > mt:
                mt = c.mtime
            ck = c.kind
            for i in range(kinds.N):
                k[i] += ck[i]
        n.size, n.alloc, n.files, n.dirs, n.mtime = size, alloc, files, dirs, mt


def remove_from_totals(d: Dir, size: int, alloc: int, files: int, dirs: int, kind_bytes: list[int] | None = None):
    """Tras borrar algo: se resta en la carpeta y en todas las de arriba."""
    n = d
    while n is not None:
        n.size = max(0, n.size - size)
        n.alloc = max(0, n.alloc - alloc)
        n.files = max(0, n.files - files)
        n.dirs = max(0, n.dirs - dirs)
        if kind_bytes:
            for i, v in enumerate(kind_bytes):
                n.kind[i] = max(0, n.kind[i] - v)
        n = n.parent


def detach(scan: Scan, d: Dir):
    """Quita una carpeta borrada del árbol (y sus archivos grandes de la lista)."""
    p = d.parent
    if p is None:
        return
    remove_from_totals(p, d.size, d.alloc, d.files, d.dirs + 1, list(d.kind))
    try:
        p.children.remove(d)
    except ValueError:
        pass
    inside = set()
    stack = [d]
    while stack:
        n = stack.pop()
        inside.add(id(n))
        stack.extend(n.children)
    scan.big = [b for b in scan.big if id(b.dir) not in inside]
