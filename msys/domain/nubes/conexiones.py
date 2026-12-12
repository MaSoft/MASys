"""Conexiones de esta app (independientes de las del móvil: decisión del usuario, 15/11/2026).

Mismos tipos y misma forma de darlas de alta que MArchivos APK (remote/Conns.kt):
- Nubes con inicio de sesión (OneDrive, Google Drive, Dropbox, Box, pCloud, Yandex Disk): «rclone authorize» y la página
  de la nube en el navegador PIDIENDO ELEGIR CUENTA; OneDrive necesita además su unidad (se pregunta a Microsoft).
- Con usuario y contraseña (SMB, FTP, SFTP, WebDAV, MEGA) o claves (S3): «config create --obscure».
Como MaSync: nada de «config show»; la lista sale de «listremotes --long» y los datos para editar de «config redacted»
(sin contraseñas ni permisos). Solo «Cambiar nombre» necesita el contenido entero («config dump»), que se lee en
memoria y no se escribe en ningún sitio."""
import configparser
import json
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from . import rclone_base as R

NUBE, REMOTO = "nube", "remoto"


@dataclass
class Campo:
    clave: str
    etiqueta: str
    secreto: bool = False
    opcional: bool = False
    serie: str = ""
    ejemplo: str = ""
    opciones: list = field(default_factory=list)      # [(valor, texto)]
    numero: bool = False


@dataclass
class Tipo:
    clave: str
    nombre: str
    clase: str
    sesion: bool                      # True = inicio de sesión en el navegador
    campos: list = field(default_factory=list)
    icono: str = "cloud"
    color: str = "#2563EB"


@dataclass
class Conexion:
    nombre: str
    tipo: str

    @property
    def info(self) -> "Tipo | None":
        return tipo(self.tipo)

    @property
    def clase(self) -> str:
        t = self.info
        return t.clase if t else NUBE

    @property
    def tipo_nombre(self) -> str:
        t = self.info
        return t.nombre if t else self.tipo


_USUARIO = Campo("user", "Usuario")
_CLAVE = Campo("pass", "Contraseña", secreto=True)

TIPOS = [
    Tipo("onedrive", "OneDrive", NUBE, True, icono="cloud", color="#0F6CBD"),
    Tipo("drive", "Google Drive", NUBE, True, icono="cloud", color="#16A34A"),
    Tipo("dropbox", "Dropbox", NUBE, True, icono="cloud", color="#0EA5E9"),
    Tipo("box", "Box", NUBE, True, icono="cloud", color="#2563EB"),
    Tipo("pcloud", "pCloud", NUBE, True, icono="cloud", color="#0D9488"),
    Tipo("yandex", "Yandex Disk", NUBE, True, icono="cloud", color="#DC2626"),
    Tipo("mega", "MEGA", NUBE, False, [_USUARIO, _CLAVE], icono="cloud", color="#B91C1C"),
    Tipo("s3", "S3 y compatibles", NUBE, False, [
        Campo("provider", "Tipo", serie="Other", opciones=[("AWS", "Amazon S3"), ("Cloudflare", "Cloudflare R2"),
                                                          ("Wasabi", "Wasabi"), ("Minio", "MinIO"), ("Other", "Otro")]),
        Campo("access_key_id", "Clave"), Campo("secret_access_key", "Secreto", secreto=True),
        Campo("region", "Región", opcional=True), Campo("endpoint", "Servidor", opcional=True)],
        icono="cloud", color="#CA8A04"),
    Tipo("smb", "Carpeta de red (SMB)", REMOTO, False, [
        Campo("host", "Servidor", ejemplo="nas o 192.168.1.10"), _USUARIO, _CLAVE,
        Campo("domain", "Dominio", opcional=True, serie="WORKGROUP"),
        Campo("port", "Puerto", opcional=True, serie="445", numero=True)], icono="server", color="#0D9488"),
    Tipo("ftp", "FTP", REMOTO, False, [
        Campo("host", "Servidor", ejemplo="ftp.dominio.es"), _USUARIO, _CLAVE,
        Campo("port", "Puerto", opcional=True, serie="21", numero=True),
        Campo("explicit_tls", "Cifrado", serie="true", opciones=[("true", "Con TLS"), ("false", "Sin cifrar")])],
        icono="server", color="#0D9488"),
    Tipo("sftp", "SFTP (SSH)", REMOTO, False, [
        Campo("host", "Servidor", ejemplo="nas o 192.168.1.10"), _USUARIO, _CLAVE,
        Campo("port", "Puerto", opcional=True, serie="22", numero=True)], icono="server", color="#0D9488"),
    Tipo("webdav", "WebDAV", REMOTO, False, [
        Campo("url", "Dirección", ejemplo="https://servidor/dav"),
        Campo("vendor", "Tipo", serie="other", opciones=[("nextcloud", "Nextcloud"), ("owncloud", "ownCloud"),
                                                         ("sharepoint", "SharePoint"), ("other", "Otro")]),
        _USUARIO, _CLAVE], icono="globe", color="#0D9488"),
]


