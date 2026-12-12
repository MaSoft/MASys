"""Revisión de seguridad de la red, sin atacar nada (solo se pregunta lo que cualquier equipo de la red puede ver):

Red: servidores DHCP (uno de más = DHCP falso), doble NAT, qué puertos ha abierto el router hacia Internet por UPnP,
     si el router deja abrirlos (UPnP activo), y conflictos de IP con este equipo en el registro de Windows.
Equipos: Telnet, SMBv1, escritorio remoto sin NLA, FTP anónimo, paneles web con contraseña sin HTTPS, SNMP con la
     comunidad «public», bases de datos y servicios de administración a la vista, Docker sin cifrar, ADB de Android.
"""
import random
import re
import socket
import struct
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict, List, Optional
from urllib.parse import urljoin

from . import descubrir, npcap, sondas, winnet
from .. import ps

CRITICO, AVISO, INFO, BIEN = "Crítico", "Aviso", "Información", "Correcto"


def hallazgo(nivel: str, area: str, que: str, detalle: str, ip: str = "", equipo: str = "", consejo: str = "") -> dict:
    return {"nivel": nivel, "area": area, "que": que, "detalle": detalle, "ip": ip, "equipo": equipo,
            "consejo": consejo}


# ── DHCP ─────────────────────────────────────────────────────────────────────

def servidores_dhcp(ad: winnet.Adaptador, espera: float = 4.0, parar=lambda: False) -> Optional[List[Dict[str, str]]]:
    """Servidores DHCP que responden. Con Npcap, en bruto; sin él, con un socket en el puerto 68 (Windows puede no
    dejar que llegue la respuesta: entonces None = no se pudo comprobar)."""
    if npcap.disponible():
        try:
            return npcap.servidores_dhcp(ad, espera, parar)
        except Exception:
            pass
    mac = bytes.fromhex(ad.mac.replace("-", ""))
    xid = random.randint(1, 0xFFFFFFFF)
    paquete = (struct.pack(">BBBBIHH4s4s4s4s16s64s128s", 1, 1, 6, 0, xid, 0, 0x8000, b"\0" * 4, b"\0" * 4, b"\0" * 4,
                           b"\0" * 4, mac.ljust(16, b"\0"), b"\0" * 64, b"\0" * 128)
               + b"\x63\x82\x53\x63\x35\x01\x01\x37\x04\x01\x03\x06\x0f\xff")
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            s.bind(("0.0.0.0", 68))
        except OSError:
            return None
        s.sendto(paquete, ("255.255.255.255", 67))
        salida, vistos = [], set()
        for d, ip in sondas._recibir(s, espera, parar):
            if len(d) < 240 or d[0] != 2 or struct.unpack(">I", d[4:8])[0] != xid:
                continue
            servidor, puerta = ip, ""
            i = 240
            while i + 1 < len(d) and d[i] != 0xFF:
                if d[i] == 0:
                    i += 1
                    continue
                cod, ln = d[i], d[i + 1]
                v = d[i + 2:i + 2 + ln]
                if cod == 54 and ln == 4:
                    servidor = socket.inet_ntoa(v)
                elif cod == 3 and ln >= 4:
                    puerta = socket.inet_ntoa(v[:4])
                i += 2 + ln
            if servidor not in vistos:
                vistos.add(servidor)
                salida.append({"servidor": servidor, "mac": "", "ofrece": socket.inet_ntoa(d[16:20]), "puerta": puerta,
                               "mascara": ""})
        return salida or None
    finally:
        s.close()


# ── UPnP del router ──────────────────────────────────────────────────────────

def _soap(control: str, servicio: str, accion: str, args: str = "", espera: float = 4.0) -> str:
    cuerpo = (f'<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
              f's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body><u:{accion} xmlns:u="{servicio}">'
              f'{args}</u:{accion}></s:Body></s:Envelope>').encode()
    req = urllib.request.Request(control, data=cuerpo, headers={
        "Content-Type": 'text/xml; charset="utf-8"', "SOAPAction": f'"{servicio}#{accion}"', "User-Agent": "MASys"})
    try:
        with urllib.request.urlopen(req, timeout=espera) as r:
            return r.read(128 * 1024).decode("utf-8", "replace")
    except Exception as e:                  # 500 = fin de la lista de reglas o acción no admitida
        cuerpo = getattr(e, "read", None)
        try:
            return cuerpo().decode("utf-8", "replace") if cuerpo else ""
        except Exception:
            return ""


