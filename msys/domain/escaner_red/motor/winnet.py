"""Llamadas de red de Windows (iphlpapi) con ctypes: adaptadores con su puerta de enlace y servidor DHCP, ARP
(SendARP), ping con el TTL de la respuesta (IcmpSendEcho), saltos de una traza y la caché ARP del equipo.

Nada de esto necesita permisos de administrador ni controladores (Npcap): es lo que ya trae Windows."""
import ctypes
import socket
import struct
import threading
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

_iphlp = ctypes.WinDLL("iphlpapi.dll", use_last_error=True)

NO_ERROR = 0
ERROR_BUFFER_OVERFLOW = 111
IP_SUCCESS = 0
IP_TTL_EXPIRED_TRANSIT = 11013
IP_REQ_TIMED_OUT = 11010


def ip_a_ulong(ip: str) -> int:
    """«192.168.1.5» → el ULONG que esperan las funciones de Windows (bytes en orden de red)."""
    return struct.unpack("<I", socket.inet_aton(ip))[0]


def ulong_a_ip(v: int) -> str:
    return socket.inet_ntoa(struct.pack("<I", v & 0xFFFFFFFF))


def mac_texto(b: bytes) -> str:
    return "-".join(f"{x:02X}" for x in b)


# ── Adaptadores (GetAdaptersInfo: IPv4, con puerta de enlace y servidor DHCP) ──

class _IP_ADDR_STRING(ctypes.Structure):
    pass


_IP_ADDR_STRING._fields_ = [("Next", ctypes.POINTER(_IP_ADDR_STRING)), ("IpAddress", ctypes.c_char * 16),
                            ("IpMask", ctypes.c_char * 16), ("Context", wintypes.DWORD)]


class _IP_ADAPTER_INFO(ctypes.Structure):
    pass


_IP_ADAPTER_INFO._fields_ = [
    ("Next", ctypes.POINTER(_IP_ADAPTER_INFO)), ("ComboIndex", wintypes.DWORD),
    ("AdapterName", ctypes.c_char * 260), ("Description", ctypes.c_char * 132),
    ("AddressLength", wintypes.UINT), ("Address", ctypes.c_ubyte * 8), ("Index", wintypes.DWORD),
    ("Type", wintypes.UINT), ("DhcpEnabled", wintypes.UINT), ("CurrentIpAddress", ctypes.POINTER(_IP_ADDR_STRING)),
    ("IpAddressList", _IP_ADDR_STRING), ("GatewayList", _IP_ADDR_STRING), ("DhcpServer", _IP_ADDR_STRING),
    ("HaveWins", wintypes.BOOL), ("PrimaryWinsServer", _IP_ADDR_STRING), ("SecondaryWinsServer", _IP_ADDR_STRING),
    ("LeaseObtained", ctypes.c_int64), ("LeaseExpires", ctypes.c_int64)]

_TIPOS = {6: "Ethernet", 71: "Wi-Fi", 23: "PPP", 24: "Bucle local", 131: "Túnel", 53: "Virtual"}


@dataclass
class Adaptador:
    indice: int
    nombre: str                       # descripción del adaptador (la que enseña Windows)
    tipo: str
    mac: str
    ip: str
    mascara: str
    prefijo: int
    puerta: str = ""
    dhcp: bool = False
    servidor_dhcp: str = ""
    otras_ip: List[Tuple[str, str]] = field(default_factory=list)
    guid: str = ""                    # {…} del adaptador (para abrirlo con Npcap)

    @property
    def red(self) -> str:
        n = ip_a_ulong(self.ip) & ip_a_ulong(self.mascara)
        return f"{ulong_a_ip(n)}/{self.prefijo}"


def _lista(primero: _IP_ADDR_STRING) -> List[Tuple[str, str]]:
    salida, p = [], ctypes.pointer(primero)
    while p:
        a = p.contents
        ip = a.IpAddress.decode("ascii", "ignore")
        if ip and ip != "0.0.0.0":
            salida.append((ip, a.IpMask.decode("ascii", "ignore")))
        p = a.Next
    return salida


