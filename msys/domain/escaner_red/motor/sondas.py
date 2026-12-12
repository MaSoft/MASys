"""Sondas de descubrimiento e identificación, todas de solo lectura y sin dependencias:

- NetBIOS (UDP 137): nombre del equipo, grupo de trabajo o dominio y la MAC que declara.
- mDNS / Bonjour (UDP 5353): nombre «.local» y servicios anunciados (impresoras, AirPlay, Chromecast, HomeKit…).
- SSDP / UPnP (UDP 1900): fabricante y modelo de su descripción XML; el router (IGD) para la revisión de seguridad.
- SNMP v1 «public» (UDP 161): descripción y nombre del sistema.
- DNS inverso.
- Web: título de la página, cabecera Server y, en HTTPS, a quién está emitido el certificado.
- SMB2 + NTLM (TCP 445): nombre, dominio y versión exacta de Windows sin iniciar sesión.
- SMBv1, RDP sin NLA y FTP anónimo para la revisión de seguridad.
"""
import html
import os
import random
import re
import select
import socket
import ssl
import struct
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict, Iterable, List, Optional, Tuple

ParaFn = Callable[[], bool]


def _nunca() -> bool:
    return False


def _recibir(sock: socket.socket, segundos: float, parar: ParaFn = _nunca):
    """Recoge (datos, ip) de un socket UDP durante `segundos`."""
    fin = time.monotonic() + segundos
    while not parar():
        resto = fin - time.monotonic()
        if resto <= 0:
            return
        r, _w, _x = select.select([sock], [], [], min(resto, 0.25))
        if not r:
            continue
        try:
            datos, origen = sock.recvfrom(65535)
        except (ConnectionResetError, OSError):          # ICMP «puerto inalcanzable» en Windows
            continue
        yield datos, origen[0]


def _udp(origen: str = "", broadcast: bool = False) -> socket.socket:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    if broadcast:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    try:     # sin esto, un «puerto inalcanzable» de un equipo cierra el socket en Windows
        s.ioctl(socket.SIO_UDP_CONNRESET, False)
    except (AttributeError, OSError, ValueError):
        pass
    s.bind((origen, 0))
    return s


# ── NetBIOS ──────────────────────────────────────────────────────────────────

_NB_SUFIJOS = {0x00: "estación", 0x20: "servidor", 0x1B: "maestro", 0x1C: "controlador de dominio", 0x1D: "maestro"}


def _nb_consulta(tid: int) -> bytes:
    nombre = b"CKAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"      # «*» codificado
    return struct.pack(">HHHHHH", tid, 0, 1, 0, 0, 0) + b"\x20" + nombre + b"\x00" + struct.pack(">HH", 0x21, 1)


def _nb_leer(d: bytes) -> Optional[Dict]:
    try:
        i = 12
        while d[i] != 0:
            i += 1 + d[i]
        i += 1 + 2 + 2 + 4 + 2           # fin del nombre, tipo, clase, TTL y longitud de los datos
        n = d[i]
        i += 1
        equipo, grupo, dc = "", "", False
        for _ in range(n):
            nom = d[i:i + 15].decode("latin-1").rstrip()
            suf = d[i + 15]
            flags = struct.unpack(">H", d[i + 16:i + 18])[0]
            grupal = bool(flags & 0x8000)
            if suf == 0x00 and not grupal and not equipo:
                equipo = nom
            elif suf == 0x00 and grupal and not grupo:
                grupo = nom
            elif suf == 0x1C and grupal:
                dc = True
            i += 18
        mac = d[i:i + 6]
        mac_txt = "-".join(f"{x:02X}" for x in mac) if len(mac) == 6 and any(mac) else ""
        return {"nombre": equipo, "grupo": grupo, "dc": dc, "mac": mac_txt}
    except (IndexError, struct.error):
        return None


