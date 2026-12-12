"""Escaneo de una red: qué equipos hay, quiénes son y qué ofrecen.

Pasos (todos en paralelo donde se puede):
  1. ARP a cada IP de la red local (encuentra también los equipos con el cortafuegos cerrado al ping), ping ICMP con
     su TTL y, fuera de la red local, sondeo TCP a puertos típicos. Si Npcap está instalado, además ARP en bruto, que
     ve TODAS las respuestas (dos MAC para una IP = IP duplicada).
  2. A la vez: NetBIOS, mDNS, SSDP/UPnP y SNMP a toda la red (una sonda UDP por equipo).
  3. Por cada equipo vivo: puertos típicos, DNS inverso, título web y certificado, SMB (versión de Windows) y la
     descripción UPnP.
  4. Fabricante, tipo, sistema y nombre preferido a partir de todo lo anterior.
"""
import ipaddress
import logging
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from typing import Callable, Dict, List, Optional, Set, Tuple

from . import clasificar, npcap, sondas, winnet

log = logging.getLogger("msys.escaner_red")

AvanceFn = Callable[[int, str], None]
MAX_DIRECCIONES = 4096


@dataclass
class Equipo:
    ip: str
    mac: str = ""
    metodos: List[str] = field(default_factory=list)          # cómo se encontró: ARP, Ping, TCP, NetBIOS…
    ms: int = -1
    ttl: int = 0
    nombre: str = ""
    nombres: Dict[str, str] = field(default_factory=dict)     # fuente → nombre (NetBIOS, mDNS, DNS, SNMP, SMB, UPnP)
    grupo: str = ""                                           # grupo de trabajo o dominio
    fabricante: str = ""
    modelo: str = ""
    tipo: str = ""
    so: str = ""
    puertos: List[int] = field(default_factory=list)
    web: Dict[str, Dict[str, str]] = field(default_factory=dict)   # puerto → título, server, certificado…
    servicios_mdns: List[str] = field(default_factory=list)
    snmp: str = ""
    smb: Dict[str, str] = field(default_factory=dict)
    upnp: Dict[str, str] = field(default_factory=dict)
    mac_privada: bool = False
    es_puerta: bool = False
    es_este: bool = False
    macs_extra: List[str] = field(default_factory=list)       # otras MAC que respondieron por la misma IP
    mac_netbios: str = ""

    def a_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def de_dict(d: dict) -> "Equipo":
        campos = Equipo.__dataclass_fields__
        return Equipo(**{k: v for k, v in d.items() if k in campos})

    @property
    def clave(self) -> str:
        """Identidad del equipo en la memoria: su MAC; sin MAC (otra subred), su IP."""
        return self.mac or f"IP:{self.ip}"


@dataclass
class Resultado:
    rango: str
    inicio: float
    fin: float = 0.0
    adaptador: Optional[winnet.Adaptador] = None
    equipos: List[Equipo] = field(default_factory=list)
    puerta_mac: str = ""
    duplicadas: Dict[str, List[str]] = field(default_factory=dict)   # ip → MAC distintas que respondieron
    npcap: bool = False
    parado: bool = False
    direcciones: int = 0
    profundo: bool = True                     # se miraron puertos y nombres (si no, solo quién está)


# ── Rangos ───────────────────────────────────────────────────────────────────