def _prefijo(mascara: str) -> int:
    try:
        return bin(struct.unpack("!I", socket.inet_aton(mascara))[0]).count("1")
    except OSError:
        return 24


def adaptadores() -> List[Adaptador]:
    """Adaptadores con IPv4 (los desconectados, sin IP, no salen)."""
    tam = wintypes.ULONG(16 * 1024)
    for _ in range(4):
        buf = ctypes.create_string_buffer(tam.value)
        r = _iphlp.GetAdaptersInfo(buf, ctypes.byref(tam))
        if r == ERROR_BUFFER_OVERFLOW:
            continue
        if r != NO_ERROR:
            return []
        break
    else:
        return []
    salida = []
    p = ctypes.cast(buf, ctypes.POINTER(_IP_ADAPTER_INFO))
    while p:
        a = p.contents
        ips = _lista(a.IpAddressList)
        if ips:
            ip, mask = ips[0]
            gws = _lista(a.GatewayList)
            dh = _lista(a.DhcpServer)
            salida.append(Adaptador(
                indice=a.Index, nombre=a.Description.decode("mbcs", "replace"), tipo=_TIPOS.get(a.Type, "Otro"),
                mac=mac_texto(bytes(a.Address[:a.AddressLength])), ip=ip, mascara=mask, prefijo=_prefijo(mask),
                puerta=gws[0][0] if gws else "", dhcp=bool(a.DhcpEnabled),
                servidor_dhcp=dh[0][0] if dh and a.DhcpEnabled else "", otras_ip=ips[1:],
                guid=a.AdapterName.decode("ascii", "ignore")))
        p = a.Next
    return salida


# ── ARP ──────────────────────────────────────────────────────────────────────

_iphlp.SendARP.argtypes = [wintypes.ULONG, wintypes.ULONG, ctypes.c_void_p, ctypes.POINTER(wintypes.ULONG)]
_iphlp.SendARP.restype = wintypes.DWORD


def arp(ip: str, origen: str = "") -> Optional[str]:
    """MAC de esa IP preguntando por ARP (solo en la red local). None si nadie responde (tarda hasta ~1 s)."""
    buf = (ctypes.c_ubyte * 8)()
    largo = wintypes.ULONG(8)
    try:
        r = _iphlp.SendARP(ip_a_ulong(ip), ip_a_ulong(origen) if origen else 0, buf, ctypes.byref(largo))
    except OSError:
        return None
    if r != NO_ERROR or largo.value == 0:
        return None
    mac = bytes(buf[:largo.value])
    if not any(mac) or mac == b"\xff" * len(mac):
        return None
    return mac_texto(mac)


class _MIB_IPNETROW(ctypes.Structure):
    _fields_ = [("dwIndex", wintypes.DWORD), ("dwPhysAddrLen", wintypes.DWORD), ("bPhysAddr", ctypes.c_ubyte * 8),
                ("dwAddr", wintypes.DWORD), ("dwType", wintypes.DWORD)]


def cache_arp() -> List[Tuple[str, str, int]]:
    """Caché ARP del equipo: (ip, mac, índice del adaptador). Solo entradas dinámicas o estáticas válidas."""
    tam = wintypes.ULONG(0)
    _iphlp.GetIpNetTable(None, ctypes.byref(tam), False)
    if not tam.value:
        return []
    buf = ctypes.create_string_buffer(tam.value + 1024)
    tam = wintypes.ULONG(len(buf))
    if _iphlp.GetIpNetTable(buf, ctypes.byref(tam), True) != NO_ERROR:
        return []
    n = struct.unpack_from("<I", buf, 0)[0]
    filas = ctypes.cast(ctypes.addressof(buf) + 4, ctypes.POINTER(_MIB_IPNETROW * n)).contents
    salida = []
    for f in filas:
        if f.dwType in (3, 4) and f.dwPhysAddrLen == 6:         # 3 dinámica · 4 estática
            mac = bytes(f.bPhysAddr[:6])
            if any(mac) and mac != b"\xff" * 6 and not (mac[0] == 0x01 and mac[1] == 0x00 and mac[2] == 0x5E):
                salida.append((ulong_a_ip(f.dwAddr), mac_texto(mac), f.dwIndex))
    return salida


