"""Unidades de red mapeadas en este equipo: las conectadas ahora, las fijas de cada perfil de usuario (también de los
que no tienen la sesión abierta), las que reparte la directiva de grupo (Drives.xml de SYSVOL) y las credenciales
guardadas (solo destino, usuario y tipo: nunca la contraseña).

Los perfiles sin sesión se leen montando una COPIA de su NTUSER.DAT (reg load abre el archivo en escritura: nunca el
original) y se desmonta y borra al terminar."""
import glob
import logging
import os
import shutil
import subprocess
import tempfile
import uuid
import winreg
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Tuple

import pywintypes
import win32security
import win32wnet

from msys.domain import permisos as perm

log = logging.getLogger("msys.servidor_archivos")


@dataclass
class Unidad:
    letra: str
    destino: str
    usuario: str = ""           # perfil al que pertenece
    origen: str = ""            # Conectada ahora / Fija del perfil / Directiva de grupo
    cuenta: str = ""            # usuario con el que se conecta (si es otro)
    detalle: str = ""


# ── Conectadas ahora ───────────────────────────────────────────────────────

def conectadas() -> List[Unidad]:
    """Unidades de red de la sesión de MASys. Ojo: abierto como administrador, Windows puede no ver las de la
    sesión normal (por eso se leen también las fijas de cada perfil)."""
    salida = []
    for alcance, origen in ((1, "Conectada ahora"), (3, "Recordada")):     # RESOURCE_CONNECTED / RESOURCE_REMEMBERED
        h = None
        try:
            h = win32wnet.WNetOpenEnum(alcance, 1, 0, None)                 # RESOURCETYPE_DISK
            while True:
                lote = win32wnet.WNetEnumResource(h, 64)
                if not lote:
                    break
                for r in lote:
                    if r.lpLocalName:
                        salida.append(Unidad(r.lpLocalName.upper(), r.lpRemoteName or "", os.environ.get("USERNAME", ""),
                                             origen, detalle=r.lpProvider or ""))
        except pywintypes.error as e:
            log.info("WNetEnumResource: %s", e)
        finally:
            try:
                if h:
                    win32wnet.WNetCloseEnum(h)
            except pywintypes.error:
                pass
    # Sin duplicados (REMEMBERED y CONNECTED pueden repetir)
    vistas, unicas = set(), []
    for u in salida:
        k = (u.letra, u.destino.lower())
        if k not in vistas:
            vistas.add(k)
            unicas.append(u)
    return unicas


# ── Fijas de cada perfil ───────────────────────────────────────────────────

def _nombre(sid: str) -> str:
    try:
        n, d, _t = win32security.LookupAccountSid(None, win32security.ConvertStringSidToSid(sid))
        return f"{d}\\{n}" if d else n
    except pywintypes.error:
        return sid


def _leer_network(raiz, ruta: str, usuario: str) -> List[Unidad]:
    salida = []
    try:
        with winreg.OpenKey(raiz, ruta) as k:
            i = 0
            while True:
                try:
                    letra = winreg.EnumKey(k, i)
                except OSError:
                    break
                i += 1
                try:
                    with winreg.OpenKey(k, letra) as kk:
                        destino = _valor(kk, "RemotePath")
                        cuenta = _valor(kk, "UserName")
                        salida.append(Unidad(f"{letra.upper()}:", destino, usuario, "Fija del perfil", cuenta or ""))
                except OSError:
                    continue
    except OSError:
        pass
    return salida


def _valor(k, nombre: str) -> str:
    try:
        return str(winreg.QueryValueEx(k, nombre)[0] or "")
    except OSError:
        return ""


def perfiles() -> List[Tuple[str, str, bool]]:
    """[(SID, carpeta del perfil, cargado)] de los perfiles de usuario del equipo (sin los de servicio)."""
    salida = []
    cargados = set()
    i = 0
    while True:
        try:
            cargados.add(winreg.EnumKey(winreg.HKEY_USERS, i).upper())
        except OSError:
            break
        i += 1
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList") as k:
            j = 0
            while True:
                try:
                    sid = winreg.EnumKey(k, j)
                except OSError:
                    break
                j += 1
                if not sid.startswith("S-1-5-21-"):
                    continue
                try:
                    with winreg.OpenKey(k, sid) as kk:
                        carpeta = os.path.expandvars(_valor(kk, "ProfileImagePath"))
                except OSError:
                    continue
                salida.append((sid, carpeta, sid.upper() in cargados))
    except OSError:
        pass
    return salida


def fijas(cargar_sin_sesion: bool = True) -> Tuple[List[Unidad], List[str]]:
    """Unidades fijas (HKCU\\Network) de todos los perfiles. (unidades, avisos)."""
    salida: List[Unidad] = []
    avisos: List[str] = []
    for sid, carpeta, cargado in perfiles():
        usuario = _nombre(sid)
        if cargado:
            salida += _leer_network(winreg.HKEY_USERS, sid + r"\Network", usuario)
            continue
        if not cargar_sin_sesion:
            continue
        ntuser = os.path.join(carpeta, "NTUSER.DAT")
        if not os.path.isfile(ntuser):
            continue
        u, aviso = _leer_copia(ntuser, usuario)
        salida += u
        if aviso:
            avisos.append(aviso)
    return salida, avisos


