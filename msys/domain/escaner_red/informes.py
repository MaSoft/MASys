"""Informes HTML autónomos (sin internet; un poco de JavaScript propio para buscar, filtrar y ordenar) y exportación CSV
de cualquier tabla de la app.

Diseño común a TODOS los informes (1.1.0): cabecera con la marca y los metadatos (nunca como cifras), cifras con icono,
gráficas calculadas de los propios datos (anillo por categorías y ranking de barras), índice de secciones y, en cada
tabla, buscador, filtros por columna, contador «N de M» y orden al pulsar la cabecera; las columnas de estado llevan
insignia de color. El CSV va con «;» y UTF-8 con BOM (Excel lo abre bien)."""
import csv
import html
import os
from datetime import datetime
from typing import List, Optional, Sequence, Tuple

from msys.version import APP_NAME, APP_VERSION

Seccion = Tuple[str, Sequence[str], Sequence[Sequence[object]]]


def guardar_csv(ruta: str, cabeceras: Sequence[str], filas: Sequence[Sequence[object]]) -> str:
    tmp = ruta + ".tmp"
    with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";", quoting=csv.QUOTE_MINIMAL)
        w.writerow(list(cabeceras))
        for fila in filas:
            w.writerow(["" if v is None else str(v).strip() for v in fila])
    os.replace(tmp, ruta)
    return ruta


# ── Informe HTML ───────────────────────────────────────────────────────────

_NIVEL = {"crítico": "crit", "critico": "crit", "aviso": "warn", "información": "info", "informacion": "info",
          "de fuera": "crit", "externa": "crit", "desactivada": "warn", "eliminada": "crit", "inactiva": "warn", "bloqueada": "warn",
          "denegar": "crit", "permitir": "ok", "cortada": "warn", "hereda": "ok", "deshabilitada": "warn", "habilitada": "ok", "propio": "info", "heredado": "mute",
          "sí": "ok", "no": "mute", "activa": "ok", "activo": "ok", "conectada": "ok", "desconectada": "warn",
          "error": "crit", "en curso": "info", "control total": "crit", "modificar": "warn",
          "lectura y ejecución": "info", "lectura": "info", "escritura": "warn"}
_CLASE_INSIGNIA = {"crit", "warn", "info"}
_COL_INSIGNIA = ("nivel", "estado", "origen", "herencia", "permiso", "tipo", "acción", "accion", "resultado")
_COL_RANKING = ("cuenta", "usuario", "recurso", "equipo", "cliente", "ip", "propietario", "grupo")
_COLORES = ["#2A78D6", "#EB6834", "#1BAF7A", "#EDA100", "#E87BA4", "#4A3AA7", "#008300", "#E34948", "#0EA5B7", "#8A909A"]
_COLOR_FIJO = {"Crítico": "#DC2626", "Aviso": "#CA8A04", "Información": "#2563EB", "Permitir": "#16A34A",
               "Denegar": "#DC2626", "Hereda": "#16A34A", "Cortada": "#CA8A04", "Habilitada": "#16A34A", "Deshabilitada": "#CA8A04", "Propio": "#2563EB",
               "Heredado": "#8A909A", "Sí": "#16A34A", "No": "#8A909A"}

