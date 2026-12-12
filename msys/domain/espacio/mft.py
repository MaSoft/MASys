"""Análisis rápido de una unidad NTFS leyendo su tabla de archivos ($MFT) directamente, como TreeSize.

Necesita permisos de administrador (se abre la unidad entera, solo para leer). Si algo no cuadra (no es NTFS, sin
permiso, la tabla tiene una lista de atributos propia…) se lanza MftError y se analiza carpeta a carpeta.

Formato (documentación pública de NTFS, p. ej. el proyecto Linux-NTFS):
- Sector de arranque: bytes por sector (0x0B), sectores por clúster (0x0D), clúster de $MFT (0x30), tamaño del registro
  (0x40, con signo: negativo = 2^-n bytes).
- Registro «FILE»: matriz de corrección (desplazamiento 0x04, número 0x06), primer atributo (0x14), banderas (0x16:
  1 en uso, 2 carpeta), registro base (0x20).
- Atributos: 0x10 información estándar (fecha de cambio en +8), 0x20 lista de atributos, 0x30 nombre (padre, espacio
  de nombres: 2 = nombre corto DOS, que se ignora), 0x80 datos (el sin nombre: residente = tamaño del valor; no
  residente desde el VCN 0 = tamaño real en +0x30, ocupado en +0x28 o, si está comprimido o es disperso, en +0x40).
"""
import logging
import os
import struct
import threading
import time
from array import array

from . import kinds
from .model import BigFile, Dir, Scan, finish_totals

log = logging.getLogger("msys.espacio")

ROOT_RECORD = 5
EPOCH = 116444736000000000
MASK48 = 0xFFFFFFFFFFFF
CHUNK = 4 << 20


class MftError(Exception):
    pass


_u16 = struct.Struct("<H").unpack_from
_u32 = struct.Struct("<I").unpack_from
_u64 = struct.Struct("<Q").unpack_from
_hdr = struct.Struct("<4sHH8x4xHHIIQ").unpack_from     # firma, usa_off, usa_n, seq, attr_off, flags, used, alloc, base


def volume_of(path: str) -> str | None:
    """«C:» si la ruta es de una unidad local con letra; None si es de red."""
    drive = os.path.splitdrive(os.path.abspath(path))[0]
    if len(drive) == 2 and drive[1] == ":":
        return drive.upper()
    return None


def filesystem(drive: str) -> str:
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(64)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(drive + "\\", None, 0, None, None, None, buf, 64)
        return buf.value if ok else ""
    except Exception:
        return ""


def is_admin() -> bool:
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def can_use(path: str) -> bool:
    d = volume_of(path)
    return bool(d) and is_admin() and filesystem(d) == "NTFS"


def _runs(rec: bytes | bytearray | memoryview, off: int) -> list[tuple[int, int]]:
    """Lista de tramos (clúster inicial, clústeres) de un atributo no residente. Tramo disperso = clúster -1."""
    out, lcn = [], 0
    while True:
        h = rec[off]
        if h == 0:
            break
        nl, no = h & 0x0F, h >> 4
        off += 1
        length = int.from_bytes(rec[off:off + nl], "little")
        off += nl
        if no:
            delta = int.from_bytes(rec[off:off + no], "little", signed=True)
            lcn += delta
            out.append((lcn, length))
        else:
            out.append((-1, length))
        off += no
    return out


def _fixup(buf: bytearray, base: int, rec_size: int) -> bool:
    usa_off = _u16(buf, base + 4)[0]
    usa_n = _u16(buf, base + 6)[0]
    if usa_n < 2:
        return True
    check = buf[base + usa_off:base + usa_off + 2]
    for i in range(1, usa_n):
        end = base + i * 512 - 2
        if end + 2 > base + rec_size:
            break
        if buf[end:end + 2] != check:
            return False
        p = base + usa_off + 2 * i
        buf[end:end + 2] = buf[p:p + 2]
    return True


