"""Formatos en español: tamaños (como el Explorador de Windows, en unidades de 1024), números, fecha y hora aparte."""
import time

UNITS = ["bytes", "KB", "MB", "GB", "TB", "PB"]


def size(n: int | float, signed: bool = False) -> str:
    if n is None or n < 0 and not signed:
        return "—"
    neg = n < 0
    v = float(abs(n))
    i = 0
    while v >= 1024 and i < len(UNITS) - 1:
        v /= 1024
        i += 1
    if i == 0:
        txt = f"{int(v)} bytes" if int(v) != 1 else "1 byte"
    else:
        txt = (f"{v:.2f}" if v < 10 else f"{v:.1f}" if v < 100 else f"{v:.0f}").replace(".", ",") + " " + UNITS[i]
    if signed:
        return ("−" if neg else "+") + txt if n else "0 bytes"
    return txt


def num(n: int) -> str:
    return f"{int(n):,}".replace(",", ".")


def pct(part: float, whole: float) -> str:
    if not whole:
        return "0 %"
    v = 100.0 * part / whole
    return (f"{v:.1f}" if v < 10 else f"{v:.0f}").replace(".", ",") + " %"


def date(ts: float) -> str:
    if not ts:
        return ""
    try:
        return time.strftime("%d/%m/%Y", time.localtime(ts))
    except (OSError, ValueError, OverflowError):
        return ""


def hour(ts: float) -> str:
    if not ts:
        return ""
    try:
        return time.strftime("%H:%M", time.localtime(ts))
    except (OSError, ValueError, OverflowError):
        return ""


def seconds(s: float) -> str:
    s = int(round(s))
    if s < 60:
        return f"{s} s"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m} min {s:02d} s"
    h, m = divmod(m, 60)
    return f"{h} h {m:02d} min"


MB = 1 << 20
GB = 1 << 30
