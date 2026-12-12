"""Auditoría de Windows para las carpetas compartidas: estado de la directiva, activarla y volver a dejarla como
estaba, vigilar carpetas concretas (SACL), tamaño del registro de Seguridad, leer los eventos y avisar de borrados o
renombrados masivos.

Decisiones:
- Las subcategorías se identifican por GUID (no por nombre: depende del idioma de Windows) y se leen con
  AuditQuerySystemPolicy, que devuelve banderas y no textos traducidos.
- Antes del primer cambio se guarda `auditpol /backup` en DATA\\auditoria; «Dejar como estaba» hace `auditpol /restore`
  con esa copia. Lo mismo con el tamaño del registro de Seguridad y con la SACL de cada carpeta vigilada.
- Vigilar una carpeta = entrada de auditoría para Todos (aciertos) con escritura, añadir, borrar, borrar dentro,
  cambiar permisos y propietario (no lecturas: llenaría el registro). Se hereda a todo lo de dentro.
- Los eventos se leen con la API de registros de Windows (EvtQuery), filtrados por número y fecha en el propio Windows.
- Los eventos 4663 (archivos) no traen IP: se cruza su sesión (SubjectLogonId) con el 4624 de esa sesión."""
import ctypes
import json
import logging
import os
import subprocess
import uuid
import winreg
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable, Dict, Iterable, List, Optional, Tuple

import pywintypes
import win32api
import win32evtlog
import win32security

from . import historial, paths
from msys.domain import permisos as perm

log = logging.getLogger("msys.servidor_archivos")


@dataclass
class Subcategoria:
    clave: str
    guid: str
    nombre: str
    eventos: str
    detalle: str
    recomendada: bool = True


SUBCATEGORIAS = [
    Subcategoria("recurso", "{0CCE9224-69AE-11D9-BED3-505054503030}", "Recurso compartido de archivos", "5140",
                 "Quién entra en cada recurso y desde qué IP"),
    Subcategoria("detallado", "{0CCE9244-69AE-11D9-BED3-505054503030}", "Recurso compartido detallado", "5145",
                 "Cada acceso a archivos por la red (gran volumen)", recomendada=False),
    Subcategoria("archivos", "{0CCE921D-69AE-11D9-BED3-505054503030}", "Sistema de archivos", "4663",
                 "Modificaciones y eliminaciones en carpetas auditadas"),
    Subcategoria("inicio", "{0CCE9215-69AE-11D9-BED3-505054503030}", "Inicio de sesión", "4624 · 4625",
                 "Inicios de sesión por red y escritorio remoto"),
    Subcategoria("cierre", "{0CCE9216-69AE-11D9-BED3-505054503030}", "Cierre de sesión", "4634",
                 "Duración de cada sesión"),
]
POR_CLAVE = {s.clave: s for s in SUBCATEGORIAS}

EXITO, ERROR_ = 1, 2


# ── Directiva de auditoría ─────────────────────────────────────────────────

class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort), ("Data3", ctypes.c_ushort),
                ("Data4", ctypes.c_ubyte * 8)]


class _AUDIT_POLICY_INFORMATION(ctypes.Structure):
    _fields_ = [("AuditSubCategoryGuid", _GUID), ("AuditingInformation", ctypes.c_ulong), ("AuditCategoryGuid", _GUID)]


def _guid(texto: str) -> _GUID:
    return _GUID.from_buffer_copy(uuid.UUID(texto.strip("{}")).bytes_le)


