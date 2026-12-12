"""rclone de la app. Sigue las decisiones de MaSync 1.3.0 (core/rclone_manager.py y core/rclone_ops.py) y de MArchivos APK
(remote/Rclone.kt):

- rclone PROPIO (bin\\rclone.exe) y configuración PROPIA (DATA\\rclone.conf) con --config en todas las llamadas: nunca
  el rclone.conf del usuario ni el de otra app. Variables RCLONE_* del usuario fuera del proceso.
- El rclone.conf va CIFRADO por rclone (como la APK) con la clave de secretos.py, que llega por entorno.
- Todo lo que dice rclone va a LOGS\\rclone.log (sin claves: rclone nunca recibe tokens ni contraseñas por argumento
  salvo en el alta, y esas órdenes no se escriben en el registro).
- Las operaciones largas leen su salida de errores EN VIVO (JSON con estadísticas cada segundo): nunca se deja una
  tubería de rclone sin leer (bloqueaba el montaje de MaSync 1.2.0).
- Errores en llano; el texto técnico, al registro.
"""
import json
import logging
import logging.handlers
import os
import subprocess
import threading
import time

from . import rutas, secretos

SIN_VENTANA = subprocess.CREATE_NO_WINDOW
# Tiempos de red de MaSync: conectar 30 s, sin datos 2 min, 3 reintentos y 10 de bajo nivel
ARGS_RED = ["--contimeout", "30s", "--timeout", "2m", "--retries", "3", "--low-level-retries", "10"]
# Para listar y probar: avisar en segundos si el servidor no contesta
ARGS_RAPIDO = ["--contimeout", "15s", "--timeout", "30s", "--retries", "1", "--low-level-retries", "2"]
VAR_CLAVE = "MASYS_NUBES_CLAVE"

log = logging.getLogger("msys.nubes.rclone")
_log_listo = False
_log_cerrojo = threading.Lock()


class ErrorRclone(Exception):
    """Error para el usuario (texto en llano). El detalle técnico ya está en LOGS\\rclone.log."""

    def __init__(self, texto: str, tecnico: str = ""):
        super().__init__(texto)
        self.texto = texto
        self.tecnico = tecnico


class Cancelado(Exception):
    pass


def _preparar_log():
    global _log_listo
    with _log_cerrojo:
        if _log_listo:
            return
        try:
            h = logging.handlers.RotatingFileHandler(os.path.join(rutas.logs(), "rclone.log"), maxBytes=2 * 1024 * 1024,
                                                     backupCount=3, encoding="utf-8")
            h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)-7s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
            log.addHandler(h)
            log.setLevel(logging.INFO)
            log.propagate = False
        except OSError:
            pass
        _log_listo = True


def registrar(nivel: int, texto: str):
    _preparar_log()
    log.log(nivel, texto)


def reiniciar_registro():
    """Solo para las pruebas (otra carpeta LOGS)."""
    global _log_listo
    with _log_cerrojo:
        for h in list(log.handlers):
            log.removeHandler(h)
            h.close()
        _log_listo = False


def disponible() -> bool:
    return os.path.isfile(rutas.rclone_exe())


def orden(args: list) -> list:
    exe = rutas.rclone_exe()
    if not os.path.isfile(exe):
        raise ErrorRclone("Falta rclone (msys\\tools\\rclone\\rclone.exe). Reinstala MASys.")
    return [exe, "--config", rutas.rclone_conf(), "--ask-password=false"] + args


def entorno() -> dict:
    e = {k: v for k, v in os.environ.items() if not k.startswith("RCLONE_")}
    clave = secretos.clave_conexiones()
    e["RCLONE_CONFIG_PASS"] = clave
    e[VAR_CLAVE] = clave
    e["RCLONE_CACHE_DIR"] = os.path.join(rutas.datos(), "cache_rclone")
    return e


def describir(args: list) -> str:
    return "rclone " + " ".join(f'"{a}"' if " " in a else a for a in args)


