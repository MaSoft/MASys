"""Aplicaciones instaladas: las del registro (para todos los usuarios, de 32 y 64 bits, y las de este usuario) y las de
la Tienda de Microsoft (Get-AppxPackage). Cada una marcada como Sistema o Usuario, con el tamaño que dice Windows y el
real medido en su carpeta."""
import json
import logging
import os
import subprocess
import winreg
from dataclasses import dataclass, field

log = logging.getLogger("msys.espacio")

UNINSTALL = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
NO_WINDOW = 0x08000000


@dataclass
class App:
    name: str
    publisher: str = ""
    version: str = ""
    source: str = "registry"          # registry | store
    scope: str = "all"                # all (todos los usuarios) | user (este usuario)
    system: bool = False
    location: str = ""
    reported: int = 0                 # bytes que dice Windows
    real: int = -1                    # bytes medidos (-1 = sin medir, -2 = sin carpeta)
    installed: str = ""               # AAAAMMDD
    uninstall: str = ""
    quiet_uninstall: str = ""
    package: str = ""                 # Tienda: PackageFullName
    key: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def kind_label(self) -> str:
        if self.system:
            return "Sistema"
        return "Tienda" if self.source == "store" else "Usuario"

    @property
    def scope_label(self) -> str:
        return "Este usuario" if self.scope == "user" else "Todos"

    @property
    def date_text(self) -> str:
        d = self.installed
        if len(d) == 8 and d.isdigit():
            return f"{d[6:8]}/{d[4:6]}/{d[0:4]}"
        return ""


SYSTEM_PUBLISHERS = ("microsoft corporation", "microsoft")
SYSTEM_NAME_HINTS = ("microsoft visual c++", "microsoft .net", "windows sdk", "windows software development kit",
                     "microsoft update health", "microsoft edge webview2", "microsoft windows desktop runtime",
                     "microsoft asp.net", "vs_", "microsoft gameinput", "windows driver package")


def _q(k, name, default=""):
    try:
        v, _t = winreg.QueryValueEx(k, name)
        return v
    except OSError:
        return default


def _registry(hive, path: str, view: int, scope: str) -> list[App]:
    out = []
    try:
        root = winreg.OpenKey(hive, path, 0, winreg.KEY_READ | view)
    except OSError:
        return out
    with root:
        i = 0
        while True:
            try:
                sub = winreg.EnumKey(root, i)
            except OSError:
                break
            i += 1
            try:
                with winreg.OpenKey(root, sub) as k:
                    name = str(_q(k, "DisplayName") or "").strip()
                    if not name:
                        continue
                    if _q(k, "ParentKeyName") or str(_q(k, "ReleaseType")).lower() in ("update", "hotfix", "security update"):
                        continue                                  # actualizaciones de otro programa
                    syscomp = int(_q(k, "SystemComponent", 0) or 0) == 1
                    if syscomp and not _q(k, "UninstallString"):
                        continue                                  # piezas internas sin desinstalar
                    pub = str(_q(k, "Publisher") or "").strip()
                    loc = str(_q(k, "InstallLocation") or "").strip().strip('"')
                    if not loc:
                        icon = str(_q(k, "DisplayIcon") or "").split(",")[0].strip().strip('"')
                        if icon.lower().endswith(".exe") and os.path.isfile(icon):
                            loc = os.path.dirname(icon)
                    est = _q(k, "EstimatedSize", 0)
                    try:
                        est = int(est) * 1024
                    except (TypeError, ValueError):
                        est = 0
                    low = name.lower()
                    system = syscomp or (pub.lower() in SYSTEM_PUBLISHERS and any(h in low for h in SYSTEM_NAME_HINTS))
                    out.append(App(name=name, publisher=pub, version=str(_q(k, "DisplayVersion") or ""),
                                   source="registry", scope=scope, system=system, location=loc if os.path.isdir(loc) else "",
                                   reported=est, installed=str(_q(k, "InstallDate") or ""),
                                   uninstall=str(_q(k, "UninstallString") or ""),
                                   quiet_uninstall=str(_q(k, "QuietUninstallString") or ""), key=sub))
            except OSError:
                continue
    return out