def netbios(ips: Iterable[str], espera: float = 2.0, origen: str = "", parar: ParaFn = _nunca) -> Dict[str, Dict]:
    """Nombre NetBIOS de cada IP que responda (una sola sonda UDP a cada una, en paralelo)."""
    salida = {}
    s = _udp(origen)
    try:
        tid = random.randint(1, 60000)
        for ip in ips:
            try:
                s.sendto(_nb_consulta(tid), (ip, 137))
            except OSError:
                continue
        for d, ip in _recibir(s, espera, parar):
            r = _nb_leer(d)
            if r and r["nombre"]:
                salida[ip] = r
    finally:
        s.close()
    return salida


# ── DNS (mDNS y DNS inverso) ─────────────────────────────────────────────────

def _dns_pregunta(nombre: str, tipo: int, qu: bool = False, tid: int = 0) -> bytes:
    cuerpo = b"".join(bytes([len(p)]) + p.encode("utf-8") for p in nombre.strip(".").split(".")) + b"\x00"
    return struct.pack(">HHHHHH", tid, 0, 1, 0, 0, 0) + cuerpo + struct.pack(">HH", tipo, 0x8001 if qu else 1)


def _dns_nombre(d: bytes, i: int) -> Tuple[str, int]:
    partes, fin, saltos = [], -1, 0
    while i < len(d):
        n = d[i]
        if n == 0:
            return ".".join(partes), (fin if fin >= 0 else i + 1)
        if n & 0xC0 == 0xC0:
            if fin < 0:
                fin = i + 2
            i = ((n & 0x3F) << 8) | d[i + 1]
            saltos += 1
            if saltos > 20:
                break
            continue
        partes.append(d[i + 1:i + 1 + n].decode("utf-8", "replace"))
        i += 1 + n
    raise ValueError("nombre DNS roto")


def _dns_registros(d: bytes) -> List[Tuple[str, int, bytes, int]]:
    """(nombre, tipo, datos, posición de los datos) de respuestas, autoridad y adicionales."""
    salida = []
    try:
        qd, an, ns, ar = struct.unpack(">HHHH", d[4:12])
        i = 12
        for _ in range(qd):
            _n, i = _dns_nombre(d, i)
            i += 4
        for _ in range(an + ns + ar):
            nom, i = _dns_nombre(d, i)
            tipo, _cl, _ttl, ln = struct.unpack(">HHIH", d[i:i + 10])
            i += 10
            salida.append((nom, tipo, d[i:i + ln], i))
            i += ln
    except (ValueError, IndexError, struct.error):
        pass
    return salida


def _limpiar_nombre(n: str) -> str:
    n = n.rstrip(".")
    for suf in (".local", ".home", ".lan", ".localdomain", ".home.arpa"):
        if n.lower().endswith(suf):
            n = n[:-len(suf)]
    return n


def inverso(ip: str) -> str:
    return ".".join(reversed(ip.split("."))) + ".in-addr.arpa"


_MDNS_SERVICIOS = ["_services._dns-sd._udp.local", "_workstation._tcp.local", "_ipp._tcp.local", "_printer._tcp.local",
                   "_pdl-datastream._tcp.local", "_airplay._tcp.local", "_raop._tcp.local", "_googlecast._tcp.local",
                   "_hap._tcp.local", "_smb._tcp.local", "_afpovertcp._tcp.local", "_http._tcp.local",
                   "_device-info._tcp.local", "_spotify-connect._tcp.local", "_homekit._tcp.local", "_sonos._tcp.local",
                   "_amzn-wplay._tcp.local", "_androidtvremote2._tcp.local", "_companion-link._tcp.local",
                   "_rdlink._tcp.local", "_ssh._tcp.local", "_sftp-ssh._tcp.local", "_nvstream._tcp.local"]


