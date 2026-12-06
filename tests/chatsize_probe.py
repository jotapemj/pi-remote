"""Tamano del texto del chat (v0.136.0).

- de 12 a 20 px; se guardan los px (pi.chatPx), no el indice;
- el indice viejo (pi.size sobre 13..20) se migra sin cambiar el tamano;
- tablas, codigo y titulos del chat siguen al tamano (em): a 14 px miden
  lo de siempre, a 20 px crecen en proporcion.
"""
import asyncio
import json

from harness import Bridge, FakeProject, Page, report

TEXT = "## Titulo\n\nTexto con `code` dentro.\n\n```\nbloque\n```\n\n| a | b |\n|---|---|\n| 1 | `x` |"

SIZES = """(() => {
  feed.innerHTML = ''; nodes.clear();
  render({id: 1, kind: 'assistant', streaming: false, text: %s});
  const q = s => parseFloat(getComputedStyle(document.querySelector('.said ' + s)).fontSize);
  return {p: q('p'), h4: q('h4'), code: q('p code'), pre: q('pre code'),
          table: q('table'), tcode: q('table code')};
})()""" % json.dumps(TEXT)


async def main():
    checks = []
    with Bridge(), FakeProject():
        async with Page(port=9337) as p:
            js = p.js
            # un tamano guardado a la vieja: indice 6 = 19 px
            await p.go()
            await js("localStorage.removeItem('pi.chatPx'); localStorage.setItem('pi.size', '6')")
            await js("location.reload()")
            await asyncio.sleep(2.0)
            mig = await js("""({px: getComputedStyle(document.documentElement).getPropertyValue('--chat-size').trim(),
                               saved: localStorage.getItem('pi.chatPx'), old: localStorage.getItem('pi.size'),
                               step: sizeStep(), min: SIZES[0]})""")
            print("   migracion:", mig)
            checks += [
                ("el indice viejo se migra sin cambiar el tamano (19 px)",
                 mig["px"] == "19px" and mig["saved"] == "19" and mig["old"] is None),
                ("el minimo es 12 px", mig["min"] == 12),
            ]

            await js("setSize(SIZES.indexOf(12))")
            small = await js("getComputedStyle(document.documentElement).getPropertyValue('--chat-size').trim()")
            checks.append(("se puede bajar a 12 px", small == "12px"))

            await js("setSize(SIZES.indexOf(14))")
            a = await js(SIZES)
            await js("setSize(SIZES.indexOf(20))")
            b = await js(SIZES)
            print("   14:", a, "\n   20:", b)
            near = lambda x, y: abs(x - y) < 0.3
            checks += [
                ("a 14 px, lo de siempre (tabla 12.5, codigo 13, h4 15)",
                 near(a["table"], 12.6) and near(a["code"], 13) and near(a["h4"], 15)
                 and near(a["pre"], 12.6)),
                ("a 20 px la tabla crece en proporcion", near(b["table"] / b["p"], a["table"] / a["p"])),
                ("y el codigo, el bloque y el titulo tambien",
                 near(b["code"] / b["p"] * 14, a["code"]) and near(b["pre"] / b["p"] * 14, a["pre"])
                 and near(b["h4"] / b["p"] * 14, a["h4"])),
            ]
            await js("setSize(SIZES.indexOf(14))")
            await p.drain(0.3)
    return checks


raise SystemExit(report(asyncio.run(main())))
