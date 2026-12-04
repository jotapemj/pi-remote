"""Tabla a medio llegar (v0.135.0). Mientras el agente escribe una tabla no
se ven sus | crudos ni la tabla creciendo fila a fila: tres barras skeleton
(como la app de Claude) hasta que cierra, y entonces la tabla entera.

- streaming con la tabla abierta: barras, ni | ni <table>; la prosa de
  antes, tal cual;
- cerrada (linea en blanco, texto detras o fin del mensaje): la tabla real;
- un | dentro de un bloque de codigo abierto no es tabla;
- las barras se ven (pixel, no nodo) y la onda no reempieza en cada token
  (fase del reloj, no del nodo);
- modo Block: tambien barras mientras la tabla no cierra.
"""
import asyncio
import json
import os

from harness import Bridge, FakeProject, Page, report

HEAD = "Mi estimacion:\n\n| Que | Exito | Por que |\n|---|---|---|\n| Fotos | ~90 % | Enteras |\n| APK | ~80"

STATE = """((text, streaming) => {
  feed.innerHTML = ''; nodes.clear();
  render({id: 1, kind: 'assistant', streaming, text});
  const said = document.querySelector('.said');
  const sk = said.querySelector('.tskel');
  const bars = sk ? [...sk.querySelectorAll('.skel')].map(b => {
    const r = b.getBoundingClientRect(); return [Math.round(r.width), Math.round(r.height)]; }) : [];
  return {skel: !!sk, bars, table: !!said.querySelector('table'),
          rows: said.querySelectorAll('tbody tr').length,
          pipe: said.textContent.includes('|'), text: said.textContent.trim(),
          ad: sk ? sk.style.getPropertyValue('--ad') : null};
})"""


async def main():
    checks = []
    with Bridge(), FakeProject():
        async with Page(port=9327) as p:
            js = p.js
            await p.go()
            await asyncio.sleep(0.6)
            await js("setLang('es')")

            s = await js(STATE + "(%s, true)" % json.dumps(HEAD))
            print("   abierta:", s)
            if os.environ.get("PI_SHOT"):
                await asyncio.sleep(0.8)
                await p.shot(os.environ["PI_SHOT"])
            checks += [
                ("streaming con la tabla abierta: barras skeleton", s["skel"] and len(s["bars"]) == 3),
                ("ni | crudos ni tabla a medias", not s["pipe"] and not s["table"]),
                ("la prosa de antes sigue", s["text"].startswith("Mi estimacion")),
                ("las barras se ven (ancho y alto)", all(w > 40 and h >= 10 for w, h in s["bars"])),
                ("anchos distintos (corta, larga, media)",
                 len(s["bars"]) == 3 and s["bars"][0][0] < s["bars"][2][0] < s["bars"][1][0]),
            ]
            # la fase sale del reloj: dos repintados seguidos dan la misma onda
            a = await js(STATE + "(%s, true)" % json.dumps(HEAD + " %"))
            await asyncio.sleep(0.3)
            b = await js(STATE + "(%s, true)" % json.dumps(HEAD + " % | Sin FAT"))
            da, db = (float(x["ad"].replace("ms", "")) for x in (a, b))
            print("   fase:", a["ad"], b["ad"])
            checks.append(("la onda no reempieza en cada token",
                           abs(((da - db) % 2200) - 300) < 120 or abs(((db - da) % 2200) - 300) < 120))

            closed = HEAD + " % | Sin FAT |\n\nResumen: casi todo."
            s = await js(STATE + "(%s, true)" % json.dumps(closed))
            checks.append(("cerrada por linea en blanco: tabla real", s["table"] and not s["skel"] and s["rows"] == 2))
            s = await js(STATE + "(%s, true)" % json.dumps(HEAD + " % | Sin FAT |\nY sigue"))
            checks.append(("cerrada por texto detras: tabla real", s["table"] and not s["skel"]))
            s = await js(STATE + "(%s, false)" % json.dumps(HEAD + " % | Sin FAT |"))
            checks.append(("fin del mensaje: tabla real", s["table"] and not s["skel"] and s["rows"] == 2))

            code = "Ejemplo:\n\n```\n| a | b |\n|---|"
            s = await js(STATE + "(%s, true)" % json.dumps(code))
            checks.append(("| dentro de un bloque de codigo abierto: sin barras", not s["skel"]))

            # modo Block: el parrafo en curso va oculto; si es tabla, barras
            blk = await js("""((text) => {
              const keep = motion; motion = 'block';
              feed.innerHTML = ''; nodes.clear();
              render({id: 2, kind: 'assistant', streaming: true, text});
              const el = nodes.get(2); renderBlock(el);
              const said = el.querySelector('.said');
              const r = {skel: !!said.querySelector('.tskel'), pipe: said.textContent.includes('|')};
              motion = keep; return r; })(%s)""" % json.dumps(HEAD))
            print("   block:", blk)
            checks.append(("modo Block: barras mientras la tabla no cierra", blk["skel"] and not blk["pipe"]))
            await p.drain(0.3)
    return checks


raise SystemExit(report(asyncio.run(main())))