def mdns(ips: Iterable[str], espera: float = 2.5, origen: str = "", parar: ParaFn = _nunca) -> Dict[str, Dict]:
    """Nombre .local, servicios y modelo (TXT md=/model=/ty=) de los equipos que anuncian por mDNS. Pregunta a la
    dirección de grupo y, además, a cada IP directamente (muchos equipos solo contestan así)."""
    salida: Dict[str, Dict] = {}
    s = _udp(origen)
    try:
        try:
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
            if origen:
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(origen))
        except OSError:
            pass
        for svc in _MDNS_SERVICIOS:
            try:
                s.sendto(_dns_pregunta(svc, 12, qu=True), ("224.0.0.251", 5353))
            except OSError:
                pass
        for ip in ips:
            try:
                s.sendto(_dns_pregunta(inverso(ip), 12, qu=True), (ip, 5353))
            except OSError:
                continue
        for d, ip in _recibir(s, espera, parar):
            info = salida.setdefault(ip, {"nombre": "", "servicios": set(), "modelo": "", "instancias": set()})
            for nom, tipo, datos, pos in _dns_registros(d):
                try:
                    if tipo == 12:                                     # PTR
                        destino, _ = _dns_nombre(d, pos)
                        if nom.endswith(".in-addr.arpa") and destino:
                            info["nombre"] = info["nombre"] or _limpiar_nombre(destino)
                        elif nom.startswith("_") and "._dns-sd." not in nom:
                            info["servicios"].add(nom.split(".")[0])
                            inst = destino.split("._")[0]
                            if inst:
                                info["instancias"].add(inst)
                    elif tipo == 33:                                   # SRV → nombre del equipo
                        destino, _ = _dns_nombre(d, pos + 6)
                        if destino and not info["nombre"]:
                            info["nombre"] = _limpiar_nombre(destino)
                        partes = nom.split("._")
                        if len(partes) > 1:
                            info["servicios"].add("_" + partes[1].split(".")[0])
                    elif tipo == 16:                                   # TXT
                        i = 0
                        while i < len(datos):
                            ln = datos[i]
                            txt = datos[i + 1:i + 1 + ln].decode("utf-8", "replace")
                            i += 1 + ln
                            k, _, v = txt.partition("=")
                            if k.lower() in ("md", "model", "ty", "usb_mdl", "product", "fn") and v and not info["modelo"]:
                                info["modelo"] = v[:80]
                    elif tipo == 1 and not info["nombre"] and nom.endswith(".local"):
                        info["nombre"] = _limpiar_nombre(nom)
                except (ValueError, IndexError):
                    continue
    finally:
        s.close()
    for v in salida.values():
        if _UUID.match(v["nombre"] or "") and v["instancias"]:          # Chromecast y otros: el nombre es un UUID
            legibles = [i for i in v["instancias"] if not re.search(r"[0-9a-f]{20,}", i, re.I)]
            v["nombre"] = (legibles or [v["nombre"]])[0]
        v["servicios"] = sorted(v["servicios"])
        v["instancias"] = sorted(v["instancias"])
    return {k: v for k, v in salida.items() if v["nombre"] or v["servicios"] or v["modelo"]}


_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


def dns_inverso(ips: Iterable[str], hilos: int = 32) -> Dict[str, str]:
    def uno(ip):
        try:
            n = socket.gethostbyaddr(ip)[0]
            return ip, ("" if n == ip else n)
        except (OSError, UnicodeError):
            return ip, ""
    with ThreadPoolExecutor(hilos) as ex:
        return {ip: n for ip, n in ex.map(uno, list(ips)) if n}


# ── SSDP / UPnP ──────────────────────────────────────────────────────────────

