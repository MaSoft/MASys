"""Carpetas compartidas de este servidor: lista, permisos de red, configuración de cada recurso (mostrar solo lo que
cada uno puede abrir, trabajar sin conexión, cifrado), configuración SMB del servidor, espacios de nombres DFS y cuotas.
También el acceso real de una cuenta a cada recurso (el más restrictivo entre el permiso de red y el de la carpeta).

Todo se lee de este equipo (la app se ejecuta en el propio servidor)."""
import logging
import os
import winreg
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import pywintypes
import win32net
import win32security

from msys.domain import permisos as perm
from . import ps

log = logging.getLogger("msys.servidor_archivos")

STYPE_DISKTREE, STYPE_PRINTQ, STYPE_DEVICE, STYPE_IPC = 0, 1, 2, 3
STYPE_SPECIAL = 0x80000000
STYPE_TEMPORARY = 0x40000000

CACHE = {"Manual": "Manual (lo que elija cada usuario)", "Documents": "Automático",
         "Programs": "Automático (optimizado para programas)", "BranchCache": "BranchCache",
         "None": "No", "Unknown": "Desconocido"}


@dataclass
class Compartida:
    nombre: str
    ruta: str
    descripcion: str = ""
    tipo: str = "Carpeta"            # Carpeta / Impresora / Dispositivo / IPC
    especial: bool = False           # administrativo (C$, ADMIN$, IPC$…)
    oculto: bool = False             # acaba en $
    usuarios: int = 0                # conectados ahora
    maximo: int = -1                 # -1 = sin límite
    sddl: str = ""                   # permisos de red
    # Configuración (Get-SmbShare; vacío si no se pudo leer)
    abe: Optional[bool] = None       # mostrar solo lo que cada usuario puede abrir
    cache: str = ""                  # trabajar sin conexión
    cifrado: Optional[bool] = None
    continuo: Optional[bool] = None  # disponibilidad continua (clúster)
    ambito: str = ""
    cuota: str = ""                  # cuota FSRM de la carpeta, si la hay
    error: str = ""

    @property
    def descriptor(self) -> perm.Descriptor:
        return perm.Descriptor.desde_sddl(self.sddl) if self.sddl else perm.Descriptor(sin_dacl=True)

    @property
    def unc(self) -> str:
        return f"\\\\{perm.equipo_local()}\\{self.nombre}"


@dataclass
class ConfigServidor:
    smb1: Optional[bool] = None
    smb2: Optional[bool] = None
    cifrado: Optional[bool] = None
    rechazar_sin_cifrar: Optional[bool] = None
    firma_obligatoria: Optional[bool] = None
    firma_activada: Optional[bool] = None
    auditar_smb1: Optional[bool] = None
    sesiones_nulas_restringidas: Optional[bool] = None
    recursos_sesion_nula: List[str] = field(default_factory=list)
    todos_incluye_anonimo: Optional[bool] = None
    restringir_anonimo: Optional[int] = None
    error: str = ""


@dataclass
class Aviso:
    nivel: str          # Crítico / Aviso / Información
    tema: str
    donde: str
    detalle: str
    que_hacer: str


# ── Recursos ───────────────────────────────────────────────────────────────

def _tipo(t: int) -> str:
    base = t & 0xFF
    return {STYPE_DISKTREE: "Carpeta", STYPE_PRINTQ: "Impresora", STYPE_DEVICE: "Dispositivo", STYPE_IPC: "IPC"}.get(base, "Otro")


def listar(con_config: bool = True) -> List[Compartida]:
    """Todos los recursos compartidos del servidor, administrativos incluidos (se filtran en pantalla)."""
    salida: List[Compartida] = []
    nivel = 502
    reanudar = 0
    while True:
        try:
            filas, _total, reanudar = win32net.NetShareEnum(None, nivel, reanudar)
        except pywintypes.error as e:
            if nivel == 502 and e.winerror == 5:      # sin administrador: sin permisos de red
                nivel, reanudar, salida = 2, 0, []
                continue
            if nivel == 2 and e.winerror == 5:
                nivel, reanudar, salida = 1, 0, []
                continue
            raise
        for f in filas:
            t = int(f.get("type") or 0)
            nombre = f.get("netname") or ""
            sd = f.get("security_descriptor") if nivel == 502 else None
            sddl = ""
            if sd:
                try:
                    sddl = win32security.ConvertSecurityDescriptorToStringSecurityDescriptor(
                        sd, win32security.SDDL_REVISION_1, win32security.DACL_SECURITY_INFORMATION)
                except pywintypes.error:
                    sddl = ""
            salida.append(Compartida(
                nombre=nombre, ruta=f.get("path") or "", descripcion=f.get("remark") or "", tipo=_tipo(t),
                especial=bool(t & STYPE_SPECIAL), oculto=nombre.endswith("$"),
                usuarios=int(f.get("current_uses") or 0), maximo=int(f.get("max_uses") or -1) if nivel != 1 else -1,
                sddl=sddl, error="" if nivel == 502 else "Sin permisos de administrador no se pueden leer los permisos de red"))
        if not reanudar:
            break
    if con_config:
        _completar_config(salida)
        _completar_cuotas(salida)
    salida.sort(key=lambda c: (c.especial, c.tipo != "Carpeta", c.nombre.lower()))
    return salida


