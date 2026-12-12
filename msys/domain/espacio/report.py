"""Informe HTML de un análisis (mismo diseño que los informes de MAUbicaPC: cabecera con la marca, cifras en tarjetas
con icono, reparto en barra, ranking con barras y tablas) y exportaciones a Excel (CSV con «;» y BOM)."""
import csv
import html
import os
import time

from . import fmt, kinds
from .model import Scan
from msys.version import APP_NAME, APP_VERSION

_SVG = {
    "disk": "<rect x='3' y='6' width='18' height='12' rx='2'/><circle cx='17' cy='12' r='1.2'/><path d='M6 12h7'/>",
    "file": "<path d='M6 3h8l4 4v14H6z'/><path d='M14 3v4h4'/>",
    "folder": "<path d='M3 6h6l2 2h10v11H3z'/>",
    "free": "<circle cx='12' cy='12' r='9'/><path d='M8 12h8'/>",
    "clock": "<circle cx='12' cy='12' r='9'/><path d='M12 7v5l3 2'/>",
    "big": "<path d='M4 20h16M7 16V8M12 16V4M17 16v-6'/>",
}


def _icon(name: str, color: str, size: int = 20) -> str:
    return (f"<svg width='{size}' height='{size}' viewBox='0 0 24 24' fill='none' stroke='{color}' stroke-width='2' "
            f"stroke-linecap='round' stroke-linejoin='round'>{_SVG[name]}</svg>")


LOGO = ("<svg width='46' height='46' viewBox='0 0 108 108'><rect width='108' height='108' rx='24' fill='rgba(255,255,255,.12)'/>"
        "<rect x='26' y='60' width='14' height='22' rx='3' fill='#5E93D6'/><rect x='47' y='42' width='14' height='40' rx='3' fill='#9CC4EE'/>"
        "<rect x='68' y='26' width='14' height='56' rx='3' fill='#fff'/></svg>")

CSS = """
:root{--primary:#1a3a5c;--bg:#f7f9fc;--card:#fff;--text:#1a1a2e;--muted:#5b6472;--faint:#8a909a;--border:#dde3ea}
*{box-sizing:border-box} body{font-family:'Segoe UI',Arial,sans-serif;background:var(--bg);color:var(--text);margin:0;font-size:14px}
.hero{background:linear-gradient(135deg,#1a3a5c 0%,#0d2038 100%);color:#fff;padding:28px 0 64px}
.wrap{max-width:1080px;margin:0 auto;padding:0 28px}
.brand{display:flex;align-items:center;gap:14px}
.brand small{display:block;opacity:.75;font-size:12px;letter-spacing:.06em;text-transform:uppercase}
.hero h1{margin:2px 0 0;font-weight:300;font-size:30px;letter-spacing:-.5px;word-break:break-all}
.hero p{margin:10px 0 0;opacity:.8}
main.wrap{margin-top:-44px}
.card{background:var(--card);border:1px solid var(--border);border-radius:14px;box-shadow:0 2px 10px rgba(26,58,92,.07);padding:18px 20px;margin-bottom:18px}
.card h2{margin:0 0 14px;font-size:16px;color:var(--primary);font-weight:600;display:flex;align-items:center;gap:10px}
.card h2 .count{background:#d3e4fa;color:#0b1f33;border-radius:10px;padding:1px 9px;font-size:12px}
.kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}
.kpi{display:flex;align-items:center;gap:12px;border:1px solid var(--border);border-radius:12px;padding:12px 14px;background:#fff}
.bubble{width:40px;height:40px;border-radius:50%;display:flex;align-items:center;justify-content:center;flex:none}
.kpi b{display:block;font-size:20px;font-weight:600;line-height:1.15} .kpi span{color:var(--muted);font-size:12px}
.split{margin-top:16px} .split .bar{display:flex;height:12px;border-radius:6px;overflow:hidden;background:#e5e9f0}
.split .legend{display:flex;flex-wrap:wrap;gap:6px 18px;font-size:13px;margin-top:8px}
.split .legend i{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:6px;vertical-align:-1px}
table{width:100%;border-collapse:collapse}
th{text-align:left;color:var(--muted);font-weight:600;font-size:12px;text-transform:uppercase;letter-spacing:.04em;padding:8px 10px;border-bottom:2px solid var(--border)}
td{padding:8px 10px;border-bottom:1px solid var(--border);vertical-align:top} tr:last-child td{border-bottom:none}
td.num{text-align:right;white-space:nowrap} th.num{text-align:right}
td.path{word-break:break-all;color:var(--muted);font-size:12.5px}
.dot{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:8px;vertical-align:-1px}
.rank{display:grid;grid-template-columns:1fr 100px 70px;gap:4px 14px;align-items:center}
.rank .name b{display:block;word-break:break-all} .rank .name span{color:var(--muted);font-size:12px}
.rank .track{grid-column:1/2;height:8px;border-radius:4px;background:#e5e9f0;overflow:hidden;margin:-2px 0 10px}
.rank .track div{height:100%;border-radius:4px;background:#2a78d6}
.rank .v{text-align:right;font-weight:600} .rank .p{text-align:right;color:var(--muted)}
.empty{color:var(--muted);font-style:italic}
footer{text-align:center;color:var(--faint);font-size:12px;padding:8px 0 26px}
@media (max-width:760px){.kpis{grid-template-columns:repeat(2,1fr)} .hero h1{font-size:24px}}
@media print{body{background:#fff;font-size:12px} .hero{padding:18px 0 22px} main.wrap{margin-top:14px}
 .card{box-shadow:none;break-inside:avoid} *{-webkit-print-color-adjust:exact;print-color-adjust:exact}}
"""


