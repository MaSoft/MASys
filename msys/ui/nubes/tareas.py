# -*- coding: utf-8 -*-
# Copia propia de ui/tareas.py de MArchivos escritorio pasada a PyQt5 (MASys 6.1.0).
"""Ejecutar en segundo plano lo que tarda (listar una nube, iniciar sesión, medir…) sin congelar la ventana.
Patrón de MaSync 1.3.0 (ui/tareas.py): los hilos se guardan aquí hasta que terminan (destruir un QThread en marcha
aborta la app) y el resultado vuelve al hilo de la ventana por una señal. Si el widget que lo pidió ya no existe, no se
le llama (memoria error_pyqt_hilo_emite_a_widget_destruido…)."""
from PyQt5 import sip
from PyQt5.QtCore import QThread, pyqtSignal

from msys.domain.nubes.rclone_base import Cancelado, ErrorRclone

_VIVAS = set()


class TareaFondo(QThread):
    terminado = pyqtSignal(object)

    def __init__(self, funcion):
        super().__init__()
        self._funcion = funcion

    def run(self):
        try:
            resultado = self._funcion()
        except Exception as e:  # noqa: BLE001 - se entrega al que espera, nunca tumba la app
            resultado = e
        self.terminado.emit(resultado)


def lanzar(funcion, bien=None, mal=None, dueno=None) -> TareaFondo:
    """funcion() en un hilo. bien(resultado) o mal(texto) en el hilo de la ventana. Cancelado = ni una ni otra."""
    t = TareaFondo(funcion)

    def acabar(resultado):
        if dueno is not None and sip.isdeleted(dueno):
            return
        if isinstance(resultado, Cancelado):
            return
        if isinstance(resultado, ErrorRclone):
            if mal:
                mal(resultado.texto)
            return
        if isinstance(resultado, Exception):
            import logging
            logging.getLogger("msys.nubes").error("Error en segundo plano: %r", resultado)
            if mal:
                mal(f"Algo ha fallado: {resultado}")
            return
        if bien:
            bien(resultado)
    t.terminado.connect(acabar)
    t.finished.connect(lambda t=t: _VIVAS.discard(t))
    _VIVAS.add(t)
    t.start()
    return t


def esperar_todas(ms: int = 5000):
    for t in list(_VIVAS):
        t.wait(ms)
