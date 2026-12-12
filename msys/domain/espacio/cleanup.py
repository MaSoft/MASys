"""Limpieza: temporales (de este y de los demás usuarios), cachés de navegadores y de apps, Papeleras, restos de Windows
Update y de actualizaciones de Windows, Windows.old, volcados, registros CBS antiguos, Prefetch (solo SSD), caché de
instaladores, miniaturas, hibernación, versiones antiguas de controladores y copias antiguas de Windows Update (DISM).

Lo que se puede quitar se toma de MANTENIMIENTO V2 (Start-DiskCleanup), con las rutas reales de los restos de
actualización ($WINDOWS.~BT, $WINDOWS.~WS y $GetCurrent están en la raíz de la unidad, no dentro de Windows).

Antes de limpiar se mide. Los archivos van a la Papelera o se borran (lo elige el usuario); lo que no son archivos
sueltos (hibernación, controladores, DISM, Windows.old, Papeleras) solo con «Borrar definitivamente»: mandarlo a la
Papelera no tiene sentido o no libera nada. Lo que está en uso se salta (se cuenta)."""
import ctypes
import glob
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, field

log = logging.getLogger("msys.espacio")
NO_WINDOW = 0x08000000
DAY = 86400
CBS_DAYS = 180                      # registros CBS archivados: los de más de 180 días (igual que MANTENIMIENTO V2)


@dataclass
class Item:
    id: str
    name: str
    detail: str
    icon: str
    admin: bool = False
    special: str = ""                 # recycle | recycle_all | hiber | drivers | winold | dism | dism_reset
    temp: bool = False                # se aplica «solo lo de más de un día»
    older_days: int = 0               # solo lo de más de N días siempre (registros CBS)
    delete_only: bool = False         # solo con «Borrar definitivamente»
    default: bool = True              # marcado de serie
    unavailable: str = ""             # motivo por el que no se puede (Prefetch en disco duro, hibernación apagada…)
    size: int = -1                    # medido (-1 = sin medir)
    count: int = 0
    targets: list = field(default_factory=list)
    extra: list = field(default_factory=list)      # controladores: [(oemNN.inf, carpeta, tamaño)]


def _env(n: str) -> str:
    return os.environ.get(n, "")


def _run(cmd: list[str], timeout: float = 120) -> subprocess.CompletedProcess:
    """Orden del sistema sin ventana. Nunca lanza: un fallo vuelve con returncode distinto de 0."""
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
    except Exception as e:                      # noqa: BLE001 — se informa en el registro de pasos
        return subprocess.CompletedProcess(cmd, 1, b"", str(e).encode("utf-8", "replace"))