def ssdp(espera: float = 3.0, origen: str = "", parar: ParaFn = _nunca) -> Dict[str, Dict]:
    """Equipos que anuncian UPnP: {ip: {"location", "server", "st": set()}}."""
    salida: Dict[str, Dict] = {}
    s = _udp(origen)
    try:
        try:
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            if origen:
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(origen))
        except OSError:
            pass
        for st in ("ssdp:all", "upnp:rootdevice", "urn:schemas-upnp-org:device:InternetGatewayDevice:1"):
            msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\nMX: 2\r\n"
                   f"ST: {st}\r\n\r\n").encode()
            try:
                s.sendto(msg, ("239.255.255.250", 1900))
            except OSError:
                pass
        for d, ip in _recibir(s, espera, parar):
            txt = d.decode("utf-8", "replace")
            cab = {}
            for linea in txt.split("\r\n")[1:]:
                k, _, v = linea.partition(":")
                if k:
                    cab[k.strip().lower()] = v.strip()
            e = salida.setdefault(ip, {"location": "", "server": "", "st": set()})
            loc = cab.get("location", "")
            if loc and (not e["location"] or "rootdesc" in loc.lower() or "igd" in loc.lower()):
                e["location"] = loc
            e["server"] = e["server"] or cab.get("server", "")
            if cab.get("st"):
                e["st"].add(cab["st"])
    finally:
        s.close()
    return salida


def _etiqueta(xml: str, t: str) -> str:
    m = re.search(rf"<{t}>\s*([^<]{{1,160}}?)\s*</{t}>", xml, re.I)
    return m.group(1).strip() if m else ""


def upnp_descripcion(location: str, espera: float = 3.0) -> Dict[str, str]:
    """friendlyName, fabricante, modelo y el XML (para buscar el servicio WANIPConnection del router)."""
    try:
        req = urllib.request.Request(location, headers={"User-Agent": "MASys"})
        with urllib.request.urlopen(req, timeout=espera) as r:
            xml = r.read(256 * 1024).decode("utf-8", "replace")
    except Exception:                       # urllib lanza de todo (OSError, ValueError, http.client.*)
        return {}
    return {"nombre": _etiqueta(xml, "friendlyName"), "fabricante": _etiqueta(xml, "manufacturer"),
            "modelo": " ".join(x for x in (_etiqueta(xml, "modelName"), _etiqueta(xml, "modelNumber")) if x),
            "tipo": _etiqueta(xml, "deviceType"), "xml": xml}


# ── SNMP v1 «public» ─────────────────────────────────────────────────────────

def _ber_len(n: int) -> bytes:
    return bytes([n]) if n < 128 else (bytes([0x81, n]) if n < 256 else bytes([0x82]) + struct.pack(">H", n))


def _ber(t: int, v: bytes) -> bytes:
    return bytes([t]) + _ber_len(len(v)) + v


def _oid(txt: str) -> bytes:
    p = [int(x) for x in txt.split(".")]
    cuerpo = bytes([40 * p[0] + p[1]])
    for n in p[2:]:
        trozo = [n & 0x7F]
        n >>= 7
        while n:
            trozo.insert(0, 0x80 | (n & 0x7F))
            n >>= 7
        cuerpo += bytes(trozo)
    return _ber(0x06, cuerpo)


_SYS_DESCR, _SYS_NAME, _SYS_OBJECT = "1.3.6.1.2.1.1.1.0", "1.3.6.1.2.1.1.5.0", "1.3.6.1.2.1.1.2.0"


def _snmp_get(comunidad: str, rid: int) -> bytes:
    vb = b"".join(_ber(0x30, _oid(o) + b"\x05\x00") for o in (_SYS_DESCR, _SYS_NAME))
    pdu = _ber(0xA0, _ber(0x02, struct.pack(">I", rid)) + b"\x02\x01\x00\x02\x01\x00" + _ber(0x30, vb))
    return _ber(0x30, b"\x02\x01\x00" + _ber(0x04, comunidad.encode()) + pdu)


def _ber_leer(d: bytes, i: int) -> Tuple[int, bytes, int]:
    t = d[i]
    n = d[i + 1]
    i += 2
    if n & 0x80:
        k = n & 0x7F
        n = int.from_bytes(d[i:i + k], "big")
        i += k
    return t, d[i:i + n], i + n