_SVG = {
    "rows": "<path d='M4 6h16M4 12h16M4 18h16'/>",
    "alert": "<path d='M12 3 2 21h20z'/><path d='M12 10v5M12 18v.5'/>",
    "user": "<circle cx='12' cy='8' r='4'/><path d='M4 21c1-4 4-6 8-6s7 2 8 6'/>",
    "folder": "<path d='M3 6h6l2 2h10v11H3z'/>",
    "share": "<rect x='3' y='5' width='18' height='12' rx='2'/><path d='M8 21h8M12 17v4'/>",
    "shield": "<path d='M12 3 4 6v6c0 5 3.5 8 8 9 4.5-1 8-4 8-9V6z'/>",
    "clock": "<circle cx='12' cy='12' r='9'/><path d='M12 7v5l3 2'/>",
    "chart": "<path d='M4 20h16M7 16V9M12 16V5M17 16v-4'/>",
    "file": "<path d='M6 3h8l4 4v14H6z'/><path d='M14 3v4h4'/>",
    "lock": "<rect x='5' y='11' width='14' height='10' rx='2'/><path d='M8 11V7a4 4 0 0 1 8 0v4'/>",
}
LOGO = ("<svg width='46' height='46' viewBox='0 0 108 108'><rect width='108' height='108' rx='24' fill='rgba(255,255,255,.12)'/>"
        "<path d='M54 20 28 30v20c0 18 11 30 26 36 15-6 26-18 26-36V30z' fill='#9CC4EE'/>"
        "<path d='M44 54l7 7 14-15' fill='none' stroke='#0d2038' stroke-width='7' stroke-linecap='round' "
        "stroke-linejoin='round'/></svg>")

