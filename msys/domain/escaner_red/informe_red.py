"""Informe completo de una red en HTML (motor común de informes: cifras con icono, gráficas, índice, tablas con buscador,
filtros y orden): equipos, puertos abiertos, conflictos de IP, IP libres recomendadas, seguridad, alertas, calidad,
historial de IP y escaneos."""
import socket
import time
from typing import List

from . import informes
from .memoria import Memoria, nombre_dispositivo
from .motor import calidad as cal
from .motor import clasificar, riesgo
from .motor.descubrir import Equipo


def _f(ts):
    return time.strftime("%d/%m/%Y", time.localtime(ts)) if ts else ""


def _h(ts):
    return time.strftime("%H:%M", time.localtime(ts)) if ts else ""


def generar(mem: Memoria, red_id: int, equipos: List[Equipo]) -> str:
    red = mem.red(red_id)
    disp = {d["clave"]: d for d in mem.dispositivos(red_id)}
    ult = mem.ultimo_escaneo(red_id)
    conectados = {e.clave for e in equipos}
    # Equipos
    filas_eq, tipos, fabs, puertos_filas = [], {}, {}, []
    for e in equipos:
        d = disp.get(e.clave, {})
        tipo = d.get("tipo_manual") or e.tipo or "Otro"
        nombre = d.get("alias") or e.nombre
        tipos[tipo] = tipos.get(tipo, 0) + 1
        fab = e.fabricante or ("MAC privada" if e.mac_privada else "Desconocido")
        fabs[fab] = fabs.get(fab, 0) + 1
        filas_eq.append([nombre, e.ip, e.mac, fab, tipo, e.so, d.get("ubicacion", ""), ", ".join(map(str, e.puertos)),
                         f"{e.ms} ms" if e.ms >= 0 else "", "Sí" if d.get("critico") else "No", _f(d.get("primera"))])
        for p in e.puertos:
            w = e.web.get(str(p), {})
            nivel, motivo = riesgo.evaluar(p, clasificar.servicio(p))
            puertos_filas.append([nombre, e.ip, p, clasificar.servicio(p), nivel, motivo,
                                  " · ".join(x for x in (w.get("server", ""), w.get("titulo", "")) if x)])
    # Dispositivos no conectados ahora
    ausentes = [[nombre_dispositivo(d), d["ultima_ip"], d["mac"], d["tipo_manual"] or d["tipo"] or "Otro", _f(d["ultima"]),
                 _h(d["ultima"]), "Sí" if d["critico"] else "No"] for k, d in disp.items() if k not in conectados]
    conf = mem.conflictos(red_id)
    filas_conf = [[c["nivel"], c["tipo"], c["ip"], c["equipos"], c["detalle"], _f(c.get("momento")), _h(c.get("momento"))]
                  for c in conf]
    libres = [[x["ip"], x["estado"], x["dhcp"]] for x in mem.ip_libres(red_id) if x["recomendada"]][:60]
    rev = mem.ultima_revision(red_id) or {}
    filas_seg = [[h["nivel"], h["area"], h["que"], h.get("equipo", ""), h.get("ip", ""), h["detalle"], h.get("consejo", "")]
                 for h in rev.get("hallazgos", [])]
    alertas = [[a["nivel"], a["tipo"], a["texto"], _f(a["momento"]), _h(a["momento"]),
                "Vigilante" if a["origen"] == "vigilante" else "Escaneo"] for a in mem.alertas(red_id, limite=500)]
    vistos_cal = {}
    for m in mem.calidad(red_id):
        if m["clave"] not in vistos_cal:
            vistos_cal[m["clave"]] = m
    filas_cal = []
    for k, m in vistos_cal.items():
        d = disp.get(k, {})
        mm = dict(m, perdida=100.0 * (m["enviados"] - m["recibidos"]) / max(1, m["enviados"]))
        filas_cal.append([nombre_dispositivo(d) or m["ip"], m["ip"], cal.nota(mm), f"{m['media']:.1f} ms",
                          f"{m['variacion']:.1f} ms", f"{mm['perdida']:.0f} %", _f(m["momento"])])
    hist = []
    for k, d in disp.items():
        ips = mem.historial_ip(red_id, k)
        if len(ips) > 1:
            for r in ips:
                hist.append([nombre_dispositivo(d), d["mac"], r["ip"], _f(r["desde"]), _f(r["hasta"]), r["veces"]])
    escaneos = [[_f(e["inicio"]), _h(e["inicio"]), e["rango"], e["equipos"], "Completo" if e["profundo"] else "Rápido",
                 "Sí" if e["npcap"] else "No"] for e in mem.escaneos(red_id, 200)]
    crit = sum(1 for f in filas_seg if f[0] == "Crítico") + sum(1 for f in filas_conf if f[0] == "Crítico")
    cifras = [("Equipos conectados", len(equipos), "user", "#2A78D6"),
              ("Dispositivos conocidos", len(disp), "rows", "#1A3A5C"),
              ("Puertos abiertos", len(puertos_filas), "share", "#EB6834"),
              ("Puertos de peligro", sum(1 for f in puertos_filas if f[4] == riesgo.PELIGRO), "alert", "#DC2626"),
              ("Conflictos de IP", len(filas_conf), "alert", "#CA8A04"),
              ("Hallazgos críticos", crit, "alert", "#DC2626"),
              ("Alertas", len(alertas), "clock", "#0EA5B7")]
    graficas = [informes.anillo("Equipos por tipo", sorted(tipos.items(), key=lambda kv: -kv[1])),
                informes.ranking("Fabricantes", sorted(fabs.items(), key=lambda kv: -kv[1]))]
    secciones = [
        ("Equipos conectados", ["Nombre", "IP", "MAC", "Fabricante", "Tipo", "Sistema", "Ubicación", "Puertos",
                                "Respuesta", "Crítico", "Primera vez"], filas_eq),
        ("Puertos abiertos", ["Equipo", "IP", "Puerto", "Servicio", "Riesgo", "Motivo", "Respuesta"], puertos_filas),
        ("Conflictos de IP", ["Nivel", "Conflicto", "IP", "Equipos", "Detalle", "Fecha", "Hora"], filas_conf),
        ("Seguridad", ["Nivel", "Área", "Hallazgo", "Equipo", "IP", "Detalle", "Recomendación"], filas_seg,
         "Última revisión: " + (time.strftime("%d/%m/%Y %H:%M", time.localtime(rev["momento"])) if rev else "sin revisar")),
        ("Dispositivos no conectados ahora", ["Nombre", "Última IP", "MAC", "Tipo", "Última vez", "Hora", "Crítico"], ausentes),
        ("IP libres recomendadas", ["IP", "Estado", "En el rango DHCP"], libres,
         "Nunca usadas en todo el historial y fuera del rango DHCP: las más seguras para dar una IP fija"),
        ("Alertas", ["Nivel", "Tipo", "Detalle", "Fecha", "Hora", "Origen"], alertas),
        ("Calidad de la conexión", ["Equipo", "IP", "Valoración", "Media", "Variación", "Pérdida", "Fecha"], filas_cal),
        ("Equipos que han cambiado de IP", ["Equipo", "MAC", "IP", "Desde", "Hasta", "Veces"], hist),
        ("Escaneos", ["Fecha", "Hora", "Rango", "Equipos", "Tipo", "Npcap"], escaneos),
    ]
    sub = f"{red.subred} · router {red.puerta_ip or '—'} ({red.puerta_mac or 'sin MAC'})"
    if ult and ult.get("fin"):
        sub += f" · último escaneo {_f(ult['fin'])} {_h(ult['fin'])}"
    ruta = informes.nombre_archivo(f"Red_{red.nombre}", "html")
    informes.guardar_html(ruta, informes.html_informe(f"Red {red.nombre}", sub, cifras, secciones, socket.gethostname(),
                                                      graficas=graficas, tipo="Informe de la red"))
    return ruta
