"""Cuentas con acceso: de dominio o locales, activas, desactivadas, bloqueadas, eliminadas o que llevan tiempo sin
entrar, y los miembros de cada grupo (también los de grupos dentro de grupos).

Sirve igual en dominio que en grupo de trabajo: las cuentas locales se leen con la API de red de Windows
(NetUserGetInfo, NetLocalGroupGetMembers) y las de dominio con Active Directory (ADSI)."""
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional, Set, Tuple

import pywintypes
import win32api
import win32con
import win32net
import win32security

from msys.domain import permisos as perm

log = logging.getLogger("msys.servidor_archivos")

UF_ACCOUNTDISABLE, UF_LOCKOUT, UF_DONT_EXPIRE_PASSWD = 0x2, 0x10, 0x10000
ADS_UF_ACCOUNTDISABLE, ADS_UF_LOCKOUT, ADS_UF_DONT_EXPIRE_PASSWD = 0x2, 0x10, 0x10000

ACTIVA, DESACTIVADA, BLOQUEADA, ELIMINADA, INACTIVA, NUNCA = (
    "Activa", "Desactivada", "Bloqueada", "Eliminada", "Inactiva", "Sin inicios de sesión")


@dataclass
class Equipo:
    nombre: str
    dominio: str = ""             # nombre del dominio o del grupo de trabajo
    en_dominio: bool = False
    dns: str = ""


def equipo() -> Equipo:
    e = Equipo(perm.equipo_local())
    try:
        nombre, estado = win32net.NetGetJoinInformation(None)
        e.dominio = nombre or ""
        e.en_dominio = estado == 3          # NetSetupDomainName
    except pywintypes.error:
        pass
    try:
        e.dns = win32api.GetComputerNameEx(win32con.ComputerNameDnsDomain) or ""
    except pywintypes.error:
        e.dns = ""
    return e


@dataclass
class Cuenta:
    sid: str
    nombre: str
    tipo: str
    estado: str = ""
    ultimo: str = ""              # último inicio de sesión (ISO)
    dias: Optional[int] = None    # días sin entrar
    nunca_caduca: bool = False
    descripcion: str = ""
    carpetas: int = 0             # carpetas con permiso propio de esta cuenta
    recursos: List[str] = field(default_factory=list)
    nivel: str = ""               # el nivel más alto que se le da
    miembros: int = 0             # en los grupos
    error: str = ""


def _ad_fecha(valor) -> str:
    """Fecha de AD (entero de 100 ns desde 1601, a veces como objeto con HighPart / LowPart) → ISO local."""
    try:
        if hasattr(valor, "HighPart"):
            n = (int(valor.HighPart) << 32) + (int(valor.LowPart) & 0xFFFFFFFF)
        else:
            n = int(valor)
    except (TypeError, ValueError):
        return ""
    if n <= 0 or n >= 0x7FFFFFFFFFFFFFFF:
        return ""
    seg = n / 10_000_000 - 11644473600
    try:
        return datetime.fromtimestamp(seg).isoformat(timespec="seconds")
    except (OSError, ValueError, OverflowError):
        return ""


def _dias(iso: str) -> Optional[int]:
    if not iso:
        return None
    try:
        return max(0, (datetime.now() - datetime.fromisoformat(iso)).days)
    except ValueError:
        return None


def es_local(nombre: str) -> bool:
    dom = nombre.rpartition("\\")[0]
    return not dom or dom.upper() in (perm.equipo_local().upper(), "BUILTIN", "NT AUTHORITY", "NT SERVICE",
                                      "ENTIDAD NT", "AUTORIDAD NT")


