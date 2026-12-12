# -*- coding: utf-8 -*-
"""6.2.0 · Grupos y BLOQUEADOS de Procesos y Servicios (operativa de MAProcess y MAServ, sin su vigilancia).

Guardado en multisys.db, tablas propias por clase («proc_…» y «serv_…»): grupos (nombre único, descripción, color),
sus miembros (por nombre de ejecutable o nombre interno del servicio) y los bloqueados (en servicios, con el tipo de
inicio que tenía para devolvérselo al quitar el bloqueo). El CSV de un grupo es el mismo de MAProcess y MAServ
(«tipo,nombre,descripcion,color»; una fila «grupo» y una por miembro), así se pueden pasar grupos de una app a otra."""

import csv
import os
import sqlite3
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from msys import config as msys_config

COLORES = ["#1565C0", "#15803d", "#b91c1c", "#92400e", "#6d28d9", "#0e7490", "#be185d", "#c2410c"]
CLASES = {"proceso": "proc", "servicio": "serv"}


@dataclass
class Grupo:
    id: int
    nombre: str
    descripcion: str = ""
    color: str = COLORES[0]
    miembros: List[str] = field(default_factory=list)


class GruposDB:
    def __init__(self, clase: str, ruta: Optional[str] = None):
        if clase not in CLASES:
            raise ValueError(f"Clase desconocida: {clase}")
        self.clase = clase
        self.p = CLASES[clase]
        self.ruta = ruta or os.path.join(msys_config.app_base_dir(), "multisys.db")
        with self._conn() as c:
            c.executescript(f"""
                CREATE TABLE IF NOT EXISTS {self.p}_grupos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    nombre TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    descripcion TEXT NOT NULL DEFAULT '',
                    color TEXT NOT NULL DEFAULT '{COLORES[0]}');
                CREATE TABLE IF NOT EXISTS {self.p}_grupo_miembros (
                    grupo_id INTEGER NOT NULL REFERENCES {self.p}_grupos(id) ON DELETE CASCADE,
                    nombre TEXT NOT NULL COLLATE NOCASE,
                    UNIQUE(grupo_id, nombre));
                CREATE TABLE IF NOT EXISTS {self.p}_bloqueados (
                    nombre TEXT PRIMARY KEY COLLATE NOCASE,
                    inicio_anterior TEXT NOT NULL DEFAULT '',
                    desde TEXT NOT NULL DEFAULT (datetime('now', 'localtime')));
            """)

    def _conn(self):
        c = sqlite3.connect(self.ruta, timeout=10)
        c.execute("PRAGMA foreign_keys = ON")
        return c

    # ── Grupos ────────────────────────────────────────────────────────────
    def grupos(self) -> List[Grupo]:
        with self._conn() as c:
            gs = [Grupo(*f) for f in c.execute(f"SELECT id, nombre, descripcion, color FROM {self.p}_grupos "
                                               "ORDER BY nombre COLLATE NOCASE")]
            for g in gs:
                g.miembros = [f[0] for f in c.execute(f"SELECT nombre FROM {self.p}_grupo_miembros WHERE grupo_id = ? "
                                                      "ORDER BY nombre COLLATE NOCASE", (g.id,))]
        return gs

    def grupo(self, gid: int) -> Optional[Grupo]:
        return next((g for g in self.grupos() if g.id == gid), None)

    def crear(self, nombre: str, descripcion: str = "", color: str = COLORES[0]) -> int:
        nombre = nombre.strip()
        if not nombre:
            raise ValueError("El nombre del grupo está vacío")
        with self._conn() as c:
            try:
                return c.execute(f"INSERT INTO {self.p}_grupos (nombre, descripcion, color) VALUES (?, ?, ?)",
                                 (nombre, descripcion.strip(), color)).lastrowid
            except sqlite3.IntegrityError:
                raise ValueError(f"Ya hay un grupo «{nombre}»") from None

    def cambiar(self, gid: int, nombre: str, descripcion: str, color: str) -> None:
        nombre = nombre.strip()
        if not nombre:
            raise ValueError("El nombre del grupo está vacío")
        with self._conn() as c:
            try:
                c.execute(f"UPDATE {self.p}_grupos SET nombre = ?, descripcion = ?, color = ? WHERE id = ?",
                          (nombre, descripcion.strip(), color, gid))
            except sqlite3.IntegrityError:
                raise ValueError(f"Ya hay un grupo «{nombre}»") from None

    def eliminar(self, gid: int) -> None:
        with self._conn() as c:
            c.execute(f"DELETE FROM {self.p}_grupos WHERE id = ?", (gid,))

    def anadir(self, gid: int, nombres: List[str]) -> int:
        n = 0
        with self._conn() as c:
            for nombre in nombres:
                nombre = (nombre or "").strip()
                if nombre:
                    n += c.execute(f"INSERT OR IGNORE INTO {self.p}_grupo_miembros (grupo_id, nombre) VALUES (?, ?)",
                                   (gid, nombre)).rowcount
        return n

    def quitar(self, gid: int, nombres: List[str]) -> None:
        with self._conn() as c:
            c.executemany(f"DELETE FROM {self.p}_grupo_miembros WHERE grupo_id = ? AND nombre = ?",
                          [(gid, n) for n in nombres])

    def renombrar_miembro(self, gid: int, viejo: str, nuevo: str) -> None:
        nuevo = nuevo.strip()
        if not nuevo:
            raise ValueError("El nombre está vacío")
        with self._conn() as c:
            try:
                c.execute(f"UPDATE {self.p}_grupo_miembros SET nombre = ? WHERE grupo_id = ? AND nombre = ?",
                          (nuevo, gid, viejo))
            except sqlite3.IntegrityError:
                raise ValueError(f"«{nuevo}» ya está en el grupo") from None

    # ── Bloqueados ────────────────────────────────────────────────────────
    def bloqueados(self) -> List[Tuple[str, str, str]]:
        """[(nombre, inicio_anterior, desde)]"""
        with self._conn() as c:
            return list(c.execute(f"SELECT nombre, inicio_anterior, desde FROM {self.p}_bloqueados "
                                  "ORDER BY nombre COLLATE NOCASE"))

    def nombres_bloqueados(self) -> List[str]:
        return [b[0] for b in self.bloqueados()]

    def bloquear(self, nombre: str, inicio_anterior: str = "") -> bool:
        with self._conn() as c:
            return c.execute(f"INSERT OR IGNORE INTO {self.p}_bloqueados (nombre, inicio_anterior) VALUES (?, ?)",
                             (nombre.strip(), inicio_anterior)).rowcount > 0

    def desbloquear(self, nombre: str) -> str:
        """Lo quita de BLOQUEADOS y devuelve el tipo de inicio que tenía (servicios)."""
        with self._conn() as c:
            f = c.execute(f"SELECT inicio_anterior FROM {self.p}_bloqueados WHERE nombre = ?", (nombre,)).fetchone()
            c.execute(f"DELETE FROM {self.p}_bloqueados WHERE nombre = ?", (nombre,))
        return f[0] if f else ""

    # ── CSV (formato de MAProcess / MAServ) ───────────────────────────────
    def exportar_csv(self, gid: int, ruta: str) -> int:
        g = self.grupo(gid)
        if g is None:
            raise ValueError("El grupo ya no existe")
        with open(ruta, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["tipo", "nombre", "descripcion", "color"])
            w.writerow(["grupo", g.nombre, g.descripcion, g.color])
            for m in g.miembros:
                w.writerow([self.clase, m, "", ""])
        return len(g.miembros)