def _leer_copia(ntuser: str, usuario: str) -> Tuple[List[Unidad], str]:
    tmp = tempfile.mkdtemp(prefix="mapermisos_hive_")
    clave = "MASys_" + uuid.uuid4().hex[:8]
    copia = os.path.join(tmp, "NTUSER.DAT")
    try:
        try:
            shutil.copy2(ntuser, copia)
            for extra in ("NTUSER.DAT.LOG1", "NTUSER.DAT.LOG2"):
                p = os.path.join(os.path.dirname(ntuser), extra)
                if os.path.isfile(p):
                    shutil.copy2(p, os.path.join(tmp, extra))
        except OSError as e:
            return [], f"{usuario}: no se pudo copiar su perfil ({e.strerror})"
        r = subprocess.run(["reg", "load", f"HKU\\{clave}", copia], capture_output=True, timeout=60,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        if r.returncode != 0:
            return [], f"{usuario}: no se pudo leer su perfil"
        try:
            return _leer_network(winreg.HKEY_USERS, clave + r"\Network", usuario), ""
        finally:
            subprocess.run(["reg", "unload", f"HKU\\{clave}"], capture_output=True, timeout=60,
                           creationflags=subprocess.CREATE_NO_WINDOW)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── Directiva de grupo ─────────────────────────────────────────────────────

def directiva(dominio_dns: str) -> Tuple[List[Unidad], str]:
    """Unidades que reparte la directiva de grupo (Preferencias › Asignaciones de unidades) en SYSVOL."""
    if not dominio_dns:
        return [], "El equipo no está en un dominio."
    base = f"\\\\{dominio_dns}\\SYSVOL\\{dominio_dns}\\Policies"
    if not os.path.isdir(base):
        return [], f"No se puede abrir {base}"
    nombres = _nombres_gpo()
    salida = []
    for xml in glob.glob(os.path.join(base, "*", "User", "Preferences", "Drives", "Drives.xml")):
        guid = xml.split(os.sep)[-5] if len(xml.split(os.sep)) >= 5 else ""
        gpo = nombres.get(guid.upper(), guid)
        try:
            raiz = ET.parse(xml).getroot()
        except (ET.ParseError, OSError):
            continue
        for d in raiz.iter("Drive"):
            p = d.find("Properties")
            if p is None:
                continue
            letra = (p.get("letter") or "").upper()
            accion = {"C": "Crear", "R": "Sustituir", "U": "Actualizar", "D": "Quitar"}.get(p.get("action") or "", "")
            filtros = []
            f = d.find("Filters")
            if f is not None:
                for g in f:
                    n = g.get("name") or g.get("value") or ""
                    if n:
                        filtros.append(("No " if g.get("not") == "1" else "") + n)
            salida.append(Unidad(f"{letra}:" if letra else "(primera libre)", p.get("path") or "",
                                 ", ".join(filtros) or "Todos", "Directiva de grupo", p.get("userName") or "",
                                 f"{gpo} · {accion}" + (f" · {p.get('label')}" if p.get("label") else "")))
    return salida, ""


def _nombres_gpo() -> Dict[str, str]:
    """{GUID: nombre} de las directivas de grupo (de Active Directory)."""
    try:
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        try:
            raiz = win32com.client.GetObject("LDAP://RootDSE")
            dn = raiz.Get("defaultNamingContext")
            cont = win32com.client.GetObject(f"LDAP://CN=Policies,CN=System,{dn}")
            return {str(o.Get("cn")).upper(): str(o.Get("displayName")) for o in cont}
        finally:
            pythoncom.CoUninitialize()
    except Exception:
        return {}


# ── Credenciales guardadas ─────────────────────────────────────────────────

@dataclass
class Credencial:
    destino: str
    usuario: str
    tipo: str
    guardada: str
    persistencia: str


def credenciales() -> Tuple[List[Credencial], str]:
    """Credenciales del Administrador de credenciales del usuario que ejecuta MASys (sin las contraseñas)."""
    try:
        import win32cred
    except ImportError:
        return [], "Falta win32cred"
    try:
        lista = win32cred.CredEnumerate(None, 0) or []
    except pywintypes.error as e:
        if e.winerror == 1168:           # ERROR_NOT_FOUND: no hay ninguna
            return [], ""
        return [], f"No se pudieron leer: {e.strerror}"
    tipos = {1: "Genérica", 2: "Windows (dominio)", 3: "Certificado", 4: "Pasaporte", 5: "Certificado genérico"}
    pers = {1: "Esta sesión", 2: "Este equipo", 3: "Empresa (itinerante)"}
    salida = []
    for c in lista:
        destino = (c.get("TargetName") or "").replace("Domain:target=", "").replace("LegacyGeneric:target=", "")
        cuando = c.get("LastWritten")
        try:
            fecha = datetime.fromtimestamp(cuando.timestamp()).isoformat(timespec="seconds") if cuando else ""
        except (OSError, ValueError, AttributeError):
            fecha = ""
        salida.append(Credencial(destino, c.get("UserName") or "", tipos.get(c.get("Type"), str(c.get("Type"))),
                                 fecha, pers.get(c.get("Persist"), "")))
    salida.sort(key=lambda x: x.destino.lower())
    return salida, ""


def servidor_de(destino: str) -> str:
    d = (destino or "").lstrip("\\")
    return d.split("\\", 1)[0] if d else ""


def apunta_aqui(destino: str) -> bool:
    """True si la unidad apunta a este mismo servidor."""
    s = servidor_de(destino).upper().split(".")[0]
    return bool(s) and s in (perm.equipo_local().upper(), "LOCALHOST", "127.0.0.1")