def info_local(nombre: str, sid: str, tipo: int, inactiva_dias: int) -> Cuenta:
    c = Cuenta(sid, nombre, perm.TIPOS_CUENTA.get(tipo, ""))
    cuenta = nombre.rpartition("\\")[2]
    if tipo != 1:
        c.estado = ACTIVA
        return c
    try:
        i = win32net.NetUserGetInfo(None, cuenta, 3)
    except pywintypes.error as e:
        c.error = e.strerror
        return c
    flags = int(i.get("flags") or 0)
    ultimo = int(i.get("last_logon") or 0)
    c.ultimo = datetime.fromtimestamp(ultimo).isoformat(timespec="seconds") if ultimo else ""
    c.dias = _dias(c.ultimo)
    c.nunca_caduca = bool(flags & UF_DONT_EXPIRE_PASSWD)
    c.descripcion = i.get("comment") or ""
    c.estado = _estado(flags & UF_ACCOUNTDISABLE, flags & UF_LOCKOUT, c.ultimo, c.dias, inactiva_dias)
    return c


def _estado(desactivada, bloqueada, ultimo: str, dias: Optional[int], inactiva_dias: int) -> str:
    if desactivada:
        return DESACTIVADA
    if bloqueada:
        return BLOQUEADA
    if not ultimo:
        return NUNCA
    if dias is not None and dias > inactiva_dias:
        return INACTIVA
    return ACTIVA


def info_dominio(nombre: str, sid: str, tipo: int, inactiva_dias: int) -> Cuenta:
    c = Cuenta(sid, nombre, perm.TIPOS_CUENTA.get(tipo, ""))
    try:
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        try:
            o = win32com.client.GetObject(f"LDAP://<SID={sid}>")
            c.descripcion = str(_ad(o, "description") or "")
            if tipo == 1:
                uac = int(_ad(o, "userAccountControl") or 0)
                ultimo = _ad_fecha(_ad(o, "lastLogonTimestamp"))
                c.ultimo = ultimo
                c.dias = _dias(ultimo)
                c.nunca_caduca = bool(uac & ADS_UF_DONT_EXPIRE_PASSWD)
                bloqueo = _ad_fecha(_ad(o, "lockoutTime"))
                c.estado = _estado(uac & ADS_UF_ACCOUNTDISABLE, bool(bloqueo), ultimo, c.dias, inactiva_dias)
            else:
                c.estado = ACTIVA
                miembros = _ad(o, "member")
                c.miembros = len(miembros) if isinstance(miembros, (list, tuple)) else (1 if miembros else 0)
        finally:
            pythoncom.CoUninitialize()
    except Exception as e:          # sin dominio a la vista o sin permiso de lectura en AD
        c.error = f"No se pudo consultar Active Directory: {e}"
    return c


def _ad(o, atributo):
    try:
        return o.Get(atributo)
    except Exception:
        return None


def cuentas_de(lec: perm.Lectura, inactiva_dias: int = 90, progreso=None) -> List[Cuenta]:
    """Todas las cuentas y grupos que aparecen en los permisos leídos (salvo las de Windows), con su estado y en
    cuántas carpetas tienen permiso propio."""
    uso: Dict[str, Tuple[int, int]] = {}
    for e in lec.elementos:
        if e.error or not e.sddl:
            continue
        vistos = set()
        for x in e.descriptor.propias:
            # Cualquier entrada propia cuenta (también «solo para lo de dentro» y las de denegar)
            n, m = uso.get(x.sid, (0, 0))
            if x.sid not in vistos and e.carpeta:
                n += 1
                vistos.add(x.sid)
            if x.permitir:
                m = max(m, perm.mascara_efectiva(x.mascara))
            uso[x.sid] = (n, m)
    recursos: Dict[str, List[str]] = {}
    for r in lec.recursos:
        for x in r.descriptor.entradas:
            recursos.setdefault(x.sid, []).append(r.nombre)
    # Solo cuentas y grupos de dominio o del equipo (S-1-5-21-…): las de Windows (Todos, SYSTEM…) no tienen estado
    sids = [s for s in set(uso) | set(recursos) if s.startswith("S-1-5-21-")]
    total = len(sids)
    salida: List[Cuenta] = []

    def una(s: str) -> Cuenta:
        nombre, tipo = lec.nombre(s), lec.tipo(s)
        if lec.huerfana(s):
            c = Cuenta(s, nombre, "Eliminada", ELIMINADA)
        elif es_local(nombre):
            c = info_local(nombre, s, tipo, inactiva_dias)
        else:
            c = info_dominio(nombre, s, tipo, inactiva_dias)
        n, m = uso.get(s, (0, 0))
        c.carpetas = n
        c.nivel = perm.nombre_nivel(m) if m else ""
        c.recursos = sorted(set(recursos.get(s, [])), key=str.lower)
        return c

    with ThreadPoolExecutor(max_workers=8) as pool:
        for i, c in enumerate(pool.map(una, sids), 1):
            salida.append(c)
            if progreso and i % 10 == 0:
                progreso(i, f"Cuentas: {i} de {total}")
    orden = {ELIMINADA: 0, DESACTIVADA: 1, BLOQUEADA: 2, INACTIVA: 3, NUNCA: 4, ACTIVA: 5}
    salida.sort(key=lambda c: (orden.get(c.estado, 6), c.nombre.lower()))
    return salida


