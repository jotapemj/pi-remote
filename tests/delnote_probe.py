"""Borrar una conversacion y barra de contexto (v0.138.0).

- borrar no deja nota en el chat (el exito no se anuncia);
- borrar la conversacion abierta (chat o sesion de proyecto) cierra el rail
  para que se vea la sesion nueva con su saludo; borrar otra, no;
- la barra de contexto se oculta al cambiar de sessionFile y vuelve con el
  primer turno.
"""
import asyncio
import json

from harness import Bridge, FakeProject, Page, report

NOTES = "[...$('#feed').querySelectorAll('.note')].length"
RAIL = "$('#rail').classList.contains('on')"


async def delete(js, proj, path):
    """el menu de la fila: Borrar y Aceptar"""
    await js("sessMenu($('#railBtn'), %s, {path: %s})" % (json.dumps(proj), json.dumps(path)))
    await asyncio.sleep(0.3)
    await js("[...document.querySelectorAll('.ctxpop .ctxrow.bad')].pop().click()")
    await asyncio.sleep(0.3)
    await js("$('#modalOk').click()")
    await asyncio.sleep(0.8)


async def main():
    import pi_web_bridge as B
    checks = []
    with FakeProject("delnote", sessions=3) as proj, Bridge():
        async with Page(port=9353, collect_errors=True) as p:
            js = p.js
            await p.go()
            await js("setLang('es')")
            await js("send({type:'open_project', path:%s})" % json.dumps(proj.path))
            for _ in range(50):
                if await js("!!state.cwd && state.alive && !state.loading"):
                    break
                await asyncio.sleep(0.2)
            await asyncio.sleep(0.8)

            # --- barra: otra sesion la oculta, el primer turno la trae
            await js("barShown = true; paint()")
            b1 = await js("!$('#readout').hidden")
            await js("state.sessionFile = 'otra.jsonl'; paint()")
            b2 = await js("!$('#readout').hidden")
            await js("state.running = true; paint()")
            b3 = await js("!$('#readout').hidden")
            await js("state.running = false; paint()")
            print("   barra:", b1, b2, b3)
            checks += [
                ("barra visible tras un turno", b1 is True),
                ("otra sesion: la barra se oculta", b2 is False),
                ("vuelve con el primer turno", b3 is True),
            ]

            files = sorted(B.session_dir(proj.path).glob("*.jsonl"))
            n0 = await js(NOTES)

            # --- borrar otra: el rail sigue abierto, sin nota
            await js("openRail ? openRail() : $('#railBtn').click()")
            await asyncio.sleep(0.5)
            await delete(js, proj.path, str(files[0]))
            other = await js("[%s, %s]" % (RAIL, NOTES))

            # --- borrar la abierta: el rail se cierra (la ruta con otra forma)
            await js("state.sessionFile = %s" % json.dumps(str(files[1]).replace("\\", "/").upper()))
            await delete(js, proj.path, str(files[1]))
            mine = await js("[%s, %s]" % (RAIL, NOTES))
            print("   otra:", other, "abierta:", mine, "notas antes:", n0,
                  "fuera:", [not f.exists() for f in files[:2]])
            checks += [
                ("borrar otra: va a la papelera, el rail sigue",
                 not files[0].exists() and other[0] is True),
                ("borrar la abierta: el rail se cierra", mine[0] is False),
                ("borrar no deja nota en el chat", other[1] == n0 and mine[1] == n0),
            ]
            problems = [x for x in p.problems if "favicon" not in x[1]]
            checks.append(("sin fallos en consola", not problems))
            if problems:
                print("   consola:", problems[:3])
    return checks


raise SystemExit(report(asyncio.run(main())))