def interpretar_rango(texto: str) -> List[str]:
    """«192.168.1.0/24», «192.168.1.1-254», «192.168.1.10-192.168.1.40», IP sueltas, separadas por comas.
    ValueError con el motivo si no se entiende o pasa de MAX_DIRECCIONES."""
    salida: List[str] = []
    vistos: Set[str] = set()

    def poner(ip):
        if ip not in vistos:
            vistos.add(ip)
            salida.append(ip)
    for parte in (texto or "").replace(";", ",").split(","):
        p = parte.strip()
        if not p:
            continue
        try:
            if "/" in p:
                red = ipaddress.ip_network(p, strict=False)
                if red.version != 4:
                    raise ValueError
                for h in (red.hosts() if red.prefixlen < 31 else red):
                    poner(str(h))
                    if len(salida) > MAX_DIRECCIONES:
                        break
            elif "-" in p:
                a, _, b = p.partition("-")
                ini = ipaddress.IPv4Address(a.strip())
                b = b.strip()
                fin = ipaddress.IPv4Address(b) if "." in b else ipaddress.IPv4Address(
                    a.strip().rsplit(".", 1)[0] + "." + b)
                if int(fin) < int(ini):
                    ini, fin = fin, ini
                if int(fin) - int(ini) >= MAX_DIRECCIONES:
                    raise OverflowError
                for n in range(int(ini), int(fin) + 1):
                    poner(str(ipaddress.IPv4Address(n)))
            else:
                poner(str(ipaddress.IPv4Address(p)))
        except OverflowError:
            raise ValueError(f"El rango «{p}» tiene más de {MAX_DIRECCIONES} direcciones")
        except ValueError:
            raise ValueError(f"No se entiende «{p}». Ejemplos: 192.168.1.0/24 · 192.168.1.1-254 · 10.0.0.5")
        if len(salida) > MAX_DIRECCIONES:
            raise ValueError(f"El rango tiene más de {MAX_DIRECCIONES} direcciones: divídelo en partes")
    if not salida:
        raise ValueError("Escribe el rango que se va a escanear")
    return salida


def rango_de(ad: winnet.Adaptador) -> str:
    """Red del adaptador; una red mayor que /22 se limita a su /24 (si no, serían miles de direcciones)."""
    pref = ad.prefijo if 22 <= ad.prefijo <= 30 else 24
    red = ipaddress.ip_network(f"{ad.ip}/{pref}", strict=False)
    return str(red)


_VIRTUALES = ("hyper-v", "virtualbox", "vmware", "radmin", "hamachi", "zerotier", "tailscale", "wireguard", "tap-",
              "openvpn", "loopback", "bluetooth", "wan miniport", "npcap", "fortinet", "cisco anyconnect", "vpn")


def adaptador_principal(lista: Optional[List[winnet.Adaptador]] = None) -> Optional[winnet.Adaptador]:
    """El adaptador de la red de verdad: con puerta de enlace, IP privada y que no sea virtual ni VPN."""
    lista = adaptadores_utiles() if lista is None else lista
    return lista[0] if lista else None


def adaptadores_utiles() -> List[winnet.Adaptador]:
    def puntos(a: winnet.Adaptador) -> int:
        n = a.nombre.lower()
        p = 0
        p += 4 if a.puerta else 0
        p += 2 if es_interna(a.ip) and not a.ip.startswith("100.") else 0
        p -= 6 if any(v in n for v in _VIRTUALES) else 0
        p += 1 if a.tipo in ("Ethernet", "Wi-Fi") else 0
        return p
    lista = [a for a in winnet.adaptadores() if not a.ip.startswith(("127.", "169.254."))]
    return sorted(lista, key=puntos, reverse=True)


_INTERNAS = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10",
                                                "169.254.0.0/16", "127.0.0.0/8")]


def es_interna(ip: str) -> bool:
    """Red interna de verdad (lista explícita: ipaddress.is_private incluye rangos reservados)."""
    try:
        a = ipaddress.IPv4Address(ip)
    except ValueError:
        return False
    return any(a in n for n in _INTERNAS)


def _adaptador_para(ips: List[str], lista: List[winnet.Adaptador]) -> Optional[winnet.Adaptador]:
    """El adaptador cuya red contiene la mayoría del rango (para el ARP y como origen de las sondas)."""
    mejor, cuenta = None, 0
    for a in lista:
        try:
            red = ipaddress.ip_network(f"{a.ip}/{a.prefijo}", strict=False)
        except ValueError:
            continue
        n = sum(1 for ip in ips[:512] if ipaddress.IPv4Address(ip) in red)
        if n > cuenta:
            mejor, cuenta = a, n
    return mejor


# ── Escaneo ──────────────────────────────────────────────────────────────────