def _completar_config(recursos: List[Compartida]) -> None:
    try:
        datos = ps.as_list(ps.run_json(
            "Get-SmbShare | Select-Object Name,FolderEnumerationMode,CachingMode,EncryptData,ContinuouslyAvailable,"
            "ScopeName | ForEach-Object { [pscustomobject]@{Name=$_.Name; Abe=[string]$_.FolderEnumerationMode; "
            "Cache=[string]$_.CachingMode; Enc=[bool]$_.EncryptData; Ca=[bool]$_.ContinuouslyAvailable; "
            "Scope=[string]$_.ScopeName} } | ConvertTo-Json -Compress", timeout=40))
    except ps.PsError as e:
        log.info("Get-SmbShare no disponible: %s", e)
        return
    por = {str(d.get("Name", "")).lower(): d for d in datos if isinstance(d, dict)}
    for r in recursos:
        d = por.get(r.nombre.lower())
        if not d:
            continue
        r.abe = d.get("Abe") == "AccessBased"
        r.cache = CACHE.get(d.get("Cache") or "Unknown", d.get("Cache") or "")
        r.cifrado = bool(d.get("Enc"))
        r.continuo = bool(d.get("Ca"))
        r.ambito = d.get("Scope") or ""


def _completar_cuotas(recursos: List[Compartida]) -> None:
    """Cuotas del Administrador de recursos del servidor de archivos (si está instalado)."""
    try:
        datos = ps.as_list(ps.run_json(
            "if (-not (Get-Module -ListAvailable FileServerResourceManager)) { return }; "
            "Get-FsrmQuota -ErrorAction SilentlyContinue | ForEach-Object { [pscustomobject]@{P=$_.Path; S=[int64]$_.Size; "
            "U=[int64]$_.Usage; Soft=[bool]$_.SoftLimit} } | ConvertTo-Json -Compress", timeout=40))
    except ps.PsError:
        return
    from . import fmt
    for r in recursos:
        for q in datos:
            if not isinstance(q, dict) or not r.ruta:
                continue
            if os.path.normcase((q.get("P") or "").rstrip("\\")) == os.path.normcase(r.ruta.rstrip("\\")):
                tipo = "aviso" if q.get("Soft") else "límite"
                r.cuota = f"{fmt.size(q.get('U') or 0)} de {fmt.size(q.get('S') or 0)} ({tipo})"


def cambiar_config(nombre: str, abe: Optional[bool] = None, cache: Optional[str] = None,
                   cifrado: Optional[bool] = None) -> None:
    """Cambia la configuración de un recurso (Set-SmbShare). cache: Manual / Documents / Programs / None."""
    partes = []
    if abe is not None:
        partes.append("-FolderEnumerationMode " + ("AccessBased" if abe else "Unrestricted"))
    if cache is not None:
        if cache not in ("Manual", "Documents", "Programs", "None", "BranchCache"):
            raise ValueError("Modo sin conexión no válido")
        partes.append("-CachingMode " + cache)
    if cifrado is not None:
        partes.append("-EncryptData $" + ("true" if cifrado else "false"))
    if not partes:
        return
    try:
        ps.run(f"Set-SmbShare -Name {ps.quote(nombre)} {' '.join(partes)} -Force", timeout=40)
    except ps.PsError as e:
        raise ValueError(f"No se pudo cambiar «{nombre}»: {e}")


def aplicar_permisos_red(nombre: str, desc: perm.Descriptor) -> None:
    perm.aplicar_recurso(None, nombre, desc.sddl())