def tipo(clave: str) -> Tipo | None:
    return next((t for t in TIPOS if t.clave == clave), None)


def tipos(clase: str) -> list:
    return [t for t in TIPOS if t.clase == clase]


NOMBRE_VALIDO = re.compile(r"^[\w.+@ -]{1,60}$")
CLAVE_VALIDA = re.compile(r"^[a-z0-9_]{1,40}$")
URL_LOCAL = re.compile(r"http://127\.0\.0\.1:53682/auth\?state=[^\s\"']+")
CON_SERVIDOR = {"smb", "ftp", "sftp"}

_cerrojo = threading.RLock()
_cache = None                         # (fecha y tamaño del rclone.conf, lista)


def listar(clase: str | None = None) -> list:
    """Conexiones con su tipo («listremotes --long», sin secretos). Sin rclone.conf todavía = ninguna."""
    import os
    from . import rutas
    global _cache
    conf = rutas.rclone_conf()
    if not os.path.isfile(conf) or os.path.getsize(conf) == 0:
        return []
    st = os.stat(conf)
    marca = (st.st_mtime_ns, st.st_size)
    with _cerrojo:
        if _cache and _cache[0] == marca:
            todas = _cache[1]
        else:
            r = R.ejecutar(["listremotes", "--long"], 30)
            if r.returncode != 0:
                raise R.ErrorRclone("No se pudieron leer las conexiones", R.ultimo_error(r.stderr))
            todas = []
            for linea in r.stdout.splitlines():
                if ":" in linea:
                    nombre, _, t = linea.partition(":")
                    todas.append(Conexion(nombre.strip(), t.strip()))
            todas.sort(key=lambda c: c.nombre.lower())
            _cache = (marca, todas)
    return [c for c in todas if clase is None or c.clase == clase]


def buscar(nombre: str) -> Conexion | None:
    return next((c for c in listar() if c.nombre == nombre), None)


def _olvidar_cache():
    global _cache
    _cache = None


def datos_para_editar(nombre: str) -> tuple:
    """(valores, ocultos): lo guardado SIN contraseñas ni permisos. «config redacted» tacha con XXX los datos sensibles
    (también el usuario): esos van en «ocultos» para que el editor diga «Sin cambios» en vez de dejarlos vacíos."""
    r = R.ejecutar(["config", "redacted", nombre], 30)
    if r.returncode != 0:
        raise R.ErrorRclone(R.en_llano(nombre, r.stderr, "leer la conexión"))
    cp = configparser.ConfigParser(interpolation=None)
    try:
        cp.read_string(r.stdout)
    except configparser.Error:
        return {}, set()
    if not cp.has_section(nombre):
        return {}, set()
    pares = cp.items(nombre)
    return {k: v for k, v in pares if "XXX" not in v}, {k for k, v in pares if "XXX" in v}


def nombre_libre(nombre: str, actual: str | None = None) -> str | None:
    """None si vale; si no, el motivo."""
    if not nombre.strip():
        return "Pon un nombre"
    if not NOMBRE_VALIDO.match(nombre) or nombre.startswith("-") or nombre != nombre.strip():
        return "Usa letras, números, espacios y - _ . + @"
    if nombre != actual and any(c.nombre.lower() == nombre.lower() for c in listar()):
        return "Ya hay una conexión con ese nombre"
    return None


def probar(nombre: str) -> str | None:
    """None si responde; si no, el motivo en llano. Lista la raíz sin bajar nada."""
    r = R.ejecutar(["lsjson", f"{nombre}:", "--max-depth", "1", "--no-mimetype", "--no-modtime"] + R.ARGS_RAPIDO, 90)
    return None if r.returncode == 0 else R.en_llano(nombre, r.stderr, "entrar")


