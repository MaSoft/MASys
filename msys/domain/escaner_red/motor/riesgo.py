"""Riesgo de cada puerto abierto (1.1.0): Peligro, Advertencia, No reconocido o Normal, con el motivo en una línea.

Solo mira lo que ya se sabe del puerto (número, servicio y respuesta): no ataca ni prueba contraseñas.
- Peligro: servicios sin cifrar que dan acceso (Telnet, FTP, VNC, r-servicios), bases de datos y servicios de gestión
  que no deberían estar abiertos a la red, y puertos que usan habitualmente programas maliciosos y puertas traseras.
- Advertencia: accesos legítimos que conviene limitar (escritorio remoto, carpetas compartidas, administración remota,
  paneles web sin cifrar, correo sin cifrar).
- No reconocido: no responde ningún servicio conocido en ese puerto (posible programa propio o algo que no debería estar).
"""
from typing import Tuple

from . import clasificar

PELIGRO = "Peligro"
ADVERTENCIA = "Advertencia"
DESCONOCIDO = "No reconocido"
NORMAL = "Normal"
NIVELES = [PELIGRO, ADVERTENCIA, DESCONOCIDO, NORMAL]
COLOR = {PELIGRO: "#DC2626", ADVERTENCIA: "#CA8A04", DESCONOCIDO: "#7C3AED", NORMAL: "#16A34A"}

_PELIGRO = {
    21: "FTP: usuario y contraseña viajan sin cifrar",
    23: "Telnet: acceso a la consola sin cifrar",
    69: "TFTP: archivos sin contraseña",
    512: "rexec: ejecución remota sin cifrar",
    513: "rlogin: acceso remoto sin cifrar",
    514: "rsh: consola remota sin cifrar",
    1080: "Proxy SOCKS abierto: se puede usar para salir a Internet a través de este equipo",
    1433: "SQL Server abierto a la red",
    1521: "Oracle abierto a la red",
    2323: "Telnet en puerto alternativo (habitual en dispositivos infectados)",
    2375: "Docker sin cifrar ni contraseña: control total del equipo",
    3127: "Puerto de puerta trasera conocida (MyDoom)",
    3306: "MySQL / MariaDB abierto a la red",
    4444: "Puerto típico de puertas traseras y consolas remotas maliciosas",
    5432: "PostgreSQL abierto a la red",
    5554: "Puerto de gusano conocido (Sasser)",
    5800: "VNC por web: control del escritorio, a menudo sin cifrar",
    5900: "VNC: control del escritorio, a menudo sin cifrar",
    5901: "VNC: control del escritorio, a menudo sin cifrar",
    5902: "VNC: control del escritorio, a menudo sin cifrar",
    5903: "VNC: control del escritorio, a menudo sin cifrar",
    6379: "Redis abierto a la red (sin contraseña de serie)",
    6666: "Puerto IRC usado por redes de equipos infectados",
    6667: "Puerto IRC usado por redes de equipos infectados",
    6668: "Puerto IRC usado por redes de equipos infectados",
    6669: "Puerto IRC usado por redes de equipos infectados",
    9200: "Elasticsearch abierto a la red (sin contraseña de serie)",
    9996: "Puerto de gusano conocido (Sasser)",
    11211: "Memcached abierto a la red",
    12345: "Puerto de puerta trasera conocida (NetBus)",
    27017: "MongoDB abierto a la red",
    31337: "Puerto de puerta trasera conocida (Back Orifice)",
}

_ADVERTENCIA = {
    25: "Servidor de correo (SMTP): comprobar que no reenvía correo de cualquiera",
    80: "Web sin cifrar: las contraseñas del panel viajan a la vista",
    110: "Correo POP3 sin cifrar",
    135: "RPC de Windows: limitarlo a la red de confianza",
    139: "Carpetas compartidas (NetBIOS)",
    143: "Correo IMAP sin cifrar",
    445: "Carpetas compartidas (SMB): revisar qué se comparte y con quién",
    3389: "Escritorio remoto: limitarlo y usar NLA",
    5000: "Panel web o UPnP sin cifrar",
    5985: "Administración remota de Windows (WinRM) sin cifrar",
    5986: "Administración remota de Windows (WinRM)",
    7547: "Gestión remota del operador (TR-069)",
    8000: "Web sin cifrar en puerto alternativo",
    8080: "Web sin cifrar en puerto alternativo",
    8291: "Administración de MikroTik (Winbox)",
    8888: "Web sin cifrar en puerto alternativo",
    10000: "Panel de administración (Webmin)",
}


def evaluar(puerto: int, servicio: str = "", version: str = "") -> Tuple[str, str]:
    """(nivel, motivo) de un puerto abierto."""
    try:
        puerto = int(puerto)
    except (TypeError, ValueError):
        return DESCONOCIDO, "Puerto no válido"
    if puerto in _PELIGRO:
        return PELIGRO, _PELIGRO[puerto]
    if puerto in _ADVERTENCIA:
        return ADVERTENCIA, _ADVERTENCIA[puerto]
    serv = (servicio or "").strip()
    if not serv or serv.lower() == "desconocido":
        if clasificar.servicio(puerto):
            return NORMAL, ""
        if (version or "").strip():
            return DESCONOCIDO, "Servicio que no está en la lista de conocidos (responde, pero no se sabe qué es)"
        return DESCONOCIDO, "Puerto abierto sin servicio conocido: comprobar qué programa lo usa"
    return NORMAL, ""
