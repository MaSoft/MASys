"""Fabricante por la MAC (lista OUI del IEEE, la misma de MASysMov), nombre de cada servicio por su puerto, tipo de
dispositivo y sistema aproximado a partir de todo lo averiguado."""
import gzip
import threading
from typing import Dict, Iterable, Optional

from .. import paths

_oui: Optional[Dict[str, str]] = None
_lock = threading.Lock()

_COLAS = [" co., ltd", " co.,ltd", " co ltd", " co.ltd", ", inc", " inc", " ltd", " llc", " gmbh", " s.a.", " sa",
          " corporation", " corp", " limited", " ag", " b.v.", " bv", " s.r.l.", " srl", " oy", " ab", " a/s", " plc",
          " pte", " technologies", " technology", " communications", " electronics"]


def _cargar() -> Dict[str, str]:
    global _oui
    with _lock:
        if _oui is None:
            datos = {}
            try:
                with gzip.open(paths.oui_path(), "rt", encoding="utf-8") as f:
                    for linea in f:
                        if len(linea) > 7 and linea[6] == "\t":
                            datos[linea[:6]] = linea[7:].strip()
            except OSError:
                datos = {}
            _oui = datos
    return _oui


def corto(v: str) -> str:
    """«Xiaomi Communications Co Ltd» → «Xiaomi»: sin la forma jurídica."""
    s = v.strip().rstrip(".,")
    for _ in range(3):
        low = s.lower()
        for c in _COLAS:
            if low.endswith(c):
                s = s[:-len(c)].rstrip(".,  ")
                break
    s = s or v
    return s.title() if s.isupper() and len(s) > 4 else s


def fabricante(mac: str) -> str:
    if not mac:
        return ""
    clave = mac.replace("-", "").replace(":", "").upper()[:6]
    if len(clave) < 6:
        return ""
    if mac_privada(mac):
        return ""
    v = _cargar().get(clave)
    return corto(v) if v else ""


def mac_privada(mac: str) -> bool:
    """MAC «administrada localmente» (segundo bit del primer byte): la aleatoria de los móviles y de algunas máquinas
    virtuales. No sale en la lista de fabricantes."""
    try:
        return bool(int(mac.replace(":", "-").split("-")[0], 16) & 0x02)
    except (ValueError, IndexError):
        return False


# ── Servicios por puerto ──────────────────────────────────────────────────────

SERVICIOS: Dict[int, str] = {
    20: "FTP (datos)", 21: "FTP", 22: "SSH", 23: "Telnet", 25: "Correo (SMTP)", 53: "DNS", 67: "DHCP", 69: "TFTP",
    80: "Web", 81: "Web", 88: "Kerberos", 102: "Siemens S7", 110: "Correo (POP3)", 111: "RPC (Unix)", 119: "Noticias (NNTP)",
    123: "Hora (NTP)", 135: "RPC de Windows", 137: "NetBIOS (nombres)", 139: "NetBIOS (sesiones)", 143: "Correo (IMAP)",
    161: "SNMP", 179: "BGP", 389: "LDAP", 427: "SLP", 443: "Web segura", 445: "Carpetas compartidas (SMB)",
    465: "Correo seguro (SMTPS)", 500: "VPN (IKE)", 502: "Modbus", 515: "Impresión (LPD)", 548: "Archivos Apple (AFP)",
    554: "Vídeo (RTSP)", 587: "Correo (envío)", 623: "Gestión remota (IPMI)", 631: "Impresión (IPP)", 636: "LDAP seguro",
    873: "Rsync", 902: "VMware", 993: "Correo seguro (IMAPS)", 995: "Correo seguro (POP3S)", 1080: "Proxy SOCKS",
    1194: "OpenVPN", 1433: "SQL Server", 1434: "SQL Server (navegador)", 1521: "Oracle", 1701: "VPN (L2TP)",
    1723: "VPN (PPTP)", 1883: "Domótica (MQTT)", 1900: "UPnP", 2049: "Archivos (NFS)", 2082: "cPanel", 2083: "cPanel seguro",
    2179: "Hyper-V (consola)", 2375: "Docker (sin cifrar)", 2376: "Docker", 3000: "Web (desarrollo)", 3128: "Proxy",
    3260: "Discos en red (iSCSI)", 3268: "Catálogo global (AD)", 3306: "MySQL / MariaDB", 3389: "Escritorio remoto",
    3478: "STUN", 3702: "WS-Discovery", 4000: "Web (desarrollo)", 4443: "Web segura (alternativa)", 4500: "VPN (NAT-T)",
    4899: "Radmin", 5000: "Panel de NAS / UPnP", 5001: "Panel de NAS seguro", 5060: "Telefonía IP (SIP)",
    5061: "Telefonía IP segura (SIP)", 5353: "mDNS", 5355: "LLMNR", 5357: "WSD", 5432: "PostgreSQL", 5555: "ADB (Android)",
    5800: "VNC (web)", 5900: "VNC", 5901: "VNC", 5938: "TeamViewer", 5985: "Administración remota (WinRM)",
    5986: "Administración remota segura (WinRM)", 6379: "Redis", 6443: "Kubernetes", 6568: "AnyDesk",
    7000: "AirPlay", 7070: "AnyDesk / RTSP", 7547: "Gestión del operador (TR-069)", 8000: "Web (alternativa)",
    8006: "Proxmox", 8008: "Chromecast", 8009: "Chromecast", 8080: "Web (alternativa)", 8081: "Web (alternativa)",
    8086: "InfluxDB", 8088: "Web (alternativa)", 8123: "Home Assistant", 8291: "MikroTik (Winbox)",
    8443: "Web segura (alternativa)", 8554: "Vídeo (RTSP)", 8888: "Web (alternativa)", 9000: "Web (alternativa)",
    9090: "Web (administración)", 9100: "Impresión directa", 9200: "Elasticsearch", 9443: "Web segura (alternativa)",
    10000: "Webmin", 11211: "Memcached", 21064: "HomeKit", 21115: "RustDesk", 21116: "RustDesk", 21117: "RustDesk",
    27017: "MongoDB", 32400: "Plex", 37777: "Cámaras Dahua", 34567: "Grabador de vídeo (DVR)", 49152: "UPnP / Windows",
    51820: "WireGuard", 62078: "Apple (sincronización)",
}


