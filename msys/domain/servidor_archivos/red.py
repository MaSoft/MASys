"""IP de los clientes: de dónde vienen (red local, red propia de los ajustes o de fuera) y el nombre del equipo.

El nombre se busca con DNS inverso (y NetBIOS si el DNS no responde) en segundo plano, con caché y tiempo límite, para
que la lista no se quede esperando."""
import ipaddress
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional

LOCAL, PROPIA, FUERA, NOMBRE = "Red local", "Red propia", "Externa", "Nombre"

# Redes internas de verdad (no ipaddress.is_private: incluye rangos reservados que no son de ninguna red local)
_INTERNAS = [ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16", "127.0.0.0/8",
    "fc00::/7", "fe80::/10", "::1/128")]

_cache: Dict[str, str] = {}
_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="mapermisos-dns")
_pendientes: set = set()


def limpiar(cliente: str) -> str:
    """«\\\\10.0.0.5» o «[fe80::1]» → «10.0.0.5» / «fe80::1»."""
    c = (cliente or "").strip().lstrip("\\").strip("[]")
    if c.startswith("::ffff:"):
        c = c[7:]
    return c


def es_ip(texto: str) -> bool:
    try:
        ipaddress.ip_address(limpiar(texto))
        return True
    except ValueError:
        return False


def redes(texto: str) -> List[ipaddress._BaseNetwork]:
    """Redes de los ajustes («10.8.0.0/24, 172.20.1.0/24»); las mal escritas se ignoran."""
    salida = []
    for parte in (texto or "").replace(";", ",").split(","):
        p = parte.strip()
        if not p:
            continue
        try:
            salida.append(ipaddress.ip_network(p, strict=False))
        except ValueError:
            continue
    return salida


def origen(cliente: str, propias: str = "") -> str:
    """Red local (privada, del propio equipo o enlace), Red propia (de los ajustes) o De fuera (IP pública).
    Si el cliente es un nombre y no una IP: Nombre (se entiende que es de la red)."""
    c = limpiar(cliente)
    try:
        ip = ipaddress.ip_address(c)
    except ValueError:
        return NOMBRE if c else ""
    for n in redes(propias):
        if ip.version == n.version and ip in n:
            return PROPIA
    if any(ip.version == n.version and ip in n for n in _INTERNAS):
        return LOCAL
    return FUERA


def nombre(cliente: str, esperar: float = 0.0) -> str:
    """Nombre del equipo de esa IP (de la caché). Si no está, se busca en segundo plano y se devuelve «» (o se espera
    hasta `esperar` segundos)."""
    c = limpiar(cliente)
    if not c or not es_ip(c):
        return c
    with _lock:
        if c in _cache:
            return _cache[c]
        lanzar = c not in _pendientes
        if lanzar:
            _pendientes.add(c)
    if lanzar:
        fut = _pool.submit(_buscar, c)
        if esperar:
            try:
                return fut.result(timeout=esperar)
            except Exception:
                return ""
    return ""


def _buscar(ip: str) -> str:
    n = ""
    try:
        n = socket.gethostbyaddr(ip)[0]
    except (OSError, UnicodeError):
        n = ""
    if n:
        n = n.split(".")[0].upper() if not n.replace(".", "").isdigit() else ""
    with _lock:
        _cache[ip] = n
        _pendientes.discard(ip)
    return n


def conocido(cliente: str) -> Optional[str]:
    """Nombre si ya se buscó (aunque sea «»); None si todavía no."""
    with _lock:
        return _cache.get(limpiar(cliente))
