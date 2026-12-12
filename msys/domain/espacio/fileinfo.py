"""1.0.4: información de un archivo (Archivos grandes › clic derecho › Información): qué es, de quién es, si es de
Windows, si está en uso y quién lo tiene abierto, y si se puede eliminar (con el porqué y la forma segura de hacerlo).

Solo lee: nunca abre el archivo para escribir. «En uso» se pregunta al Administrador de reinicio de Windows (el mismo
que usan los instaladores para decir qué programa tiene un archivo abierto)."""
import ctypes
import logging
import os
import sys
from ctypes import wintypes

from . import kinds

log = logging.getLogger("msys.espacio.fileinfo")

# Veredictos
YES, CARE, NO = "yes", "care", "no"
VERDICT = {YES: ("Se puede eliminar", "#16A34A", "check"),
           CARE: ("Eliminar con cuidado", "#CA8A04", "warning"),
           NO: ("No eliminar a mano", "#DC2626", "shield")}

# Archivos de Windows conocidos por su nombre: (qué es, veredicto, cómo se reduce o se quita)
NAMES = {
    "pagefile.sys": ("Memoria virtual de Windows", NO,
                     "Windows lo usa siempre. Se reduce en Sistema › Configuración avanzada › Rendimiento › Memoria virtual."),
    "hiberfil.sys": ("Archivo de hibernación", NO,
                     "Se quita en Limpieza › «Hibernación» (apaga la hibernación y el inicio rápido)."),
    "swapfile.sys": ("Memoria de las aplicaciones de la Tienda", NO, "Lo gestiona Windows junto a la memoria virtual."),
    "memory.dmp": ("Volcado de memoria de un error grave de Windows", YES,
                   "Solo sirve para estudiar aquel error. Se vacía en Limpieza › «Volcados de errores»."),
    "windows.edb": ("Índice de búsqueda de Windows", NO,
                    "Se reduce reconstruyendo el índice: Opciones de indización › Opciones avanzadas › Reconstruir."),
    "ext4.vhdx": ("Disco virtual de una distribución de Linux (WSL)", NO,
                  "Contiene todo ese Linux. Se quita desinstalando la distribución (wsl --unregister) o se compacta."),
    "docker_data.vhdx": ("Disco virtual de Docker Desktop", NO,
                         "Contiene las imágenes y contenedores. Se reduce desde Docker (docker system prune) o sus ajustes."),
}

