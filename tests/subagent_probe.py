"""Barra del subagente: mientras corre la herramienta `subagent` (extension
de ejemplo de pi), el compositor crece una fila sobre la lectura general.
Debajo de la general. Izquierda: agente que corre (ambar), paso de la
cadena y segundos, sin comandos (JP: UI limpia, eso esta en el chat); derecha: su contexto sobre la ventana del modelo.
Se va al terminar la herramienta. Contra fake_pi (`subagentrun slow`:
cadena scout -> planner con dos actualizaciones parciales).
"""
import asyncio
import json
import sys

from harness import Bridge, FakeProject, Page, report

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


async def until(p, expr, timeout=10.0, step=0.1):
    for _ in range(int(timeout / step)):
        if await p.js(expr):
            return True
        await asyncio.sleep(step)
    return False


ROW = ("(() => { const r = $('#subrow'), b = r.getBoundingClientRect(),"
       " ro = $('#readout').getBoundingClientRect();"
       " return {hidden: r.hidden, h: b.height, below: b.top >= ro.bottom - 1,"
       " name: $('#subname').textContent, step: $('#substep').textContent,"
       " text: r.textContent, secs: $('#subsecs').textContent,"
       " ctx: $('#subctx span').textContent,"
       " color: getComputedStyle($('#subname')).color,"
       " amber: getComputedStyle(document.documentElement)"
       ".getPropertyValue('--amber').trim(),"
       " fill: parseFloat($('#subctx i').style.width) || 0,"
       " win: kilo((state.context || {}).window), pre: prefilling()}; })()")


def rgb(h):
    h = h.lstrip("#")
    return "rgb(%d, %d, %d)" % tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


async def main():
    checks = []
    with Bridge(), FakeProject() as proj:
        async with Page() as p:
            js = p.js
            await p.go()
            await asyncio.sleep(0.8)
            await js("setLang('es'); send({type:'open_project', path:%s})"
                     % json.dumps(proj.path))
            await until(p, "state.running === false")
            await asyncio.sleep(1.0)
            foot0 = await js("$('footer').getBoundingClientRect().height")
            await js("send({type:'prompt', message:'subagentrun slow'})")

            # arranca: nombre del plan, aun sin datos del hijo
            await until(p, "!$('#subrow').hidden", timeout=8)
            await asyncio.sleep(0.5)
            a = await js(ROW)
            foot1 = await js("$('footer').getBoundingClientRect().height")
            print("  inicio:", a, "footer %.0f -> %.0f" % (foot0, foot1))
            checks += [
                ("al lanzar el subagente aparece su barra",
                 a["hidden"] is False and a["h"] > 10),
                ("va debajo de la lectura general", a["below"]),
                ("el compositor crece una fila", foot1 > foot0 + 10),
                ("a la izquierda el nombre del agente, en ambar",
                 a["name"] == "scout" and a["color"] == rgb(a["amber"])),
                ("cadena: paso 1/2", a["step"] == "1/2"),
                ("sin prefill mientras el hijo trabaja", a["pre"] is False),
            ]

            # primera actualizacion: herramienta y contexto del hijo
            await until(p, "$('#subctx span').textContent.includes('40k')", 6)
            b = await js(ROW)
            print("  update 1:", b)
            checks += [
                ("sin comandos ni herramientas en la barra (UI limpia)",
                 "grep" not in b["text"] and "dolphin" not in b["text"]
                 and b["h"] < 26),
                ("su contexto sobre la ventana",
                 b["ctx"].endswith("40k/" + b["win"]) and b["fill"] > 10),
                ("cuenta segundos", b["secs"].endswith("s")),
            ]

            # segunda: la cadena pasa al planner
            await until(p, "$('#subname').textContent === 'planner'", 6)
            c = await js(ROW)
            print("  update 2:", c)
            checks += [
                ("la cadena avanza al planner, paso 2/2",
                 c["name"] == "planner" and c["step"] == "2/2"),
                ("contexto del nuevo agente", c["ctx"].endswith("9k/" + c["win"])),
            ]

            # fin de la herramienta: la barra se va
            gone = await until(p, "$('#subrow').hidden", timeout=8)
            await until(p, "state.running === false", timeout=8)
            st = await js("state.sub")
            print("  fin: oculta=%s state.sub=%r" % (gone, st))
            checks += [
                ("al acabar la herramienta la barra se va", gone),
                ("el puente limpia state.sub", st is None),
            ]
            checks.append(("sin errores de consola", not p.problems))
    return checks


raise SystemExit(report(asyncio.run(main())))