_CSS = """
:root{--primary:#1a3a5c;--primary2:#2c5f8a;--bg:#f7f9fc;--card:#fff;--text:#1a1a2e;--muted:#5b6472;--faint:#8a909a;
--border:#dde3ea;--crit:#dc2626;--warn:#ca8a04;--info:#2563eb;--ok:#16a34a}
*{box-sizing:border-box}body{margin:0;font-family:'Segoe UI',Arial,sans-serif;background:var(--bg);color:var(--text);font-size:14px}
.hero{background:linear-gradient(135deg,#1a3a5c 0%,#0d2038 100%);color:#fff;padding:26px 0 62px}
.wrap{max-width:1360px;margin:0 auto;padding:0 28px}
.brand{display:flex;align-items:center;gap:14px}
.brand small{display:block;opacity:.75;font-size:12px;letter-spacing:.06em;text-transform:uppercase}
.hero h1{margin:2px 0 0;font-weight:300;font-size:30px;letter-spacing:-.4px;word-break:break-word}
.hero p{margin:10px 0 0;opacity:.82}
main.wrap{margin-top:-44px}
.card{background:var(--card);border:1px solid var(--border);border-radius:14px;box-shadow:0 2px 10px rgba(26,58,92,.07);padding:18px 20px;margin-bottom:18px}
.card h2{margin:0 0 14px;font-size:16px;color:var(--primary);font-weight:600;display:flex;align-items:center;gap:10px}
.count{background:#d3e4fa;color:#0b1f33;border-radius:10px;padding:1px 9px;font-size:12px;font-weight:600}
.kpis{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:12px}
.kpi{display:flex;align-items:center;gap:12px;border:1px solid var(--border);border-radius:12px;padding:12px 14px;background:#fff}
.bubble{width:40px;height:40px;border-radius:50%;display:flex;align-items:center;justify-content:center;flex:none}
.kpi b{display:block;font-size:20px;font-weight:600;line-height:1.15;word-break:break-word}.kpi span{color:var(--muted);font-size:12px}
.indice{display:flex;flex-wrap:wrap;gap:8px}.indice a{border:1px solid var(--border);border-radius:16px;padding:4px 12px;
 color:var(--primary);text-decoration:none;font-size:13px;background:#fff}.indice a:hover{background:#eef3fa}
.charts{display:grid;grid-template-columns:repeat(auto-fill,minmax(330px,1fr));gap:16px;margin-bottom:16px}
.chart{border:1px solid var(--border);border-radius:12px;padding:14px 16px}
.chart h3{margin:0 0 10px;font-size:12px;color:var(--muted);font-weight:600;text-transform:uppercase;letter-spacing:.04em}
.donut{display:flex;align-items:center;gap:18px}.donut svg{flex:none}
.legend{display:flex;flex-direction:column;gap:5px;font-size:13px;min-width:0;flex:1}
.legend div{display:flex;align-items:center;gap:8px;min-width:0}.legend i{width:10px;height:10px;border-radius:50%;flex:none}
.legend span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.legend b{margin-left:auto;padding-left:10px}
.rank{display:grid;grid-template-columns:minmax(0,1fr) 54px;gap:3px 12px;align-items:center;font-size:13px}
.rank .n{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.rank .v{text-align:right;font-weight:600}
.rank .t{grid-column:1/3;height:7px;border-radius:4px;background:#e5e9f0;overflow:hidden;margin-bottom:6px}
.rank .t div{height:100%;border-radius:4px}
.tools{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:10px}
.tools input,.tools select{font:inherit;font-size:13px;border:1px solid var(--border);border-radius:8px;padding:6px 10px;background:#fff;color:var(--text)}
.tools input{min-width:220px;flex:1 1 240px;max-width:420px}.tools select{max-width:230px}
.tools button{font:inherit;font-size:13px;border:1px solid var(--border);border-radius:8px;padding:6px 12px;background:#fff;cursor:pointer;color:var(--primary)}
.tools button:hover{background:#eef3fa}.tools .shown{margin-left:auto;color:var(--muted);font-size:12px}
.tabla{overflow:auto;max-height:78vh;border:1px solid var(--border);border-radius:10px}
table{border-collapse:collapse;width:100%}
th{background:#f1f4f9;color:var(--muted);text-align:left;font-weight:600;font-size:12px;text-transform:uppercase;letter-spacing:.03em;
 padding:9px 10px;white-space:nowrap;border-bottom:2px solid var(--border);cursor:pointer;user-select:none;position:sticky;top:0;z-index:1}
th:hover{color:var(--primary)}th.asc:after{content:' \\25B2';font-size:9px}th.desc:after{content:' \\25BC';font-size:9px}
td{padding:7px 10px;border-bottom:1px solid var(--border);vertical-align:top;font-size:13px}
tbody tr:nth-child(even) td{background:#fafbfd}tbody tr:hover td{background:#eef3fa}
td.num{text-align:right;white-space:nowrap}
.b{display:inline-block;border-radius:10px;padding:1px 9px;font-size:12px;font-weight:600;white-space:nowrap}
.b.crit{background:#fde8e8;color:#b91c1c}.b.warn{background:#fdf3d7;color:#92400e}.b.info{background:#e0ebfd;color:#1d4ed8}
.b.ok{background:#dcfce7;color:#166534}.b.mute{background:#eef0f3;color:#5b6472}
.vacio{padding:16px;color:var(--muted);font-style:italic}.nota{color:var(--muted);margin:-6px 0 12px;font-size:13px}
footer{text-align:center;color:var(--faint);font-size:12px;padding:8px 0 26px}
@media (max-width:760px){.wrap{padding:0 16px}.hero h1{font-size:24px}.charts{grid-template-columns:1fr}}
@media print{body{background:#fff;font-size:11px}.hero{padding:16px 0 20px}main.wrap{margin-top:12px}.tools,.indice{display:none}
 .tabla{max-height:none;overflow:visible}.card{box-shadow:none}th{position:static}
 *{-webkit-print-color-adjust:exact;print-color-adjust:exact}}
"""