# ── Ping (ICMP) ──────────────────────────────────────────────────────────────

class _IP_OPTION_INFORMATION(ctypes.Structure):
    _fields_ = [("Ttl", ctypes.c_ubyte), ("Tos", ctypes.c_ubyte), ("Flags", ctypes.c_ubyte),
                ("OptionsSize", ctypes.c_ubyte), ("OptionsData", ctypes.c_void_p)]


class _ICMP_ECHO_REPLY(ctypes.Structure):
    _fields_ = [("Address", wintypes.ULONG), ("Status", wintypes.ULONG), ("RoundTripTime", wintypes.ULONG),
                ("DataSize", wintypes.USHORT), ("Reserved", wintypes.USHORT), ("Data", ctypes.c_void_p),
                ("Options", _IP_OPTION_INFORMATION)]


_iphlp.IcmpCreateFile.restype = wintypes.HANDLE
_iphlp.IcmpCloseHandle.argtypes = [wintypes.HANDLE]
_iphlp.IcmpSendEcho.argtypes = [wintypes.HANDLE, wintypes.ULONG, ctypes.c_void_p, wintypes.WORD,
                                ctypes.POINTER(_IP_OPTION_INFORMATION), ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD]
_iphlp.IcmpSendEcho.restype = wintypes.DWORD

_local = threading.local()


def _icmp_handle():
    h = getattr(_local, "h", None)
    if h is None:
        h = _iphlp.IcmpCreateFile()
        _local.h = h
    return h


@dataclass
class Eco:
    ok: bool
    ms: int = 0
    ttl: int = 0
    desde: str = ""                    # quién respondió (en una traza, el salto)
    estado: int = 0


def ping(ip: str, espera_ms: int = 800, ttl: int = 0, datos: bytes = b"MASys") -> Eco:
    """Un eco ICMP. Con ttl > 0 la respuesta puede venir de un salto intermedio (estado IP_TTL_EXPIRED_TRANSIT)."""
    h = _icmp_handle()
    if not h or h == wintypes.HANDLE(-1).value:
        return Eco(False)
    tam = ctypes.sizeof(_ICMP_ECHO_REPLY) + len(datos) + 64
    resp = ctypes.create_string_buffer(tam)
    opciones = _IP_OPTION_INFORMATION(Ttl=ttl) if ttl else None
    try:
        n = _iphlp.IcmpSendEcho(h, ip_a_ulong(ip), datos, len(datos),
                                ctypes.byref(opciones) if opciones is not None else None, resp, tam, int(espera_ms))
    except OSError:
        return Eco(False)
    if n == 0:
        return Eco(False, estado=ctypes.get_last_error())
    r = _ICMP_ECHO_REPLY.from_buffer_copy(resp)
    return Eco(r.Status == IP_SUCCESS, int(r.RoundTripTime), int(r.Options.Ttl), ulong_a_ip(r.Address), int(r.Status))


def traza(ip: str, saltos: int = 12, espera_ms: int = 900) -> List[Tuple[int, str, int]]:
    """Ruta hasta esa IP: (salto, quién responde o «», ms). Se para al llegar."""
    salida = []
    for t in range(1, saltos + 1):
        e = ping(ip, espera_ms, ttl=t)
        if e.estado in (IP_SUCCESS, IP_TTL_EXPIRED_TRANSIT) and e.desde:
            salida.append((t, e.desde, e.ms))
            if e.estado == IP_SUCCESS:
                break
        else:
            salida.append((t, "", 0))
    return salida


def so_por_ttl(ttl: int) -> str:
    """Sistema aproximado por el TTL con que llega la respuesta (valor inicial 64, 128 o 255 menos los saltos)."""
    if ttl <= 0:
        return ""
    if ttl <= 64:
        return "Linux, Android, macOS o iOS"
    if ttl <= 128:
        return "Windows"
    return "Equipo de red (router, switch, impresora)"