def _e(s) -> str:
    return html.escape(str(s))


def _kpis(items) -> str:
    cells = "".join(f"<div class='kpi'><div class='bubble' style='background:{c}22'>{_icon(i, c)}</div><div><b>{_e(v)}</b>"
                    f"<span>{_e(k)}</span></div></div>" for i, c, v, k in items)
    return f"<div class='kpis'>{cells}</div>"


def html_report(scan: Scan, top_n: int = 25, big_n: int = 50) -> str:
    r = scan.root
    now = time.time()
    body = []
    kp = [("folder", "#1A3A5C", fmt.size(r.size), "Tamaño"), ("disk", "#2A78D6", fmt.size(r.alloc), "Ocupado en el disco"),
          ("file", "#1BAF7A", fmt.num(r.files), "Archivos"), ("folder", "#EB6834", fmt.num(r.dirs), "Carpetas")]
    card = f"<div class='card'><h2>Resumen</h2>{_kpis(kp)}"
    if scan.disk_total:
        used = scan.disk_total - scan.disk_free
        up = used / scan.disk_total * 100
        card += (f"<div class='split'><div class='bar'><div style='width:{up:.2f}%;background:{'#DC2626' if up > 90 else '#2A78D6'}'></div></div>"
                 f"<div class='legend'><span><i style='background:#2A78D6'></i>Usado <b>{fmt.size(used)}</b> · {fmt.pct(used, scan.disk_total)}</span>"
                 f"<span><i style='background:#e5e9f0'></i>Libre <b>{fmt.size(scan.disk_free)}</b></span>"
                 f"<span>Total <b>{fmt.size(scan.disk_total)}</b></span></div></div>")
    card += "</div>"
    body.append(card)
    # Tipos
    tot = sum(r.kind) or 1
    seg = "".join(f"<div style='width:{r.kind[i] / tot * 100:.3f}%;background:{kinds.KINDS[i][3]}'></div>" for i in range(kinds.N))
    leg = "".join(f"<span><i style='background:{kinds.KINDS[i][3]}'></i>{_e(kinds.KINDS[i][1])} <b>{fmt.size(r.kind[i])}</b></span>"
                  for i in sorted(range(kinds.N), key=lambda i: -r.kind[i]) if r.kind[i])
    body.append(f"<div class='card'><h2>Por tipo de archivo</h2><div class='split'><div class='bar'>{seg}</div>"
                f"<div class='legend'>{leg}</div></div></div>")
    # Carpetas que más ocupan (las más grandes de cualquier nivel sin contar las que las contienen enteras)
    top = sorted(r.children, key=lambda c: -c.size)[:top_n]
    rows = ""
    mx = top[0].size if top else 1
    for c in top:
        rows += (f"<div class='name'><b>{_e(c.name)}</b><span>{fmt.num(c.files)} archivos · {fmt.num(c.dirs)} carpetas</span></div>"
                 f"<div class='v'>{fmt.size(c.size)}</div><div class='p'>{fmt.pct(c.size, r.size)}</div>"
                 f"<div class='track'><div style='width:{c.size / max(1, mx) * 100:.2f}%'></div></div><div></div><div></div>")
    body.append(f"<div class='card'><h2>Carpetas que más ocupan <span class='count'>{len(top)}</span></h2>"
                f"{'<div class=rank>' + rows + '</div>' if rows else '<p class=empty>Sin carpetas</p>'}</div>")
    # Archivos grandes
    big = scan.big[:big_n]
    trs = "".join(f"<tr><td>{_e(b.name)}</td><td class='path'>{_e(b.dir.path())}</td><td class='num'>{fmt.size(b.size)}</td>"
                  f"<td class='num'>{fmt.date(b.mtime)}</td></tr>" for b in big)
    body.append(f"<div class='card'><h2>Archivos más grandes <span class='count'>{len(big)}</span></h2>"
                + (f"<table><tr><th>Archivo</th><th>Carpeta</th><th class='num'>Tamaño</th><th class='num'>Modificado</th></tr>{trs}</table>"
                   if big else "<p class='empty'>Ninguno</p>") + "</div>")
    # Extensiones
    exts = sorted(scan.ext.items(), key=lambda kv: -kv[1][1])[:20]
    trs = "".join(f"<tr><td><span class='dot' style='background:{kinds.KINDS[kinds.EXT_KIND.get(x, kinds.OTHER)][3]}'></span>"
                  f"{_e(('.' + x) if x else 'Sin extensión')}</td><td class='num'>{fmt.num(n)}</td><td class='num'>{fmt.size(b)}</td>"
                  f"<td class='num'>{fmt.pct(b, r.size)}</td></tr>" for x, (n, b) in exts)
    body.append(f"<div class='card'><h2>Extensiones que más ocupan</h2><table><tr><th>Extensión</th><th class='num'>Archivos</th>"
                f"<th class='num'>Tamaño</th><th class='num'>%</th></tr>{trs}</table></div>")
    method = "tabla de archivos de la unidad" if scan.method == "mft" else "carpeta a carpeta"
    sub = (f"Analizado el {fmt.date(scan.finished or now)} a las {fmt.hour(scan.finished or now)} · {method} · "
           f"{fmt.seconds(scan.seconds)}" + (f" · {scan.denied} carpetas sin permiso" if scan.denied else ""))
    title = r.path()
    return (f"<!doctype html><html lang='es'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>Informe de espacio · {_e(title)}</title><style>{CSS}</style></head><body>"
            f"<div class='hero'><div class='wrap'><div class='brand'>{LOGO}<div><small>{APP_NAME} · Informe de espacio</small>"
            f"<h1>{_e(title)}</h1></div></div><p>{_e(sub)}</p></div></div>"
            f"<main class='wrap'>{''.join(body)}</main><footer>{APP_NAME} {APP_VERSION} · Masoft.es · generado el {fmt.date(now)} a las "
            f"{fmt.hour(now)}</footer></body></html>")