_JS = r"""
document.querySelectorAll('.sec').forEach(function(sec){
 var tb=sec.querySelector('tbody'); if(!tb) return;
 var filas=[].slice.call(tb.rows), q=sec.querySelector('.q'), sels=[].slice.call(sec.querySelectorAll('select[data-col]')),
     shown=sec.querySelector('.shown'), total=filas.length;
 function norm(t){return (t||'').toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g,'');}
 function aplicar(){
  var t=norm(q?q.value:''), n=0;
  filas.forEach(function(r){
   var ok=!t||norm(r.textContent).indexOf(t)>=0;
   sels.forEach(function(s){ if(ok&&s.value){ ok=(r.cells[+s.dataset.col].textContent.trim()===s.value); } });
   r.style.display=ok?'':'none'; if(ok) n++; });
  if(shown) shown.textContent=(n===total? total+' filas' : n+' de '+total+' filas'); }
 if(q) q.addEventListener('input',aplicar);
 sels.forEach(function(s){ s.addEventListener('change',aplicar); });
 var b=sec.querySelector('.limpiar');
 if(b) b.addEventListener('click',function(){ if(q) q.value=''; sels.forEach(function(s){ s.value=''; }); aplicar(); });
 [].slice.call(sec.querySelectorAll('th')).forEach(function(th,i){ th.addEventListener('click',function(){
  var asc=!th.classList.contains('asc');
  sec.querySelectorAll('th').forEach(function(x){ x.classList.remove('asc','desc'); });
  th.classList.add(asc?'asc':'desc');
  filas.sort(function(a,b){
   var x=a.cells[i].textContent.trim(), y=b.cells[i].textContent.trim();
   var num=/^-?[\d.,]+\s*%?$/;
   var c=(num.test(x)&&num.test(y)) ? parseFloat(x.replace(/\./g,'').replace(',','.'))-parseFloat(y.replace(/\./g,'').replace(',','.'))
                                    : x.localeCompare(y,'es',{numeric:true});
   return asc?c:-c; });
  filas.forEach(function(r){ tb.appendChild(r); }); }); });
 aplicar(); });
"""


def _e(v) -> str:
    return html.escape("" if v is None else str(v))


def _icono(nombre: str, color: str, tam: int = 20) -> str:
    return (f"<svg width='{tam}' height='{tam}' viewBox='0 0 24 24' fill='none' stroke='{color}' stroke-width='2' "
            f"stroke-linecap='round' stroke-linejoin='round'>{_SVG.get(nombre, _SVG['chart'])}</svg>")


_ICONO_CIFRA = [("crít", "alert", "#DC2626"), ("aviso", "alert", "#CA8A04"), ("fuera", "alert", "#DC2626"),
                ("deneg", "alert", "#DC2626"), ("cuenta", "user", "#4A3AA7"), ("usuario", "user", "#4A3AA7"),
                ("conect", "user", "#1BAF7A"), ("sesi", "clock", "#0EA5B7"), ("compart", "share", "#EB6834"),
                ("recurso", "share", "#EB6834"), ("herencia", "shield", "#CA8A04"), ("propio", "shield", "#2C5F8A"),
                ("permiso", "shield", "#2C5F8A"), ("carpeta", "folder", "#2A78D6"), ("elemento", "folder", "#2A78D6"),
                ("archivo", "file", "#1BAF7A"), ("auditor", "lock", "#2C5F8A"), ("recolector", "clock", "#0EA5B7"),
                ("evento", "clock", "#0EA5B7"), ("informaci", "chart", "#2563EB")]


def _kpis(cifras) -> str:
    celdas = []
    for c in cifras:
        k, v = c[0], c[1]
        icono, color = (c[2], c[3]) if len(c) >= 4 else next(
            ((i, col) for clave, i, col in _ICONO_CIFRA if clave in k.lower()), ("rows", "#1A3A5C"))
        celdas.append(f"<div class='kpi'><div class='bubble' style='background:{color}1f'>{_icono(icono, color)}</div>"
                      f"<div><b>{_e(v)}</b><span>{_e(k)}</span></div></div>")
    return f"<div class='kpis'>{''.join(celdas)}</div>"