def _text(b: bytes) -> str:
    for enc in ("utf-8", "cp850", "cp1252"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("latin-1", "replace")


def _change(cmd: list[str], timeout: float = 120) -> subprocess.CompletedProcess:
    """Orden que CAMBIA el equipo (powercfg, pnputil, takeown, icacls, attrib). Aparte para que las pruebas la bloqueen."""
    return _run(cmd, timeout)


def _ps(script: str, timeout: float = 120) -> str:
    r = _run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
              "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + script], timeout)
    return _text(r.stdout) if r.returncode == 0 else ""


def _profiles(base: str, sub: list[str]) -> list[str]:
    """Cachés de cada perfil de un navegador de Chromium (Default, Profile 1…)."""
    out = []
    if not os.path.isdir(base):
        return out
    try:
        names = os.listdir(base)
    except OSError:
        return out
    for prof in names:
        if prof == "Default" or prof.startswith("Profile ") or prof == "Guest Profile":
            for s in sub:
                p = os.path.join(base, prof, s)
                if os.path.isdir(p):
                    out.append(p)
    return out


CHROMIUM = ["Cache", "Code Cache", "GPUCache", os.path.join("Service Worker", "CacheStorage")]


def _browser_caches(local: str) -> list[str]:
    out = []
    for base in (os.path.join(local, "Google", "Chrome", "User Data"), os.path.join(local, "Microsoft", "Edge", "User Data"),
                 os.path.join(local, "BraveSoftware", "Brave-Browser", "User Data"), os.path.join(local, "Vivaldi", "User Data"),
                 os.path.join(local, "Opera Software", "Opera Stable")):
        out += _profiles(base, CHROMIUM)
    ff = os.path.join(local, "Mozilla", "Firefox", "Profiles")
    if os.path.isdir(ff):
        out += [p for p in glob.glob(os.path.join(ff, "*", "cache2")) if os.path.isdir(p)]
    inet = os.path.join(local, "Microsoft", "Windows", "INetCache")
    if os.path.isdir(inet):
        out.append(inet)
    return out


def _app_caches(local: str, roaming: str) -> list[str]:
    """Teams (clásico y nuevo), Discord y Slack: guardan cachés tan grandes como un navegador."""
    out = []
    for app in (os.path.join(roaming, "Microsoft", "Teams"), os.path.join(roaming, "discord"), os.path.join(roaming, "Slack")):
        for s in CHROMIUM:
            p = os.path.join(app, s)
            if os.path.isdir(p):
                out.append(p)
    for p in glob.glob(os.path.join(local, "Packages", "MSTeams_*", "LocalCache", "Microsoft", "MSTeams", "EBWebView", "*")):
        for s in CHROMIUM:
            q = os.path.join(p, s)
            if os.path.isdir(q):
                out.append(q)
    return out


def _other_profiles() -> list[str]:
    """Carpetas de los demás usuarios del equipo (no la de este)."""
    users = os.path.dirname(_env("USERPROFILE") or r"C:\Users\x")
    me = os.path.normcase(_env("USERPROFILE"))
    out = []
    try:
        for e in os.scandir(users):
            if e.is_dir(follow_symlinks=False) and os.path.normcase(e.path) != me and \
                    os.path.isdir(os.path.join(e.path, "AppData")):
                out.append(e.path)
    except OSError:
        pass
    return out


def _fixed_drives() -> list[str]:
    out = []
    try:
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        for i in range(26):
            if mask & (1 << i):
                root = f"{chr(65 + i)}:\\"
                if ctypes.windll.kernel32.GetDriveTypeW(root) == 3:      # DRIVE_FIXED
                    out.append(root)
    except Exception:
        log.exception("Unidades fijas")
    return out


_SID: str | None = None


def _my_sid() -> str:
    global _SID
    if _SID is None:
        r = _run(["whoami", "/user", "/fo", "csv", "/nh"], 15)
        m = re.search(r"(S-1-[\d-]+)", _text(r.stdout))
        _SID = m.group(1) if m else ""
    return _SID


def _other_recycle_bins() -> list[str]:
    mine = _my_sid()
    out = []
    for d in _fixed_drives():
        root = os.path.join(d, "$Recycle.Bin")
        try:
            for e in os.scandir(root):
                if e.is_dir(follow_symlinks=False) and e.name.startswith("S-1-") and e.name != mine:
                    out.append(e.path)
        except OSError:
            continue
    return out


_SSD: bool | None = None


def system_is_ssd() -> bool | None:
    """¿El disco de Windows es SSD? None si no se sabe. En disco duro Prefetch acelera el arranque: no se toca."""
    global _SSD
    if _SSD is None:
        letter = (_env("SystemDrive") or "C:")[0]
        out = _ps(f"$n=(Get-Partition -DriveLetter {letter} -ErrorAction Stop).DiskNumber; "
                  f"(Get-PhysicalDisk | Where-Object DeviceId -eq $n).MediaType", 40).strip()
        _SSD = True if out == "SSD" else (False if out == "HDD" else None)
    return _SSD


def hiberfil() -> str:
    return os.path.join((_env("SystemDrive") or "C:") + "\\", "hiberfil.sys")


def items() -> list[Item]:
    win = _env("SystemRoot") or r"C:\Windows"
    sysdrive = (_env("SystemDrive") or "C:") + "\\"
    local = _env("LOCALAPPDATA")
    roaming = _env("APPDATA")
    pdata = _env("ProgramData") or r"C:\ProgramData"
    temp = _env("TEMP")
    others = _other_profiles()
    other_targets = []
    for prof in others:
        ol = os.path.join(prof, "AppData", "Local")
        for p in (os.path.join(ol, "Temp"), os.path.join(prof, "AppData", "LocalLow", "Temp")):
            if os.path.isdir(p):
                other_targets.append(p)
        other_targets += _browser_caches(ol) + _app_caches(ol, os.path.join(prof, "AppData", "Roaming"))
    return [
        Item("user_temp", "Temporales del usuario", "Carpeta TEMP de este usuario", "clock", temp=True,
             targets=[t for t in {temp, os.path.join(local, "Temp"), os.path.join(os.path.dirname(local), "LocalLow", "Temp")}
                      if t and os.path.isdir(t)]),
        Item("others_temp", "Temporales y cachés de los demás usuarios",
             f"{len(others)} usuarios más: TEMP, navegadores y apps", "person",
             admin=True, temp=True, targets=other_targets,
             unavailable="" if others else "No hay otros usuarios en el equipo"),
        Item("win_temp", "Temporales de Windows", os.path.join(win, "Temp"), "clock", admin=True, temp=True,
             targets=[os.path.join(win, "Temp")]),
        Item("browsers", "Cachés de los navegadores", "Chrome, Edge, Firefox, Brave, Opera y más",
             "globe", targets=_browser_caches(local)),
        Item("apps_cache", "Cachés de Teams, Discord y Slack", "Se vuelven a crear al abrirlas", "apps",
             targets=_app_caches(local, roaming)),
        Item("recycle", "Papelera", "Lo que hay en la Papelera de todas las unidades", "erase", special="recycle",
             delete_only=True, default=False),
        Item("recycle_all", "Papeleras de los demás usuarios", "Cada usuario tiene la suya en cada unidad", "erase",
             admin=True, special="recycle_all", delete_only=True, default=False),
        Item("wu_download", "Descargas de Windows Update", "Actualizaciones ya instaladas", "download", admin=True,
             targets=[os.path.join(win, "SoftwareDistribution", "Download")]),
        Item("delivery", "Optimización de distribución", "Actualizaciones compartidas con otros equipos", "sync", admin=True,
             targets=[os.path.join(win, "ServiceProfiles", "NetworkService", "AppData", "Local", "Microsoft", "Windows",
                                   "DeliveryOptimization", "Cache")]),
        Item("upgrade", "Restos de actualizaciones de Windows", "$WINDOWS.~BT, $WINDOWS.~WS y $GetCurrent", "layers",
             admin=True, delete_only=True,
             targets=[p for p in (os.path.join(sysdrive, "$WINDOWS.~BT"), os.path.join(sysdrive, "$WINDOWS.~WS"),
                                  os.path.join(sysdrive, "$Windows.~WS"), os.path.join(sysdrive, "$GetCurrent"))]),
        Item("winold", "Windows anterior (Windows.old)", "Ya no se podrá volver a la versión anterior de Windows", "history",
             admin=True, special="winold", delete_only=True, targets=[os.path.join(sysdrive, "Windows.old")]),
        Item("evtlogs", "Registros de eventos de Windows", "Se vacían con wevtutil; los archivados se borran", "report",
             admin=True, special="evtlogs", delete_only=True, default=False,
             targets=[os.path.join(win, "System32", "winevt", "Logs")]),
        Item("dumps", "Volcados e informes de errores", "Volcados de memoria e informes de Windows",
             "warning", admin=True,
             targets=[os.path.join(win, "Minidump"), os.path.join(win, "MEMORY.DMP"), os.path.join(win, "LiveKernelReports"),
                      os.path.join(local, "CrashDumps"),
                      os.path.join(pdata, "Microsoft", "Windows", "WER", "ReportArchive"),
                      os.path.join(pdata, "Microsoft", "Windows", "WER", "ReportQueue"),
                      os.path.join(local, "Microsoft", "Windows", "WER", "ReportArchive"),
                      os.path.join(local, "Microsoft", "Windows", "WER", "ReportQueue")]),
        Item("cbs", "Registros antiguos de Windows (CBS)", f"Archivados de más de {CBS_DAYS} días; el actual no se toca",
             "document", admin=True, older_days=CBS_DAYS,
             targets=glob.glob(os.path.join(win, "Logs", "CBS", "CbsPersist_*"))),
        Item("prefetch", "Prefetch", "Solo en SSD; en disco duro se conserva", "speed",
             admin=True, targets=[os.path.join(win, "Prefetch")]),
        Item("package_cache", "Instaladores guardados (Package Cache)",
             "Algunos programas los piden al repararlos", "zip", admin=True, default=False,
             targets=[os.path.join(pdata, "Package Cache")]),
        Item("thumbs", "Miniaturas del Explorador", "Se vuelven a crear al abrir las carpetas", "photo", default=False,
             targets=glob.glob(os.path.join(local, "Microsoft", "Windows", "Explorer", "thumbcache_*.db"))),
        Item("hiber", "Hibernación (hiberfil.sys)", "Apaga la hibernación y el inicio rápido; se puede volver a encender",
             "power", admin=True, special="hiber", delete_only=True, targets=[hiberfil()]),
        Item("drivers", "Versiones antiguas de controladores", "Las superadas; las que están en uso no se tocan", "devices",
             admin=True, special="drivers", delete_only=True),
        Item("dism", "Copias antiguas de Windows Update", "Componentes sustituidos (DISM; tarda varios minutos)", "layers",
             admin=True, special="dism", delete_only=True),
        Item("dism_reset", "Copias antiguas de Windows Update (a fondo)",
             "DISM /ResetBase: libera más, pero ya no se podrán desinstalar actualizaciones", "layers",
             admin=True, special="dism_reset", delete_only=True, default=False),
    ]


# ------------------------------------------------------------------------------ medir
def _walk_size(path: str, older: float | None) -> tuple[int, int]:
    total = n = 0
    if os.path.isfile(path):
        try:
            st = os.stat(path)
            if older is None or st.st_mtime < older:
                return st.st_size, 1
        except OSError:
            pass
        return 0, 0
    stack = [path]
    while stack:
        p = stack.pop()
        try:
            with os.scandir(p) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        else:
                            st = e.stat(follow_symlinks=False)
                            if older is None or st.st_mtime < older:
                                total += st.st_size
                                n += 1
                    except OSError:
                        continue
        except OSError:
            continue
    return total, n


class _SHQUERYRBINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("i64Size", ctypes.c_longlong), ("i64NumItems", ctypes.c_longlong)]