def _snmp_textos(d: bytes) -> List[str]:
    """Los OCTET STRING de las variables de la respuesta."""
    salida = []
    try:
        _t, msg, _ = _ber_leer(d, 0)
        i = 0
        _t, _ver, i = _ber_leer(msg, i)
        _t, _com, i = _ber_leer(msg, i)
        _t, pdu, i = _ber_leer(msg, i)
        j = 0
        for _ in range(3):
            _t, _v, j = _ber_leer(pdu, j)
        _t, lista, _ = _ber_leer(pdu, j)
        k = 0
        while k < len(lista):
            _t, vb, k = _ber_leer(lista, k)
            _t, _oidb, m = _ber_leer(vb, 0)
            t, val, _ = _ber_leer(vb, m)
            if t == 0x04:
                salida.append(val.decode("utf-8", "replace").strip())
    except (IndexError, ValueError):
        pass
    return salida


def snmp(ips: Iterable[str], comunidad: str = "public", espera: float = 2.0, origen: str = "",
         parar: ParaFn = _nunca) -> Dict[str, Dict]:
    """{ip: {"descripcion", "nombre"}} de los equipos que responden a SNMP v1 con esa comunidad."""
    salida = {}
    s = _udp(origen)
    try:
        paquete = _snmp_get(comunidad, random.randint(1, 1 << 30))
        for ip in ips:
            try:
                s.sendto(paquete, (ip, 161))
            except OSError:
                continue
        for d, ip in _recibir(s, espera, parar):
            t = _snmp_textos(d)
            if t:
                salida[ip] = {"descripcion": re.sub(r"\s+", " ", t[0])[:200], "nombre": t[1] if len(t) > 1 else ""}
    finally:
        s.close()
    return salida


# ── TCP: puertos y servicios ─────────────────────────────────────────────────

def tcp_abierto(ip: str, puerto: int, espera: float = 0.6) -> bool:
    try:
        with socket.create_connection((ip, puerto), timeout=espera):
            return True
    except OSError:
        return False


def _ctx_tls() -> ssl.SSLContext:
    c = ssl.create_default_context()
    c.check_hostname = False
    c.verify_mode = ssl.CERT_NONE
    try:
        c.set_ciphers("DEFAULT:@SECLEVEL=0")         # paneles viejos de impresoras y cámaras
    except ssl.SSLError:
        pass
    c.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
    return c


def certificado(der: bytes) -> Dict[str, str]:
    """Para quién está emitido el certificado (CN), quién lo emite y cuándo caduca (sin librerías externas)."""
    if not der:
        return {}
    ruta = ""
    try:
        fd, ruta = tempfile.mkstemp(suffix=".pem")
        with os.fdopen(fd, "w") as f:
            f.write(ssl.DER_cert_to_PEM_cert(der))
        info = ssl._ssl._test_decode_cert(ruta)           # decodificador de CPython (no hay otro sin dependencias)
    except Exception:
        return {}
    finally:
        if ruta:
            try:
                os.remove(ruta)
            except OSError:
                pass

    def campo(clave, nombre):
        for rdn in info.get(clave, ()):
            for k, v in rdn:
                if k == nombre:
                    return v
        return ""
    alt = [v for k, v in info.get("subjectAltName", ()) if k in ("DNS", "IP Address")]
    return {"para": campo("subject", "commonName") or (alt[0] if alt else ""), "emisor": campo("issuer", "organizationName")
            or campo("issuer", "commonName"), "caduca": info.get("notAfter", ""),
            "autofirmado": "sí" if info.get("subject") == info.get("issuer") else "no"}