def anillo(titulo: str, cuentas: List[Tuple[str, int]]) -> str:
    """Gráfico de anillo con leyenda (máximo 8 porciones; el resto va a «Otros»)."""
    cuentas = [(k, n) for k, n in cuentas if n]
    if len(cuentas) > 8:
        cuentas = cuentas[:7] + [("Otros", sum(n for _k, n in cuentas[7:]))]
    total = sum(n for _k, n in cuentas)
    r = 52
    circ = 2 * 3.14159265 * r
    arcos, acum, leyenda = [], 0.0, []
    for i, (k, n) in enumerate(cuentas):
        col = _COLOR_FIJO.get(k) or ("#9A9A96" if k == "Otros" else _COLORES[i % len(_COLORES)])
        largo = n / (total or 1) * circ
        arcos.append(f"<circle r='{r}' cx='70' cy='70' fill='none' stroke='{col}' stroke-width='22' "
                     f"stroke-dasharray='{largo:.2f} {circ - largo:.2f}' stroke-dashoffset='{-acum:.2f}'/>")
        acum += largo
        pct = n / (total or 1) * 100
        leyenda.append(f"<div><i style='background:{col}'></i><span title='{_e(k)}'>{_e(k)}</span>"
                       f"<b>{n}</b><small style='color:#8a909a;width:42px;text-align:right'>{pct:.0f} %</small></div>")
    svg = (f"<svg width='140' height='140' viewBox='0 0 140 140'><g transform='rotate(-90 70 70)'>"
           f"<circle r='{r}' cx='70' cy='70' fill='none' stroke='#e5e9f0' stroke-width='22'/>{''.join(arcos)}</g>"
           f"<text x='70' y='70' text-anchor='middle' font-size='22' font-weight='600' fill='#1a1a2e'>{total}</text>"
           f"<text x='70' y='88' text-anchor='middle' font-size='11' fill='#5b6472'>total</text></svg>")
    return f"<div class='chart'><h3>{_e(titulo)}</h3><div class='donut'>{svg}<div class='legend'>{''.join(leyenda)}</div></div></div>"


def ranking(titulo: str, cuentas: List[Tuple[str, int]], maximo: int = 10) -> str:
    """Ranking con barras (los `maximo` primeros)."""
    top = [(k, n) for k, n in cuentas if n][:maximo]
    mx = max((n for _k, n in top), default=1) or 1
    filas = "".join(f"<div class='n' title='{_e(k)}'>{_e(k)}</div><div class='v'>{n}</div>"
                    f"<div class='t'><div style='width:{n / mx * 100:.1f}%;background:{_COLORES[i % 3]}'></div></div>"
                    for i, (k, n) in enumerate(top))
    return f"<div class='chart'><h3>{_e(titulo)}</h3><div class='rank'>{filas}</div></div>"


def frecuencias(filas, i) -> List[Tuple[str, int]]:
    """Cuántas filas tiene cada valor de la columna i (los valores con «; » se cuentan por separado)."""
    cuenta = {}
    for f in filas:
        if i < len(f):
            v = "" if f[i] is None else str(f[i]).strip()
            for parte in ([v] if "; " not in v else [x.strip() for x in v.split(";")]):
                if parte:
                    cuenta[parte] = cuenta.get(parte, 0) + 1
    return sorted(cuenta.items(), key=lambda kv: (-kv[1], kv[0].lower()))


def graficas_auto(cab: Sequence[str], filas: Sequence[Sequence[object]], maximo: int = 3) -> List[str]:
    """Gráficas que salen de los datos: anillo para columnas de categorías (2 a 10 valores) y ranking para columnas de
    cuentas, usuarios, recursos o equipos que se repiten."""
    if len(filas) < 3:
        return []
    salida = []
    orden = sorted(range(len(cab)), key=lambda i: (0 if cab[i].lower() in _COL_INSIGNIA else
                                                   (1 if cab[i].lower().startswith(_COL_RANKING) else 2), i))
    for i in orden:
        if len(salida) >= maximo:
            break
        nombre = cab[i].lower()
        valores = {str(f[i]).strip() for f in filas if i < len(f) and str(f[i] or "").strip()}
        if nombre.startswith(_COL_RANKING) and 1 < len(valores) < len(filas):
            salida.append(ranking(f"{cab[i]}: las que más aparecen", frecuencias(filas, i)))
        elif 2 <= len(valores) <= 10 and len(valores) < len(filas) and all(len(v) <= 40 for v in valores):
            salida.append(anillo(f"Por {nombre}", frecuencias(filas, i)))
    return salida