# Por extensión: (qué es, veredicto, consejo)
EXTS = {
    "dmp": ("Volcado de memoria de un error", YES, "Solo sirve para estudiar el error que lo creó."),
    "evtx": ("Registro de eventos de Windows", CARE, "No se borra el archivo: se vacía en Limpieza › «Registros de eventos de Windows»."),
    "etl": ("Traza de diagnóstico", CARE, "La crea Windows o un programa para diagnóstico; las antiguas se pueden borrar."),
    "log": ("Registro de un programa", CARE, "Los antiguos se pueden borrar; el programa crea otro si lo necesita."),
    "tmp": ("Archivo temporal", YES, "Si no está en uso, se puede borrar."),
    "bak": ("Copia de seguridad", CARE, "Comprobar antes que el original está bien."),
    "old": ("Copia antigua", CARE, "Comprobar antes que ya no se necesita."),
    "vhdx": ("Disco virtual", CARE, "Contiene un sistema o unos datos enteros (Hyper-V, WSL, Docker, copias de Windows)."),
    "vhd": ("Disco virtual", CARE, "Contiene un sistema o unos datos enteros."),
    "vmdk": ("Disco de una máquina virtual (VMware)", CARE, "Borrarlo elimina esa máquina virtual."),
    "vdi": ("Disco de una máquina virtual (VirtualBox)", CARE, "Borrarlo elimina esa máquina virtual."),
    "ost": ("Copia local del correo de Outlook", CARE,
            "Outlook la vuelve a crear descargando el correo del servidor; cerrar Outlook antes."),
    "pst": ("Archivo de datos de Outlook", NO, "Puede tener el único ejemplar del correo: hacer copia antes de nada."),
    "iso": ("Imagen de disco", YES, "Si ya no la usas, se puede borrar."),
    "img": ("Imagen de disco", CARE, "Comprobar que no es de una máquina virtual o una copia de seguridad."),
    "esd": ("Imagen de instalación de Windows", CARE, "Solo hace falta para reinstalar o reparar Windows."),
    "wim": ("Imagen de instalación de Windows", CARE, "Solo hace falta para reinstalar o reparar Windows."),
    "msi": ("Instalador de un programa", CARE, "En Windows\\Installer no se borra: Windows lo necesita para reparar o desinstalar."),
    "msp": ("Revisión de un programa", CARE, "En Windows\\Installer no se borra."),
    "cab": ("Paquete comprimido de instalación", CARE, "Lo usan Windows o los instaladores."),
    "zip": ("Archivo comprimido", YES, "Si ya se descomprimió y no se necesita, se puede borrar."),
    "rar": ("Archivo comprimido", YES, "Si ya se descomprimió y no se necesita, se puede borrar."),
    "7z": ("Archivo comprimido", YES, "Si ya se descomprimió y no se necesita, se puede borrar."),
    "db": ("Base de datos de un programa", CARE, "La usa un programa: borrarla pierde sus datos."),
    "sqlite": ("Base de datos de un programa", CARE, "La usa un programa: borrarla pierde sus datos."),
    "edb": ("Base de datos de Windows", NO, "La usa un servicio de Windows."),
    "exe": ("Programa", CARE, "Si es de un programa instalado, se quita desinstalándolo (página Aplicaciones)."),
    "dll": ("Biblioteca de un programa", NO, "Forma parte de un programa: se quita desinstalándolo."),
    "sys": ("Archivo del sistema", NO, "Lo usa Windows."),
}

FILE_ATTRIBUTE_READONLY, FILE_ATTRIBUTE_HIDDEN, FILE_ATTRIBUTE_SYSTEM = 0x1, 0x2, 0x4
FILE_ATTRIBUTE_COMPRESSED, FILE_ATTRIBUTE_ENCRYPTED, FILE_ATTRIBUTE_SPARSE = 0x800, 0x4000, 0x200
FILE_ATTRIBUTE_OFFLINE, FILE_ATTRIBUTE_RECALL = 0x1000, 0x400000 | 0x40000
ATTRS = [(FILE_ATTRIBUTE_SYSTEM, "Sistema"), (FILE_ATTRIBUTE_HIDDEN, "Oculto"), (FILE_ATTRIBUTE_READONLY, "Solo lectura"),
         (FILE_ATTRIBUTE_COMPRESSED, "Comprimido"), (FILE_ATTRIBUTE_ENCRYPTED, "Cifrado"), (FILE_ATTRIBUTE_SPARSE, "Disperso"),
         (FILE_ATTRIBUTE_OFFLINE | FILE_ATTRIBUTE_RECALL, "En la nube (no descargado)")]


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(p))


def program_of(path: str) -> str:
    """Programa al que pertenece por su carpeta (Archivos de programa, ProgramData, AppData), o «»."""
    parts = os.path.normpath(path).split(os.sep)
    low = [p.lower() for p in parts]
    for i, p in enumerate(low[:-1]):
        if p in ("program files", "program files (x86)", "programdata") and i + 1 < len(parts) - 1:
            name = parts[i + 1]
            if name.lower() in ("microsoft", "windowsapps", "common files", "packages") and i + 2 < len(parts) - 1:
                name = parts[i + 2]
            return name
        if p == "appdata" and i + 2 < len(parts) - 1 and low[i + 1] in ("local", "roaming", "locallow"):
            name = parts[i + 2]
            if name.lower() in ("programs", "packages", "microsoft") and i + 3 < len(parts) - 1:
                name = parts[i + 3]
            if name.lower() == "temp":
                return ""
            return name
    return ""