def recycle_bin_size() -> tuple[int, int]:
    info = _SHQUERYRBINFO()
    info.cbSize = ctypes.sizeof(info)
    try:
        if ctypes.windll.shell32.SHQueryRecycleBinW(None, ctypes.byref(info)) == 0:
            return int(info.i64Size), int(info.i64NumItems)
    except Exception:
        log.exception("Tamaño de la Papelera")
    return 0, 0


def _version_key(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:4])


def old_drivers(drivers: list[dict]) -> list[tuple[str, str]]:
    """De la lista de controladores instalados ({Driver, OriginalFileName, Version, ProviderName}), los superados:
    mismo .inf original y mismo fabricante con una versión más nueva instalada. (oemNN.inf, carpeta). Pura."""
    groups: dict[tuple, list[dict]] = {}
    for d in drivers:
        orig = d.get("OriginalFileName") or ""
        pub = d.get("Driver") or ""
        if not orig or not pub.lower().startswith("oem"):
            continue
        key = (os.path.basename(orig).lower(), (d.get("ProviderName") or "").lower())
        groups.setdefault(key, []).append(d)
    out = []
    for g in groups.values():
        if len(g) < 2:
            continue
        g.sort(key=lambda d: _version_key(d.get("Version", "")), reverse=True)
        for d in g[1:]:
            out.append((d["Driver"], os.path.dirname(d["OriginalFileName"])))
    return out


