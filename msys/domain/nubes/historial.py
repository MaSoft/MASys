"""Historial de transferencias terminadas (DATA\\historial.json, las 500 últimas) e informe HTML.

El informe sigue la norma de informes (MASize 1.0.4, error_html_informe_resultado_como_bloque_de_texto): cabecera con
fecha y hora, cifras en tarjetas, filtro Todas / Hechas / Con errores y TABLA de resultados (nunca bloques de texto)."""
import html
import json
import logging
import os
import threading
import time

from . import fmt, rutas

log = logging.getLogger("msys.nubes")
_cerrojo = threading.Lock()
GUARDAR = 500


def leer() -> list:
    try:
        with open(rutas.historial(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, list) else []
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        log.exception("Historial ilegible")
        return []


def _escribir(filas: list):
    tmp = rutas.historial() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(filas[-GUARDAR:], f, ensure_ascii=False)
    os.replace(tmp, rutas.historial())


def anadir(t):
    from .transferencias import TEXTO
    fin = t.fin or time.time()
    fila = {"fin": fin, "operacion": t.operacion, "titulo": t.titulo, "desde": t.desde, "hacia": t.hacia,
            "elementos": len(t.origenes), "bytes": t.copiado, "segundos": round(fin - (t.inicio or fin), 1),
            "estado": t.estado, "estado_texto": TEXTO.get(t.estado, t.estado), "errores": t.errores[:50],
            "avisos": t.avisos[:50]}
    with _cerrojo:
        try:
            filas = leer()
            filas.append(fila)
            _escribir(filas)
        except OSError:
            log.exception("No se pudo guardar el historial")


def vaciar():
    with _cerrojo:
        try:
            _escribir([])
        except OSError:
            log.exception("No se pudo vaciar el historial")


def informe(filas: list) -> str:
    ahora = time.time()
    hechas = sum(1 for f in filas if f.get("estado") == "hecha")
    malas = sum(1 for f in filas if f.get("estado") == "errores")
    total = sum(int(f.get("bytes", 0)) for f in filas)
    trs = []
    for f in sorted(filas, key=lambda f: -float(f.get("fin", 0))):
        e = f.get("estado", "")
        cls = "ok" if e == "hecha" else "mal" if e == "errores" else "med"
        notas = "".join(f"<li class='e'>{html.escape(x)}</li>" for x in f.get("errores") or [])
        notas += "".join(f"<li class='a'>{html.escape(x)}</li>" for x in f.get("avisos") or [])
        trs.append(
            f"<tr class='f {cls}'><td>{fmt.date(f.get('fin', 0))}</td><td>{fmt.hour(f.get('fin', 0))}</td>"
            f"<td><b>{html.escape(f.get('titulo', ''))}</b><div class='sub'>{html.escape(f.get('desde', ''))} &rarr; "
            f"{html.escape(f.get('hacia', ''))}</div>{f'<ul>{notas}</ul>' if notas else ''}</td>"
            f"<td class='n'>{fmt.size(int(f.get('bytes', 0)))}</td><td class='n'>{fmt.seconds(float(f.get('segundos', 0)))}</td>"
            f"<td><span class='st {cls}'>{html.escape(f.get('estado_texto', ''))}</span></td></tr>")
    return f"""<!DOCTYPE html><html lang="es"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Transferencias · MASys</title><style>
:root{{--p:#1a3a5c;--bg:#f7f9fc;--c:#fff;--t:#1a1a2e;--m:#555;--b:#dde3ea;--ok:#16a34a;--mal:#dc2626;--med:#ca8a04;--a:#2979FF}}
body{{margin:0;font-family:"Segoe UI",Arial,sans-serif;background:var(--bg);color:var(--t)}}
header{{background:linear-gradient(135deg,#122334,#20476C);color:#fff;padding:26px 34px}}
header h1{{margin:0;font-weight:300;font-size:30px}} header p{{margin:6px 0 0;opacity:.8}}
main{{padding:22px 34px;max-width:1200px}}
.cifras{{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:14px;margin-bottom:18px}}
.cifra{{background:var(--c);border:1px solid var(--b);border-top:4px solid var(--a);border-radius:12px;padding:14px 18px}}
.cifra b{{display:block;font-size:24px}} .cifra span{{color:var(--m);font-size:13px}}
.filtro{{margin:4px 0 12px}} .filtro label{{margin-right:16px;cursor:pointer}}
table{{width:100%;border-collapse:collapse;background:var(--c);border:1px solid var(--b)}}
th{{background:var(--p);color:#fff;text-align:left;padding:9px 10px}}
td{{padding:9px 10px;border-top:1px solid var(--b);vertical-align:top}} tr:nth-child(even) td{{background:#f8fafc}}
.n{{text-align:right;white-space:nowrap}} .sub{{color:var(--m);font-size:12px;margin-top:2px}}
ul{{margin:6px 0 0 18px;padding:0;font-size:12px}} li.e{{color:var(--mal)}} li.a{{color:var(--med)}}
.st{{padding:2px 9px;border-radius:10px;font-size:12px;color:#fff;white-space:nowrap}}
.st.ok{{background:var(--ok)}} .st.mal{{background:var(--mal)}} .st.med{{background:var(--med)}}
#vh:checked~table tr.f:not(.ok),#ve:checked~table tr.f:not(.mal){{display:none}}
footer{{text-align:center;color:var(--m);padding:18px;font-size:12px}}
</style></head><body>
<header><h1>Transferencias</h1><p>{fmt.date(ahora)} &middot; {fmt.hour(ahora)} &middot; MASys · Nubes y remotos</p></header>
<main><div class="cifras">
<div class="cifra"><b>{len(filas)}</b><span>Transferencias</span></div>
<div class="cifra"><b>{hechas}</b><span>Hechas</span></div>
<div class="cifra"><b>{malas}</b><span>Con errores</span></div>
<div class="cifra"><b>{fmt.size(total)}</b><span>Copiado en total</span></div></div>
<div class="filtro"><input type="radio" name="v" id="vt" checked><label for="vt">Todas</label>
<input type="radio" name="v" id="vh"><label for="vh">Hechas</label>
<input type="radio" name="v" id="ve"><label for="ve">Con errores</label>
<table><tr><th>Fecha</th><th>Hora</th><th>Qué</th><th class="n">Tamaño</th><th class="n">Tiempo</th><th>Estado</th></tr>
{''.join(trs) or '<tr><td colspan="6">Sin transferencias</td></tr>'}</table></div></main>
<footer>MASys &middot; Aplicación desarrollada por Masoft.es</footer></body></html>"""
