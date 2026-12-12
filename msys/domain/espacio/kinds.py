"""Tipos de archivo (por extensión) y clase de cada carpeta conocida (Sistema, Aplicaciones, Usuario, Temporales…).

Los tipos son 8 y fijos (el índice se guarda en cada carpeta para el mapa y la página Tipos)."""
import os

# índice, nombre, icono, color (paleta de gráficos validada en las APK)
KINDS = [
    ("video", "Vídeo", "video", "#2A78D6"),
    ("photo", "Fotos e imágenes", "photo", "#1BAF7A"),
    ("music", "Música y audio", "music", "#E87BA4"),
    ("doc", "Documentos", "document", "#EDA100"),
    ("zip", "Comprimidos e imágenes de disco", "zip", "#4A3AA7"),
    ("prog", "Programas y librerías", "apps", "#EB6834"),
    ("temp", "Temporales, registros y copias", "clock", "#E34948"),
    ("other", "Otros", "more", "#8A8F98"),
]
N = len(KINDS)
OTHER = N - 1

_EXT = {
    0: "mp4 mkv avi mov wmv flv webm m4v mpg mpeg m2ts mts ts vob 3gp ogv rmvb divx",
    1: "jpg jpeg png gif bmp tif tiff webp heic heif raw cr2 cr3 nef arw dng orf rw2 raf psd svg ico jxl avif",
    2: "mp3 wav flac aac ogg m4a wma opus aiff aif mid midi ape alac",
    3: "pdf doc docx xls xlsx xlsm ppt pptx odt ods odp txt rtf csv md epub mobi html htm xml json one msg eml pst ost vsdx accdb mdb",
    4: "zip rar 7z tar gz tgz bz2 xz cab iso img vhd vhdx vmdk wim esd zst lz lzma",
    5: "exe msi msix appx dll sys ocx cpl drv mui pyd so jar apk bat cmd ps1 msp com scr efi",
    6: "tmp temp log bak old dmp mdmp etl chk gid ~tmp cache crdownload partial part swp",
}
EXT_KIND: dict[str, int] = {}
for _k, _v in _EXT.items():
    for _e in _v.split():
        EXT_KIND[_e] = _k


def kind_of(name: str) -> int:
    """Tipo de un archivo por su extensión."""
    dot = name.rfind(".")
    if dot <= 0 or dot == len(name) - 1:
        return OTHER
    return EXT_KIND.get(name[dot + 1:].lower(), OTHER)


def ext_of(name: str) -> str:
    dot = name.rfind(".")
    if dot <= 0 or dot == len(name) - 1 or len(name) - dot > 12:
        return ""
    return name[dot + 1:].lower()


# ------------------------------------------------------------------------------ carpetas conocidas
# clase -> (nombre visible, color, icono)
CLASSES = {
    "system": ("Sistema", "#DC2626", "shield"),
    "apps": ("Aplicaciones", "#EB6834", "apps"),
    "user": ("Usuario", "#2A78D6", "person"),
    "temp": ("Temporales", "#CA8A04", "clock"),
    "data": ("Datos de programas", "#4A3AA7", "settings"),
    "other": ("Otros", "#8A8F98", "folder"),
}


def _env(name: str, default: str = "") -> str:
    return os.path.normcase(os.path.normpath(os.environ.get(name) or default)) if (os.environ.get(name) or default) else ""