def _installed_drivers() -> list[dict]:
    out = _ps("Get-WindowsDriver -Online -ErrorAction Stop | Select-Object Driver,OriginalFileName,Version,ProviderName "
              "| ConvertTo-Json -Compress", 300)
    try:
        data = json.loads(out) if out.strip() else []
    except ValueError:
        return []
    return data if isinstance(data, list) else [data]


def measure(it: Item, only_old: bool = True) -> Item:
    if it.special == "recycle":
        it.size, it.count = recycle_bin_size()
        return it
    if it.special in ("dism", "dism_reset"):
        it.size, it.count = -1, 0
        return it
    if it.special == "recycle_all":
        it.targets = _other_recycle_bins()
    if it.special == "hiber":
        try:
            st = os.stat(it.targets[0])
            it.size, it.count, it.unavailable = st.st_size, 1, ""
        except OSError:
            it.size, it.count, it.unavailable = 0, 0, "La hibernación ya está apagada"
        return it
    if it.special == "drivers":
        it.extra = []
        total = 0
        for pub, folder in old_drivers(_installed_drivers()):
            s, _n = _walk_size(folder, None)
            it.extra.append((pub, folder, s))
            total += s
        it.size, it.count = total, len(it.extra)
        return it
    if it.id == "prefetch":
        ssd = system_is_ssd()
        if ssd is not True:
            it.unavailable = "Disco duro: se conserva" if ssd is False else "No se sabe si el disco es SSD: se conserva"
            it.size, it.count = 0, 0
            return it
    older = _older(it, only_old)
    total = n = 0
    for t in it.targets:
        if os.path.exists(t):
            s, c = _walk_size(t, older)
            total += s
            n += c
    it.size, it.count = total, n
    return it