def write_html(scan: Scan, path: str):
    with open(path, "w", encoding="utf-8") as f:
        f.write(html_report(scan))


# ------------------------------------------------------------------------------ registro de una limpieza (1.0.4)
BAD_WORDS = ("no se pudo", "error", "en uso", "sin permiso", "se conserva")

# estado -> (texto, color, grupo del filtro)
STATUS = {"ok": ("Hecho", "#16A34A", "ok"),
          "warn": ("Con avisos", "#CA8A04", "warn"),
          "stopped": ("Parado a medias", "#CA8A04", "warn"),
          "empty": ("Nada que quitar", "#8A909A", "no"),
          "error": ("Error", "#DC2626", "no"),
          "not_run": ("No aplicado (parado antes)", "#DC2626", "no")}


def clean_status(freed: int, done: int, skipped: int, steps: list[str], stopped: bool) -> str:
    if stopped:
        return "stopped"
    if skipped or any(w in ln.lower() for ln in steps for w in BAD_WORDS):
        return "warn"
    if not done and not freed:
        return "empty"
    return "ok"


def _clean_numbers(meta: dict) -> dict:
    res = meta.get("results") or []
    disk = meta.get("disk") or {}
    freed = meta.get("freed_bytes")
    if freed is None:
        freed = sum(r.get("freed", 0) for r in res)
    gained = None
    if disk.get("free_after") and disk.get("free_before"):
        gained = disk["free_after"] - disk["free_before"]
    groups = {"ok": 0, "warn": 0, "no": 0}
    for r in res:
        groups[STATUS.get(r.get("status"), STATUS["ok"])[2]] += 1
    return {"res": res, "disk": disk, "freed": freed, "gained": gained, "groups": groups,
            "removed": sum(r.get("done", 0) for r in res), "left": sum(r.get("skipped", 0) for r in res)}