def _servicio_wan(location: str) -> Optional[tuple]:
    d = sondas.upnp_descripcion(location)
    xml = d.get("xml", "")
    for bloque in re.findall(r"<service>(.*?)</service>", xml, re.S | re.I):
        tipo = sondas._etiqueta(bloque, "serviceType")
        if "WANIPConnection" in tipo or "WANPPPConnection" in tipo:
            return tipo, urljoin(location, sondas._etiqueta(bloque, "controlURL"))
    return None


def upnp_router(location: str) -> Dict:
    """IP pública que ve el router y reglas que ha abierto por UPnP: {"ip_externa", "reglas": [...], "activo"}."""
    s = _servicio_wan(location)
    if not s:
        return {"activo": False, "reglas": [], "ip_externa": ""}
    tipo, control = s
    r = _soap(control, tipo, "GetExternalIPAddress")
    ip = sondas._etiqueta(r, "NewExternalIPAddress")
    reglas = []
    for i in range(200):
        r = _soap(control, tipo, "GetGenericPortMappingEntry", f"<NewPortMappingIndex>{i}</NewPortMappingIndex>")
        externo = sondas._etiqueta(r, "NewExternalPort")
        if not externo:
            break
        reglas.append({"externo": externo, "protocolo": sondas._etiqueta(r, "NewProtocol"),
                       "interno": sondas._etiqueta(r, "NewInternalClient"), "puerto": sondas._etiqueta(r, "NewInternalPort"),
                       "descripcion": sondas._etiqueta(r, "NewPortMappingDescription"),
                       "activa": sondas._etiqueta(r, "NewEnabled") in ("1", "true")})
    return {"activo": True, "reglas": reglas, "ip_externa": ip}


# ── Conflictos de IP en el registro de Windows ───────────────────────────────

def conflictos_windows(dias: int = 30) -> List[Dict[str, str]]:
    """Eventos 4199 de Tcpip (Windows detectó otro equipo con su misma IP)."""
    guion = (f"$d=(Get-Date).AddDays(-{int(dias)});"
             "Get-WinEvent -FilterHashtable @{LogName='System';ProviderName='Tcpip';Id=4199;StartTime=$d} "
             "-ErrorAction SilentlyContinue | Select-Object -First 50 | ForEach-Object { [pscustomobject]@{"
             "fecha=$_.TimeCreated.ToString('o'); texto=$_.Message} } | ConvertTo-Json -Compress")
    try:
        return [{"fecha": x.get("fecha", ""), "texto": re.sub(r"\s+", " ", x.get("texto", ""))[:300]}
                for x in ps.as_list(ps.run_json(guion, 40))]
    except ps.PsError:
        return []


# ── Revisión de la red ───────────────────────────────────────────────────────