def estado_directiva() -> Dict[str, int]:
    """{clave: banderas} (1 aciertos, 2 errores, 3 los dos, 0 nada). Necesita administrador."""
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    adv.AuditQuerySystemPolicy.argtypes = [ctypes.POINTER(_GUID), ctypes.c_ulong,
                                           ctypes.POINTER(ctypes.POINTER(_AUDIT_POLICY_INFORMATION))]
    adv.AuditQuerySystemPolicy.restype = ctypes.c_ubyte
    adv.AuditFree.argtypes = [ctypes.c_void_p]
    guids = (_GUID * len(SUBCATEGORIAS))(*[_guid(s.guid) for s in SUBCATEGORIAS])
    salida = ctypes.POINTER(_AUDIT_POLICY_INFORMATION)()
    if not adv.AuditQuerySystemPolicy(guids, len(SUBCATEGORIAS), ctypes.byref(salida)):
        err = ctypes.get_last_error()
        raise OSError(err, "No se pudo leer la directiva de auditoría (¿administrador?)")
    try:
        return {s.clave: int(salida[i].AuditingInformation) & 3 for i, s in enumerate(SUBCATEGORIAS)}
    finally:
        adv.AuditFree(salida)


def texto_banderas(b: int) -> str:
    return {0: "Sin auditar", 1: "Aciertos", 2: "Errores", 3: "Aciertos y errores"}.get(b & 3, "?")