def user_of(path: str) -> str:
    parts = os.path.normpath(path).split(os.sep)
    if len(parts) > 3 and parts[1].lower() == "users" and parts[2].lower() not in ("public", "default", "all users"):
        return parts[2]
    return ""


# ------------------------------------------------------------------------------ datos de la versión (exe, dll)
def version_info(path: str) -> dict:
    """Fabricante, descripción, producto y versión de un exe/dll/sys (vacío si no tiene)."""
    if sys.platform != "win32":
        return {}
    try:
        ver = ctypes.WinDLL("version", use_last_error=True)
        n = ver.GetFileVersionInfoSizeW(path, None)
        if not n:
            return {}
        buf = ctypes.create_string_buffer(n)
        if not ver.GetFileVersionInfoW(path, 0, n, buf):
            return {}
        p = ctypes.c_void_p()
        ln = wintypes.UINT()
        langs = []
        if ver.VerQueryValueW(buf, "\\VarFileInfo\\Translation", ctypes.byref(p), ctypes.byref(ln)) and ln.value >= 4:
            arr = ctypes.cast(p, ctypes.POINTER(wintypes.WORD * (ln.value // 2))).contents
            langs = [f"{arr[i]:04x}{arr[i + 1]:04x}" for i in range(0, len(arr) - 1, 2)]
        langs += ["040904b0", "040904e4", "0c0a04b0"]
        out = {}
        for key in ("CompanyName", "FileDescription", "ProductName", "FileVersion"):
            for lang in langs:
                if ver.VerQueryValueW(buf, f"\\StringFileInfo\\{lang}\\{key}", ctypes.byref(p), ctypes.byref(ln)) and ln.value:
                    v = ctypes.wstring_at(p, ln.value).rstrip("\x00").strip()
                    if v:
                        out[key] = v
                        break
        return out
    except (OSError, ValueError, AttributeError):
        log.debug("Sin datos de versión: %s", path, exc_info=True)
        return {}


# ------------------------------------------------------------------------------ quién lo tiene abierto
class _UniqueProcess(ctypes.Structure):
    _fields_ = [("dwProcessId", wintypes.DWORD), ("ProcessStartTime", wintypes.FILETIME)]


class _ProcessInfo(ctypes.Structure):
    _fields_ = [("Process", _UniqueProcess), ("strAppName", wintypes.WCHAR * 256),
                ("strServiceShortName", wintypes.WCHAR * 64), ("ApplicationType", ctypes.c_int),
                ("AppStatus", wintypes.ULONG), ("TSSessionId", wintypes.DWORD), ("bRestartable", wintypes.BOOL)]


def users_of(path: str) -> list[str] | None:
    """Programas que tienen el archivo abierto ahora (lista vacía = ninguno; None = no se pudo saber)."""
    if sys.platform != "win32":
        return None
    try:
        rm = ctypes.WinDLL("rstrtmgr")
    except OSError:
        return None
    handle = wintypes.DWORD()
    key = ctypes.create_unicode_buffer(64)
    if rm.RmStartSession(ctypes.byref(handle), 0, key) != 0:
        return None
    try:
        files = (wintypes.LPCWSTR * 1)(path)
        if rm.RmRegisterResources(handle, 1, files, 0, None, 0, None) != 0:
            return None
        needed, count, reasons = wintypes.UINT(), wintypes.UINT(0), wintypes.DWORD()
        arr = None
        for _ in range(3):
            n = max(count.value, needed.value)
            arr = (_ProcessInfo * max(1, n))() if n else None
            count = wintypes.UINT(n)
            r = rm.RmGetList(handle, ctypes.byref(needed), ctypes.byref(count), arr, ctypes.byref(reasons))
            if r == 0:
                break
            if r != 234:                                  # ERROR_MORE_DATA: otra vuelta con sitio
                return None
        else:
            return None
        out = []
        for i in range(count.value if arr is not None else 0):
            pi = arr[i]
            name = pi.strAppName or pi.strServiceShortName or f"proceso {pi.Process.dwProcessId}"
            if pi.strServiceShortName and pi.strServiceShortName != name:
                name += f" (servicio {pi.strServiceShortName})"
            if name not in out:
                out.append(name)
        return out
    except (OSError, ValueError):
        log.debug("Administrador de reinicio: %s", path, exc_info=True)
        return None
    finally:
        rm.RmEndSession(handle)


# ------------------------------------------------------------------------------ todo junto
def describe(path: str, clean_item=None) -> dict:
    """Ficha del archivo. clean_item = elemento de Limpieza que lo vacía con seguridad (o None)."""
    try:
        from .walker import real_name
        path = real_name(path) or path                 # «USUARI~1» → nombre largo (como en el resto del análisis)
    except (ImportError, OSError):
        pass
    st = None
    try:
        st = os.stat(path)
    except OSError as e:
        log.debug("stat %s: %s", path, e)
    name = os.path.basename(path)
    ext = kinds.ext_of(name)
    cls, tip = kinds.classify(path)
    attrs = getattr(st, "st_file_attributes", 0) if st else 0
    known = NAMES.get(name.lower())
    by_ext = EXTS.get(ext)
    what = known[0] if known else (by_ext[0] if by_ext else kinds.KINDS[kinds.kind_of(name)][1])
    prog = program_of(path)
    user = user_of(path)
    ver = version_info(path) if ext in ("exe", "dll", "sys", "msi", "ocx", "cpl") else {}
    in_use = users_of(path) if st else None

    # Veredicto: lo más concreto manda (nombre conocido > carpeta de Windows > extensión > clase de la carpeta)
    reasons = []
    if known:
        verdict, how = known[1], known[2]
    elif cls == "system" or kinds.protected(path):
        verdict, how = NO, tip or "Está en una carpeta de Windows."
    elif cls == "temp":
        verdict, how = YES, tip or "Es un temporal."
    elif cls == "apps":
        verdict, how = NO, "Es parte de un programa instalado: se quita desinstalándolo (página Aplicaciones)."
    elif by_ext:
        verdict, how = by_ext[1], by_ext[2]
    elif cls == "data":
        verdict, how = CARE, "Son datos de un programa: si el programa sigue instalado, puede necesitarlos."
    elif cls == "user":
        verdict, how = YES, "Es un archivo personal: se puede borrar si ya no lo necesitas."
    else:
        verdict, how = CARE, "No está en ninguna carpeta conocida: comprobar de qué programa es antes de borrarlo."
    if by_ext and not known and verdict != by_ext[1] and by_ext[1] == NO:
        verdict = NO
    if attrs & FILE_ATTRIBUTE_SYSTEM and verdict == YES:
        verdict = CARE
        reasons.append("Windows lo marca como archivo del sistema.")
    if in_use:
        reasons.append(f"Ahora está abierto por {', '.join(in_use)}: no se podrá borrar hasta cerrarlo.")
    if clean_item is not None:
        reasons.append(f"Se vacía con seguridad en Limpieza › «{clean_item.name}».")
    return {
        "path": path, "name": name, "folder": os.path.dirname(path), "ext": ext, "what": what,
        "class": cls, "class_name": kinds.CLASSES[cls][0], "class_tip": tip,
        "size": st.st_size if st else 0, "created": getattr(st, "st_birthtime", None) or (st.st_ctime if st else 0),
        "modified": st.st_mtime if st else 0, "accessed": st.st_atime if st else 0,
        "attrs": [t for bit, t in ATTRS if attrs & bit], "program": prog, "user": user, "version": ver,
        "in_use": in_use, "verdict": verdict, "how": how, "reasons": reasons, "exists": st is not None,
        "clean_item": clean_item,
    }


def clean_item_for(items, path: str):
    """Elemento de Limpieza que vacía con seguridad esta ruta (o la carpeta que la contiene), o None."""
    p = _norm(path)
    for it in items:
        if it.special in ("recycle", "recycle_all", "hiber", "drivers", "dism", "dism_reset"):
            continue
        for t in it.targets:
            tt = _norm(t)
            if p == tt or p.startswith(tt + os.sep):
                return it
    return None