def ejecutar(args: list, tiempo: float = 120, secreto: bool = False, cancelar=None) -> subprocess.CompletedProcess:
    """Orden corta de rclone. secreto=True: no se escribe la orden en el registro (alta con contraseñas)."""
    registrar(logging.INFO, "(alta de conexión)" if secreto else describir(args))
    try:
        p = subprocess.Popen(orden(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                             text=True, encoding="utf-8", errors="replace", env=entorno(), creationflags=SIN_VENTANA)
    except OSError as e:
        raise ErrorRclone("No se pudo arrancar rclone", str(e))
    salida, errores = [], []
    hilos = [threading.Thread(target=lambda: salida.append(p.stdout.read()), daemon=True),
             threading.Thread(target=lambda: errores.append(p.stderr.read()), daemon=True)]
    for h in hilos:
        h.start()
    fin = time.monotonic() + tiempo
    while p.poll() is None:
        if cancelar is not None and cancelar():
            _parar(p)
            raise Cancelado()
        if time.monotonic() > fin:
            _parar(p)
            registrar(logging.ERROR, f"Sin respuesta en {tiempo:.0f} s")
            raise ErrorRclone("El servidor no ha respondido a tiempo. Comprueba la conexión.")
        time.sleep(0.03)
    for h in hilos:
        h.join(5)
    r = subprocess.CompletedProcess(args, p.returncode, "".join(salida), "".join(errores))
    if r.returncode != 0:
        registrar(logging.ERROR, f"código {r.returncode}: {r.stderr.strip()[:4000]}")
    return r


def _parar(p: subprocess.Popen):
    try:
        p.terminate()
        p.wait(5)
    except Exception:
        try:
            p.kill()
        except Exception:
            pass


class Operacion:
    """Proceso rclone largo (copiar, mover, comparar…) con su salida de errores leída en vivo:
    estadísticas cada segundo (--use-json-log --stats 1s) y errores por archivo. Cancelable."""

    def __init__(self, args: list, al_avance=None, al_stats=None):
        self.args = args + ["--use-json-log", "-v", "--stats", "1s", "--stats-log-level", "NOTICE"]
        self.al_avance = al_avance            # al_avance(bytes, total, velocidad, en_curso)
        self.al_stats = al_stats              # al_stats(dict de rclone): comparar y borrar cuentan comprobados/borrados
        self.errores = {}                     # ruta -> mensaje
        self.error_general = ""
        self.avisos = []                      # mensajes «notice»/«warning» (p. ej. «no common hash» al comparar)
        self.borrados = set()                 # rutas que rclone dice haber borrado («Deleted»)
        self.resto = []
        self._p = None
        self._cancelado = False

    @property
    def cancelado(self) -> bool:
        return self._cancelado

    def cancelar(self):
        self._cancelado = True
        if self._p is not None and self._p.poll() is None:
            _parar(self._p)

    def _linea(self, linea: str):
        linea = linea.strip()
        if not linea:
            return
        if not linea.startswith("{"):
            self.resto.append(linea)
            return
        try:
            d = json.loads(linea)
        except ValueError:
            self.resto.append(linea)
            return
        stats = d.get("stats")
        if stats:
            if self.al_avance is not None:
                try:
                    en_curso = (stats.get("transferring") or [{}])[0].get("name", "")
                    self.al_avance(int(stats.get("bytes", 0)), int(stats.get("totalBytes", 0)),
                                   float(stats.get("speed", 0) or 0), en_curso)
                except Exception:
                    pass                     # el avance nunca rompe la operación
            if self.al_stats is not None:
                try:
                    self.al_stats(stats)
                except Exception:
                    pass
            return
        nivel, msg = d.get("level", ""), d.get("msg", "") or ""
        objeto = d.get("object", "") or ""
        if msg == "Deleted" and objeto:
            self.borrados.add(objeto)
        elif nivel in ("notice", "warning") and len(self.avisos) < 200:
            self.avisos.append(msg)
        if nivel in ("error", "critical", "fatal"):
            registrar(logging.ERROR, f"{objeto}: {msg}" if objeto else msg)
            if objeto:
                self.errores[objeto] = msg
            else:
                self.error_general = msg

    def ejecutar(self) -> int:
        registrar(logging.INFO, describir(self.args))
        try:
            self._p = subprocess.Popen(orden(self.args), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                       stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                                       env=entorno(), creationflags=SIN_VENTANA)
        except OSError as e:
            self.error_general = f"No se pudo arrancar rclone: {e}"
            return -1
        if self._cancelado:
            self.cancelar()
        with self._p.stderr:
            for linea in self._p.stderr:
                self._linea(linea)
        codigo = self._p.wait()
        if codigo != 0 and not self._cancelado:
            registrar(logging.ERROR, f"código {codigo}: {' | '.join(self.resto[-5:])}")
        return codigo


def arrancar(args: list) -> subprocess.Popen:
    """Proceso que sigue vivo (iniciar sesión en el navegador, unidad). La salida la lee quien lo llama, siempre."""
    registrar(logging.INFO, describir(args))
    return subprocess.Popen(orden(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            text=True, encoding="utf-8", errors="replace", env=entorno(), creationflags=SIN_VENTANA)


def parar(p: subprocess.Popen):
    _parar(p)


# ------------------------------------------------------------------------------ rclone.conf cifrado
def cifrado() -> bool:
    try:
        with open(rutas.rclone_conf(), encoding="utf-8", errors="replace") as f:
            return f.readline().startswith("# Encrypted")
    except OSError:
        return False


def cifrar():
    """rclone guarda la conexión nueva en claro: se cifra el archivo entero justo después de cada alta."""
    conf = rutas.rclone_conf()
    if not os.path.isfile(conf) or os.path.getsize(conf) == 0 or cifrado():
        return
    r = ejecutar(["config", "encryption", "set", "--password-command", f"cmd /c echo %{VAR_CLAVE}%"], 30)
    if r.returncode != 0 or not cifrado():
        raise ErrorRclone("No se pudieron proteger las conexiones", ultimo_error(r.stderr))


# ------------------------------------------------------------------------------ errores en llano
_CADUCADO = ("invalid_grant", "token expired", "token has expired", "couldn't fetch token", "aadsts",
             "unauthenticated", "invalidauthenticationtoken", "401 unauthorized", "expired_access_token",
             "invalid_access_token")
_RED = ("no such host", "dial tcp", "connection refused", "network is unreachable", "i/o timeout",
        "tls handshake timeout", "connectex", "wsarecv", "no route to host")


def ultimo_error(texto: str) -> str:
    ultimo = ""
    for linea in (texto or "").splitlines():
        linea = linea.strip()
        if linea.startswith("{"):
            try:
                d = json.loads(linea)
            except ValueError:
                continue
            if d.get("level") in ("error", "critical", "fatal"):
                ultimo = d.get("msg", "") or ultimo
        elif "ERROR" in linea or "CRITICAL" in linea or "Failed" in linea:
            ultimo = linea.split("ERROR : ")[-1].split("CRITICAL: ")[-1]
    return ultimo[:300]


def en_llano(conexion: str, texto: str, que: str = "hacerlo") -> str:
    b = (texto or "").lower()
    if any(p in b for p in _CADUCADO):
        return f"El acceso a «{conexion}» ha caducado: en Conexiones, edítala y pulsa «Volver a iniciar sesión»."
    if "didn't find section in config" in b:
        return f"La conexión «{conexion}» ya no existe."
    if "no such host" in b:
        return f"No se encuentra el servidor de «{conexion}» por su nombre. Prueba con su IP."
    if any(p in b for p in _RED):
        return f"No hay conexión con «{conexion}». Comprueba la red."
    if any(p in b for p in ("logon failure", "login incorrect", "530 ", "authentication failed", "unable to authenticate")):
        return f"Usuario o contraseña incorrectos en «{conexion}»."
    if "directory not found" in b or "object not found" in b or "itemnotfound" in b or "not found" in b:
        return f"No se pudo {que}: ya no existe en «{conexion}» (¿se ha movido o borrado?)."
    if any(p in b for p in ("quota", "insufficient storage", "507", "no space left")):
        return f"No se pudo {que}: no queda espacio en «{conexion}»."
    if "too many requests" in b or "429" in b or "throttl" in b or "rate limit" in b:
        return f"«{conexion}» está limitando las peticiones. Vuelve a intentarlo en unos minutos."
    if any(p in b for p in ("403", "forbidden", "permission denied", "access denied", "access is denied")):
        return f"No se pudo {que}: no hay permiso en «{conexion}»."
    if "x509" in b or "certificate" in b:
        return f"No se pudo comprobar el certificado del servidor de «{conexion}»."
    if "doesn't support" in b or "not supported" in b or "can't" in b and "link" in b:
        return f"No se pudo {que}: «{conexion}» no lo permite."
    detalle = ultimo_error(texto)
    return f"No se pudo {que} en «{conexion}»: {detalle}" if detalle else f"No se pudo {que} en «{conexion}»."