def espacio(nombre: str) -> dict:
    """{'total','used','free','trashed'} si el servicio lo da; vacío si no."""
    try:
        r = R.ejecutar(["about", f"{nombre}:", "--json"] + R.ARGS_RAPIDO, 60)
    except R.ErrorRclone:
        return {}
    if r.returncode != 0:
        return {}
    try:
        d = json.loads(r.stdout or "{}")
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


# ------------------------------------------------------------------------------ alta
def iniciar_sesion(tipo_clave: str, al_tener_direccion, cancelar) -> str:
    """Inicio de sesión en el navegador (hasta 5 minutos). al_tener_direccion(url) la abre. Devuelve el permiso (JSON)."""
    p = R.arrancar(["authorize", tipo_clave, "--auth-no-open-browser"])
    salida = []
    enviada = [False]

    def leer():
        for linea in p.stdout:
            salida.append(linea)
            if not enviada[0]:
                m = URL_LOCAL.search(linea)
                if m:
                    enviada[0] = True
                    al_tener_direccion(con_eleccion_de_cuenta(m.group(0)))
    h = threading.Thread(target=leer, daemon=True)
    h.start()
    fin = time.monotonic() + 300
    try:
        while p.poll() is None:
            if cancelar():
                R.parar(p)
                raise R.Cancelado()
            if time.monotonic() > fin:
                R.parar(p)
                raise R.ErrorRclone("No se terminó de iniciar sesión en 5 minutos")
            time.sleep(0.2)
    finally:
        h.join(3)
    texto = "".join(salida)
    permiso = texto.split("--->", 1)[-1].split("<---End paste", 1)[0].strip() if "--->" in texto else ""
    if p.returncode != 0 or not permiso.startswith("{"):
        R.registrar(40, f"authorize: {R.ultimo_error(texto)}")
        raise R.ErrorRclone("No se pudo iniciar sesión", R.ultimo_error(texto))
    return permiso