def leer_csv(ruta: str, clase: str) -> Tuple[str, str, str, List[str]]:
    """(nombre, descripción, color, miembros). Acepta las filas del tipo de la clase («proceso» o «servicio»)."""
    with open(ruta, "r", encoding="utf-8-sig", newline="") as f:
        filas = list(csv.DictReader(f))
    g = next((r for r in filas if (r.get("tipo") or "").strip() == "grupo"), None)
    otra = "servicio" if clase == "proceso" else "proceso"
    if any((r.get("tipo") or "").strip() == otra for r in filas) and \
            not any((r.get("tipo") or "").strip() == clase for r in filas):
        raise ValueError(f"Es un grupo de {otra}s, no de {clase}s")
    if g is None:
        raise ValueError("No tiene ninguna fila de tipo «grupo»: no es un CSV de grupo de MASys, MAProcess o MAServ")
    nombre = (g.get("nombre") or "").strip()
    if not nombre:
        raise ValueError("El nombre del grupo está vacío")
    color = (g.get("color") or "").strip()
    if not (len(color) == 7 and color.startswith("#")):
        color = COLORES[0]
    miembros = [(r.get("nombre") or "").strip() for r in filas if (r.get("tipo") or "").strip() == clase]
    return nombre, (g.get("descripcion") or "").strip(), color, [m for m in miembros if m]