def _auditpol(args: List[str]) -> Tuple[bool, str]:
    try:
        r = subprocess.run(["auditpol"] + args, capture_output=True, timeout=60,
                           creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    salida = ((r.stdout or b"") + (r.stderr or b"")).decode("cp850", errors="replace").strip()
    return r.returncode == 0, salida


def copia_directiva() -> str:
    return os.path.join(paths.auditoria_dir(), "directiva_antes.csv")


def guardar_copia_directiva() -> str:
    """Guarda la directiva actual (solo la primera vez: es «cómo estaba antes de MASys»)."""
    destino = copia_directiva()
    if os.path.isfile(destino):
        return destino
    ok, salida = _auditpol(["/backup", f"/file:{destino}"])
    if not ok or not os.path.isfile(destino):
        raise ValueError(f"No se pudo guardar la directiva actual: {salida}")
    return destino


def activar(claves: Iterable[str], exito: bool = True, error: bool = True) -> List[Tuple[str, bool, str]]:
    guardar_copia_directiva()
    res = []
    for c in claves:
        s = POR_CLAVE[c]
        ok, salida = _auditpol(["/set", f"/subcategory:{s.guid}", f"/success:{'enable' if exito else 'disable'}",
                                f"/failure:{'enable' if error else 'disable'}"])
        res.append((s.nombre, ok, "" if ok else salida))
    return res


def desactivar(claves: Iterable[str]) -> List[Tuple[str, bool, str]]:
    guardar_copia_directiva()
    res = []
    for c in claves:
        s = POR_CLAVE[c]
        ok, salida = _auditpol(["/set", f"/subcategory:{s.guid}", "/success:disable", "/failure:disable"])
        res.append((s.nombre, ok, "" if ok else salida))
    return res


def dejar_como_estaba() -> str:
    """Restaura la directiva guardada antes del primer cambio y borra esa copia."""
    origen = copia_directiva()
    if not os.path.isfile(origen):
        raise ValueError("No hay copia: la directiva no se ha cambiado desde MASys.")
    ok, salida = _auditpol(["/restore", f"/file:{origen}"])
    if not ok:
        raise ValueError(f"No se pudo restaurar la directiva: {salida}")
    os.replace(origen, origen + f".restaurada_{datetime.now():%Y%m%d_%H%M%S}")
    return "Directiva de auditoría anterior a MASys"


def hay_copia_directiva() -> bool:
    return os.path.isfile(copia_directiva())


def directiva_forzada_por_gpo() -> Optional[bool]:
    """True si una directiva de grupo obliga a usar la auditoría avanzada (entonces puede volver a pisar los cambios
    locales en la siguiente actualización de directivas)."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Lsa") as k:
            return bool(winreg.QueryValueEx(k, "SCENoApplyLegacyAuditPolicy")[0])
    except OSError:
        return None


# ── Registro de Seguridad ──────────────────────────────────────────────────

@dataclass
class Registro:
    tamano_max: int = 0
    tamano: int = 0
    retencion: str = ""
    archivados: int = 0
    archivados_bytes: int = 0
    primero: str = ""
    error: str = ""


def registro_seguridad() -> Registro:
    r = Registro()
    try:
        h = win32evtlog.EvtOpenLog("Security", win32evtlog.EvtOpenChannelPath, None)
        r.tamano = int(win32evtlog.EvtGetLogInfo(h, win32evtlog.EvtLogFileSize)[0])
    except pywintypes.error as e:
        r.error = f"No se pudo abrir el registro de Seguridad: {e.strerror}"
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services\EventLog\Security") as k:
            r.tamano_max = int(winreg.QueryValueEx(k, "MaxSize")[0])
            try:
                ret = int(winreg.QueryValueEx(k, "Retention")[0])
            except OSError:
                ret = 0
            try:
                auto = int(winreg.QueryValueEx(k, "AutoBackupLogFiles")[0])
            except OSError:
                auto = 0
            r.retencion = ("Archivar cuando esté lleno" if auto else "No sobrescribir") if ret == -1 or ret == 0xFFFFFFFF \
                else "Sobrescribir los más antiguos"
    except OSError:
        pass
    carpeta = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "winevt", "Logs")
    try:
        for n in os.listdir(carpeta):
            if n.lower().startswith("archive-security-") and n.lower().endswith(".evtx"):
                r.archivados += 1
                r.archivados_bytes += os.path.getsize(os.path.join(carpeta, n))
    except OSError:
        pass
    try:
        h = win32evtlog.EvtQuery("Security", win32evtlog.EvtQueryChannelPath | win32evtlog.EvtQueryForwardDirection, "*")
        evs = win32evtlog.EvtNext(h, 1)
        if evs:
            r.primero = _xml_datos(win32evtlog.EvtRender(evs[0], win32evtlog.EvtRenderEventXml))["_fecha"]
    except pywintypes.error:
        pass
    return r


def cambiar_tamano_registro(bytes_: int) -> None:
    if bytes_ < 20 << 20:
        raise ValueError("Mínimo 20 MB")
    destino = os.path.join(paths.auditoria_dir(), "registro_antes.json")
    if not os.path.isfile(destino):
        actual = registro_seguridad()
        with open(destino, "w", encoding="utf-8") as f:
            json.dump({"MaxSize": actual.tamano_max}, f)
    r = subprocess.run(["wevtutil", "sl", "Security", f"/ms:{int(bytes_)}"], capture_output=True, timeout=60,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    if r.returncode != 0:
        raise ValueError(((r.stdout or b"") + (r.stderr or b"")).decode("cp850", errors="replace").strip())


def tamano_registro_anterior() -> int:
    try:
        with open(os.path.join(paths.auditoria_dir(), "registro_antes.json"), encoding="utf-8") as f:
            return int(json.load(f).get("MaxSize") or 0)
    except (OSError, ValueError):
        return 0


# ── Carpetas vigiladas (SACL) ──────────────────────────────────────────────

MASCARA_CAMBIOS = 0x2 | 0x4 | 0x40 | 0x10000 | 0x40000 | 0x80000   # escribir, añadir, borrar dentro, borrar, permisos, propietario
MASCARA_LECTURA = 0x1


def _privilegio_seguridad() -> None:
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(),
                                           win32security.TOKEN_ADJUST_PRIVILEGES | win32security.TOKEN_QUERY)
    try:
        luid = win32security.LookupPrivilegeValue(None, win32security.SE_SECURITY_NAME)
        win32security.AdjustTokenPrivileges(token, False, [(luid, win32security.SE_PRIVILEGE_ENABLED)])
        if win32api.GetLastError() != 0:
            raise ValueError("Para auditar carpetas, MASys debe ejecutarse como administrador.")
    finally:
        win32api.CloseHandle(token)


def leer_sacl(ruta: str) -> str:
    """Parte S: del descriptor (auditoría) de la carpeta; «» si no tiene."""
    _privilegio_seguridad()
    sd = win32security.GetNamedSecurityInfo(perm.ruta_larga(ruta), win32security.SE_FILE_OBJECT,
                                            win32security.SACL_SECURITY_INFORMATION)
    sddl = win32security.ConvertSecurityDescriptorToStringSecurityDescriptor(
        sd, win32security.SDDL_REVISION_1, win32security.SACL_SECURITY_INFORMATION)
    i = sddl.find("S:")
    return sddl[i:] if i >= 0 else ""


def _escribir_sacl(ruta: str, sddl_s: str) -> None:
    _privilegio_seguridad()
    sd = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(sddl_s or "S:", win32security.SDDL_REVISION_1)
    sacl = sd.GetSecurityDescriptorSacl()
    if sacl is None:
        sacl = win32security.ACL()
    win32security.SetNamedSecurityInfo(perm.ruta_larga(ruta), win32security.SE_FILE_OBJECT,
                                       win32security.SACL_SECURITY_INFORMATION, None, None, None, sacl)


def _vigiladas_json() -> str:
    return os.path.join(paths.auditoria_dir(), "carpetas.json")


def carpetas_vigiladas() -> Dict[str, Dict[str, str]]:
    """{ruta: {"antes": SACL anterior, "desde": fecha, "lecturas": "0/1"}} de las carpetas vigiladas desde MASys."""
    try:
        with open(_vigiladas_json(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _guardar_vigiladas(d: Dict) -> None:
    tmp = _vigiladas_json() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, _vigiladas_json())


def vigilar(ruta: str, lecturas: bool = False) -> None:
    """Añade la entrada de auditoría (Todos, aciertos, heredable) a la carpeta. Windows la propaga a todo lo de
    dentro: en carpetas muy grandes tarda."""
    ruta = perm.normalizar_raiz(ruta)
    if not os.path.isdir(perm.ruta_larga(ruta)):
        raise ValueError(f"No existe la carpeta {ruta}")
    antes = leer_sacl(ruta)
    m = MASCARA_CAMBIOS | (MASCARA_LECTURA if lecturas else 0)
    ace = f"(AU;OICISA;0x{m:x};;;WD)"
    base = antes if antes else "S:"
    # Se quita una entrada igual anterior de MASys para no duplicar
    for viejo in (f"(AU;OICISA;0x{MASCARA_CAMBIOS:x};;;WD)", f"(AU;OICISA;0x{MASCARA_CAMBIOS | MASCARA_LECTURA:x};;;WD)"):
        base = base.replace(viejo, "")
    _escribir_sacl(ruta, base + ace)
    d = carpetas_vigiladas()
    previo = d.get(ruta, {}).get("antes", antes)
    d[ruta] = {"antes": previo, "desde": datetime.now().isoformat(timespec="seconds"), "lecturas": "1" if lecturas else "0"}
    _guardar_vigiladas(d)


def dejar_de_vigilar(ruta: str) -> None:
    """Vuelve a poner la SACL que tenía la carpeta antes de vigilarla."""
    d = carpetas_vigiladas()
    info = d.get(ruta)
    if info is None:
        raise ValueError("Esa carpeta no está auditada desde MASys.")
    if os.path.isdir(perm.ruta_larga(ruta)):
        _escribir_sacl(ruta, info.get("antes") or "S:")
    d.pop(ruta, None)
    _guardar_vigiladas(d)


# ── Eventos ────────────────────────────────────────────────────────────────

EVENTOS = {5140: "Acceso a un recurso compartido", 5145: "Acceso a un archivo por la red", 4663: "Cambio en una carpeta auditada",
           4624: "Inicio de sesión", 4625: "Inicio de sesión fallido", 4634: "Cierre de sesión"}
TIPOS_LOGON = {"2": "Local (interactivo)", "3": "Por la red", "4": "Tarea", "5": "Servicio", "7": "Desbloqueo",
               "8": "Red (texto claro)", "9": "Otras credenciales", "10": "Escritorio remoto", "11": "En caché"}
_NS = "{http://schemas.microsoft.com/win/2004/08/events/event}"


def _xml_datos(xml: str) -> Dict[str, str]:
    raiz = ET.fromstring(xml)
    d: Dict[str, str] = {}
    sistema = raiz.find(_NS + "System")
    if sistema is not None:
        d["_id"] = (sistema.findtext(_NS + "EventID") or "").strip()
        d["_registro"] = (sistema.findtext(_NS + "EventRecordID") or "").strip()
        d["_equipo"] = (sistema.findtext(_NS + "Computer") or "").strip()
        t = sistema.find(_NS + "TimeCreated")
        d["_fecha"] = _fecha_local(t.get("SystemTime") if t is not None else "")
    datos = raiz.find(_NS + "EventData")
    if datos is not None:
        for x in datos.findall(_NS + "Data"):
            d[x.get("Name") or ""] = (x.text or "").strip()
    return d


def _fecha_local(utc: str) -> str:
    """«2026-11-19T07:21:03.1234567Z» (UTC) → «2026-11-19T08:21:03» (hora local)."""
    if not utc:
        return ""
    s = utc.rstrip("Z")
    if "." in s:
        s = s[:s.index(".")]
    try:
        import calendar
        dt = datetime.fromisoformat(s)
        return datetime.fromtimestamp(calendar.timegm(dt.timetuple())).isoformat(timespec="seconds")
    except ValueError:
        return s


def _ip(v: str) -> str:
    v = (v or "").strip()
    return "" if v in ("-", "::1", "127.0.0.1") else v.replace("::ffff:", "")


def _limpio(v: str) -> str:
    v = (v or "").strip()
    return "" if v == "-" else v


def _consulta(ids: Iterable[int], dias: int) -> str:
    cond = " or ".join(f"EventID={i}" for i in ids)
    ms = int(dias) * 86400000
    return f"*[System[({cond}) and TimeCreated[timediff(@SystemTime) <= {ms}]]]"


def archivados() -> List[str]:
    carpeta = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "winevt", "Logs")
    try:
        return sorted(os.path.join(carpeta, n) for n in os.listdir(carpeta)
                      if n.lower().startswith("archive-security-") and n.lower().endswith(".evtx"))
    except OSError:
        return []


def leer_eventos(ids: Iterable[int], dias: int, con_archivados: bool = False, maximo: int = 300000,
                 progreso: Optional[Callable[[int, str], None]] = None, parar: Optional[Callable[[], bool]] = None,
                 sin_equipos: bool = True) -> Tuple[List[Tuple], str]:
    """Lee los eventos y los devuelve como filas para historial.guardar_eventos. (filas, aviso)."""
    ids = list(ids)
    fuentes: List[Tuple[str, int]] = [("Security", win32evtlog.EvtQueryChannelPath)]
    if con_archivados:
        fuentes += [(p, win32evtlog.EvtQueryFilePath) for p in archivados()]
    filas: List[Tuple] = []
    logons: Dict[str, Tuple[str, str]] = {}
    aviso = ""
    q = _consulta(ids + ([4624] if 4663 in ids and 4624 not in ids else []), dias)
    for fuente, tipo in fuentes:
        if parar and parar():
            break
        registro = "Security" if tipo == win32evtlog.EvtQueryChannelPath else os.path.basename(fuente)
        try:
            h = win32evtlog.EvtQuery(fuente, tipo | win32evtlog.EvtQueryReverseDirection, q)
        except pywintypes.error as e:
            aviso = f"No se pudo leer {registro}: {e.strerror}"
            continue
        while True:
            if parar and parar():
                break
            try:
                lote = win32evtlog.EvtNext(h, 256)
            except pywintypes.error:
                break
            if not lote:
                break
            for ev in lote:
                try:
                    d = _xml_datos(win32evtlog.EvtRender(ev, win32evtlog.EvtRenderEventXml))
                except (pywintypes.error, ET.ParseError):
                    continue
                f = _fila(d, registro, sin_equipos)
                if d.get("_id") == "4624":
                    lid = d.get("TargetLogonId") or ""
                    if lid:
                        logons[lid.lower()] = (_ip(d.get("IpAddress")), d.get("WorkstationName") or "")
                if f is not None and f[2] in ids:
                    filas.append(f)
            if progreso and len(filas) % 2560 < 256:
                progreso(len(filas), f"Leyendo {registro}: {len(filas)} eventos")
            if len(filas) >= maximo:
                aviso = f"Se han leído los {maximo} más recientes; reduce el número de días para verlos todos."
                break
        if len(filas) >= maximo:
            break
    # 4663 sin IP: la de su sesión de red
    salida = []
    for f in filas:
        if f[2] == 4663 and not f[5] and f[10]:
            ip, eq = logons.get(f[10].lower(), ("", ""))
            f = f[:5] + (ip, eq or f[6]) + f[7:]
        salida.append(f)
    return salida, aviso


def _fila(d: Dict[str, str], registro: str, sin_equipos: bool) -> Optional[Tuple]:
    try:
        i = int(d.get("_id") or 0)
    except ValueError:
        return None
    num = int(d.get("_registro") or 0)
    fecha = d.get("_fecha", "")
    clave_reg = f"{registro}"
    if i in (5140, 5145):
        u = d.get("SubjectUserName") or ""
        if sin_equipos and u.endswith("$"):
            return None
        usuario = f"{d.get('SubjectDomainName')}\\{u}" if d.get("SubjectDomainName") else u
        recurso = (d.get("ShareName") or "").replace("\\\\*\\", "")
        objeto = d.get("RelativeTargetName") or d.get("ShareLocalPath") or ""
        return (clave_reg, num, i, fecha, usuario, _ip(d.get("IpAddress")), "", recurso, objeto,
                d.get("AccessMask") or "", d.get("SubjectLogonId") or "", "", "")
    if i in (4624, 4625, 4634):
        u = d.get("TargetUserName") or ""
        tipo = d.get("LogonType") or ""
        if sin_equipos and (u.endswith("$") or u.upper() in ("SYSTEM", "SISTEMA", "SERVICIO LOCAL", "LOCAL SERVICE",
                                                               "SERVICIO DE RED", "NETWORK SERVICE", "DWM-1", "UMFD-0")):
            return None
        if i != 4625 and tipo not in ("3", "10", "8"):
            return None                 # solo red y escritorio remoto
        usuario = f"{d.get('TargetDomainName')}\\{u}" if d.get("TargetDomainName") else u
        acceso = ""
        if i == 4625:
            acceso = d.get("SubStatus") or d.get("Status") or ""
        return (clave_reg, num, i, fecha, usuario, _ip(d.get("IpAddress")), _limpio(d.get("WorkstationName")), "", "",
                acceso, d.get("TargetLogonId") or "", TIPOS_LOGON.get(tipo, tipo), _limpio(d.get("LogonProcessName")))
    if i == 4663:
        u = d.get("SubjectUserName") or ""
        if sin_equipos and u.endswith("$"):
            return None
        usuario = f"{d.get('SubjectDomainName')}\\{u}" if d.get("SubjectDomainName") else u
        return (clave_reg, num, i, fecha, usuario, "", "", "", d.get("ObjectName") or "", d.get("AccessMask") or "",
                d.get("SubjectLogonId") or "", "", d.get("ProcessName") or "")
    return None


def texto_acceso(mascara: str) -> str:
    try:
        m = int(mascara, 16) if str(mascara).lower().startswith("0x") else int(mascara)
    except (TypeError, ValueError):
        return mascara or ""
    p = []
    if m & 0x10000:
        p.append("Eliminar o renombrar")
    if m & 0x40:
        p.append("Eliminar contenido")
    if m & 0x2:
        p.append("Escribir")
    if m & 0x4:
        p.append("Añadir")
    if m & 0x40000:
        p.append("Cambiar permisos")
    if m & 0x80000:
        p.append("Cambiar propietario")
    if m & 0x1:
        p.append("Leer")
    return ", ".join(p) or mascara


# ── Sesiones de red (4624 → 4634) ──────────────────────────────────────────

@dataclass
class SesionLogon:
    usuario: str
    ip: str
    equipo: str
    tipo: str
    inicio: str
    fin: str
    segundos: int


def sesiones_logon(filas: List[Tuple]) -> List[SesionLogon]:
    """Empareja cada inicio de sesión (4624) con su cierre (4634) por el identificador de sesión."""
    cierres = {}
    for f in filas:
        if f[2] == 4634 and f[10]:
            cierres.setdefault(f[10].lower(), f[3])
    salida = []
    for f in filas:
        if f[2] != 4624:
            continue
        fin = cierres.get((f[10] or "").lower(), "")
        seg = 0
        if fin:
            try:
                seg = max(0, int((datetime.fromisoformat(fin) - datetime.fromisoformat(f[3])).total_seconds()))
            except ValueError:
                seg = 0
        salida.append(SesionLogon(f[4], f[5], f[6], f[11], f[3], fin, seg))
    salida.sort(key=lambda s: s.inicio, reverse=True)
    return salida


# ── Alertas: borrados o renombrados masivos ────────────────────────────────

@dataclass
class Alerta:
    usuario: str
    ip: str
    desde: str
    hasta: str
    cuantos: int
    ejemplos: List[str] = field(default_factory=list)
    carpetas: List[str] = field(default_factory=list)


def alertas(filas: List[Tuple], umbral: int, minutos: int) -> List[Alerta]:
    """Una cuenta que borra o renombra al menos `umbral` elementos en `minutos` minutos (eventos 4663 y 5145 con el
    derecho de borrar). Las ventanas que se solapan se juntan en una sola alerta."""
    por_usuario: Dict[str, List[Tuple[datetime, str, str]]] = defaultdict(list)
    for f in filas:
        if f[2] not in (4663, 5145):
            continue
        try:
            m = int(f[9], 16) if str(f[9]).lower().startswith("0x") else int(f[9] or 0)
        except ValueError:
            continue
        if not m & 0x10000:
            continue
        try:
            t = datetime.fromisoformat(f[3])
        except ValueError:
            continue
        por_usuario[f[4]].append((t, f[8], f[5]))
    salida = []
    ventana = timedelta(minutes=max(1, int(minutos)))
    for usuario, lista in por_usuario.items():
        lista.sort()
        i = 0
        actual: Optional[Alerta] = None
        for j in range(len(lista)):
            while lista[j][0] - lista[i][0] > ventana:
                i += 1
            if j - i + 1 >= umbral:
                ini, fin = lista[i][0], lista[j][0]
                if actual is not None and datetime.fromisoformat(actual.hasta) + ventana >= ini:
                    actual.hasta = fin.isoformat(timespec="seconds")
                else:
                    actual = Alerta(usuario, lista[j][2], ini.isoformat(timespec="seconds"),
                                    fin.isoformat(timespec="seconds"), 0)
                    salida.append(actual)
        for a in [x for x in salida if x.usuario == usuario]:
            dentro = [x for x in lista if a.desde <= x[0].isoformat(timespec="seconds") <= a.hasta]
            a.cuantos = len(dentro)
            a.ejemplos = [x[1] for x in dentro[:10]]
            carpetas = []
            for x in dentro:
                c = os.path.dirname(x[1])
                if c and c not in carpetas:
                    carpetas.append(c)
            a.carpetas = carpetas[:10]
            if not a.ip:
                a.ip = next((x[2] for x in dentro if x[2]), "")
    salida.sort(key=lambda a: a.desde, reverse=True)
    return salida


def importar(dias: int, con_archivados: bool, progreso=None, parar=None) -> Tuple[int, int, str]:
    """Lee los eventos de las subcategorías y los guarda en el historial. (leídos, nuevos, aviso)."""
    filas, aviso = leer_eventos(list(EVENTOS), dias, con_archivados, progreso=progreso, parar=parar)
    nuevos = historial.guardar_eventos(filas)
    return len(filas), nuevos, aviso