def servicio(p: int) -> str:
    return SERVICIOS.get(p, "")


# Listas de puertos para el escáner de puertos
PUERTOS_DESCUBRIR = [22, 80, 135, 139, 443, 445, 554, 3389, 5000, 8080, 9100, 62078]       # sondeo rápido al buscar equipos
PUERTOS_HABITUALES = sorted(SERVICIOS)
_TOP = [21, 22, 23, 25, 53, 80, 81, 88, 110, 111, 135, 139, 143, 161, 389, 443, 445, 465, 515, 548, 554, 587, 631, 636,
        993, 995, 1080, 1433, 1521, 1723, 1883, 2049, 3000, 3128, 3306, 3389, 5000, 5001, 5060, 5432, 5900, 5985, 6379,
        7547, 8000, 8008, 8080, 8081, 8443, 8888, 9000, 9090, 9100, 9200, 10000, 27017, 32400, 49152, 62078]


def puertos_lista(clave: str, texto: str = "") -> list:
    """rapida | habitual | 1-1024 | todos | personalizada (texto «22, 80, 8000-8100»)."""
    if clave == "rapida":
        return list(_TOP)
    if clave == "habitual":
        return sorted(set(PUERTOS_HABITUALES) | set(range(1, 1025)))
    if clave == "todos":
        return list(range(1, 65536))
    return interpretar_puertos(texto)


def interpretar_puertos(texto: str) -> list:
    """«22, 80, 8000-8100» → lista ordenada sin repetidos. Lo mal escrito se ignora."""
    salida = set()
    for parte in (texto or "").replace(";", ",").replace(" ", ",").split(","):
        p = parte.strip()
        if not p:
            continue
        if "-" in p:
            a, _, b = p.partition("-")
            if a.strip().isdigit() and b.strip().isdigit():
                x, y = sorted((int(a), int(b)))
                salida.update(range(max(1, x), min(65535, y) + 1))
        elif p.isdigit() and 1 <= int(p) <= 65535:
            salida.add(int(p))
    return sorted(salida)


# ── Tipo de dispositivo ──────────────────────────────────────────────────────

TIPOS = ["Router", "Ordenador", "Servidor", "Impresora", "NAS", "Cámara", "Televisión", "Altavoz", "Móvil o tableta",
         "Consola", "Punto de acceso", "Domótica", "Teléfono IP", "Máquina virtual", "Otro"]

ICONO_TIPO = {"Router": "globe", "Ordenador": "devices", "Servidor": "drive", "Impresora": "page", "NAS": "drive",
              "Cámara": "camera", "Televisión": "video", "Altavoz": "audio", "Móvil o tableta": "phone",
              "Consola": "apps", "Punto de acceso": "wifi", "Domótica": "home", "Teléfono IP": "phone",
              "Máquina virtual": "layers", "Otro": "help"}

