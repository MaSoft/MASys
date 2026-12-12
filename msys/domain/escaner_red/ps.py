"""Ejecutar PowerShell (5.1, el que trae Windows) sin ventana y leer su salida en JSON.

El guion va con -EncodedCommand (UTF-16 en base64): sin problemas de comillas ni de rutas con «$» o espacios.
La salida se fuerza a UTF-8 para que lleguen bien las tildes."""
import base64
import json
import logging
import os
import subprocess

log = logging.getLogger("msys.escaner_red")

_CABECERA = ("$ErrorActionPreference='Stop';$ProgressPreference='SilentlyContinue';"
             "[Console]::OutputEncoding=[Text.Encoding]::UTF8;")


class PsError(Exception):
    pass


def run(script: str, timeout: int = 60) -> str:
    """Ejecuta el guion y devuelve la salida. PsError con el mensaje de PowerShell si falla.

    El guion va dentro de un bloque (& { … }) con try/catch y un «exit» explícito: con -Command, PowerShell sale con
    código 1 si el último comando tuvo un error aunque se silenciara (-ErrorAction SilentlyContinue) o si el guion
    acaba en «return»; así solo es error lo que de verdad falla."""
    envuelto = (_CABECERA + "try { & {\n" + script + "\n} } catch { [Console]::Error.WriteLine($_.Exception.Message); "
                "exit 1 }; exit 0")
    cod = base64.b64encode(envuelto.encode("utf-16-le")).decode("ascii")
    # Si MASys se abre desde PowerShell 7, hereda su PSModulePath y el PowerShell 5.1 de Windows no carga sus
    # propios módulos (Get-AuthenticodeSignature, ScheduledTasks…). Sin la variable, 5.1 usa la suya de serie.
    entorno = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    try:
        r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-EncodedCommand", cod], capture_output=True, timeout=timeout, env=entorno,
                           creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise PsError(f"PowerShell no respondió en {timeout} s")
    except OSError as e:
        raise PsError(f"No se pudo abrir PowerShell: {e}")
    out = (r.stdout or b"").decode("utf-8", errors="replace").strip()
    err = (r.stderr or b"").decode("utf-8", errors="replace").strip()
    if r.returncode != 0:
        raise PsError(_limpiar(err) or out or f"PowerShell terminó con el código {r.returncode}")
    return out


def run_json(script: str, timeout: int = 60):
    """Ejecuta el guion (que debe acabar en ConvertTo-Json) y devuelve lista, diccionario o None."""
    out = run(script, timeout)
    if not out:
        return None
    try:
        return json.loads(out)
    except ValueError:
        log.warning("Salida de PowerShell que no es JSON: %s", out[:500])
        raise PsError("PowerShell devolvió algo que no se entiende")


def as_list(v) -> list:
    """ConvertTo-Json devuelve un objeto suelto cuando solo hay uno."""
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def quote(s: str) -> str:
    """Texto entre comillas simples para PowerShell (las comillas se doblan)."""
    return "'" + str(s).replace("'", "''") + "'"


def _limpiar(err: str) -> str:
    """Primera línea útil del error (sin el «En línea: 1 Carácter: …» de PowerShell)."""
    lineas = [x.strip() for x in err.splitlines() if x.strip()]
    utiles = [x for x in lineas if not x.startswith(("En línea", "At line", "+ ", "~", "CategoryInfo", "FullyQualifiedErrorId"))]
    return (utiles or lineas or [""])[0]