def _older(it: Item, only_old: bool) -> float | None:
    if it.older_days:
        return time.time() - it.older_days * DAY
    return time.time() - DAY if (it.temp and only_old) else None


# ------------------------------------------------------------------------------ limpiar
def _remove(path: str, to_trash: bool) -> bool:
    try:
        if to_trash:
            from send2trash import send2trash
            send2trash(path)
        elif os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        else:
            os.remove(path)
        return True
    except Exception:
        return False


def clean(it: Item, to_trash: bool, only_old: bool = True, stop: threading.Event | None = None,
          tick=None) -> tuple[int, int, int]:
    """Archivos y carpetas de [it].targets. (bytes liberados, elementos quitados, elementos saltados por estar en uso o
    sin permiso). tick(fracción 0-1) informa del avance."""
    if it.special == "recycle":
        before, n = recycle_bin_size()
        flags = 0x1 | 0x2 | 0x4          # sin confirmación, sin avance, sin sonido
        try:
            ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, flags)
        except Exception:
            log.exception("Vaciar la Papelera")
        after, _n = recycle_bin_size()
        return max(0, before - after), n, 0
    if it.delete_only:
        to_trash = False
    older = _older(it, only_old)
    freed = done = skipped = 0
    work: list[tuple[str, bool]] = []          # (ruta, es el objetivo entero)
    for t in it.targets:
        if os.path.isfile(t):
            work.append((t, True))
        elif os.path.isdir(t):
            try:
                work += [(e.path, False) for e in os.scandir(t)]
            except OSError:
                skipped += 1
    for k, (p, whole) in enumerate(work):
        if stop is not None and stop.is_set():
            break
        if tick and (k % 20 == 0):
            tick(k / max(1, len(work)))
        s, c = _walk_size(p, older)
        if older is not None and c == 0:
            continue
        if older is not None and os.path.isdir(p) and not os.path.islink(p):
            # Carpeta con cosas recientes: se quitan solo los archivos viejos de dentro
            f2, d2, k2 = _clean_old_inside(p, older, to_trash)
            freed += f2
            done += d2
            skipped += k2
            continue
        if _remove(p, to_trash):
            freed += s
            done += 1
        else:
            skipped += 1
    if tick:
        tick(1.0)
    return freed, done, skipped


def _clean_old_inside(path: str, older: float, to_trash: bool) -> tuple[int, int, int]:
    freed = done = skipped = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            p = os.path.join(root, f)
            try:
                st = os.stat(p)
            except OSError:
                continue
            if st.st_mtime < older:
                if _remove(p, to_trash):
                    freed += st.st_size
                    done += 1
                else:
                    skipped += 1
    return freed, done, skipped


def disk_info(path: str | None = None) -> dict:
    """1.0.4: unidad del sistema con su total y lo libre ahora (para el informe: libre antes y después)."""
    root = path or ((_env("SystemDrive") or "C:") + "\\")
    try:
        u = shutil.disk_usage(root)
        return {"drive": root.rstrip("\\"), "total": u.total, "free_before": u.free}
    except OSError:
        return {"drive": root.rstrip("\\"), "total": 0, "free_before": 0}


def free_space(path: str | None = None) -> int:
    try:
        return shutil.disk_usage(path or ((_env("SystemDrive") or "C:") + "\\")).free
    except OSError:
        return 0


def dism_command(reset: bool = False) -> list[str]:
    cmd = [os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "Dism.exe"), "/Online", "/Cleanup-Image",
           "/StartComponentCleanup"]
    return cmd + ["/ResetBase"] if reset else cmd


