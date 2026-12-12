"""Buscar en la red (como MArchivos APK, remote/LanScan.kt): equipos de la red de este PC con carpetas compartidas (445),
SFTP (22) o FTP (21), con su nombre por NetBIOS (NBSTAT, RFC 1002) o DNS inverso."""
import random
import socket
import struct
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

PUERTOS = {445: "smb", 22: "sftp", 21: "ftp"}


@dataclass
class Equipo:
    ip: str
    nombre: str = ""
    servicios: list = field(default_factory=list)


def mis_ips() -> list:
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))          # no envía nada: solo elige la interfaz
            ips.add(s.getsockname()[0])
    except OSError:
        pass
    return sorted(ip for ip in ips if _privada(ip))


def _privada(ip: str) -> bool:
    a, b = (int(x) for x in ip.split(".")[:2])
    return a == 10 or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168) or (a == 100 and 64 <= b <= 127)


def a_probar(propias: list) -> list:
    """Las 254 de la red /24 de cada dirección propia (como la APK), sin las propias."""
    out = []
    for ip in propias:
        base = ip.rsplit(".", 1)[0]
        out += [f"{base}.{i}" for i in range(1, 255)]
    return [x for x in dict.fromkeys(out) if x not in propias]


def consulta_nbstat(ident: int) -> bytes:
    nombre = b"*" + b"\x00" * 15
    cod = bytes(c for v in nombre for c in (ord("A") + (v >> 4), ord("A") + (v & 0x0F)))
    return struct.pack(">HHHHHH", ident, 0, 1, 0, 0, 0) + b"\x20" + cod + b"\x00" + struct.pack(">HH", 0x21, 1)


def nombre_nbstat(datos: bytes, ident: int) -> str | None:
    """Primer nombre que no es de grupo con sufijo 0x00 o 0x20 (cabecera 12 + nombre 34 + tipo/clase/TTL/longitud 10)."""
    if len(datos) < 57 or struct.unpack(">H", datos[:2])[0] != ident or not datos[2] & 0x80:
        return None
    for i in range(datos[56]):
        o = 57 + i * 18
        if o + 18 > len(datos):
            break
        if not datos[o + 16] & 0x80 and datos[o + 15] in (0x00, 0x20):
            n = datos[o:o + 15].decode("ascii", "replace").strip()
            if n and all(33 <= ord(c) <= 126 for c in n):
                return n
    return None


def nombre_de(ip: str) -> str:
    ident = random.randint(1, 0xFFFE)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(0.6)
            for _ in range(2):
                try:
                    s.sendto(consulta_nbstat(ident), (ip, 137))
                    datos, _ = s.recvfrom(1024)
                except OSError:
                    continue
                n = nombre_nbstat(datos, ident)
                if n:
                    return n
    except OSError:
        pass
    try:
        h = socket.gethostbyaddr(ip)[0]
        return h.split(".")[0] if h != ip else ""
    except OSError:
        return ""


def _abierto(ip: str, puerto: int) -> bool:
    try:
        with socket.create_connection((ip, puerto), timeout=0.4):
            return True
    except OSError:
        return False


def buscar(cancelar=lambda: False, al_avance=lambda hechos, total: None) -> list:
    pruebas = [(ip, p) for ip in a_probar(mis_ips()) for p in PUERTOS]
    hallados, hechos = {}, [0]

    def probar(par):
        if cancelar():
            return
        ip, p = par
        if _abierto(ip, p):
            hallados.setdefault(ip, Equipo(ip)).servicios.append(PUERTOS[p])
        hechos[0] += 1
        if hechos[0] % 60 == 0:
            al_avance(hechos[0], len(pruebas))
    try:
        with ThreadPoolExecutor(96) as ex:
            list(ex.map(probar, pruebas))
        if cancelar():
            return []
        with ThreadPoolExecutor(16) as ex:
            nombres = dict(zip(hallados, ex.map(nombre_de, list(hallados))))
    except RuntimeError:                 # Python cerrándose a mitad de la búsqueda
        return []
    for ip, e in hallados.items():
        e.nombre = nombres.get(ip, "")
        e.servicios.sort(key=lambda s: list(PUERTOS.values()).index(s))
    return sorted(hallados.values(), key=lambda e: tuple(int(x) for x in e.ip.split(".")))