# ── Miembros de un grupo ───────────────────────────────────────────────────

@dataclass
class Miembro:
    nombre: str
    tipo: str
    via: str                      # grupo por el que llega («» = directo)
    estado: str = ""


def miembros(nombre_grupo: str, sid: str = "", maximo: int = 5000) -> Tuple[List[Miembro], str]:
    """Miembros (también los de grupos dentro de grupos) de un grupo local o de dominio. (miembros, aviso)."""
    if es_local(nombre_grupo):
        return _miembros_locales(nombre_grupo, maximo)
    return _miembros_dominio(sid or perm.resolver_cuenta(nombre_grupo)[0], maximo)


def _miembros_locales(nombre_grupo: str, maximo: int) -> Tuple[List[Miembro], str]:
    salida: List[Miembro] = []
    aviso = ""
    vistos: Set[str] = set()

    def recorrer(grupo: str, via: str):
        if len(salida) >= maximo or grupo.lower() in vistos:
            return
        vistos.add(grupo.lower())
        try:
            filas, _t, _r = win32net.NetLocalGroupGetMembers(None, grupo.rpartition("\\")[2], 2)
        except pywintypes.error as e:
            nonlocal aviso
            aviso = f"No se pudieron leer los miembros de {grupo}: {e.strerror}"
            return
        for f in filas:
            n = f.get("domainandname") or ""
            uso = int(f.get("sidusage") or 0)
            salida.append(Miembro(n, perm.TIPOS_CUENTA.get(uso, ""), via))
            if uso in (2, 4) and not es_local(n):
                try:
                    sid = win32security.ConvertSidToStringSid(f["sid"])
                    sub, av = _miembros_dominio(sid, maximo - len(salida), via=n)
                    salida.extend(sub)
                    aviso = aviso or av
                except Exception:
                    pass
            elif uso == 4:
                recorrer(n, n)
    recorrer(nombre_grupo, "")
    return salida, aviso


def _miembros_dominio(sid: str, maximo: int, via: str = "") -> Tuple[List[Miembro], str]:
    salida: List[Miembro] = []
    try:
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        try:
            vistos: Set[str] = set()

            def recorrer(o, via_: str):
                for m in o.Members():
                    if len(salida) >= maximo:
                        return
                    clase = str(m.Class).lower()
                    nombre = str(_ad(m, "sAMAccountName") or m.Name)
                    if clase == "group":
                        salida.append(Miembro(nombre, "Grupo", via_))
                        dn = str(_ad(m, "distinguishedName") or "")
                        if dn and dn not in vistos:
                            vistos.add(dn)
                            recorrer(m, nombre)
                    else:
                        uac = int(_ad(m, "userAccountControl") or 0)
                        salida.append(Miembro(nombre, "Equipo" if clase == "computer" else "Usuario", via_,
                                              DESACTIVADA if uac & ADS_UF_ACCOUNTDISABLE else ACTIVA))
            grupo = win32com.client.GetObject(f"LDAP://<SID={sid}>")
            recorrer(grupo, via)
        finally:
            pythoncom.CoUninitialize()
        return salida, ""
    except Exception as e:
        return salida, f"No se pudo consultar Active Directory: {e}"
