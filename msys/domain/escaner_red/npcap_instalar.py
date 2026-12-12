"""Instalar Npcap desde la app, dentro de su licencia: se descarga el instalador OFICIAL de npcap.com, se comprueba su
firma digital (válida y de Nmap Software LLC; si no, no se ejecuta) y se abre para que el usuario acepte la licencia e
instale (pide administrador). Npcap no se reparte con MASys ni se instala en silencio (eso exige la edición OEM)."""
import os
import re
import shutil
import tempfile
import urllib.request

from . import ps
from .motor import npcap

WEB = "https://npcap.com/"
FIRMANTE = "O=Nmap Software LLC"
_AGENTE = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) MASys"}


def url_instalador() -> str:
    """Enlace al instalador de la última versión, leído de la página oficial."""
    try:
        with urllib.request.urlopen(urllib.request.Request(WEB, headers=_AGENTE), timeout=20) as r:
            html = r.read(2 * 1024 * 1024).decode("utf-8", "replace")
    except Exception as e:
        raise ValueError(f"No se pudo abrir npcap.com: {e}")
    enlaces = re.findall(r'(?:https://npcap\.com/)?dist/npcap-(\d+(?:\.\d+)+)\.exe', html)
    if not enlaces:
        raise ValueError("No se encontró el instalador en npcap.com (puede que hayan cambiado la página)")
    version = max(enlaces, key=lambda v: tuple(int(x) for x in v.split(".")))
    return f"https://npcap.com/dist/npcap-{version}.exe"


def descargar(url: str, carpeta: str, avance=lambda n, t: None, parar=lambda: False) -> str:
    if not url.startswith("https://npcap.com/dist/npcap-") or not url.endswith(".exe"):
        raise ValueError("Enlace de descarga no válido")
    destino = os.path.join(carpeta, url.rsplit("/", 1)[1])
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=_AGENTE), timeout=60) as r, \
                open(destino, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            hecho = 0
            while True:
                if parar():
                    raise ValueError("Descarga cancelada")
                trozo = r.read(64 * 1024)
                if not trozo:
                    break
                f.write(trozo)
                hecho += len(trozo)
                if hecho > 50 * 1024 * 1024:
                    raise ValueError("El archivo descargado es demasiado grande para ser el instalador de Npcap")
                if total:
                    avance(int(hecho * 70 / total), f"Descargando {hecho // 1024:,} de {total // 1024:,} KB".replace(",", "."))
    except ValueError:
        raise
    except Exception as e:
        raise ValueError(f"No se pudo descargar el instalador: {e}")
    return destino


def verificar_firma(ruta: str) -> str:
    """Firma Authenticode válida y de Nmap Software LLC. Devuelve el firmante; ValueError si no."""
    d = ps.run_json(f"$s = Get-AuthenticodeSignature -LiteralPath {ps.quote(ruta)}; "
                    "[pscustomobject]@{E=[string]$s.Status; F=[string]$s.SignerCertificate.Subject} | ConvertTo-Json -Compress",
                    timeout=60)
    estado, firmante = (d or {}).get("E", ""), (d or {}).get("F", "")
    if estado != "Valid":
        raise ValueError(f"El instalador no tiene una firma digital válida ({estado or 'sin firma'}). "
                         "Por seguridad no se ha abierto.")
    if FIRMANTE not in firmante:
        quien = next((p.split("=", 1)[1] for p in firmante.split(", ") if p.startswith("O=")), firmante or "desconocido")
        raise ValueError(f"El instalador está firmado por «{quien}», no por Nmap Software LLC (los autores de Npcap). "
                         "Por seguridad no se ha abierto.")
    return firmante


def abrir_instalador(ruta: str) -> int:
    """Abre el instalador con permisos de administrador y espera a que se cierre. Devuelve su código de salida."""
    try:
        r = ps.run(f"$p = Start-Process -FilePath {ps.quote(ruta)} -Verb RunAs -Wait -PassThru; Write-Output $p.ExitCode",
                   timeout=1800)
    except ps.PsError as e:
        if "cancel" in str(e).lower() or "1223" in str(e):
            raise ValueError("Se canceló el permiso de administrador")
        raise ValueError(str(e))
    lineas = r.strip().splitlines()
    try:
        return int(lineas[-1]) if lineas else -1
    except ValueError:
        return -1


def instalar(avance=lambda n, t: None, parar=lambda: False) -> str:
    """Todo el proceso. Devuelve el estado final de Npcap («Instalado» o el motivo)."""
    if npcap.disponible():
        return "Instalado"
    carpeta = tempfile.mkdtemp(prefix="masys_npcap_")
    try:
        avance(0, "Buscando la última versión en npcap.com")
        url = url_instalador()
        ruta = descargar(url, carpeta, avance, parar)
        avance(75, "Comprobando la firma digital")
        verificar_firma(ruta)
        avance(85, "Esperando a que termines la instalación de Npcap")
        abrir_instalador(ruta)
        npcap.recargar()
        avance(100, "Comprobando Npcap")
        return npcap.estado()
    finally:
        shutil.rmtree(carpeta, ignore_errors=True)