def con_eleccion_de_cuenta(local: str) -> str:
    """La dirección de rclone solo redirige a la página de la nube, que entra con la cuenta que tenga abierta el navegador:
    se lee la redirección y se abre pidiendo elegir cuenta (como la APK). Si algo falla, la de siempre."""
    class SinSeguir(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    try:
        urllib.request.build_opener(SinSeguir).open(local, timeout=5)
    except urllib.error.HTTPError as e:
        destino = e.headers.get("Location", "")
        if destino.startswith("https://"):
            return elegir_cuenta(destino)
    except Exception:
        pass
    return local


def elegir_cuenta(url: str) -> str:
    from urllib.parse import urlparse
    host = (urlparse(url).hostname or "").lower()

    def poner(extra: str) -> str:
        base, _, q = url.partition("?")
        partes = [x for x in q.split("&") if x and x.split("=")[0] not in ("prompt", "force_reauthentication")]
        return base + "?" + "&".join(partes + [extra])
    if host == "accounts.google.com":
        return poner("prompt=select_account%20consent")
    if host in ("login.microsoftonline.com", "login.live.com"):
        return poner("prompt=select_account")
    if host.endswith("dropbox.com"):
        return poner("force_reauthentication=true")
    return url


def unidad_onedrive(acceso: str) -> tuple:
    req = urllib.request.Request("https://graph.microsoft.com/v1.0/me/drive", headers={"Authorization": f"Bearer {acceso}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            d = json.loads(r.read().decode("utf-8"))
    except Exception as e:
        raise R.ErrorRclone("OneDrive no dio la unidad de la cuenta", str(e))
    if not d.get("id"):
        raise R.ErrorRclone("OneDrive no dio la unidad de la cuenta")
    return d["id"], d.get("driveType") or "personal"


def crear_con_sesion(nombre: str, tipo_clave: str, permiso: str):
    valores = {"token": permiso, "config_refresh_token": "false"}
    if tipo_clave == "onedrive":
        try:
            acceso = json.loads(permiso)["access_token"]
        except (ValueError, KeyError):
            raise R.ErrorRclone("La respuesta de OneDrive no trae el permiso")
        valores["drive_id"], valores["drive_type"] = unidad_onedrive(acceso)
    elif tipo_clave == "drive":
        valores["scope"] = "drive"
    _crear(nombre, tipo_clave, valores, ofuscar=False)


def crear_con_datos(nombre: str, tipo_clave: str, valores: dict):
    v = {k: x.strip() for k, x in valores.items() if x and x.strip()}
    _crear(nombre, tipo_clave, limpiar_servidor(tipo_clave, v), ofuscar=True)


def _comprobar(valores: dict):
    if any("\n" in x or "\r" in x for x in valores.values()) or any(not CLAVE_VALIDA.match(k) for k in valores):
        raise R.ErrorRclone("Datos de la conexión no válidos")


def _crear(nombre: str, tipo_clave: str, valores: dict, ofuscar: bool):
    _comprobar(valores)
    args = ["config", "create", nombre, tipo_clave] + [f"{k}={v}" for k, v in valores.items()] + ["--non-interactive"]
    if ofuscar:
        args.append("--obscure")
    with _cerrojo:
        _olvidar_cache()
        r = R.ejecutar(args, 60, secreto=True)
        if r.returncode != 0:
            raise R.ErrorRclone(R.en_llano(nombre, r.stderr, "guardar la conexión"))
        R.cifrar()


def cambiar_datos(nombre: str, tipo_clave: str, valores: dict):
    """Un campo vacío = se queda lo que había (contraseña, usuario tachado por «redacted»…): nunca se borra un dato
    que no se ve."""
    v = {k: x.strip() for k, x in valores.items() if x and x.strip()}
    v = limpiar_servidor(tipo_clave, v)
    if not v:
        return
    _comprobar(v)
    with _cerrojo:
        _olvidar_cache()
        r = R.ejecutar(["config", "update", nombre] + [f"{k}={x}" for k, x in v.items()] +
                       ["--non-interactive", "--obscure"], 60, secreto=True)
        if r.returncode != 0:
            raise R.ErrorRclone(R.en_llano(nombre, r.stderr, "guardar la conexión"))
        R.cifrar()


def renovar_sesion(nombre: str, permiso: str):
    """Volver a iniciar sesión (acceso caducado): cambia solo el permiso, sin borrar la conexión."""
    with _cerrojo:
        _olvidar_cache()
        r = R.ejecutar(["config", "update", nombre, f"token={permiso}", "config_refresh_token=false",
                        "--non-interactive"], 60, secreto=True)
        if r.returncode != 0:
            raise R.ErrorRclone(R.en_llano(nombre, r.stderr, "guardar la conexión"))
        R.cifrar()


def cambiar_nombre(viejo: str, nuevo: str):
    """rclone no tiene «config rename» fuera de su menú: se crea con los mismos datos (ya ofuscados) y se borra la vieja."""
    with _cerrojo:
        r = R.ejecutar(["config", "dump"], 30, secreto=True)
        if r.returncode != 0:
            raise R.ErrorRclone("No se pudo leer la conexión")
        try:
            datos = (json.loads(r.stdout or "{}") or {}).get(viejo)
        except ValueError:
            datos = None
        if not datos or not datos.get("type"):
            raise R.ErrorRclone("Esa conexión ya no existe")
        t = datos.pop("type")
        _crear(nuevo, t, {k: str(v) for k, v in datos.items()}, ofuscar=False)
        if buscar(nuevo) is None:
            raise R.ErrorRclone("No se pudo cambiar el nombre")
        quitar(viejo)


def quitar(nombre: str):
    """Quita la conexión de MASys. Los archivos de la nube o del servidor no se tocan."""
    with _cerrojo:
        _olvidar_cache()
        r = R.ejecutar(["config", "delete", nombre], 30)
        if r.returncode != 0:
            raise R.ErrorRclone(R.en_llano(nombre, r.stderr, "quitar la conexión"))


def limpiar_servidor(tipo_clave: str, valores: dict) -> dict:
    r"""«\\NAS», «smb://nas/» o «nas/carpeta» en Servidor = «nas» (rclone solo quiere el nombre o la IP)."""
    if tipo_clave in CON_SERVIDOR and valores.get("host"):
        h = valores["host"].strip().replace("\\", "/")
        h = re.sub(r"^[a-z]+://", "", h, flags=re.I).strip("/")
        valores = dict(valores, host=h.split("/")[0])
    return valores