def registry_apps() -> list[App]:
    apps = []
    apps += _registry(winreg.HKEY_LOCAL_MACHINE, UNINSTALL, winreg.KEY_WOW64_64KEY, "all")
    apps += _registry(winreg.HKEY_LOCAL_MACHINE, UNINSTALL, winreg.KEY_WOW64_32KEY, "all")
    apps += _registry(winreg.HKEY_CURRENT_USER, UNINSTALL, 0, "user")
    # Sin repetidos (el mismo programa en las vistas de 32 y 64 bits)
    seen, res = set(), []
    for a in apps:
        k = (a.name.lower(), a.version, a.scope)
        if k in seen:
            continue
        seen.add(k)
        res.append(a)
    return res


def store_apps(timeout: int = 60) -> list[App]:
    """Apps de la Tienda del usuario. Las de sistema y los marcos (runtimes) salen como Sistema."""
    ps = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-AppxPackage | Select-Object Name,PackageFullName,Publisher,Version,InstallLocation,SignatureKind,"
          "IsFramework,NonRemovable,IsResourcePackage | ConvertTo-Json -Compress")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True,
                           timeout=timeout, creationflags=NO_WINDOW)
        raw = r.stdout.decode("utf-8", "replace").strip()
        data = json.loads(raw) if raw else []
    except (OSError, subprocess.SubprocessError, ValueError):
        log.exception("Apps de la Tienda")
        return []
    if isinstance(data, dict):
        data = [data]
    out = []
    for d in data:
        if d.get("IsResourcePackage"):
            continue
        sig = d.get("SignatureKind")
        sig_txt = {0: "None", 1: "Developer", 2: "Enterprise", 3: "Store", 4: "System"}.get(sig, str(sig))
        system = sig_txt == "System" or bool(d.get("IsFramework")) or bool(d.get("NonRemovable"))
        pub = str(d.get("Publisher") or "")
        cn = pub.split(",")[0].replace("CN=", "").strip()
        out.append(App(name=_nice_store_name(str(d.get("Name") or "")), publisher=cn, version=str(d.get("Version") or ""),
                       source="store", scope="user", system=system, location=str(d.get("InstallLocation") or ""),
                       package=str(d.get("PackageFullName") or ""), extra={"raw": d.get("Name")}))
    return out


def _nice_store_name(n: str) -> str:
    """«Microsoft.WindowsCalculator» → «Windows Calculator»."""
    base = n.split(".", 1)[1] if "." in n and n.split(".", 1)[0][:1].isupper() else n
    out = ""
    for i, ch in enumerate(base):
        if i and ch.isupper() and (base[i - 1].islower()):
            out += " "
        out += ch
    return out.replace(".", " ").strip() or n


def all_apps(include_store: bool = True) -> list[App]:
    apps = registry_apps()
    if include_store:
        apps += store_apps()
    apps.sort(key=lambda a: a.name.lower())
    return apps


def folder_size(path: str, stop=None) -> int:
    """Tamaño real de la carpeta (todo lo de dentro)."""
    from .walker import long_path
    total = 0
    stack = [long_path(path)]
    while stack:
        if stop is not None and stop.is_set():
            break
        p = stack.pop()
        try:
            with os.scandir(p) as it:
                for e in it:
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if e.is_dir(follow_symlinks=False):
                        if getattr(st, "st_reparse_tag", 0) not in (0xA0000003, 0xA000000C):
                            stack.append(os.path.join(p, e.name))
                    else:
                        total += st.st_size
        except OSError:
            continue
    return total


def uninstall_command(a: App) -> list[str] | str | None:
    """Orden para desinstalar (se lanza con su propio asistente, no en silencio)."""
    if a.source == "store":
        if not a.package:
            return None
        return ["powershell", "-NoProfile", "-Command", f"Remove-AppxPackage -Package '{a.package}'"]
    cmd = a.uninstall.strip()
    return cmd or None
