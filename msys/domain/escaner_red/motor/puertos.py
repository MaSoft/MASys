"""Escáner de puertos TCP (conexión completa, sin Npcap): miles de conexiones a la vez con asyncio y, en cada puerto
abierto, qué servicio y qué versión responde (saludo del servicio, cabecera y título web, certificado)."""
import asyncio
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, Dict, List

from . import clasificar, sondas

_WEB = {80: False, 81: False, 443: True, 3000: False, 4443: True, 5000: False, 5001: True, 8000: False, 8006: True,
        8008: False, 8080: False, 8081: False, 8088: False, 8123: False, 8443: True, 8888: False, 9000: False,
        9090: False, 9443: True, 10000: True}
_SALUDAN = {21, 22, 23, 25, 110, 143, 465, 587, 993, 995, 3306, 5900, 5901, 1883, 6379}


@dataclass
class Puerto:
    ip: str
    puerto: int
    servicio: str = ""
    version: str = ""
    detalle: Dict[str, str] = field(default_factory=dict)
    ms: int = 0


async def _probar(ip: str, p: int, espera: float, sem: asyncio.Semaphore) -> int:
    async with sem:
        t = time.perf_counter()
        try:
            _r, w = await asyncio.wait_for(asyncio.open_connection(ip, p), espera)
        except (OSError, asyncio.TimeoutError, ssl.SSLError):
            return -1
        except Exception:
            return -1
        ms = int((time.perf_counter() - t) * 1000)
        w.close()
        try:
            await asyncio.wait_for(w.wait_closed(), 0.5)
        except Exception:
            pass
        return ms


def escanear(ips: List[str], puertos: List[int], espera_ms: int = 700, simultaneas: int = 600, versiones: bool = True,
             avance: Callable[[int, str], None] = lambda n, t: None, parar: Callable[[], bool] = lambda: False
             ) -> List[Puerto]:
    total = len(ips) * len(puertos)
    if total == 0:
        return []
    abiertos: List[Puerto] = []
    hechos = 0

    async def principal():
        nonlocal hechos
        sem = asyncio.Semaphore(simultaneas)
        espera = max(0.1, espera_ms / 1000)
        lote = 4000
        pares = [(ip, p) for ip in ips for p in puertos]
        for i in range(0, len(pares), lote):
            if parar():
                break
            trozo = pares[i:i + lote]
            res = await asyncio.gather(*(_probar(ip, p, espera, sem) for ip, p in trozo))
            for (ip, p), ms in zip(trozo, res):
                if ms >= 0:
                    abiertos.append(Puerto(ip, p, clasificar.servicio(p), ms=ms))
            hechos += len(trozo)
            avance(int(hechos * (70 if versiones else 100) / total),
                   f"{hechos:,} de {total:,} comprobados · {len(abiertos)} abiertos".replace(",", "."))
    asyncio.run(principal())
    if versiones and abiertos and not parar():
        def detalle(x: Puerto):
            if parar():
                return
            if x.puerto in _WEB or x.servicio.startswith("Web"):
                tls = _WEB.get(x.puerto, x.puerto in (443, 8443))
                w = sondas.web(x.ip, x.puerto, tls)
                if not w and not tls:
                    w = sondas.web(x.ip, x.puerto, True)
                if w:
                    x.detalle = w
                    x.version = " · ".join(v for v in (w.get("server", ""), w.get("titulo", "")) if v)
                    if not x.servicio:
                        x.servicio = "Web segura" if "cert_emisor" in w else "Web"
            elif x.puerto == 445:
                s = sondas.smb_info(x.ip)
                x.detalle = s
                x.version = " · ".join(v for v in (f"SMB {s['smb']}" if s.get("smb") else "", s.get("windows", "")) if v)
            elif x.puerto == 3389:
                nla = sondas.rdp_nla(x.ip, x.puerto)
                x.version = {True: "Exige NLA", False: "Sin NLA", None: ""}[nla]
            else:
                b = sondas.banner(x.ip, x.puerto, 1.5 if x.puerto in _SALUDAN else 1.0)
                x.version = b
                if not x.servicio and b:
                    x.servicio = _servicio_por_saludo(b)
        hechos2 = 0
        with ThreadPoolExecutor(32, thread_name_prefix="escaner-version") as ex:
            for _ in ex.map(detalle, abiertos):
                hechos2 += 1
                avance(70 + int(hechos2 * 30 / len(abiertos)), f"Identificando servicios: {hechos2} de {len(abiertos)}")
    abiertos.sort(key=lambda x: (tuple(int(n) for n in x.ip.split(".")), x.puerto))
    return abiertos


def _servicio_por_saludo(b: str) -> str:
    t = b.lower()
    for clave, nombre in (("ssh-", "SSH"), ("ftp", "FTP"), ("smtp", "Correo (SMTP)"), ("esmtp", "Correo (SMTP)"),
                          ("imap", "Correo (IMAP)"), ("pop3", "Correo (POP3)"), ("+ok", "Correo (POP3)"),
                          ("mysql", "MySQL / MariaDB"), ("vnc", "VNC"), ("http/", "Web"), ("redis", "Redis")):
        if clave in t:
            return nombre
    return ""