def web(ip: str, puerto: int, tls: bool, espera: float = 2.5) -> Dict[str, str]:
    """Título, Server, si pide contraseña y el certificado (en HTTPS)."""
    salida: Dict[str, str] = {}
    try:
        raw = socket.create_connection((ip, puerto), timeout=espera)
    except OSError:
        return salida
    try:
        raw.settimeout(espera)
        s = raw
        if tls:
            try:
                s = _ctx_tls().wrap_socket(raw, server_hostname=None)
                salida.update({f"cert_{k}": v for k, v in certificado(s.getpeercert(binary_form=True)).items()})
            except (ssl.SSLError, OSError):
                return salida
        s.sendall(f"GET / HTTP/1.0\r\nHost: {ip}\r\nUser-Agent: Mozilla/5.0 MASys\r\nAccept: */*\r\n\r\n".encode())
        datos = b""
        fin = time.monotonic() + espera
        while len(datos) < 96 * 1024 and time.monotonic() < fin:
            try:
                trozo = s.recv(16384)
            except (socket.timeout, OSError, ssl.SSLError):
                break
            if not trozo:
                break
            datos += trozo
    finally:
        try:
            raw.close()
        except OSError:
            pass
    txt = datos.decode("utf-8", "replace")
    cab, _, cuerpo = txt.partition("\r\n\r\n")
    primera = cab.split("\r\n", 1)[0]
    m = re.match(r"HTTP/\d\.\d\s+(\d+)", primera)
    if not m:
        return salida
    salida["estado"] = m.group(1)
    for linea in cab.split("\r\n")[1:]:
        k, _, v = linea.partition(":")
        k = k.strip().lower()
        if k == "server":
            salida["server"] = v.strip()[:80]
        elif k == "www-authenticate":
            salida["clave"] = "sí"
        elif k == "location":
            salida["redirige"] = v.strip()[:200]
    t = re.search(r"<title[^>]*>(.*?)</title>", cuerpo, re.I | re.S)
    if t:
        salida["titulo"] = html.unescape(re.sub(r"\s+", " ", t.group(1))).strip()[:120]
    if re.search(r"type\s*=\s*[\"']?password", cuerpo, re.I):
        salida["clave"] = "sí"
    return salida


def banner(ip: str, puerto: int, espera: float = 1.5) -> str:
    """Primera línea que envía el servicio al conectar (FTP, SSH, SMTP, POP, IMAP, MySQL, VNC…)."""
    try:
        with socket.create_connection((ip, puerto), timeout=espera) as s:
            s.settimeout(espera)
            d = s.recv(512)
    except OSError:
        return ""
    if d.startswith(b"RFB "):
        return "VNC " + d[4:11].decode("ascii", "replace").strip()
    if len(d) > 5 and d[4] == 0x0A:                   # saludo de MySQL / MariaDB
        v = d[5:].split(b"\x00", 1)[0].decode("ascii", "replace")
        return f"MySQL {v}" if v else ""
    t = d.decode("utf-8", "replace")
    t = "".join(ch for ch in t.split("\n", 1)[0] if ch.isprintable()).strip()
    return t[:120]


# ── SMB2 + NTLM: nombre, dominio y versión de Windows sin iniciar sesión ─────

def _nbss(d: bytes) -> bytes:
    return struct.pack(">I", len(d)) + d


def _recibir_nbss(s: socket.socket) -> bytes:
    cab = b""
    while len(cab) < 4:
        t = s.recv(4 - len(cab))
        if not t:
            return b""
        cab += t
    n = struct.unpack(">I", cab)[0] & 0xFFFFFF
    d = b""
    while len(d) < n:
        t = s.recv(n - len(d))
        if not t:
            break
        d += t
    return d


def _smb2_cab(comando: int, mid: int, sesion: int = 0) -> bytes:
    return (b"\xfeSMB" + struct.pack("<HHIHHIIQIIQ16s", 64, 0, 0, comando, 1, 0, 0, mid, 0xFEFF, 0, sesion, b"\x00" * 16))


def _smb2_negociar() -> bytes:
    dialectos = [0x0202, 0x0210, 0x0300, 0x0302]
    cuerpo = struct.pack("<HHHHI16sQ", 36, len(dialectos), 1, 0, 0x7F, os.urandom(16), 0) + b"".join(
        struct.pack("<H", x) for x in dialectos)
    return _smb2_cab(0, 0) + cuerpo


def _ntlm_negociar() -> bytes:
    flags = 0xE2088297
    return b"NTLMSSP\x00" + struct.pack("<II", 1, flags) + b"\x00" * 16 + b"\x0a\x00\x63\x45\x00\x00\x00\x0f"