class Escaner:
    def __init__(self, rango: str, profundo: bool = True, comunidad: str = "public", hilos: int = 128,
                 usar_npcap: bool = True, puertos: Optional[List[int]] = None):
        self.texto_rango = rango
        self.ips = interpretar_rango(rango)
        self.profundo = profundo
        self.comunidad = comunidad or "public"
        self.hilos = max(8, min(256, hilos))
        self.usar_npcap = usar_npcap
        self.puertos = puertos or clasificar.PUERTOS_DESCUBRIR
        self._lock = threading.Lock()

    def ejecutar(self, avance: AvanceFn = lambda n, t: None, parar: Callable[[], bool] = lambda: False) -> Resultado:
        lista = adaptadores_utiles()
        ad = _adaptador_para(self.ips, lista)
        res = Resultado(self.texto_rango, time.time(), adaptador=ad, direcciones=len(self.ips), profundo=self.profundo)
        origen = ad.ip if ad else ""
        local: Set[str] = set()
        if ad:
            red = ipaddress.ip_network(f"{ad.ip}/{ad.prefijo}", strict=False)
            local = {ip for ip in self.ips if ipaddress.IPv4Address(ip) in red}
        encontrados: Dict[str, Equipo] = {}

        def equipo(ip) -> Equipo:
            with self._lock:
                e = encontrados.get(ip)
                if e is None:
                    e = encontrados[ip] = Equipo(ip)
                return e

        def marcar(ip, metodo):
            e = equipo(ip)
            with self._lock:
                if metodo not in e.metodos:
                    e.metodos.append(metodo)
            return e

        # 2. Sondas UDP a toda la red, en paralelo con el barrido
        udp: Dict[str, dict] = {}
        hilos_udp = []
        if self.profundo:
            def lanzar(nombre, fn):
                def run():
                    try:
                        udp[nombre] = fn()
                    except Exception:
                        log.exception("Sonda %s", nombre)
                        udp[nombre] = {}
                t = threading.Thread(target=run, daemon=True, name=f"escaner-{nombre}")
                t.start()
                hilos_udp.append(t)
            lanzar("netbios", lambda: sondas.netbios(self.ips, 2.5, origen, parar))
            lanzar("mdns", lambda: sondas.mdns(self.ips, 3.0, origen, parar))
            lanzar("ssdp", lambda: sondas.ssdp(3.0, origen, parar))
            lanzar("snmp", lambda: sondas.snmp(self.ips, self.comunidad, 2.5, origen, parar))

        # 1a. ARP en bruto con Npcap (si está): ve todas las respuestas
        if self.usar_npcap and ad and local and npcap.disponible():
            try:
                respuestas = npcap.barrido_arp(ad, sorted(local), espera=2.5, parar=parar)
                res.npcap = True
                for ip, macs in respuestas.items():
                    e = marcar(ip, "ARP")
                    e.mac = e.mac or macs[0]
                    if len(set(macs)) > 1:
                        res.duplicadas[ip] = sorted(set(macs))
                        e.macs_extra = [m for m in sorted(set(macs)) if m != e.mac]
            except Exception:
                log.exception("Barrido ARP con Npcap")

        # 1b. ARP de Windows + ping (+ TCP fuera de la red local)
        hechos = 0
        total = len(self.ips)
        avance(0, f"Buscando equipos en {total} direcciones")

        def sondear(ip):
            if parar():
                return
            mac = ""
            if ip in local and ip not in encontrados:
                mac = winnet.arp(ip, origen) or ""
            eco = winnet.ping(ip, 700)
            vivo_tcp = False
            if not mac and not eco.ok and ip not in local and ip not in encontrados:
                for p in (445, 80, 443, 22, 3389, 139):
                    if parar():
                        break
                    if sondas.tcp_abierto(ip, p, 0.35):
                        vivo_tcp = True
                        break
            if mac:
                e = marcar(ip, "ARP")
                e.mac = e.mac or mac
            if eco.ok:
                e = marcar(ip, "Ping")
                e.ms, e.ttl = eco.ms, eco.ttl
            if vivo_tcp:
                marcar(ip, "TCP")
        with ThreadPoolExecutor(self.hilos, thread_name_prefix="escaner-barrido") as ex:
            futuros = [ex.submit(sondear, ip) for ip in self.ips]
            for _f in as_completed(futuros):
                hechos += 1
                if hechos % 8 == 0 or hechos == total:
                    avance(int(hechos * 60 / total), f"{hechos} de {total} direcciones · {len(encontrados)} equipos")
                if parar():
                    break
        # Caché ARP del equipo: los que respondieron hace poco a otros programas
        if ad:
            for ip, mac, idx in winnet.cache_arp():
                if ip in local and idx == ad.indice and ip != ad.ip and mac:
                    e = encontrados.get(ip)
                    if e is None:
                        marcar(ip, "ARP").mac = mac
                    elif not e.mac:
                        e.mac = mac
            if ad.ip in self.ips:
                e = marcar(ad.ip, "Este equipo")
                e.mac, e.es_este, e.ms = ad.mac, True, 0
        for t in hilos_udp:
            t.join(6)
        if parar():
            res.parado = True
        nb, md, sp, sn = (udp.get(k, {}) for k in ("netbios", "mdns", "ssdp", "snmp"))
        for ip, info in nb.items():
            if ip in self.ips:
                e = marcar(ip, "NetBIOS")
                e.nombres["NetBIOS"] = info["nombre"]
                e.grupo = e.grupo or info.get("grupo", "")
                e.mac_netbios = info.get("mac", "")
        for ip, info in md.items():
            if ip in self.ips:
                e = marcar(ip, "mDNS")
                if info.get("nombre"):
                    e.nombres["mDNS"] = info["nombre"]
                e.servicios_mdns = info.get("servicios", [])
                e.modelo = e.modelo or info.get("modelo", "")
        for ip, info in sp.items():
            if ip in self.ips:
                e = marcar(ip, "UPnP")
                e.upnp = {"location": info.get("location", ""), "server": info.get("server", ""),
                          "igd": "sí" if any("InternetGatewayDevice" in s for s in info.get("st", ())) else ""}
        for ip, info in sn.items():
            if ip in self.ips:
                e = marcar(ip, "SNMP")
                e.snmp = info.get("descripcion", "")
                if info.get("nombre"):
                    e.nombres["SNMP"] = info["nombre"]

        # 3. Detalle de cada equipo vivo
        vivos = sorted(encontrados.values(), key=lambda x: socket.inet_aton(x.ip))
        if self.profundo and vivos and not parar():
            avance(60, f"Identificando {len(vivos)} equipos")
            dns = {}
            t_dns = threading.Thread(target=lambda: dns.update(sondas.dns_inverso([e.ip for e in vivos])), daemon=True)
            t_dns.start()
            hechos = 0
            with ThreadPoolExecutor(min(48, len(vivos)), thread_name_prefix="escaner-detalle") as ex:
                futuros = [ex.submit(self._detalle, e, parar) for e in vivos]
                for _f in as_completed(futuros):
                    hechos += 1
                    avance(60 + int(hechos * 38 / len(vivos)), f"Identificando: {hechos} de {len(vivos)}")
                    if parar():
                        break
            t_dns.join(8)
            for e in vivos:
                if dns.get(e.ip):
                    e.nombres["DNS"] = dns[e.ip]
        # 4. Lo que se deduce
        puerta = ad.puerta if ad else ""
        for e in vivos:
            e.es_puerta = bool(puerta) and e.ip == puerta
            if e.es_puerta:
                res.puerta_mac = e.mac
            self._deducir(e)
            if e.mac and e.mac_netbios and e.mac_netbios != e.mac and e.mac_netbios != "00-00-00-00-00-00" \
                    and not e.es_este:
                # NetBIOS declara otra MAC: o hay dos equipos con esta IP o el equipo tiene varias tarjetas
                res.duplicadas.setdefault(e.ip, sorted({e.mac, e.mac_netbios}))
        res.equipos = vivos
        res.fin = time.time()
        avance(100, f"{len(vivos)} equipos encontrados")
        return res

    def _detalle(self, e: Equipo, parar):
        if parar():
            return
        abiertos = []
        for p in self.puertos:
            if parar():
                return
            if sondas.tcp_abierto(e.ip, p, 0.5):
                abiertos.append(p)
        e.puertos = sorted(set(e.puertos) | set(abiertos))
        if e.puertos and "Ping" not in e.metodos and "ARP" not in e.metodos and "TCP" not in e.metodos:
            e.metodos.append("TCP")
        for p, tls in ((80, False), (443, True), (8080, False), (8443, True), (5000, False), (5001, True)):
            if p in e.puertos and not parar():
                w = sondas.web(e.ip, p, tls)
                if w:
                    e.web[str(p)] = w
        if 445 in e.puertos and not parar():
            e.smb = sondas.smb_info(e.ip)
            if e.smb.get("nombre"):
                e.nombres["SMB"] = e.smb["nombre"]
            if e.smb.get("dominio") and e.smb.get("dominio") != e.smb.get("nombre"):
                e.grupo = e.grupo or e.smb.get("dominio_netbios") or e.smb["dominio"]
        loc = e.upnp.get("location") if e.upnp else ""
        if loc and not parar():
            d = sondas.upnp_descripcion(loc)
            if d:
                e.upnp.update({k: v for k, v in d.items() if k != "xml" and v})
                if d.get("nombre"):
                    e.nombres["UPnP"] = d["nombre"]
                e.modelo = e.modelo or " ".join(x for x in (d.get("fabricante"), d.get("modelo")) if x)

    def _deducir(self, e: Equipo):
        e.mac_privada = clasificar.mac_privada(e.mac) if e.mac else False
        e.fabricante = clasificar.fabricante(e.mac) if e.mac else ""
        if not e.fabricante and e.upnp.get("fabricante"):
            e.fabricante = e.upnp["fabricante"]
        e.nombre = nombre_preferido(e)
        for w in e.web.values():
            t = (w.get("titulo") or "").strip()
            if t and "Web" not in e.nombres and 2 < len(t) <= 40 and t.lower() not in _TITULOS_GENERICOS:
                e.nombres["Web"] = t
        e.nombre = nombre_preferido(e)
        textos = [e.fabricante, e.modelo, e.nombre, e.snmp, e.upnp.get("server", ""), e.upnp.get("tipo", "")] \
            + list(e.nombres.values()) + [w.get("titulo", "") for w in e.web.values()] \
            + [w.get("server", "") for w in e.web.values()] + [w.get("cert_emisor", "") for w in e.web.values()]
        e.tipo = clasificar.tipo(e.puertos, textos, e.mac_privada, e.es_puerta, e.servicios_mdns)
        if e.smb.get("windows"):
            e.so = e.smb["windows"]
            if e.so.startswith("Windows Server") and e.tipo == "Ordenador":
                e.tipo = "Servidor"
            elif "Windows" in e.so and e.tipo == "Otro":
                e.tipo = "Ordenador"
        elif e.snmp:
            e.so = e.snmp[:80]
        elif e.es_este:
            e.so = "Windows"
        else:
            e.so = winnet.so_por_ttl(e.ttl)


_ORDEN_NOMBRES = ("Alias", "SMB", "NetBIOS", "mDNS", "DNS", "UPnP", "SNMP", "Web")
_TITULOS_GENERICOS = {"login", "log in", "index", "home", "welcome", "inicio", "web", "error", "redirect", "redirecting",
                      "document", "untitled", "loading...", "loading", "401 unauthorized", "403 forbidden",
                      "404 not found", "iis windows", "iis windows server", "apache2 debian default page: it works",
                      "welcome to nginx!", "it works!"}


def nombre_preferido(e: Equipo) -> str:
    for k in _ORDEN_NOMBRES:
        n = (e.nombres.get(k) or "").strip()
        if n and n != e.ip:
            return n.split(".")[0] if k == "DNS" and not n.replace(".", "").isdigit() else n
    if e.es_este:
        return socket.gethostname()
    return ""
