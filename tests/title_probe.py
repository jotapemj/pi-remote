"""Titulo de la conversacion con pulsacion larga (v0.137.0, como Android):

- mantener pulsado el titulo (o clic derecho) abre el dialogo de siempre
  con "Titulo de la conversacion", el nombre actual todo seleccionado y
  con el foco, y un solo boton "Guardar";
- Guardar o Enter mandan set_session_name con el texto sin espacios a los
  lados; vacio o igual que el actual, nada; el dialogo se cierra;
- el velo o Escape cierran sin mandar;
- sin proyecto, la pulsacion no hace nada;
- campo con fondo de panel, borde de 1 px, radio 12, 14 px, cursor ambar.
"""
import asyncio
import json

from harness import Bridge, FakeProject, Page, report

SPY = """window.__sent = []; if(!ws.__spy){ const o = ws.send.bind(ws);
  ws.send = s => { try { const m = JSON.parse(s);
    if(m.type === 'set_session_name') window.__sent.push(m.name); } catch(e){}
    return o(s); }; ws.__spy = 1; }"""

OPEN = """(() => { const m = $('#modal'), i = $('#titleIn');
  return {open: m.classList.contains('open'), title: $('#modalTitle').textContent,
          ok: $('#modalOk').textContent, no: $('#modalNo').hidden,
          val: i && i.value, focus: document.activeElement === i,
          sel: i && [i.selectionStart, i.selectionEnd, i.value.length]}; })()"""

STYLE = """(() => { const i = $('#titleIn'), c = getComputedStyle(i);
  const v = n => { const s = document.createElement('span'); s.style.color = 'var(' + n + ')';
    document.body.appendChild(s); const r = getComputedStyle(s).color; s.remove(); return r; };
  return {bg: c.backgroundColor, panel: v('--panel'), bw: c.borderTopWidth,
          r: c.borderTopLeftRadius, fs: c.fontSize, caret: c.caretColor, amber: v('--amber')}; })()"""


async def long_press(p, ms=650):
    r = await p.js("(() => { const r = $('#title').getBoundingClientRect();"
                   " return [r.left + 20, r.top + r.height / 2]; })()")
    await p.cmd("Input.dispatchTouchEvent", type="touchStart",
                touchPoints=[{"x": r[0], "y": r[1]}])
    await asyncio.sleep(ms / 1000)
    await p.cmd("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])
    await asyncio.sleep(0.3)


async def main():
    checks = []
    with Bridge(), FakeProject() as proj:
        async with Page(port=9341) as p:
            js = p.js
            await p.cmd("Emulation.setTouchEmulationEnabled", enabled=True,
                        maxTouchPoints=5)
            await p.go()
            await js("setLang('es')")

            # sin proyecto: nada
            await js("state.cwd = ''")
            await long_press(p)
            none = await js("$('#modal').classList.contains('open')")
            checks.append(("sin proyecto, la pulsacion no hace nada", none is False))

            await js("send({type:'open_project', path:%s})" % json.dumps(proj.path))
            for _ in range(40):
                if await js("!!state.cwd && state.alive"):
                    break
                await asyncio.sleep(0.25)
            await asyncio.sleep(1.0)
            await js(SPY)
            cur = await js("state.sessionName || ''")

            # un toque corto no abre
            await long_press(p, 150)
            short = await js("$('#modal').classList.contains('open')")
            checks.append(("un toque corto no abre", short is False))

            await long_press(p)
            o = await js(OPEN)
            st = await js(STYLE)
            print("   abierto:", o, "\n   estilo:", st)
            checks += [
                ("la pulsacion larga abre el dialogo", o["open"] is True),
                ("titulo y un solo boton Guardar",
                 o["title"] == "Título de la conversación" and o["ok"] == "Guardar"
                 and o["no"] is True),
                ("con el nombre actual, todo seleccionado y con foco",
                 o["val"] == cur and o["focus"] is True
                 and o["sel"] == [0, len(cur), len(cur)]),
                ("campo: fondo de panel, 1 px, radio 12, 14 px, cursor ambar",
                 st["bg"] == st["panel"] and st["bw"] == "1px" and st["r"] == "12px"
                 and st["fs"] == "14px" and st["caret"] == st["amber"]),
            ]

            # Enter guarda, sin espacios a los lados
            await js("$('#titleIn').value = '  Nombre nuevo  '")
            await p.cmd("Input.dispatchKeyEvent", type="keyDown", key="Enter",
                        code="Enter", windowsVirtualKeyCode=13)
            await p.cmd("Input.dispatchKeyEvent", type="keyUp", key="Enter",
                        code="Enter", windowsVirtualKeyCode=13)
            await asyncio.sleep(0.3)
            sent = await js("[window.__sent.slice(), $('#modal').classList.contains('open')]")
            print("   enviado:", sent)
            checks.append(("Enter manda el nombre recortado y cierra",
                           sent[0] == ["Nombre nuevo"] and sent[1] is False))
            for _ in range(20):
                if await js("state.sessionName === 'Nombre nuevo'"):
                    break
                await asyncio.sleep(0.2)

            # igual al actual o vacio: nada
            await js("window.__sent = []")
            await long_press(p)
            await js("$('#modalOk').click()")
            await long_press(p)
            await js("$('#titleIn').value = '   '; $('#modalOk').click()")
            nothing = await js("window.__sent.length")
            checks.append(("igual o vacio: no manda nada", nothing == 0))

            # Escape y el velo cierran sin mandar
            await long_press(p)
            await js("$('#titleIn').value = 'otro'")
            await p.cmd("Input.dispatchKeyEvent", type="keyDown", key="Escape",
                        code="Escape", windowsVirtualKeyCode=27)
            await asyncio.sleep(0.3)
            esc_ = await js("[$('#modal').classList.contains('open'), window.__sent.length]")
            await long_press(p)
            await js("$('#titleIn').value = 'otro'; $('#modal').click()")
            await asyncio.sleep(0.3)
            veil = await js("[$('#modal').classList.contains('open'), window.__sent.length]")
            checks += [("Escape cierra sin mandar", esc_ == [False, 0]),
                       ("el velo cierra sin mandar", veil == [False, 0])]

        # escritorio: clic derecho
        async with Page(port=9342, width=1300, height=850, mobile=False) as p:
            js = p.js
            await p.go()
            await js("setLang('es')")
            await asyncio.sleep(1.0)
            r = await js("(() => { const r = $('#title').getBoundingClientRect();"
                         " return [r.left + 20, r.top + r.height / 2]; })()")
            for t in ("mousePressed", "mouseReleased"):
                await p.cmd("Input.dispatchMouseEvent", type=t, x=r[0], y=r[1],
                            button="right", clickCount=1)
            await asyncio.sleep(0.3)
            desk = await js("$('#modal').classList.contains('open') && !!$('#titleIn')")
            checks.append(("en escritorio, clic derecho abre el dialogo", desk is True))
    return checks


raise SystemExit(report(asyncio.run(main())))
