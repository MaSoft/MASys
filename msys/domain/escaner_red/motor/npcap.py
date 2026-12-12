r"""Npcap (opcional): si está instalado, MASys envía y escucha tramas en bruto con wpcap.dll (ctypes, sin
librerías de Python). Sirve para lo que Windows por sí solo no deja ver:

- ARP en bruto: TODAS las respuestas a cada pregunta (dos MAC para una IP = IP duplicada).
- DHCP: todos los servidores que ofrecen dirección (un segundo servidor = DHCP falso).
- Escucha pasiva de ARP: conflictos y cambios de MAC del router mientras se mira.

Si Npcap no está, todo funciona igual con lo que trae Windows (y la detección de duplicadas es por indicios).
Npcap no se reparte con MASys (su licencia no lo permite sin acuerdo): lo instala el usuario desde npcap.com.
"""
import ctypes
import os
import random
import socket
import struct
import time
from ctypes import wintypes
from typing import Callable, Dict, List, Optional, Tuple

_dll = None
_error = ""


class _pcap_pkthdr(ctypes.Structure):
    _fields_ = [("tv_sec", ctypes.c_long), ("tv_usec", ctypes.c_long), ("caplen", ctypes.c_uint32),
                ("len", ctypes.c_uint32)]


class _bpf_program(ctypes.Structure):
    _fields_ = [("bf_len", ctypes.c_uint), ("bf_insns", ctypes.c_void_p)]


def _cargar():
    global _dll, _error
    if _dll is not None or _error:
        return _dll
    carpeta = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "Npcap")
    if not os.path.exists(os.path.join(carpeta, "wpcap.dll")):
        _error = "Npcap no está instalado"
        return None
    try:
        os.add_dll_directory(carpeta)
        d = ctypes.CDLL(os.path.join(carpeta, "wpcap.dll"))
        d.pcap_open_live.restype = ctypes.c_void_p
        d.pcap_open_live.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_char_p]
        d.pcap_close.argtypes = [ctypes.c_void_p]
        d.pcap_sendpacket.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        d.pcap_next_ex.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(_pcap_pkthdr)),
                                   ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte))]
        d.pcap_compile.argtypes = [ctypes.c_void_p, ctypes.POINTER(_bpf_program), ctypes.c_char_p, ctypes.c_int,
                                   ctypes.c_uint32]
        d.pcap_setfilter.argtypes = [ctypes.c_void_p, ctypes.POINTER(_bpf_program)]
        d.pcap_freecode.argtypes = [ctypes.POINTER(_bpf_program)]
        d.pcap_geterr.restype = ctypes.c_char_p
        d.pcap_geterr.argtypes = [ctypes.c_void_p]
        _dll = d
    except (OSError, AttributeError) as e:
        _error = f"No se pudo cargar Npcap: {e}"
        _dll = None
    return _dll


def recargar():
    """Vuelve a buscar Npcap (tras instalarlo desde la app, sin reiniciar MASys)."""
    global _dll, _error
    _dll, _error = None, ""


def disponible() -> bool:
    return _cargar() is not None


def estado() -> str:
    return "Instalado" if disponible() else (_error or "Npcap no está instalado")


class _Captura:
    def __init__(self, guid: str, filtro: str):
        d = _cargar()
        if d is None:
            raise OSError(_error)
        self.d = d
        err = ctypes.create_string_buffer(256)
        nombre = f"\\Device\\NPF_{guid}".encode()
        self.h = d.pcap_open_live(nombre, 2048, 0, 50, err)
        if not self.h:
            raise OSError(err.value.decode("latin-1", "replace") or "No se pudo abrir el adaptador con Npcap")
        prog = _bpf_program()
        if d.pcap_compile(self.h, ctypes.byref(prog), filtro.encode(), 1, 0xFFFFFFFF) == 0:
            d.pcap_setfilter(self.h, ctypes.byref(prog))
            d.pcap_freecode(ctypes.byref(prog))

    def enviar(self, trama: bytes):
        if self.d.pcap_sendpacket(self.h, trama, len(trama)) != 0:
            raise OSError((self.d.pcap_geterr(self.h) or b"").decode("latin-1", "replace"))

    def leer(self, segundos: float, parar: Callable[[], bool] = lambda: False):
        fin = time.monotonic() + segundos
        cab = ctypes.POINTER(_pcap_pkthdr)()
        datos = ctypes.POINTER(ctypes.c_ubyte)()
        while time.monotonic() < fin and not parar():
            r = self.d.pcap_next_ex(self.h, ctypes.byref(cab), ctypes.byref(datos))
            if r == 1:
                yield ctypes.string_at(datos, cab.contents.caplen)
            elif r < 0:
                break

    def cerrar(self):
        if self.h:
            self.d.pcap_close(self.h)
            self.h = None


def _mac_b(mac: str) -> bytes:
    return bytes.fromhex(mac.replace("-", "").replace(":", ""))


def _mac_t(b: bytes) -> str:
    return "-".join(f"{x:02X}" for x in b)


def _guid(ad) -> str:
    """GUID del adaptador ({...}) a partir de su nombre interno de GetAdaptersInfo."""
    return getattr(ad, "guid", "") or ""


