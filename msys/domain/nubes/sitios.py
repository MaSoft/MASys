"""Sitios (una carpeta de una conexión o de este equipo) y lo que se hace con sus archivos.

- Nubes y remotos: rclone (lsjson para listar, mkdir, moveto para cambiar nombre SIN sobrescribir como MaSync,
  deletefile/purge para eliminar, link para el enlace, size para medir, copyto para la vista previa).
- Este equipo: el sistema directamente (listar es instantáneo) y eliminar a la Papelera de Windows con send2trash
  (como MASize). Copiar y mover entre sitios siempre por la cola de transferencias.
"""
import ctypes
import json
import os
import string
from dataclasses import dataclass
from datetime import datetime

from . import rclone_base as R


@dataclass(frozen=True)
class Sitio:
    conexion: str | None          # None = este equipo
    ruta: str = ""                # nube/remoto: «Carpeta/Sub» (sin «/» al principio); equipo: «C:\\Carpeta»

    @property
    def local(self) -> bool:
        return self.conexion is None

    def rclone(self) -> str:
        """Ruta para rclone: «Conexión:Carpeta» o la ruta de Windows con «/» (como MaSync)."""
        return self.ruta.replace("\\", "/") if self.local else f"{self.conexion}:{self.ruta}"

    def hijo(self, nombre: str) -> "Sitio":
        if self.local:
            return Sitio(None, os.path.join(self.ruta, nombre))
        return Sitio(self.conexion, f"{self.ruta}/{nombre}" if self.ruta else nombre)

    def padre(self) -> "Sitio | None":
        if self.local:
            r = self.ruta.rstrip("\\")
            if len(r) <= 2:                        # «C:» = raíz de la unidad
                return None
            arriba = os.path.dirname(r)
            return Sitio(None, arriba + "\\" if arriba.endswith(":") else arriba)
        if not self.ruta:
            return None
        return Sitio(self.conexion, self.ruta.rsplit("/", 1)[0] if "/" in self.ruta else "")

    def nombre(self) -> str:
        if self.local:
            r = self.ruta.rstrip("\\")
            return os.path.basename(r) if len(r) > 2 else r
        return self.ruta.rsplit("/", 1)[-1] if self.ruta else self.conexion

    def tramos(self) -> list:
        """[(texto, Sitio)] desde la raíz, para la ruta pulsable."""
        if self.local:
            partes = [p for p in self.ruta.rstrip("\\").split("\\") if p]
            out, acc = [], ""
            for i, p in enumerate(partes):
                acc = p + "\\" if i == 0 else os.path.join(acc, p)
                out.append((p, Sitio(None, acc)))
            return out
        out, acc = [(self.conexion, Sitio(self.conexion, ""))], ""
        for p in [x for x in self.ruta.split("/") if x]:
            acc = f"{acc}/{p}" if acc else p
            out.append((p, Sitio(self.conexion, acc)))
        return out

    def clave(self) -> str:
        return f"{self.conexion or ''}|{self.ruta}"

    @staticmethod
    def de_clave(k: str) -> "Sitio":
        c, _, r = (k or "").partition("|")
        return Sitio(c or None, r)

    def texto(self) -> str:
        if self.local:
            r = self.ruta.rstrip("\\")
            return nombre_unidad(self.ruta) if len(r) <= 2 else self.ruta
        return f"{self.conexion} › {self.ruta.replace('/', ' › ')}" if self.ruta else self.conexion

    def conexion_texto(self) -> str:
        return self.conexion or "este equipo"


@dataclass
class Elemento:
    nombre: str
    carpeta: bool
    tamano: int                   # -1 = carpeta sin medir
    fecha: float                  # 0 = sin fecha
    sitio: Sitio


def _fecha(texto: str) -> float:
    if not texto:
        return 0
    try:
        t = texto.replace("Z", "+00:00")
        if "." in t:                               # rclone da nanosegundos; Python entiende 6 decimales
            cabeza, resto = t.split(".", 1)
            cifras = "".join(c for c in resto if c.isdigit())
            t = f"{cabeza}.{cifras[:6]}{resto[len(cifras):]}"
        v = datetime.fromisoformat(t).timestamp()
        return v if v > 0 else 0
    except ValueError:
        return 0


def listar(sitio: Sitio, cancelar=None) -> list:
    if sitio.local:
        if not sitio.ruta:
            return [Elemento(u, True, -1, 0, Sitio(None, u)) for u in unidades()]
        out = []
        try:
            with os.scandir(sitio.ruta) as it:
                for e in it:
                    try:
                        st = e.stat(follow_symlinks=False)
                        es_dir = e.is_dir(follow_symlinks=False)
                    except OSError:
                        continue
                    out.append(Elemento(e.name, es_dir, -1 if es_dir else st.st_size, st.st_mtime, sitio.hijo(e.name)))
        except OSError as e:
            raise R.ErrorRclone(f"No se pudo abrir la carpeta: {e.strerror or e}")
        return out
    r = R.ejecutar(["lsjson", sitio.rclone(), "--no-mimetype"] + R.ARGS_RAPIDO, 180, cancelar=cancelar)
    if r.returncode != 0:
        raise R.ErrorRclone(R.en_llano(sitio.conexion, r.stderr, "abrir la carpeta"))
    try:
        datos = json.loads(r.stdout or "[]")
    except ValueError:
        raise R.ErrorRclone(f"Respuesta extraña de «{sitio.conexion}» al abrir la carpeta")
    return [Elemento(d.get("Name", ""), bool(d.get("IsDir")), int(d.get("Size", -1)), _fecha(d.get("ModTime", "")),
                     sitio.hijo(d.get("Name", ""))) for d in datos if d.get("Name")]