def revisar_red(ad: Optional[winnet.Adaptador], equipos: List[descubrir.Equipo], puerta_mac_perfil: str = "",
                avance: Callable[[int, str], None] = lambda n, t: None, parar=lambda: False) -> Dict:
    hallazgos: List[dict] = []
    info: Dict = {"dhcp": None, "upnp": None, "doble_nat": None, "traza": []}
    if ad is None:
        return {"hallazgos": [hallazgo(INFO, "Red", "Sin red", "No hay ningún adaptador con red")], "info": info}
    puerta = next((e for e in equipos if e.es_puerta), None)
    # Router
    avance(5, "Comprobando el router")
    if ad.puerta:
        mac = winnet.arp(ad.puerta, ad.ip) or ""
        if puerta_mac_perfil and mac and mac != puerta_mac_perfil:
            hallazgos.append(hallazgo(CRITICO, "Router", "La MAC del router ha cambiado",
                                      f"Esperada {puerta_mac_perfil}, responde {mac}", ad.puerta, "Router",
                                      "Si no se ha cambiado el router, otro equipo puede estar suplantándolo"))
        respuestas = [e for e in equipos if e.ip == ad.puerta and e.macs_extra]
        if respuestas:
            hallazgos.append(hallazgo(CRITICO, "Router", "Varias MAC responden por el router",
                                      ", ".join([respuestas[0].mac] + respuestas[0].macs_extra), ad.puerta, "Router",
                                      "Típico de una suplantación ARP (ataque de intermediario)"))
    # DHCP
    if not parar():
        avance(20, "Buscando servidores DHCP")
        srv = servidores_dhcp(ad, 4.0, parar)
        info["dhcp"] = srv
        if srv is None:
            hallazgos.append(hallazgo(INFO, "DHCP", "No se pudo comprobar el DHCP",
                                      "Windows no dejó escuchar la respuesta" + ("" if npcap.disponible() else
                                                                                 " (con Npcap sí se puede)"),
                                      consejo="Instala Npcap para esta comprobación"))
        elif len({s["servidor"] for s in srv}) > 1:
            hallazgos.append(hallazgo(CRITICO, "DHCP", "Hay más de un servidor DHCP",
                                      "; ".join(f"{s['servidor']} ofrece {s['ofrece']} (puerta {s['puerta'] or '—'})"
                                                for s in srv), consejo="Un segundo DHCP reparte IP que chocan con las "
                                                                       "de la red: localízalo y apágalo"))
        else:
            s = srv[0]
            hallazgos.append(hallazgo(BIEN, "DHCP", "Un solo servidor DHCP",
                                      f"{s['servidor']} ofrece {s['ofrece']}", s["servidor"]))
            if s.get("puerta") and ad.puerta and s["puerta"] != ad.puerta:
                hallazgos.append(hallazgo(AVISO, "DHCP", "El DHCP da otra puerta de enlace",
                                          f"Ofrece {s['puerta']}; este equipo usa {ad.puerta}"))
    # UPnP del router
    if not parar():
        avance(45, "Preguntando al router por UPnP")
        igd = next((e for e in equipos if e.upnp.get("igd") and e.upnp.get("location")), None) or \
            (puerta if puerta and puerta.upnp.get("location") else None)
        if igd is None:
            hallazgos.append(hallazgo(BIEN, "UPnP", "El router no ofrece UPnP",
                                      "Ningún programa de la red puede abrir puertos hacia Internet por su cuenta",
                                      ad.puerta, "Router"))
        else:
            u = upnp_router(igd.upnp["location"])
            info["upnp"] = u
            if u["activo"]:
                reglas = [r for r in u["reglas"] if r["activa"]]
                hallazgos.append(hallazgo(AVISO, "UPnP", "UPnP activo en el router",
                                          "Cualquier programa de la red puede abrir puertos hacia Internet sin pedir permiso",
                                          igd.ip, igd.nombre or "Router", "Desactívalo si no lo necesitas (consolas, "
                                                                           "videollamadas…)"))
                for r in reglas:
                    hallazgos.append(hallazgo(AVISO if r["externo"] not in ("3389", "22", "23", "445", "5900") else CRITICO,
                                              "UPnP", f"Puerto {r['externo']}/{r['protocolo']} abierto a Internet",
                                              f"Hacia {r['interno']}:{r['puerto']} · {r['descripcion'] or 'sin descripción'}",
                                              r["interno"], consejo="Comprueba que ese equipo deba estar accesible desde fuera"))
                ipx = u.get("ip_externa", "")
                if ipx:
                    info["doble_nat"] = descubrir.es_interna(ipx)
                    if descubrir.es_interna(ipx):
                        hallazgos.append(hallazgo(AVISO, "Internet", "Doble NAT",
                                                  f"El router tiene la IP {ipx}, que no es pública: hay otro router "
                                                  "delante (o CGNAT del operador)", ad.puerta,
                                                  consejo="Abrir puertos o usar VPN entrantes no funcionará sin "
                                                          "configurar también el router de delante"))
    # Traza: doble NAT sin UPnP
    if not parar() and info["doble_nat"] is None:
        avance(65, "Trazando la salida a Internet")
        tr = winnet.traza("8.8.8.8", 4, 700)
        info["traza"] = tr
        internos = [ip for _n, ip, _ms in tr if ip and descubrir.es_interna(ip) and ip != ad.puerta]
        if internos and tr and tr[0][1] == ad.puerta:
            info["doble_nat"] = True
            hallazgos.append(hallazgo(AVISO, "Internet", "Posible doble NAT",
                                      f"Después del router aparece otra red interna: {', '.join(internos)}",
                                      consejo="Si hay dos routers, pon el del operador en modo puente"))
        elif tr:
            info["doble_nat"] = False
    # Conflictos con este equipo
    if not parar():
        avance(80, "Leyendo conflictos de IP en Windows")
        conf = conflictos_windows(30)
        info["conflictos_windows"] = conf
        for c in conf[:10]:
            hallazgos.append(hallazgo(CRITICO, "Conflicto de IP", "Windows detectó otra máquina con su IP",
                                      c["texto"], ad.ip, "Este equipo"))
    avance(100, "Revisión de la red terminada")
    return {"hallazgos": hallazgos, "info": info}


# ── Revisión de cada equipo ──────────────────────────────────────────────────