COLOR_TIPO = {"Router": "#1A3A5C", "Ordenador": "#2A78D6", "Servidor": "#4A3AA7", "Impresora": "#EB6834",
              "NAS": "#0EA5B7", "Cámara": "#DC2626", "Televisión": "#E87BA4", "Altavoz": "#E87BA4",
              "Móvil o tableta": "#1BAF7A", "Consola": "#8A5CF6", "Punto de acceso": "#2C5F8A", "Domótica": "#CA8A04",
              "Teléfono IP": "#16A34A", "Máquina virtual": "#64748B", "Otro": "#8A909A"}

_VM = ("vmware", "virtualbox", "oracle vm", "hyper-v", "microsoft corp", "qemu", "xensource", "parallels", "proxmox")


def tipo(puertos: Iterable[int], textos: Iterable[str], mac_priv: bool = False, es_puerta: bool = False,
         servicios_mdns: Iterable[str] = ()) -> str:
    """Tipo deducido de los puertos abiertos, el fabricante, los nombres y anuncios (mDNS, UPnP, SNMP, web)."""
    p = set(puertos or ())
    t = " ".join(x for x in textos if x).lower()
    m = " ".join(servicios_mdns or ()).lower()

    def hay(*w):
        return any(x in t for x in w)
    if es_puerta or hay("router", "gateway", "fritz", "livebox", "mikrotik", "ubiquiti edgerouter", "routerboard",
                        "zte", "sagemcom", "askey", "openwrt", "pfsense", "opnsense", "fortigate", "draytek"):
        return "Router"
    if 9100 in p or 515 in p or 631 in p or "_ipp" in m or "_printer" in m or hay(
            "printer", "impresora", "laserjet", "deskjet", "officejet", "epson", "brother", "canon", "kyocera",
            "lexmark", "ricoh", "xerox", "konica", "sharp", "oki data", "zebra"):
        return "Impresora"
    if hay("synology", "qnap", "asustor", "western digital", "terramaster", "netgear readynas", "truenas", "diskstation") \
            or (5000 in p and 5001 in p):
        return "NAS"
    if 554 in p or 8554 in p or 37777 in p or 34567 in p or hay("hikvision", "dahua", "reolink", "ezviz", "axis comm",
                                                                 "camera", "cámara", "ipcam", "uniview", "foscam"):
        return "Cámara"
    if hay("unifi", "access point", "punto de acceso", "aruba", "ruckus", "tp-link eap", "omada", "repetidor", "mesh"):
        return "Punto de acceso"
    if 5060 in p or hay("yealink", "grandstream", "snom", "polycom", "cisco ip phone", "fanvil", "gigaset"):
        return "Teléfono IP"
    if 8008 in p or 8009 in p or 32400 in p or "_googlecast" in m or "_airplay" in m and "apple tv" in t or hay(
            "chromecast", "roku", "fire tv", "bravia", "webos", "tizen", "android tv", "smart tv", "lg electronics",
            "apple tv", "philips tv", "hisense", "tcl"):
        return "Televisión"
    if hay("sonos", "speaker", "altavoz", "echo", "homepod", "nest audio", "google home", "bose", "denon", "yamaha"):
        return "Altavoz"
    if hay("playstation", "xbox", "nintendo", "sony interactive"):
        return "Consola"
    if 1883 in p or 8123 in p or "_hap" in m or hay("shelly", "tuya", "espressif", "sonoff", "philips hue", "signify",
                                                    "home assistant", "tasmota", "xiaomi iot", "broadlink"):
        return "Domótica"
    if hay(*_VM):
        return "Máquina virtual"
    if 62078 in p or hay("iphone", "ipad", "android", "galaxy", "redmi", "pixel", "oneplus", "oppo", "huawei",
                         "motorola", "realme", "vivo mobile", "honor"):
        return "Móvil o tableta"
    servidor = (88 in p and 389 in p) or 1433 in p or 3306 in p or 5432 in p or hay("server", "servidor", "windows server",
                                                                                    "proxmox", "esxi", "dc0", "srv")
    if servidor:
        return "Servidor"
    if 445 in p or 139 in p or 3389 in p or 135 in p or 22 in p or hay(
            "desktop", "laptop", "pc-", "macbook", "imac", "windows", "dell", "lenovo", "hewlett", "intel", "msi",
            "asustek", "giga-byte", "micro-star", "apple", "_workstation"):
        return "Ordenador"
    if mac_priv and not p:
        return "Móvil o tableta"
    return "Otro"