def known_folders() -> list[tuple[str, str, str]]:
    """(ruta normalizada, clase, consejo). La más concreta primero (se busca por prefijo en ese orden)."""
    win = _env("SystemRoot", r"C:\Windows")
    drive = os.path.splitdrive(win)[0] or "c:"
    pf = _env("ProgramFiles", drive + r"\Program Files")
    pf86 = _env("ProgramFiles(x86)", drive + r"\Program Files (x86)")
    pdata = _env("ProgramData", drive + r"\ProgramData")
    users = os.path.normcase(os.path.join(drive + "\\", "Users"))
    local = _env("LOCALAPPDATA")
    roaming = _env("APPDATA")
    temp = _env("TEMP")
    out = [
        (os.path.join(win, "temp"), "temp", "Temporales de Windows: se pueden vaciar en Limpieza."),
        (os.path.join(win, "softwaredistribution", "download"), "temp", "Descargas de Windows Update: se pueden vaciar en Limpieza."),
        (os.path.join(win, "system32", "winevt", "logs"), "temp", "Registros de eventos de Windows: se vacían en Limpieza "
         "(clic derecho › Vaciar con seguridad)."),
        (os.path.join(win, "winsxs"), "system", "Componentes de Windows. No borrar a mano: usar «Copias antiguas de Windows Update» en Limpieza."),
        (os.path.join(win, "installer"), "system", "Instaladores de programas: Windows los necesita para reparar o desinstalar. No borrar."),
        (os.path.join(win, "minidump"), "temp", "Volcados de errores: se pueden vaciar en Limpieza."),
        (win, "system", "Carpeta de Windows. No borrar nada a mano."),
        (os.path.join(drive + "\\", "windows.old"), "temp", "Windows anterior: se puede quitar con «Liberador de espacio» de Windows."),
        (os.path.join(drive + "\\", "$windows.~bt"), "temp", "Archivos de una actualización de Windows."),
        (os.path.join(drive + "\\", "$recycle.bin"), "temp", "Papelera: se vacía en Limpieza."),
        (os.path.join(drive + "\\", "system volume information"), "system", "Puntos de restauración e índices. Se reducen en Protección del sistema de Windows."),
        (os.path.join(drive + "\\", "pagefile.sys"), "system", "Memoria virtual de Windows. Se ajusta en Rendimiento › Memoria virtual."),
        (os.path.join(drive + "\\", "hiberfil.sys"), "system", "Hibernación. Se quita con «powercfg /h off» (sin hibernación ni inicio rápido)."),
        (os.path.join(drive + "\\", "swapfile.sys"), "system", "Memoria de las apps de la Tienda de Windows."),
        (pf, "apps", "Programas instalados: se quitan desinstalándolos (página Aplicaciones)."),
        (pf86, "apps", "Programas de 32 bits instalados: se quitan desinstalándolos (página Aplicaciones)."),
        (pdata, "data", "Datos de los programas para todos los usuarios. Borrar solo lo de programas ya desinstalados."),
    ]
    if temp:
        out.insert(0, (temp, "temp", "Temporales del usuario: se pueden vaciar en Limpieza."))
    if local:
        out.append((os.path.join(local, "temp"), "temp", "Temporales del usuario: se pueden vaciar en Limpieza."))
        out.append((local, "data", "Datos de los programas de este usuario (cachés, configuraciones)."))
    if roaming:
        out.append((roaming, "data", "Datos de los programas de este usuario."))
    out.append((users, "user", "Carpetas de los usuarios: documentos, escritorio, descargas, fotos…"))
    # Por longitud (lo más concreto primero), sin repetidos
    seen, res = set(), []
    for p, c, tip in sorted(out, key=lambda x: -len(x[0])):
        if p and p not in seen:
            seen.add(p)
            res.append((p, c, tip))
    return res


_KNOWN = None


def classify(path: str) -> tuple[str, str]:
    """(clase, consejo) de una ruta: la de la carpeta conocida que la contiene, o («other», "")."""
    global _KNOWN
    if _KNOWN is None:
        _KNOWN = known_folders()
    p = os.path.normcase(os.path.normpath(path))
    for k, cls, tip in _KNOWN:
        if p == k or p.startswith(k + "\\"):
            # Dentro de AppData de cualquier usuario: datos de programas (o temporales)
            return cls, tip
    low = p.split("\\")
    if len(low) >= 4 and low[1] == "users" and "appdata" in low:
        i = low.index("appdata")
        if len(low) > i + 2 and low[i + 1] == "local" and low[i + 2] == "temp":
            return "temp", "Temporales del usuario: se pueden vaciar en Limpieza."
        return "data", "Datos de los programas del usuario."
    return "other", ""


def protected(path: str) -> bool:
    """Rutas que MASys no deja borrar desde el árbol (raíz de unidad, Windows, Archivos de programa, Usuarios…)."""
    p = os.path.normcase(os.path.normpath(path))
    drive, rest = os.path.splitdrive(p)
    if rest in ("", "\\"):
        return True
    for k, cls, _tip in (_KNOWN or known_folders()):
        if p == k and cls in ("system", "apps", "user", "data"):
            return True
        if cls == "system" and p.startswith(k + "\\"):
            return True
    parts = rest.strip("\\").split("\\")
    if len(parts) == 2 and parts[0] == "users":          # la carpeta de un usuario entera
        return True
    return False