class MftReader:
    def __init__(self, drive: str, progress=None, stop: threading.Event | None = None, big_min: int = 1 << 20):
        self.drive = drive.rstrip("\\").upper()
        self.progress = progress
        self.stop = stop or threading.Event()
        self.big_min = big_min

    # ------------------------------------------------------------------------------ lectura de la unidad
    def _open(self):
        try:
            return open("\\\\.\\" + self.drive, "rb", buffering=0)
        except PermissionError as e:
            raise MftError("Sin permiso para leer la unidad (hace falta administrador)") from e
        except OSError as e:
            raise MftError(f"No se pudo abrir la unidad: {e}") from e

    def _read(self, f, offset: int, length: int) -> bytearray:
        f.seek(offset)
        buf = bytearray(length)
        mv = memoryview(buf)
        got = 0
        while got < length:
            n = f.readinto(mv[got:])
            if not n:
                break
            got += n
        if got < length:
            raise MftError("Lectura corta de la unidad")
        return buf

    # ------------------------------------------------------------------------------ análisis
    def scan(self, root_path: str) -> Scan:
        t0 = time.time()
        with self._open() as f:
            boot = self._read(f, 0, 512)
            if boot[3:11] != b"NTFS    ":
                raise MftError("La unidad no es NTFS")
            bps = _u16(boot, 0x0B)[0]
            spc = boot[0x0D]
            if spc > 0x80:                       # sectores por clúster en forma 2^(256-n)
                spc = 1 << (256 - spc)
            cluster = bps * spc
            mft_lcn = _u64(boot, 0x30)[0]
            cpr = struct.unpack_from("<b", boot, 0x40)[0]
            rec_size = (1 << -cpr) if cpr < 0 else cpr * cluster
            if bps < 512 or cluster < 512 or rec_size < 512 or rec_size > 65536:
                raise MftError("Sector de arranque raro")
            first = self._read(f, mft_lcn * cluster, max(rec_size, bps))
            if first[0:4] != b"FILE" or not _fixup(first, 0, rec_size):
                raise MftError("El primer registro de la tabla no es válido")
            runs, mft_size = self._mft_runs(first, rec_size)
            total = mft_size // rec_size
            data = self._parse_all(f, runs, cluster, rec_size, total)
        scan = self._build(data, root_path, cluster)
        scan.started = t0
        scan.finished = time.time()
        return scan

    def _mft_runs(self, rec: bytearray, rec_size: int):
        off = _u16(rec, 0x14)[0]
        while off + 8 <= rec_size:
            at, alen = _u32(rec, off)[0], _u32(rec, off + 4)[0]
            if at == 0xFFFFFFFF or alen == 0:
                break
            if at == 0x20:
                raise MftError("La tabla de archivos tiene lista de atributos (muy fragmentada)")
            if at == 0x80 and rec[off + 9] == 0 and rec[off + 8]:
                runs = _runs(rec, off + _u16(rec, off + 0x20)[0])
                return runs, _u64(rec, off + 0x30)[0]
            off += alen
        raise MftError("Sin datos de la tabla de archivos")

    def _parse_all(self, f, runs, cluster: int, rec_size: int, total: int):
        parent = array("q", [-1]) * total
        size = array("q", bytes(8 * total))
        alloc = array("q", bytes(8 * total))
        mtime = array("d", bytes(8 * total))
        ext_id = array("H", bytes(2 * total))
        flags = bytearray(total)               # 1 en uso, 2 carpeta, 4 tiene datos en otro registro
        names: dict[int, str] = {}             # solo carpetas, grandes y los de lista de atributos
        ext_ids: dict[str, int] = {"": 0}
        ext_list = [""]
        big_min = self.big_min
        rec_no = 0
        last = time.monotonic()
        recs_per_chunk = max(1, CHUNK // rec_size)
        u16, u32, u64, hdr = _u16, _u32, _u64, _hdr
        for lcn, clusters in runs:
            if lcn < 0:
                rec_no += clusters * cluster // rec_size
                continue
            run_recs = clusters * cluster // rec_size
            done_in_run = 0
            while done_in_run < run_recs and rec_no < total:
                if self.stop.is_set():
                    raise MftError("Parado")
                n = min(recs_per_chunk, run_recs - done_in_run, total - rec_no)
                buf = self._read(f, lcn * cluster + done_in_run * rec_size, n * rec_size)
                for i in range(n):
                    base = i * rec_size
                    r = rec_no + i
                    if buf[base:base + 4] != b"FILE":
                        continue
                    sig, usa_off, usa_n, attr_off, rflags, used, _al, base_ref = hdr(buf, base)
                    if not rflags & 1:
                        continue
                    if not _fixup(buf, base, rec_size):
                        continue
                    base_rec = base_ref & MASK48
                    target = base_rec if base_rec else r
                    if base_rec == 0:
                        flags[r] = 1 | (2 if rflags & 2 else 0)
                    off = base + attr_off
                    end = base + min(used, rec_size)
                    fname = None
                    fpar = -1
                    while off + 8 <= end:
                        at = u32(buf, off)[0]
                        if at == 0xFFFFFFFF:
                            break
                        alen = u32(buf, off + 4)[0]
                        if alen == 0 or off + alen > end:
                            break
                        if at == 0x10:
                            if not buf[off + 8]:
                                vo = u16(buf, off + 0x14)[0]
                                ft = u64(buf, off + vo + 8)[0]
                                if ft > EPOCH:
                                    mtime[target] = (ft - EPOCH) / 1e7
                        elif at == 0x20:
                            if base_rec == 0:
                                flags[r] |= 4
                        elif at == 0x30:
                            if not buf[off + 8]:
                                vo = off + u16(buf, off + 0x14)[0]
                                ns = buf[vo + 0x41]
                                if ns != 2 and fname is None:
                                    ln = buf[vo + 0x40]
                                    fname = buf[vo + 0x42:vo + 0x42 + 2 * ln].decode("utf-16-le", "replace")
                                    fpar = u64(buf, vo)[0] & MASK48
                        elif at == 0x80:
                            if buf[off + 9] == 0:              # flujo sin nombre
                                if buf[off + 8]:
                                    if u64(buf, off + 0x10)[0] == 0:
                                        aflags = u16(buf, off + 0x0C)[0]
                                        size[target] = u64(buf, off + 0x30)[0]
                                        if aflags & 0x8001 and u16(buf, off + 0x20)[0] >= 0x48:
                                            alloc[target] = u64(buf, off + 0x40)[0]
                                        else:
                                            alloc[target] = u64(buf, off + 0x28)[0]
                                else:
                                    size[target] = u32(buf, off + 0x10)[0]
                                    alloc[target] = 0
                        off += alen
                    if fname is not None:
                        if base_rec == 0 or target not in names:
                            if parent[target] == -1:
                                parent[target] = fpar
                                isdir = flags[target] & 2
                                if isdir or flags[target] & 4 or size[target] >= big_min or base_rec:
                                    names[target] = fname
                                if not isdir:
                                    x = kinds.ext_of(fname)
                                    xi = ext_ids.get(x)
                                    if xi is None:
                                        xi = ext_ids[x] = len(ext_list)
                                        ext_list.append(x)
                                    ext_id[target] = xi
                                if target == 0 or (r < 16 and not isdir):
                                    names[target] = fname
                rec_no += n
                done_in_run += n
                now = time.monotonic()
                if self.progress and now - last > 0.2:
                    last = now
                    try:
                        self.progress(rec_no, total)
                    except Exception:
                        pass
        return parent, size, alloc, mtime, ext_id, flags, names, ext_list

    def _build(self, data, root_path: str, cluster: int) -> Scan:
        parent, size, alloc, mtime, ext_id, flags, names, ext_list = data
        total = len(flags)
        scan = Scan(root_path, "mft")
        scan.cluster = cluster
        scan.big_min = self.big_min
        root = Dir(self.drive + "\\", None)
        root.mtime = mtime[ROOT_RECORD]
        nodes: dict[int, Dir] = {ROOT_RECORD: root}
        # Carpetas
        for r in range(total):
            fl = flags[r]
            if fl & 3 == 3 and r != ROOT_RECORD and r in names:
                d = Dir(names[r], None)
                d.mtime = mtime[r]
                nodes[r] = d
        orphan = 0
        for r, d in nodes.items():
            if r == ROOT_RECORD:
                continue
            p = nodes.get(parent[r])
            if p is None or p is d:
                orphan += 1
                continue
            d.parent = p
            p.children.append(d)
        # Quitar los que no llegan a la raíz (huérfanos y sus hijos)
        reach = set()
        stack = [root]
        while stack:
            n = stack.pop()
            reach.add(id(n))
            stack.extend(n.children)
        # Subcarpeta pedida: se corta el árbol ahí
        from .walker import real_name
        root_path = real_name(root_path)
        want = os.path.normcase(os.path.normpath(root_path))
        top = root
        if want.rstrip("\\") != os.path.normcase(self.drive):
            rest = want[len(self.drive) + 1:].split("\\")
            for part in rest:
                top = next((c for c in top.children if c.name.lower() == part), None)
                if top is None:
                    raise MftError("La carpeta no está en la tabla de la unidad")
        inside = None
        if top is not root:
            inside = set()
            stack = [top]
            while stack:
                n = stack.pop()
                inside.add(id(n))
                stack.extend(n.children)
        # Archivos
        kf = scan.kind_files
        ext = scan.ext
        big = scan.big
        big_min = self.big_min
        kind_of_ext = [kinds.EXT_KIND.get(x, kinds.OTHER) for x in ext_list]
        ext_acc = [[0, 0] for _ in ext_list]
        for r in range(total):
            fl = flags[r]
            if fl & 3 != 1:
                continue
            d = nodes.get(parent[r])
            if d is None or id(d) not in reach or (inside is not None and id(d) not in inside):
                continue
            s = size[r]
            a = alloc[r]
            d.own_size += s
            d.own_alloc += a
            d.own_files += 1
            if mtime[r] > d.mtime:
                d.mtime = mtime[r]
            xi = ext_id[r]
            k = kind_of_ext[xi]
            d.kind[k] += s
            kf[k] += 1
            acc = ext_acc[xi]
            acc[0] += 1
            acc[1] += s
            if s >= big_min and r in names:
                big.append(BigFile(d, names[r], s, a, mtime[r]))
        for xi, (n, b) in enumerate(ext_acc):
            if n:
                ext[ext_list[xi]] = [n, b]
        if top is not root:
            top.parent = None
            top.name = os.path.normpath(root_path)
        scan.root = top
        finish_totals(top)
        big.sort(key=lambda b: -b.size)
        try:
            import shutil
            du = shutil.disk_usage(self.drive + "\\")
            scan.disk_total, scan.disk_free = du.total, du.free
        except OSError:
            pass
        if orphan:
            log.info("Tabla de %s: %d carpetas sin padre (se ignoran)", self.drive, orphan)
        return scan