def _celda(v: object, insignia: bool) -> str:
    t = "" if v is None else str(v)
    if insignia and t:
        clase = _NIVEL.get(t.lower())
        if clase:
            extra = " nivel" if clase in _CLASE_INSIGNIA else ""
            return f'<td><span class="b{extra} {clase}">{html.escape(t)}</span></td>'
    if t.startswith("    "):                       # fila de árbol exportada con sangría
        n = (len(t) - len(t.lstrip(" "))) // 4
        return f"<td style='padding-left:{10 + 18 * n}px'>{html.escape(t.strip())}</td>"
    limpio = t.replace(".", "").replace(",", "").replace(" ", "").replace("%", "")
    return ("<td class='num'>" if limpio.isdigit() else "<td>") + html.escape(t).replace("\n", "<br>") + "</td>"


def _tabla(cab: Sequence[str], filas: Sequence[Sequence[object]]) -> str:
    insignias = {i for i, c in enumerate(cab) if c.lower() in _COL_INSIGNIA}
    selects = []
    for i, c in enumerate(cab):
        vals = sorted({str(f[i]).strip() for f in filas if i < len(f) and str(f[i] or "").strip()}, key=str.lower)
        if 2 <= len(vals) <= 40 and len(vals) < len(filas) and all(len(v) <= 45 for v in vals):
            ops = "".join(f"<option>{_e(v)}</option>" for v in vals)
            selects.append(f"<select data-col='{i}' title='Filtrar por {_e(c.lower())}'>"
                           f"<option value=''>{_e(c)}: todos</option>{ops}</select>")
    tools = (f"<div class='tools'><input class='q' type='search' placeholder='Buscar en {len(filas)} filas…' "
             f"aria-label='Buscar'>{''.join(selects[:6])}<button class='limpiar' type='button'>Limpiar filtros</button>"
             f"<span class='shown'>{len(filas)} filas</span></div>")
    cuerpo = "".join("<tr>" + "".join(_celda(v, i in insignias) for i, v in enumerate(f)) + "</tr>" for f in filas)
    return (tools + "<div class='tabla'><table><thead><tr>"
            + "".join(f"<th title='Ordenar por {_e(c.lower())}'>{_e(c)}</th>" for c in cab)
            + f"</tr></thead><tbody>{cuerpo}</tbody></table></div>")