def crear_carpeta(sitio: Sitio, nombre: str) -> Sitio:
    nuevo = sitio.hijo(nombre)
    if sitio.local:
        try:
            os.mkdir(nuevo.ruta)
        except FileExistsError:
            raise R.ErrorRclone("Ya hay algo con ese nombre")
        except OSError as e:
            raise R.ErrorRclone(f"No se pudo crear la carpeta: {e.strerror or e}")
        return nuevo
    r = R.ejecutar(["mkdir", nuevo.rclone()] + R.ARGS_RED, 120)
    if r.returncode != 0:
        raise R.ErrorRclone(R.en_llano(sitio.conexion, r.stderr, "crear la carpeta"))
    return nuevo


def existe(sitio: Sitio) -> bool:
    if sitio.local:
        return os.path.exists(sitio.ruta)
    r = R.ejecutar(["lsjson", sitio.rclone(), "--stat", "--no-mimetype"] + R.ARGS_RAPIDO, 60)
    return r.returncode == 0


def cambiar_nombre(sitio: Sitio, nuevo: str) -> Sitio:
    """Dentro de la misma carpeta; nunca sobrescribe (como MaSync: se comprueba antes que el nombre está libre)."""
    destino = (sitio.padre() or sitio).hijo(nuevo)
    if existe(destino):
        raise R.ErrorRclone("Ya hay algo con ese nombre: no se sobrescribe")
    if sitio.local:
        try:
            os.rename(sitio.ruta, destino.ruta)
        except OSError as e:
            raise R.ErrorRclone(f"No se pudo cambiar el nombre: {e.strerror or e}")
        return destino
    r = R.ejecutar(["moveto", sitio.rclone(), destino.rclone()] + R.ARGS_RED, 600)
    if r.returncode != 0:
        raise R.ErrorRclone(R.en_llano(sitio.conexion, r.stderr, "cambiar el nombre"))
    return destino


def eliminar(sitio: Sitio, carpeta: bool):
    """Este equipo: a la Papelera de Windows. Nube o remoto: se elimina allí (las nubes con papelera propia la usan)."""
    if sitio.local:
        try:
            from send2trash import send2trash
            send2trash(sitio.ruta)
        except Exception as e:
            raise R.ErrorRclone(f"No se pudo enviar a la Papelera: {e}")
        return
    r = R.ejecutar(["purge" if carpeta else "deletefile", sitio.rclone()] + R.ARGS_RED, 3600)
    if r.returncode != 0:
        raise R.ErrorRclone(R.en_llano(sitio.conexion, r.stderr, "eliminar"))


def enlace(sitio: Sitio) -> str:
    r = R.ejecutar(["link", sitio.rclone()] + R.ARGS_RED, 120)
    url = (r.stdout or "").strip().splitlines()[-1] if r.returncode == 0 and r.stdout.strip() else ""
    if not url.startswith("http"):
        raise R.ErrorRclone(R.en_llano(sitio.conexion, r.stderr or "not supported", "crear el enlace"))
    return url


def medir(sitio: Sitio, cancelar=None) -> tuple:
    """(bytes, archivos) de una carpeta."""
    r = R.ejecutar(["size", sitio.rclone(), "--json"] + ([] if sitio.local else R.ARGS_RED), 3600, cancelar=cancelar)
    if r.returncode != 0:
        raise R.ErrorRclone(R.en_llano(sitio.conexion_texto(), r.stderr, "medir la carpeta"))
    try:
        d = json.loads(r.stdout or "{}")
    except ValueError:
        d = {}
    return int(d.get("bytes", 0)), int(d.get("count", 0))


def bajar(sitio: Sitio, carpeta_destino: str) -> str:
    """Copia un archivo de una nube o remoto a una carpeta de este equipo (vista previa). Devuelve la ruta."""
    os.makedirs(carpeta_destino, exist_ok=True)
    destino = os.path.join(carpeta_destino, sitio.nombre())
    r = R.ejecutar(["copyto", sitio.rclone(), destino.replace("\\", "/")] + R.ARGS_RED, 3600)
    if r.returncode != 0 or not os.path.isfile(destino):
        raise R.ErrorRclone(R.en_llano(sitio.conexion, r.stderr, "bajar el archivo"))
    return destino


def unidades() -> list:
    try:
        mascara = ctypes.windll.kernel32.GetLogicalDrives()
    except Exception:
        return ["C:\\"]
    return [f"{l}:\\" for i, l in enumerate(string.ascii_uppercase) if mascara >> i & 1]


def nombre_unidad(raiz: str) -> str:
    raiz = raiz.rstrip("\\") + "\\"
    buf = ctypes.create_unicode_buffer(261)
    try:
        if ctypes.windll.kernel32.GetVolumeInformationW(raiz, buf, 261, None, None, None, None, 0) and buf.value:
            return f"{buf.value} ({raiz[:2]})"
    except Exception:
        pass
    return raiz[:2]
