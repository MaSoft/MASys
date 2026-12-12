"""Unidades del equipo: locales, extraíbles y de red, con nombre, sistema de archivos, total y libre."""
import ctypes
import os
import shutil
import string
from dataclasses import dataclass

TYPES = {2: "removable", 3: "fixed", 4: "network", 5: "cdrom", 6: "ram"}


@dataclass
class Drive:
    root: str                 # «C:\»
    label: str
    fs: str
    kind: str                 # fixed | removable | network | cdrom | ram
    total: int
    free: int
    remote: str = ""          # unidad de red: \\servidor\recurso

    @property
    def used(self) -> int:
        return max(0, self.total - self.free)

    @property
    def title(self) -> str:
        letter = self.root.rstrip("\\")
        name = self.label or {"fixed": "Disco local", "removable": "Extraíble", "network": "Unidad de red",
                              "cdrom": "Unidad de CD/DVD", "ram": "Disco en memoria"}.get(self.kind, "Unidad")
        return f"{name} ({letter})"

    @property
    def kind_label(self) -> str:
        return {"fixed": "Disco local", "removable": "Extraíble", "network": "Red", "cdrom": "CD/DVD",
                "ram": "Memoria"}.get(self.kind, "Unidad")


def _volume(root: str) -> tuple[str, str]:
    label = ctypes.create_unicode_buffer(261)
    fs = ctypes.create_unicode_buffer(64)
    try:
        if ctypes.windll.kernel32.GetVolumeInformationW(root, label, 261, None, None, None, fs, 64):
            return label.value, fs.value
    except Exception:
        pass
    return "", ""


def _remote(letter: str) -> str:
    buf = ctypes.create_unicode_buffer(1024)
    size = ctypes.c_ulong(1024)
    try:
        if ctypes.windll.mpr.WNetGetConnectionW(letter, buf, ctypes.byref(size)) == 0:
            return buf.value
    except Exception:
        pass
    return ""


def list_drives() -> list[Drive]:
    out = []
    try:
        mask = ctypes.windll.kernel32.GetLogicalDrives()
    except Exception:
        mask = 0
    errmode = ctypes.windll.kernel32.SetErrorMode(1)      # sin «Inserte un disco» en lectores vacíos
    try:
        for i, letter in enumerate(string.ascii_uppercase):
            if not mask & (1 << i):
                continue
            root = letter + ":\\"
            t = TYPES.get(ctypes.windll.kernel32.GetDriveTypeW(root), "")
            if not t:
                continue
            label, fs = _volume(root)
            try:
                du = shutil.disk_usage(root)
                total, free = du.total, du.free
            except OSError:
                if t in ("cdrom", "removable"):
                    continue                              # sin disco dentro
                total = free = 0
            out.append(Drive(root, label, fs, t, total, free, _remote(letter + ":") if t == "network" else ""))
    finally:
        ctypes.windll.kernel32.SetErrorMode(errmode)
    return out


def usage(path: str) -> tuple[int, int]:
    try:
        du = shutil.disk_usage(path)
        return du.total, du.free
    except OSError:
        return 0, 0


def is_drive_root(path: str) -> bool:
    p = os.path.abspath(path)
    return os.path.dirname(p) == p
