"""Calidad de la conexión con cada equipo: N pings seguidos → latencia media, mínima, máxima, variación (jitter) y
pérdida de paquetes."""
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict, List

from . import winnet


def medir(ip: str, n: int = 20, intervalo_ms: int = 250, espera_ms: int = 1000, parar=lambda: False) -> Dict:
    tiempos: List[float] = []
    enviados = 0
    for i in range(n):
        if parar():
            break
        t0 = time.monotonic()
        e = winnet.ping(ip, espera_ms)
        enviados += 1
        if e.ok:
            tiempos.append(float(e.ms))
        resto = intervalo_ms / 1000 - (time.monotonic() - t0)
        if resto > 0 and i < n - 1:
            time.sleep(resto)
    variaciones = [abs(a - b) for a, b in zip(tiempos, tiempos[1:])]
    return {"enviados": enviados, "recibidos": len(tiempos),
            "perdida": 0.0 if not enviados else 100.0 * (enviados - len(tiempos)) / enviados,
            "media": statistics.fmean(tiempos) if tiempos else -1.0, "minimo": min(tiempos) if tiempos else -1.0,
            "maximo": max(tiempos) if tiempos else -1.0,
            "variacion": statistics.fmean(variaciones) if variaciones else 0.0, "serie": tiempos}


def medir_varios(ips: List[str], n: int = 20, intervalo_ms: int = 250, avance: Callable[[int, str], None] = lambda a, b: None,
                 parar=lambda: False) -> Dict[str, Dict]:
    salida: Dict[str, Dict] = {}
    hechos = 0

    def uno(ip):
        return ip, medir(ip, n, intervalo_ms, parar=parar)
    with ThreadPoolExecutor(min(32, max(1, len(ips))), thread_name_prefix="escaner-calidad") as ex:
        for ip, m in ex.map(uno, ips):
            salida[ip] = m
            hechos += 1
            avance(int(hechos * 100 / max(1, len(ips))), f"Midiendo: {hechos} de {len(ips)}")
    return salida


def nota(m: Dict) -> str:
    """Valoración en una palabra: Buena, Regular, Mala o Sin respuesta."""
    if m.get("recibidos", 0) == 0:
        return "Sin respuesta"
    if m["perdida"] >= 5 or m["media"] >= 150 or m["variacion"] >= 50:
        return "Mala"
    if m["perdida"] > 0 or m["media"] >= 40 or m["variacion"] >= 15:
        return "Regular"
    return "Buena"