def _spnego(ntlm: bytes) -> bytes:
    mech = _ber(0x30, _ber(0x06, bytes.fromhex("2b0601040182370202 0a".replace(" ", ""))))
    token = _ber(0xA2, _ber(0x04, ntlm))
    inicio = _ber(0x30, _ber(0xA0, mech) + token)
    return _ber(0x60, _ber(0x06, bytes.fromhex("2b0601050502")) + _ber(0xA0, inicio))


def _smb2_sesion(blob: bytes) -> bytes:
    cuerpo = struct.pack("<HBBIIHHQ", 25, 0, 1, 0, 0, 64 + 24, len(blob), 0) + blob
    return _smb2_cab(1, 1) + cuerpo


_DIALECTOS = {0x0202: "2.0.2", 0x0210: "2.1", 0x0300: "3.0", 0x0302: "3.0.2", 0x0311: "3.1.1"}


def _version_windows(mayor: int, menor: int, build: int) -> str:
    if mayor == 10 and build >= 22000:
        return f"Windows 11 o Server 2025 (compilación {build})" if build == 26100 else f"Windows 11 (compilación {build})"
    if mayor == 10:
        nombres = {14393: "Windows 10 / Server 2016", 17763: "Windows 10 / Server 2019", 20348: "Windows Server 2022"}
        return f"{nombres.get(build, 'Windows 10')} (compilación {build})"
    return {(6, 3): "Windows 8.1 / Server 2012 R2", (6, 2): "Windows 8 / Server 2012", (6, 1): "Windows 7 / Server 2008 R2",
            (6, 0): "Windows Vista / Server 2008", (5, 1): "Windows XP", (5, 2): "Windows Server 2003"}.get(
        (mayor, menor), f"Windows {mayor}.{menor} (compilación {build})")


def smb_info(ip: str, espera: float = 3.0) -> Dict[str, str]:
    """Pregunta por SMB2 con un inicio de sesión NTLM que no se completa: el servidor responde con su nombre,
    dominio, nombre DNS y versión. No se envía ninguna contraseña."""
    salida: Dict[str, str] = {}
    try:
        with socket.create_connection((ip, 445), timeout=espera) as s:
            s.settimeout(espera)
            s.sendall(_nbss(_smb2_negociar()))
            r = _recibir_nbss(s)
            if r[:4] != b"\xfeSMB" or len(r) < 64 + 8:
                return salida
            dialecto = struct.unpack_from("<H", r, 64 + 4)[0]
            firma = struct.unpack_from("<H", r, 64 + 2)[0]
            salida["smb"] = _DIALECTOS.get(dialecto, hex(dialecto))
            salida["firma"] = "obligatoria" if firma & 0x02 else "opcional"
            s.sendall(_nbss(_smb2_sesion(_spnego(_ntlm_negociar()))))
            r = _recibir_nbss(s)
            i = r.find(b"NTLMSSP\x00\x02\x00\x00\x00")
            if i < 0:
                return salida
            n = r[i:]
            ti_len, _ti_max, ti_off = struct.unpack_from("<HHI", n, 40)
            if len(n) >= 56:
                mayor, menor, build = n[48], n[49], struct.unpack_from("<H", n, 50)[0]
                if mayor:
                    salida["windows"] = _version_windows(mayor, menor, build)
            info = n[ti_off:ti_off + ti_len]
            j = 0
            claves = {1: "nombre", 2: "dominio_netbios", 3: "nombre_dns", 4: "dominio", 5: "bosque"}
            while j + 4 <= len(info):
                av, ln = struct.unpack_from("<HH", info, j)
                if av == 0:
                    break
                if av in claves:
                    salida[claves[av]] = info[j + 4:j + 4 + ln].decode("utf-16-le", "replace")
                j += 4 + ln
    except (OSError, struct.error, IndexError):
        pass
    return salida