def barrido_arp(ad, ips: List[str], espera: float = 2.5, parar: Callable[[], bool] = lambda: False) -> Dict[str, List[str]]:
    """Pregunta por ARP a cada IP y recoge todas las respuestas: {ip: [mac, mac…]}."""
    cap = _Captura(_guid(ad), "arp")
    try:
        propia, ip_propia = _mac_b(ad.mac), socket.inet_aton(ad.ip)
        for ip in ips:
            trama = (b"\xff" * 6 + propia + b"\x08\x06" + struct.pack(">HHBBH", 1, 0x0800, 6, 4, 1) + propia
                     + ip_propia + b"\x00" * 6 + socket.inet_aton(ip))
            cap.enviar(trama.ljust(60, b"\x00"))
        salida: Dict[str, List[str]] = {}
        for t in cap.leer(espera, parar):
            if len(t) >= 42 and t[12:14] == b"\x08\x06" and struct.unpack(">H", t[20:22])[0] == 2:
                ip = socket.inet_ntoa(t[28:32])
                mac = _mac_t(t[22:28])
                salida.setdefault(ip, [])
                if mac not in salida[ip]:
                    salida[ip].append(mac)
        return salida
    finally:
        cap.cerrar()


def servidores_dhcp(ad, espera: float = 4.0, parar: Callable[[], bool] = lambda: False) -> List[Dict[str, str]]:
    """Envía un DHCPDISCOVER (sin aceptar nada después: no se pide ninguna dirección) y recoge las ofertas."""
    cap = _Captura(_guid(ad), "udp and (port 67 or port 68)")
    try:
        propia = _mac_b(ad.mac)
        xid = random.randint(1, 0xFFFFFFFF)
        dhcp = (struct.pack(">BBBBIHH4s4s4s4s16s64s128s", 1, 1, 6, 0, xid, 0, 0x8000, b"\0" * 4, b"\0" * 4, b"\0" * 4,
                            b"\0" * 4, propia.ljust(16, b"\0"), b"\0" * 64, b"\0" * 128)
                + b"\x63\x82\x53\x63" + b"\x35\x01\x01" + b"\x37\x04\x01\x03\x06\x0f" + b"\xff")
        udp = struct.pack(">HHHH", 68, 67, 8 + len(dhcp), 0) + dhcp
        ip = struct.pack(">BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), 0, 0, 64, 17, 0, b"\0" * 4, b"\xff" * 4)
        suma = sum(struct.unpack(">10H", ip))
        suma = (suma & 0xFFFF) + (suma >> 16)
        suma = (suma & 0xFFFF) + (suma >> 16)
        ip = ip[:10] + struct.pack(">H", ~suma & 0xFFFF) + ip[12:]
        cap.enviar(b"\xff" * 6 + propia + b"\x08\x00" + ip + udp)
        salida, vistos = [], set()
        for t in cap.leer(espera, parar):
            if len(t) < 42 + 240 or t[12:14] != b"\x08\x00":
                continue
            ihl = (t[14] & 0x0F) * 4
            u = 14 + ihl
            if struct.unpack(">H", t[u:u + 2])[0] != 67:
                continue
            b = t[u + 8:]
            if len(b) < 240 or b[0] != 2 or struct.unpack(">I", b[4:8])[0] != xid:
                continue
            ofrecida = socket.inet_ntoa(b[16:20])
            servidor, puerta, mascara = socket.inet_ntoa(t[14 + 12:14 + 16]), "", ""
            i = 240
            while i < len(b) and b[i] != 0xFF:
                if b[i] == 0:
                    i += 1
                    continue
                cod, ln = b[i], b[i + 1]
                v = b[i + 2:i + 2 + ln]
                if cod == 54 and ln == 4:
                    servidor = socket.inet_ntoa(v)
                elif cod == 3 and ln >= 4:
                    puerta = socket.inet_ntoa(v[:4])
                elif cod == 1 and ln == 4:
                    mascara = socket.inet_ntoa(v)
                i += 2 + ln
            clave = (servidor, _mac_t(t[6:12]))
            if clave in vistos:
                continue
            vistos.add(clave)
            salida.append({"servidor": servidor, "mac": _mac_t(t[6:12]), "ofrece": ofrecida, "puerta": puerta,
                           "mascara": mascara})
        return salida
    finally:
        cap.cerrar()


def escuchar_arp(ad, segundos: float, parar: Callable[[], bool] = lambda: False) -> List[Tuple[float, str, str, int]]:
    """Escucha pasiva de ARP: (hora, ip, mac, operación 1=pregunta 2=respuesta). Para ver conflictos en directo."""
    cap = _Captura(_guid(ad), "arp")
    try:
        salida = []
        for t in cap.leer(segundos, parar):
            if len(t) >= 42 and t[12:14] == b"\x08\x06":
                op = struct.unpack(">H", t[20:22])[0]
                ip = socket.inet_ntoa(t[28:32])
                if ip != "0.0.0.0":
                    salida.append((time.time(), ip, _mac_t(t[22:28]), op))
        return salida
    finally:
        cap.cerrar()
