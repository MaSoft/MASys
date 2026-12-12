"""Acciones sobre un equipo: abrir sus carpetas compartidas, su web, escritorio remoto, SSH, FTP, ping continuo, traza,
encender (Wake-on-LAN), apagar o reiniciar. Todo valida la IP y la MAC antes de usarlas (nunca se pasa texto libre a
una consola)."""
import ipaddress
import re
import subprocess
import webbrowser
from typing import Optional

from .motor import sondas

_USUARIO = re.compile(r"^[A-Za-z0-9._\\@-]{1,64}$")


def _ip(ip: str) -> str:
    try:
        return str(ipaddress.IPv4Address((ip or "").strip()))
    except ValueError:
        raise ValueError(f"«{ip}» no es una IP válida")


def _consola(*args: str):
    """Abre una consola nueva con ese programa (argumentos ya validados)."""
    subprocess.Popen(["cmd.exe", "/c", "start", "", *args], creationflags=subprocess.CREATE_NO_WINDOW)


def carpetas(ip: str):
    import os
    os.startfile(f"\\\\{_ip(ip)}")


def web(ip: str, puerto: int = 80, https: Optional[bool] = None):
    ip = _ip(ip)
    if https is None:
        https = puerto in (443, 4443, 5001, 8443, 9443, 8006, 10000)
    esquema = "https" if https else "http"
    defecto = 443 if https else 80
    webbrowser.open(f"{esquema}://{ip}" + ("" if int(puerto) == defecto else f":{int(puerto)}"))


def escritorio_remoto(ip: str, puerto: int = 3389):
    destino = _ip(ip) + ("" if int(puerto) == 3389 else f":{int(puerto)}")
    subprocess.Popen(["mstsc.exe", f"/v:{destino}"])


def ssh(ip: str, usuario: str = "", puerto: int = 22):
    ip = _ip(ip)
    if usuario and not _USUARIO.match(usuario):
        raise ValueError("El usuario de SSH tiene caracteres no válidos")
    destino = f"{usuario}@{ip}" if usuario else ip
    args = ["ssh", destino] + (["-p", str(int(puerto))] if int(puerto) != 22 else [])
    _consola(*args)


def ftp(ip: str):
    import os
    os.startfile(f"ftp://{_ip(ip)}/")


def ping_continuo(ip: str):
    _consola("ping", "-t", _ip(ip))


def traza(ip: str):
    _consola("tracert", "-d", _ip(ip))


def encender(mac: str, ip: str = "", prefijo: int = 24, origen: str = ""):
    """Wake-on-LAN a la difusión general y a la de su red (algunos routers solo dejan pasar la de la red)."""
    if not re.fullmatch(r"([0-9A-Fa-f]{2}[-:]){5}[0-9A-Fa-f]{2}", mac or ""):
        raise ValueError("Este equipo no tiene una MAC conocida")
    sondas.wake_on_lan(mac, "255.255.255.255", origen)
    if ip:
        try:
            red = ipaddress.ip_network(f"{_ip(ip)}/{int(prefijo)}", strict=False)
            sondas.wake_on_lan(mac, str(red.broadcast_address), origen)
        except ValueError:
            pass


def apagar(ip: str, reiniciar: bool = False, segundos: int = 30) -> str:
    """shutdown /m: necesita una cuenta con permisos de administrador en ese equipo (la de la sesión, en dominio o
    con la misma cuenta y contraseña en grupo de trabajo). Devuelve el mensaje de Windows si falla."""
    ip = _ip(ip)
    seg = max(0, min(600, int(segundos)))
    r = subprocess.run(["shutdown.exe", "/r" if reiniciar else "/s", "/m", f"\\\\{ip}", "/t", str(seg), "/c",
                        "MASys: apagado solicitado por el administrador de la red" if not reiniciar else
                        "MASys: reinicio solicitado por el administrador de la red"],
                       capture_output=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
    if r.returncode != 0:
        msg = (r.stderr or r.stdout or b"").decode("mbcs", "replace").strip()
        raise ValueError(msg or f"Windows devolvió el código {r.returncode}")
    return ""


def cancelar_apagado(ip: str):
    subprocess.run(["shutdown.exe", "/a", "/m", f"\\\\{_ip(ip)}"], capture_output=True, timeout=30,
                   creationflags=subprocess.CREATE_NO_WINDOW)