# ── Servidor ───────────────────────────────────────────────────────────────

def _reg(ruta: str, valor: str):
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, ruta) as k:
            return winreg.QueryValueEx(k, valor)[0]
    except OSError:
        return None


def config_servidor() -> ConfigServidor:
    c = ConfigServidor()
    try:
        d = ps.run_json(
            "$c = Get-SmbServerConfiguration; [pscustomobject]@{S1=[bool]$c.EnableSMB1Protocol; S2=[bool]$c.EnableSMB2Protocol; "
            "Enc=[bool]$c.EncryptData; Rej=[bool]$c.RejectUnencryptedAccess; ReqSig=[bool]$c.RequireSecuritySignature; "
            "EnSig=[bool]$c.EnableSecuritySignature; Aud=[bool]$c.AuditSmb1Access} | ConvertTo-Json -Compress", timeout=40)
        if isinstance(d, dict):
            c.smb1, c.smb2 = d.get("S1"), d.get("S2")
            c.cifrado, c.rechazar_sin_cifrar = d.get("Enc"), d.get("Rej")
            c.firma_obligatoria, c.firma_activada = d.get("ReqSig"), d.get("EnSig")
            c.auditar_smb1 = d.get("Aud")
    except ps.PsError as e:
        c.error = f"No se pudo leer la configuración SMB: {e}"
    base = r"SYSTEM\CurrentControlSet\Services\LanmanServer\Parameters"
    v = _reg(base, "RestrictNullSessAccess")
    c.sesiones_nulas_restringidas = None if v is None else bool(v)
    v = _reg(base, "NullSessionShares")
    c.recursos_sesion_nula = [x for x in (v or []) if x]
    lsa = r"SYSTEM\CurrentControlSet\Control\Lsa"
    v = _reg(lsa, "EveryoneIncludesAnonymous")
    c.todos_incluye_anonimo = None if v is None else bool(v)
    c.restringir_anonimo = _reg(lsa, "RestrictAnonymous")
    return c


def dfs() -> Tuple[List[Dict[str, str]], str]:
    """Espacios de nombres DFS de los que este servidor es raíz o destino. ([{espacio, carpeta, destino, estado}], aviso)."""
    try:
        datos = ps.as_list(ps.run_json(
            "if (-not (Get-Module -ListAvailable DFSN)) { return }; "
            "$r = @(); foreach ($root in (Get-DfsnRoot -ErrorAction SilentlyContinue)) { "
            "  foreach ($f in (Get-DfsnFolder -Path ($root.Path + '\\*') -ErrorAction SilentlyContinue)) { "
            "    foreach ($t in (Get-DfsnFolderTarget -Path $f.Path -ErrorAction SilentlyContinue)) { "
            "      $r += [pscustomobject]@{E=[string]$root.Path; C=[string]$f.Path; D=[string]$t.TargetPath; S=[string]$t.State} } } "
            "  if (-not $r) { $r += [pscustomobject]@{E=[string]$root.Path; C=''; D=''; S=[string]$root.State} } }; "
            "$r | ConvertTo-Json -Compress", timeout=60))
    except ps.PsError as e:
        return [], f"No se pudieron leer los espacios de nombres DFS: {e}"
    filas = [{"espacio": d.get("E", ""), "carpeta": d.get("C", ""), "destino": d.get("D", ""),
              "estado": {"Online": "En línea", "Offline": "Sin conexión"}.get(d.get("S", ""), d.get("S", ""))}
             for d in datos if isinstance(d, dict)]
    return filas, ""


# ── Avisos de configuración ────────────────────────────────────────────────