def _title(meta: dict) -> str:
    return f"Limpieza del {meta.get('date', '')} a las {meta.get('hour', '')}"


def _subtitle(meta: dict) -> str:
    parts = [meta.get("computer", ""), meta.get("mode", ""),
             f"duró {fmt.seconds(meta['seconds'])}" if meta.get("seconds") else "",
             "parada antes de terminar" if meta.get("stopped") else ""]
    return " · ".join(p for p in parts if p)


def clean_log_text(lines: list[str], meta: dict) -> str:
    """Registro de una limpieza en texto, sencillo: cabecera, resultado de cada cosa y los pasos con su hora."""
    n = _clean_numbers(meta)
    trash = meta.get("to_trash")
    out = [f"{APP_NAME} {APP_VERSION} - {_title(meta)}", _subtitle(meta), "",
           f"{'Enviado a la Papelera' if trash else 'Liberado'}: {fmt.size(n['freed'])}"]
    d = n["disk"]
    if n["gained"] is not None:
        out.append(f"Libre en {d.get('drive', '')} {fmt.size(d['free_before'])} antes -> {fmt.size(d['free_after'])} "
                   f"después ({fmt.size(n['gained'], signed=True)})")
    if n["res"]:
        out.append(f"Hechos: {n['groups']['ok']} · Con avisos: {n['groups']['warn']} · No aplicados: {n['groups']['no']}")
        out += ["", "QUÉ SE HIZO"]
        w = max(len(r["name"]) for r in n["res"])
        wl = max(len(STATUS.get(r["status"], STATUS["ok"])[0]) for r in n["res"]) + 5
        for r in n["res"]:
            label = STATUS.get(r["status"], STATUS["ok"])[0]
            line = f"  [{label}]".ljust(wl) + r["name"].ljust(w + 2)
            if r["status"] not in ("not_run", "error"):
                line += f"{fmt.size(r['freed']):>10}  {fmt.num(r['done'])} quitados"
                if r["skipped"]:
                    line += f", {fmt.num(r['skipped'])} se dejan (en uso o sin permiso)"
            elif r.get("error"):
                line += f"  {r['error']}"
            out.append(line.rstrip())
    else:
        out.append(f"Limpiado: {', '.join(meta.get('items', []))}")
    out += ["", "PASOS"] + [f"  {ln}" for ln in lines]
    return "\r\n".join(out) + "\r\n"