def smb1_activo(ip: str, espera: float = 3.0) -> Optional[bool]:
    """True si el equipo acepta SMBv1 (protocolo antiguo y vulnerable). None si no se pudo saber."""
    dial = b"\x02NT LM 0.12\x00"
    cab = b"\xffSMB" + struct.pack("<BIBH12sHHHHH", 0x72, 0, 0x18, 0xC853, b"\x00" * 12, 0, 0xFFFE, 0, 0, 0)
    cuerpo = b"\x00" + struct.pack("<H", len(dial)) + dial
    try:
        with socket.create_connection((ip, 445), timeout=espera) as s:
            s.settimeout(espera)
            s.sendall(_nbss(cab + cuerpo))
            r = _recibir_nbss(s)
    except (OSError, struct.error):
        return None
    if r[:4] == b"\xffSMB":
        return True
    if r[:4] == b"\xfeSMB" or r == b"":
        return False
    return None


def rdp_nla(ip: str, puerto: int = 3389, espera: float = 3.0) -> Optional[bool]:
    """True si el escritorio remoto exige NLA (lo seguro). False si deja entrar sin NLA (pide la contraseña ya
    dentro de la sesión, a la vista de cualquiera). None si no se pudo saber."""
    neg = struct.pack("<BBHI", 1, 0, 8, 1)                   # pide TLS sin NLA
    x224 = bytes([6 + len(neg), 0xE0, 0, 0, 0, 0, 0]) + neg
    tpkt = struct.pack(">BBH", 3, 0, 4 + len(x224)) + x224
    try:
        with socket.create_connection((ip, puerto), timeout=espera) as s:
            s.settimeout(espera)
            s.sendall(tpkt)
            r = s.recv(64)
    except OSError:
        return None
    if len(r) < 19 or r[0] != 3:
        return None
    tipo = r[11]
    codigo = struct.unpack_from("<I", r, 15)[0]
    if tipo == 3:                                           # RDP_NEG_FAILURE
        if codigo == 5:                                     # HYBRID_REQUIRED_BY_SERVER: exige NLA
            return True
        return False if codigo == 2 else None               # SSL_NOT_ALLOWED: solo la seguridad clásica
    if tipo == 2:                                           # RDP_NEG_RSP: aceptó TLS sin NLA
        return False
    return None


def ftp_anonimo(ip: str, puerto: int = 21, espera: float = 3.0) -> Optional[bool]:
    """True si el FTP deja entrar como «anonymous». No lista ni descarga nada: entra y sale."""
    try:
        with socket.create_connection((ip, puerto), timeout=espera) as s:
            s.settimeout(espera)
            f = s.makefile("rb")

            def respuesta():
                linea = f.readline().decode("latin-1", "replace")
                cod = linea[:3]
                while len(linea) > 3 and linea[3] == "-":         # respuestas de varias líneas
                    linea = f.readline().decode("latin-1", "replace")
                    if linea[:3] == cod and linea[3:4] == " ":
                        break
                return cod
            if respuesta() != "220":
                return None
            s.sendall(b"USER anonymous\r\n")
            c = respuesta()
            if c == "230":
                ok = True
            elif c == "331":
                s.sendall(b"PASS masys@\r\n")
                ok = respuesta() == "230"
            else:
                ok = False
            try:
                s.sendall(b"QUIT\r\n")
            except OSError:
                pass
            return ok
    except OSError:
        return None


# ── Wake-on-LAN ──────────────────────────────────────────────────────────────

def wake_on_lan(mac: str, difusion: str = "255.255.255.255", origen: str = "") -> None:
    b = bytes.fromhex(mac.replace("-", "").replace(":", ""))
    if len(b) != 6:
        raise ValueError("MAC no válida")
    paquete = b"\xff" * 6 + b * 16
    s = _udp(origen, broadcast=True)
    try:
        for puerto in (9, 7):
            s.sendto(paquete, (difusion, puerto))
    finally:
        s.close()