def avisos(recursos: List[Compartida], srv: ConfigServidor) -> List[Aviso]:
    a: List[Aviso] = []
    equipo = perm.equipo_local()
    if srv.smb1:
        a.append(Aviso("Crítico", "SMB1 activado", equipo, "Protocolo obsoleto e inseguro (vulnerable a WannaCry)",
                       "Deshabilitarlo si ningún equipo heredado lo necesita"))
    if srv.sesiones_nulas_restringidas is False:
        a.append(Aviso("Crítico", "Sesiones anónimas sin restringir", equipo, "RestrictNullSessAccess = 0",
                       "Establecer RestrictNullSessAccess a 1"))
    for n in srv.recursos_sesion_nula:
        a.append(Aviso("Crítico", "Recurso abierto sin usuario", f"\\\\{equipo}\\{n}", "Está en NullSessionShares",
                       "Quitarlo de NullSessionShares"))
    if srv.todos_incluye_anonimo:
        a.append(Aviso("Crítico", "«Todos» incluye a los anónimos", equipo, "EveryoneIncludesAnonymous = 1",
                       "Establecerlo a 0"))
    if srv.firma_obligatoria is False:
        a.append(Aviso("Información", "Firma SMB no obligatoria", equipo, "Se admiten conexiones sin firma",
                       "Exigir la firma si todos los equipos la admiten"))
    for r in recursos:
        if r.tipo != "Carpeta" or r.especial:
            continue
        donde = r.unc
        d = r.descriptor
        if not r.sddl and not r.error:
            a.append(Aviso("Aviso", "Recurso sin permisos de red", donde, "Control total para Todos por la red",
                           "Restringir los permisos de red o confirmar que los permisos NTFS los limitan"))
        elif r.sddl:
            todos_escribe = any(x.permitir and x.sid in (perm.TODOS, perm.ANONIMO)
                                and perm.mascara_efectiva(x.mascara) & 0x2 for x in d.entradas)
            if todos_escribe:
                a.append(Aviso("Información", "Todos pueden escribir por la red", donde,
                               "Lo limitan los permisos NTFS de la carpeta", "Correcto si los permisos NTFS de la carpeta son adecuados"))
            if any(x.sid == perm.ANONIMO and x.permitir for x in d.entradas):
                a.append(Aviso("Crítico", "Acceso anónimo", donde, "Inicio de sesión anónimo en los permisos de red",
                               "Quitar Inicio de sesión anónimo"))
        if r.abe is False:
            a.append(Aviso("Información", "Se muestran carpetas sin acceso", donde,
                           "Cada usuario ve también las carpetas a las que no tiene acceso",
                           "Activar la enumeración basada en acceso"))
        if r.cifrado is False and srv.cifrado is False:
            a.append(Aviso("Información", "Sin cifrado", donde, "Los datos viajan sin cifrar por la red",
                           "Activar el cifrado si todos los equipos admiten SMB 3"))
        if r.ruta and not os.path.isdir(r.ruta):
            a.append(Aviso("Aviso", "La carpeta no existe", donde, r.ruta, "Dejar de compartirla o volver a crear la carpeta"))
    orden = {"Crítico": 0, "Aviso": 1, "Información": 2}
    a.sort(key=lambda x: (orden.get(x.nivel, 3), x.tema, x.donde.lower()))
    return a


# ── Acceso efectivo de una cuenta ──────────────────────────────────────────────

@dataclass
class AccesoRecurso:
    recurso: str
    ruta: str
    red: str
    carpeta: str
    real: str
    mascara: int
    por: str
    aviso: str = ""


def acceso_cuenta(cuenta: str, recursos: List[Compartida]) -> Tuple[str, List[AccesoRecurso], List[str]]:
    """(nombre completo, acceso a cada recurso de carpeta, avisos). El acceso real es el más restrictivo entre el
    permiso de red y el de la carpeta compartida (su raíz)."""
    sid, completo, sids, avisos_ = perm.grupos_de(cuenta, "C:\\")
    sids = set(sids)
    sids.discard(perm.INTERACTIVO)
    sids.add(perm.RED)                     # se entra por la red
    filas = []
    for r in recursos:
        if r.tipo != "Carpeta" or not r.ruta:
            continue
        mr, por_r, _c = perm.acceso_efectivo(r.descriptor, sids, False)
        try:
            dc = perm.leer_descriptor(r.ruta)
            mc, por_c, _c2 = perm.acceso_efectivo(dc, sids, perm.sid_canonico(dc.propietario) == sid)
            aviso = ""
        except pywintypes.error as e:
            mc, por_c, aviso = 0, [], f"No se pudo leer la carpeta: {e.strerror}"
        real = perm.mascara_efectiva(mr) & mc
        nombres = []
        for s in por_c:
            n = perm.nombre_de_sid(s)[0] or s
            if n not in nombres:
                nombres.append(n)
        filas.append(AccesoRecurso(r.nombre, r.ruta, perm.nombre_nivel(mr), perm.nombre_nivel(mc),
                                   perm.nombre_nivel(real) if real else "Sin acceso", real, ", ".join(nombres), aviso))
    filas.sort(key=lambda x: (-x.mascara, x.recurso.lower()))
    return completo, filas, avisos_