CLEAN_CSS = """
.kpis.five{grid-template-columns:repeat(auto-fit,minmax(180px,1fr))}
.kpi.main-kpi b{color:#16A34A;font-size:24px}
.diskbar{display:flex;height:14px;border-radius:7px;overflow:hidden;background:#e5e9f0;margin-top:16px}
.fr{position:absolute;opacity:0;pointer-events:none}
.chips{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 12px}
.chips label{cursor:pointer;border:1px solid var(--border);border-radius:16px;padding:4px 12px;font-size:13px;color:var(--muted);background:#fff}
.chips label span{font-weight:600;margin-left:6px}
#f-all:checked~.card label[for=f-all],#f-ok:checked~.card label[for=f-ok],#f-warn:checked~.card label[for=f-warn],
#f-no:checked~.card label[for=f-no]{background:#1a3a5c;border-color:#1a3a5c;color:#fff}
#f-ok:checked~.card tr.row:not(.g-ok),#f-warn:checked~.card tr.row:not(.g-warn),#f-no:checked~.card tr.row:not(.g-no){display:none}
.badge{display:inline-block;border-radius:10px;padding:2px 9px;font-size:12px;font-weight:600;white-space:nowrap}
td .what b{display:block} td .what span{color:var(--muted);font-size:12px}
details{margin-top:6px} summary{cursor:pointer;color:#2A78D6;font-size:12.5px}
details ul{margin:6px 0 0;padding-left:18px;color:var(--muted);font-size:12.5px} details li{margin:2px 0}
details li.bad{color:#DC2626}
.log td{font-size:12.5px;padding:4px 10px} .log td.num{color:var(--muted)}
.res-wrap{overflow-x:auto}
@media (max-width:760px){.wrap{padding:0 14px} .card{padding:14px} .kpis.five{grid-template-columns:1fr 1fr}
 .res .opt{display:none} .res td,.res th{padding:8px 6px} .badge{white-space:normal}
 .rank{grid-template-columns:1fr 76px 46px} .rank .name b{word-break:normal;overflow-wrap:anywhere}}
@media print{.chips{display:none}}
"""


def _is_bad(text: str) -> bool:
    low = text.lower()
    return any(w in low for w in BAD_WORDS)


def _steps_html(steps: list[str]) -> str:
    if not steps:
        return ""
    lis = "".join(f"<li class='bad'>{_e(x)}</li>" if _is_bad(x) else f"<li>{_e(x)}</li>" for x in steps)
    plural = "s" if len(steps) != 1 else ""
    return f"<details><summary>Ver {len(steps)} paso{plural}</summary><ul>{lis}</ul></details>"