_PCT = re.compile(r"(\d{1,3}(?:[.,]\d)?)\s*%")


def dism_percent(chunk: str) -> float | None:
    """Último porcentaje de la barra de DISM («[====  25.3%  ]»). Pura."""
    found = _PCT.findall(chunk)
    if not found:
        return None
    try:
        return min(100.0, float(found[-1].replace(",", "."))) / 100
    except ValueError:
        return None


def dism_message(line: str) -> str | None:
    """Línea de DISM que vale para el registro de pasos (no la barra, ni la cabecera de versión). Pura."""
    s = line.strip()
    if not s or s.startswith("[") or _PCT.fullmatch(s.strip("[]= .")) or s.startswith("Deployment Image") \
            or s.startswith("Herramienta Administración") or s.startswith("Versión:") or s.startswith("Version:") \
            or s.startswith("Image Version") or s.startswith("Versión de imagen"):
        return None
    return s


_PROCS: set = set()
_PROCS_LOCK = threading.Lock()


def kill_running():
    """Para lo que esté en marcha (DISM) al cerrar o al pulsar Parar."""
    with _PROCS_LOCK:
        for p in list(_PROCS):
            try:
                p.kill()
            except Exception:
                pass


def _run_dism(reset: bool, stop: threading.Event | None, tick, say) -> tuple[int, int, int]:
    before = free_space()
    try:
        p = subprocess.Popen(dism_command(reset), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
    except OSError as e:
        say(f"No se pudo lanzar DISM: {e}")
        return 0, 0, 1
    with _PROCS_LOCK:
        _PROCS.add(p)
    seen = set()
    buf = b""
    try:
        while True:
            if stop is not None and stop.is_set():
                p.kill()
                say("Parado")
                break
            b = p.stdout.read1(4096) if hasattr(p.stdout, "read1") else p.stdout.read(256)
            if not b:
                break
            buf += b
            parts = re.split(rb"[\r\n]", buf)
            buf = parts.pop()
            for raw in parts:
                txt = _text(raw)
                pct = dism_percent(txt)
                if pct is not None and tick:
                    tick(pct)                          # el porcentaje va a la barra, nunca al registro
                msg = dism_message(txt)
                if msg and msg not in seen:
                    seen.add(msg)
                    say(msg)
            pct = dism_percent(_text(buf))
            if pct is not None and tick:
                tick(pct)
        code = p.wait()
    finally:
        with _PROCS_LOCK:
            _PROCS.discard(p)
    if code != 0 and not (stop is not None and stop.is_set()):
        say(f"DISM terminó con el código {code}")
        return 0, 0, 1
    return max(0, free_space() - before), 1, 0


def _run_hiber(it: Item, say) -> tuple[int, int, int]:
    before = it.size if it.size > 0 else 0
    r = _change(["powercfg.exe", "/hibernate", "off"], 60)
    if r.returncode != 0:
        say(f"powercfg no pudo apagar la hibernación: {_text(r.stdout + r.stderr).strip()[:160]}")
        return 0, 0, 1
    time.sleep(1)
    left = os.path.exists(it.targets[0])
    return (0 if left else before), 1, 0


def _run_drivers(it: Item, stop, tick, say) -> tuple[int, int, int]:
    if not it.extra:
        measure(it)
    freed = done = skipped = 0
    for k, (pub, folder, size) in enumerate(it.extra):
        if stop is not None and stop.is_set():
            break
        if tick:
            tick(k / max(1, len(it.extra)))
        # Sin /force ni /uninstall: pnputil se niega si el controlador está en uso; así nunca se rompe uno activo
        r = _change(["pnputil.exe", "/delete-driver", pub], 120)
        if r.returncode == 0:
            freed += size if not os.path.isdir(folder) else 0
            done += 1
            say(f"Quitado {pub} ({os.path.basename(folder)})")
        else:
            skipped += 1
            say(f"Se conserva {pub}: está en uso")
    return freed, done, skipped


def _run_winold(it: Item, stop, tick, say) -> tuple[int, int, int]:
    path = it.targets[0]
    if not os.path.isdir(path):
        return 0, 0, 0
    say("Tomando posesión de Windows.old (puede tardar)")
    _change(["takeown.exe", "/F", path, "/R", "/A", "/D", "S"], 1800)
    _change(["icacls.exe", path, "/grant", "*S-1-5-32-544:F", "/T", "/C", "/Q"], 1800)
    _change(["attrib.exe", "-R", "-S", "-H", os.path.join(path, "*"), "/S", "/D"], 1800)
    before = free_space()
    f, d, s = clean(it, False, False, stop, tick)
    try:
        os.rmdir(path)
    except OSError:
        pass
    return max(f, free_space() - before), d, s


def clean_item(it: Item, to_trash: bool, only_old: bool = True, stop: threading.Event | None = None,
               tick=None, say=None) -> tuple[int, int, int]:
    """Limpia un elemento de la lista. tick(0-1) = avance dentro del paso; say(texto) = línea para el registro de
    pasos. (liberado, quitados, saltados)."""
    say = say or (lambda _t: None)
    if it.special == "dism":
        return _run_dism(False, stop, tick, say)
    if it.special == "dism_reset":
        return _run_dism(True, stop, tick, say)
    if it.special == "hiber":
        return _run_hiber(it, say)
    if it.special == "drivers":
        return _run_drivers(it, stop, tick, say)
    if it.special == "winold":
        return _run_winold(it, stop, tick, say)
    if it.special == "evtlogs":
        return _run_evtlogs(it, stop, tick, say)
    return clean(it, to_trash, only_old, stop, tick)


EVT_MIN = 1 << 20          # los registros de menos de 1 MB no se tocan (no liberan nada)


def evtx_log_name(file_name: str) -> str:
    """«Microsoft-Windows-Kernel-PnP%4Configuration.evtx» → «Microsoft-Windows-Kernel-PnP/Configuration» (Windows guarda
    la barra del nombre del registro como %4 en el archivo)."""
    base = file_name[:-5] if file_name.lower().endswith(".evtx") else file_name
    return base.replace("%4", "/")


def _run_evtlogs(it: Item, stop, tick, say) -> tuple[int, int, int]:
    """1.0.3: registros de eventos (System32\\winevt\\Logs). Los ARCHIVADOS (Archive-*.evtx, copias que Windows guarda
    cuando un registro se llena y está puesto en «Archivar») se borran; los que están en uso NO se borran como archivo
    (el servicio de registro los tiene abiertos): se vacían con «wevtutil cl», que es lo que hace el Visor de eventos."""
    folder = it.targets[0] if it.targets else ""
    try:
        entries = [e for e in os.scandir(folder) if e.is_file() and e.name.lower().endswith(".evtx")]
    except OSError as e:
        say(f"No se puede leer {folder}: {e}")
        return 0, 0, 1
    freed = done = skipped = 0
    archived = [e for e in entries if e.name.lower().startswith("archive-")]
    live = sorted((e for e in entries if not e.name.lower().startswith("archive-")), key=lambda e: -e.stat().st_size)
    live = [e for e in live if e.stat().st_size >= EVT_MIN]
    work = len(archived) + len(live)
    for k, e in enumerate(archived):
        if stop is not None and stop.is_set():
            return freed, done, skipped
        size = e.stat().st_size
        try:
            os.remove(e.path)
            freed += size
            done += 1
            say(f"Borrado el archivado {e.name} ({_mb(size)})")
        except OSError:
            skipped += 1
        if tick:
            tick(k / max(1, work))
    for k, e in enumerate(live, len(archived)):
        if stop is not None and stop.is_set():
            break
        before = e.stat().st_size
        name = evtx_log_name(e.name)
        r = _change(["wevtutil.exe", "cl", name], 120)
        try:
            after = os.stat(e.path).st_size
        except OSError:
            after = 0
        if r.returncode == 0:
            freed += max(0, before - after)
            done += 1
            say(f"Vaciado {name} ({_mb(before)} → {_mb(after)})")
        else:
            skipped += 1
            say(f"No se pudo vaciar {name}: {_text(r.stdout + r.stderr).strip()[:120]}")
        if tick:
            tick(k / max(1, work))
    if tick:
        tick(1.0)
    return freed, done, skipped


def _mb(n: int) -> str:
    return f"{n / (1 << 20):.1f} MB".replace(".", ",")