_EXPUESTOS = {23: (CRITICO, "Telnet abierto", "Las contraseñas viajan sin cifrar", "Desactiva Telnet y usa SSH"),
              2375: (CRITICO, "Docker sin cifrar", "Quien llegue a este puerto controla el equipo",
                     "Cierra el puerto 2375 o usa TLS (2376)"),
              5555: (AVISO, "Depuración de Android (ADB) abierta", "Permite instalar y controlar el dispositivo",
                     "Desactiva la depuración por red"),
              6379: (AVISO, "Redis a la vista", "Suele no tener contraseña", "Ciérralo o ponle contraseña"),
              27017: (AVISO, "MongoDB a la vista", "Revisa que tenga usuario y contraseña", ""),
              9200: (AVISO, "Elasticsearch a la vista", "Revisa que tenga autenticación", ""),
              11211: (AVISO, "Memcached a la vista", "No tiene autenticación", "Ciérralo a la red"),
              1433: (INFO, "SQL Server accesible en la red", "", "Que solo lo vean los equipos que lo usan"),
              3306: (INFO, "MySQL accesible en la red", "", "Que solo lo vean los equipos que lo usan"),
              5432: (INFO, "PostgreSQL accesible en la red", "", "Que solo lo vean los equipos que lo usan"),
              5900: (AVISO, "VNC abierto", "Muchas instalaciones de VNC usan contraseñas débiles o ninguna", ""),
              7547: (AVISO, "Gestión remota del operador (TR-069) abierta", "", ""),
              623: (AVISO, "IPMI abierto", "La gestión de placa tiene fallos conocidos de contraseñas", "")}


def revisar_equipo(e: descubrir.Equipo, comunidad_publica: bool = False) -> List[dict]:
    salida: List[dict] = []
    nombre = e.nombre or e.fabricante or e.ip

    def h(nivel, que, detalle, consejo=""):
        salida.append(hallazgo(nivel, "Equipos", que, detalle, e.ip, nombre, consejo))
    p = set(e.puertos)
    for puerto, (nivel, que, det, consejo) in _EXPUESTOS.items():
        if puerto in p:
            h(nivel, que, det or f"Puerto {puerto}", consejo)
    if 445 in p:
        v1 = sondas.smb1_activo(e.ip)
        if v1:
            h(CRITICO, "SMBv1 activo", "Protocolo antiguo usado por WannaCry y similares",
              "Desactiva SMB 1.0 en Características de Windows")
        if e.smb.get("firma") == "opcional":
            h(INFO, "Firma SMB no obligatoria", "Normal en equipos de usuario; en servidores conviene exigirla")
    if 3389 in p:
        nla = sondas.rdp_nla(e.ip)
        if nla is False:
            h(AVISO, "Escritorio remoto sin NLA", "La pantalla de inicio de sesión se ofrece a cualquiera",
              "Activa «Permitir solo conexiones con Autenticación a nivel de red»")
    if 21 in p:
        anon = sondas.ftp_anonimo(e.ip)
        if anon:
            h(AVISO, "FTP anónimo permitido", "Cualquiera puede entrar sin contraseña", "Desactiva el acceso anónimo")
        else:
            h(INFO, "FTP sin cifrar", "Usuario y contraseña viajan en claro", "Usa FTPS o SFTP")
    https = {pp for pp, w in e.web.items() if "cert_emisor" in w or "cert_para" in w}
    for pp, w in e.web.items():
        if w.get("clave") == "sí" and pp not in https and not https:
            h(AVISO, "Panel con contraseña sin HTTPS", f"Puerto {pp}: {w.get('titulo') or 'acceso web'}",
              "La contraseña viaja en claro: usa la versión HTTPS si existe")
        caduca = w.get("cert_caduca", "")
        if caduca:
            try:
                fin = time.mktime(time.strptime(caduca.replace("  ", " "), "%b %d %H:%M:%S %Y %Z"))
                if fin < time.time():
                    h(INFO, "Certificado caducado", f"Puerto {pp}: caducó el {time.strftime('%d/%m/%Y', time.localtime(fin))}")
            except ValueError:
                pass
    if comunidad_publica and e.snmp:
        h(AVISO, "SNMP con la comunidad «public»", "Cualquiera puede leer la configuración del equipo",
          "Cambia la comunidad o desactiva SNMP v1/v2c")
    return salida


def revisar_equipos(equipos: List[descubrir.Equipo], comunidad: str, avance=lambda n, t: None, parar=lambda: False
                    ) -> List[dict]:
    salida: List[dict] = []
    hechos = 0
    with ThreadPoolExecutor(16, thread_name_prefix="escaner-revision") as ex:
        for r in ex.map(lambda e: [] if parar() else revisar_equipo(e, comunidad.lower() == "public"), equipos):
            salida.extend(r)
            hechos += 1
            avance(int(hechos * 100 / max(1, len(equipos))), f"Revisando equipos: {hechos} de {len(equipos)}")
    return salida