def html_informe(titulo: str, subtitulo: str, cifras: Sequence[Tuple], secciones: Sequence, servidor: str = "",
                 graficas: Sequence[str] = (), tipo: str = "Informe") -> str:
    """cifras: (etiqueta, valor) o (etiqueta, valor, icono, color). secciones: (nombre, cabeceras, filas) o
    (nombre, cabeceras, filas, nota). graficas: bloques hechos con anillo()/ranking() para el resumen; cada sección
    añade además las suyas, calculadas de sus datos."""
    ahora = datetime.now()
    partes = [f"<!DOCTYPE html><html lang='es'><head><meta charset='UTF-8'>"
              f"<meta name='viewport' content='width=device-width,initial-scale=1'><title>{_e(titulo)}</title>"
              f"<style>{_CSS}</style></head><body>",
              f"<div class='hero'><div class='wrap'><div class='brand'>{LOGO}<div><small>{APP_NAME} · {_e(tipo)}</small>"
              f"<h1>{_e(titulo)}</h1></div></div><p>{_e(subtitulo)}{' · ' + _e(servidor) if servidor else ''} · "
              f"{ahora:%d/%m/%Y} a las {ahora:%H:%M}</p></div></div><main class='wrap'>"]
    secciones = [tuple(x) for x in secciones]
    if cifras or graficas or len(secciones) > 1:
        bloque = "<div class='card'><h2>Resumen</h2>"
        if cifras:
            bloque += _kpis(cifras)
        if graficas:
            bloque += f"<div class='charts' style='margin-top:16px;margin-bottom:0'>{''.join(graficas)}</div>"
        if len(secciones) > 1:
            bloque += ("<div class='indice' style='margin-top:14px'>" + "".join(
                f"<a href='#s{i}'>{_e(s[0])} · {len(s[2])}</a>" for i, s in enumerate(secciones)) + "</div>")
        partes.append(bloque + "</div>")
    for i, s in enumerate(secciones):
        nombre, cab, filas = s[0], list(s[1]), [list(f) for f in s[2]]
        nota = s[3] if len(s) > 3 else ""
        partes.append(f"<div class='card sec' id='s{i}'><h2>{_e(nombre)}<span class='count'>{len(filas)}</span></h2>")
        if nota:
            partes.append(f"<p class='nota'>{_e(nota)}</p>")
        if not filas:
            partes.append("<div class='vacio'>Sin datos</div></div>")
            continue
        g = graficas_auto(cab, filas)
        if g:
            partes.append(f"<div class='charts'>{''.join(g)}</div>")
        partes.append(_tabla(cab, filas) + "</div>")
    partes.append(f"</main><footer>{APP_NAME} {APP_VERSION} · Desarrollado por Masoft.es · generado el "
                  f"{ahora:%d/%m/%Y} a las {ahora:%H:%M}</footer><script>{_JS}</script></body></html>")
    return "".join(partes)


def guardar_html(ruta: str, contenido: str) -> str:
    tmp = ruta + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(contenido)
    os.replace(tmp, ruta)
    return ruta


def nombre_archivo(base: str, extension: str, carpeta: Optional[str] = None) -> str:
    from . import paths
    limpio = "".join(ch if ch.isalnum() or ch in " -_" else "_" for ch in base).strip().replace(" ", "_")
    return os.path.join(carpeta or paths.informes_dir(), f"{limpio}_{datetime.now():%Y%m%d_%H%M%S}.{extension}")


def fecha(iso: str) -> str:
    """ISO → «DD/MM/AAAA»."""
    try:
        return datetime.fromisoformat(iso).strftime("%d/%m/%Y")
    except (TypeError, ValueError):
        return iso or ""


def hora(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%H:%M:%S")
    except (TypeError, ValueError):
        return ""


def duracion(segundos: int) -> str:
    s = int(segundos or 0)
    if s < 60:
        return f"{s} s"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m} min"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h} h {m:02d} min"
    d, h = divmod(h, 24)
    return f"{d} d {h} h"


def filas_de(arbol) -> Tuple[List[str], List[List[str]]]:
    """Cabeceras y filas visibles de un QTreeWidget (para exportar lo que se ve, con el filtro aplicado). Las columnas
    ocultas no salen; las filas hijas llevan sangría de cuatro espacios por nivel."""
    cols = [i for i in range(arbol.columnCount()) if not arbol.isColumnHidden(i)]
    cab = [arbol.headerItem().text(i) for i in cols]
    filas = []
    for i in range(arbol.topLevelItemCount()):
        it = arbol.topLevelItem(i)
        if it.isHidden():
            continue
        filas.append([it.text(c) for c in cols])
        pila = [it.child(j) for j in range(it.childCount() - 1, -1, -1)]
        while pila:
            h = pila.pop()
            if h.isHidden():
                continue
            nivel, p = 0, h.parent()
            while p is not None:
                nivel, p = nivel + 1, p.parent()
            filas.append([("    " * nivel if c == cols[0] else "") + h.text(c) for c in cols])
            pila += [h.child(j) for j in range(h.childCount() - 1, -1, -1)]
    return cab, filas