def clean_log_html(lines: list[str], meta: dict) -> str:
    """El registro como página: cifras arriba, el disco antes y después, dónde se liberó, la tabla de resultados con
    filtro (todos, hechos, con avisos, no aplicados; sin programas: solo HTML y CSS) y el registro completo plegado."""
    now = time.time()
    n = _clean_numbers(meta)
    trash = meta.get("to_trash")
    res, disk, g = n["res"], n["disk"], n["groups"]
    body = []
    # Cifras
    kp = [("free", "#16A34A", fmt.size(n["freed"]), "Enviado a la Papelera" if trash else "Liberado")]
    if n["gained"] is not None:
        kp.append(("disk", "#2A78D6", fmt.size(disk["free_after"]),
                   f"Libre en {disk.get('drive', '')} (antes {fmt.size(disk['free_before'])})"))
    kp += [("file", "#1A3A5C", f"{g['ok']} de {len(res)}" if res else str(len(meta.get("items", []))), "Hechos sin avisos"),
           ("big", "#EB6834", fmt.num(n["removed"]), "Archivos y carpetas quitados"),
           ("clock", "#DC2626" if g["no"] else "#8A909A", str(g["no"] + g["warn"]), "Con avisos o sin aplicar")]
    cells = ""
    for i, (ic, c, v, k) in enumerate(kp):
        cls = "kpi main-kpi" if i == 0 else "kpi"
        cells += (f"<div class='{cls}'><div class='bubble' style='background:{c}22'>{_icon(ic, c)}</div>"
                  f"<div><b>{_e(v)}</b><span>{_e(k)}</span></div></div>")
    card = f"<div class='card'><h2>Resumen</h2><div class='kpis five'>{cells}</div>"
    if disk.get("total") and n["gained"] is not None:
        tot = disk["total"]
        used_after = tot - disk["free_after"]
        gain = max(0, n["gained"])
        card += (f"<div class='diskbar'><div style='width:{used_after / tot * 100:.2f}%;background:#2A78D6'></div>"
                 f"<div style='width:{gain / tot * 100:.2f}%;background:#16A34A'></div></div>"
                 f"<div class='split'><div class='legend'><span><i style='background:#2A78D6'></i>Ocupado <b>{fmt.size(used_after)}</b></span>"
                 f"<span><i style='background:#16A34A'></i>Recuperado <b>{fmt.size(gain)}</b></span>"
                 f"<span><i style='background:#e5e9f0'></i>Libre <b>{fmt.size(disk['free_after'])}</b> de {fmt.size(tot)}</span>"
                 f"</div></div>")
    if trash:
        card += ("<p class='empty' style='margin:12px 0 0'>Se envió a la Papelera: el espacio se recupera al vaciarla "
                 "(Limpieza › Papelera, con «Borrar definitivamente»).</p>")
    card += "</div>"
    body.append(card)
    # Dónde se liberó
    top = sorted((r for r in res if r.get("freed", 0) > 0), key=lambda r: -r["freed"])
    if top:
        mx = top[0]["freed"]
        rows = ""
        for r in top:
            rows += (f"<div class='name'><b>{_e(r['name'])}</b><span>{fmt.num(r['done'])} quitados</span></div>"
                     f"<div class='v'>{fmt.size(r['freed'])}</div><div class='p'>{fmt.pct(r['freed'], n['freed'])}</div>"
                     f"<div class='track'><div style='width:{r['freed'] / max(1, mx) * 100:.2f}%;background:#16A34A'></div></div>"
                     f"<div></div><div></div>")
        body.append(f"<div class='card'><h2>Dónde se liberó <span class='count'>{len(top)}</span></h2>"
                    f"<div class='rank'>{rows}</div></div>")
    # Resultados con filtro
    if res:
        chips = ""
        for k, t, c in (("all", "Todos", len(res)), ("ok", "Hechos", g["ok"]), ("warn", "Con avisos", g["warn"]),
                        ("no", "No aplicados", g["no"])):
            chips += f"<label for='f-{k}'>{t}<span>{c}</span></label>"
        trs = ""
        for r in res:
            label, color, grp = STATUS.get(r["status"], STATUS["ok"])
            dash = r["status"] in ("not_run", "error")
            left = f"<span style='color:#CA8A04'>{fmt.num(r['skipped'])}</span>" if r["skipped"] else "—"
            note = (f"<div style='color:#DC2626;font-size:12.5px;margin-top:4px'>{_e(r['error'])}</div>"
                    if r.get("error") else "")
            measured = "—" if r["measured"] < 0 else fmt.size(r["measured"])
            trs += (f"<tr class='row g-{grp}'><td><span class='badge' style='background:{color}1F;color:{color}'>{label}</span></td>"
                    f"<td><div class='what'><b>{_e(r['name'])}</b><span>{_e(r['detail'])}</span></div>{note}"
                    f"{_steps_html(r['steps'])}</td>"
                    f"<td class='num opt'>{measured}</td>"
                    f"<td class='num'><b>{'—' if dash else fmt.size(r['freed'])}</b></td>"
                    f"<td class='num opt'>{'—' if dash else fmt.num(r['done'])}</td><td class='num'>{left}</td>"
                    f"<td class='num opt'>{'—' if dash else fmt.seconds(r['seconds'])}</td></tr>")
        body.append(f"<div class='card'><h2>Resultados <span class='count'>{len(res)}</span></h2><div class='chips'>{chips}</div>"
                    f"<div class='res-wrap'><table class='res'><tr><th>Estado</th><th>Qué</th><th class='num opt'>Medido</th>"
                    f"<th class='num'>Liberado</th><th class='num opt'>Quitados</th><th class='num'>Se dejan</th>"
                    f"<th class='num opt'>Tiempo</th></tr>{trs}</table></div>"
                    f"<p class='empty' style='margin:10px 0 0'>«Se dejan»: archivos en uso o sin permiso; se quitan otro día "
                    f"o tras reiniciar.</p></div>")
    else:
        items = meta.get("items", [])
        body.append(f"<div class='card'><h2>Qué se limpió <span class='count'>{len(items)}</span></h2>"
                    + "".join(f"<p style='margin:4px 0'>{_e(x)}</p>" for x in items) + "</div>")
    # Registro completo, plegado
    rows = ""
    for ln in lines:
        hour, _sp, text = ln.partition("  ")
        if not text:
            hour, text = "", ln
        style = " style='color:#DC2626'" if _is_bad(text) else ""
        rows += f"<tr><td class='num'>{_e(hour)}</td><td{style}>{_e(text)}</td></tr>"
    body.append(f"<div class='card'><details><summary style='font-size:15px;color:#1a3a5c;font-weight:600'>Registro completo "
                f"({len(lines)} pasos)</summary><table class='log'>{rows}</table></details></div>")
    radios = ""
    for k in ("all", "ok", "warn", "no"):
        checked = " checked" if k == "all" else ""
        radios += f"<input type='radio' name='f' id='f-{k}' class='fr'{checked}>"
    title = _e(_title(meta))
    return (f"<!doctype html><html lang='es'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{title}</title><style>{CSS}{CLEAN_CSS}</style></head><body>"
            f"<div class='hero'><div class='wrap'><div class='brand'>{LOGO}<div><small>{APP_NAME} · Registro de limpieza</small>"
            f"<h1>{title}</h1></div></div><p>{_e(_subtitle(meta))}</p></div></div>"
            f"<main class='wrap'>{radios}{''.join(body)}</main><footer>{APP_NAME} {APP_VERSION} · Masoft.es · generado el "
            f"{fmt.date(now)} a las {fmt.hour(now)}</footer></body></html>")


def write_csv(path: str, header: list[str], rows):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(header)
        for r in rows:
            w.writerow(r)


def folders_rows(scan: Scan, max_depth: int = 6):
    """Carpetas hasta max_depth niveles: ruta, nivel, tamaño (bytes), en disco, archivos, carpetas, fecha, hora."""
    stack = [(scan.root, 0)]
    while stack:
        n, d = stack.pop()
        yield [n.path(), d, n.size, n.alloc, n.files, n.dirs, fmt.date(n.mtime), fmt.hour(n.mtime)]
        if d < max_depth:
            for c in sorted(n.children, key=lambda c: c.size):
                stack.append((c, d + 1))


FOLDERS_HEADER = ["Carpeta", "Nivel", "Tamaño (bytes)", "En disco (bytes)", "Archivos", "Carpetas", "Modificado", "Hora"]


def default_name(scan: Scan, what: str, ext: str) -> str:
    base = os.path.basename(scan.root.path().rstrip("\\")) or scan.root.path()[:1]
    safe = "".join(ch for ch in base if ch.isalnum() or ch in " -_") or "unidad"
    return f"MASys_espacio_{what}_{safe}_{time.strftime('%d-%m-%Y')}.{ext}"
