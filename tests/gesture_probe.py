"""Gestos tactiles: arrastrar para cerrar las hojas, deslizar para cerrar
la barra, y sin pull-to-refresh. Sin agente real.

Hojas (v0.137.0, como la app Android): tirar desde la cabecera o desde la
lista si esta arriba del todo; los primeros 28 px no mueven la hoja, despues
baja a la mitad de velocidad que el dedo, y cierra solo por distancia (mas
de 56 px de hoja), nunca por un golpe rapido. Toques reales por CDP (el
navegador decide si es scroll). La barra, con punteros sinteticos.
"""
import asyncio

from harness import Bridge, Page, report

# arrastra un elemento con puntero: baja (dx=0) o lateral, en pasos
DRAG = """(sel, x0, y0, dx, dy) => {
  const el = document.querySelector(sel);
  const ev = (type, x, y) => el.dispatchEvent(new PointerEvent(type, {
    clientX:x, clientY:y, pointerId:1, pointerType:'touch',
    bubbles:true, cancelable:true}));
  ev('pointerdown', x0, y0);
  const steps = 8;
  for(let i=1;i<=steps;i++) ev('pointermove', x0+dx*i/steps, y0+dy*i/steps);
  ev('pointerup', x0+dx, y0+dy);
  return true;
}"""


async def touch_drag(p, sel, dy, steps=8, at=0.5, peek=None):
    """arrastra con un dedo de verdad desde `sel`; `peek` = paso en el que
    leer el transform de la hoja"""
    r = await p.js("(() => { const r = document.querySelector(%r).getBoundingClientRect();"
                   " return [r.left + r.width / 2, r.top + r.height * %s]; })()" % (sel, at))
    x, y = r
    seen = None
    await p.cmd("Input.dispatchTouchEvent", type="touchStart",
                touchPoints=[{"x": x, "y": y}])
    for i in range(1, steps + 1):
        await p.cmd("Input.dispatchTouchEvent", type="touchMove",
                    touchPoints=[{"x": x, "y": y + dy * i / steps}])
        if peek == i:
            seen = await p.js("getComputedStyle(document.querySelector(%r)"
                              ".closest('.card, .searchview')).transform" % sel)
    await p.cmd("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])
    return seen


def ty(tf):
    """translateY de un matrix(...) computado"""
    if not tf or tf == "none":
        return 0.0
    return float(tf.rstrip(")").split(",")[-1])


async def main():
    checks = []
    with Bridge():
        async with Page(port=9319, width=412, height=880, mobile=True) as p:
            js = p.js
            await p.go()
            await js("setLang('es')")
            await js("window.__drag = " + DRAG)
            await p.cmd("Emulation.setTouchEmulationEnabled", enabled=True,
                        maxTouchPoints=5)

            # pull-to-refresh apagado
            osb = await js("getComputedStyle(document.body).overscrollBehaviorY")
            print("  overscroll-behavior-y:", osb)
            checks.append(("sin pull-to-refresh del navegador", osb == "none"))

            # el agarre visible en movil
            await js("menuSheet()")
            await asyncio.sleep(0.4)
            grab = await js("(() => { const g ="
                            " document.querySelector('#sheet .grab');"
                            " return g && getComputedStyle(g).display !=="
                            " 'none'; })()")
            print("  agarre visible:", grab)
            checks.append(("la hoja muestra su agarre", grab is True))

            # touch-action deja el scroll al navegador
            ta = await js("[getComputedStyle($('#sheet .card')).touchAction,"
                          " getComputedStyle($('#rail')).touchAction,"
                          " getComputedStyle($('#sheet .grab')).touchAction]")
            print("  touch-action card/rail/grab:", ta)
            checks.append(("el scroll se lo queda el navegador (pan-y)",
                           ta[0] == "pan-y" and ta[1] == "pan-y"
                           and ta[2] == "none"))

            # tirar poco desde la barrita: los primeros 28 px no la mueven
            mid = await touch_drag(p, "#sheet .grab", 24, steps=4, peek=4)
            await asyncio.sleep(0.4)
            still = await js("$('#sheet').classList.contains('open')")
            print("  24 px: hoja en %s, abierta %s" % (ty(mid), still))
            checks += [("los primeros 28 px no mueven la hoja", ty(mid) == 0),
                       ("y no cierra", still is True)]

            # a mitad de velocidad: a 128 px de dedo, 50 px de hoja
            mid = await touch_drag(p, "#sheet .grab", 128, steps=8, peek=8)
            await asyncio.sleep(0.4)
            still = await js("$('#sheet').classList.contains('open')")
            print("  128 px: hoja en %s, abierta %s" % (ty(mid), still))
            checks += [("despues baja a la mitad que el dedo", abs(ty(mid) - 50) < 2),
                       ("50 px de hoja aun no cierran", still is True)]

            # un golpe rapido y corto no cierra (solo cuenta la distancia)
            await touch_drag(p, "#sheet .grab", 120, steps=2)
            await asyncio.sleep(0.4)
            flick = await js("$('#sheet').classList.contains('open')")
            checks.append(("un golpe rapido no cierra", flick is True))

            # con la lista desplazada, tirar es scroll: la hoja no se mueve
            await js("""(() => { const b = $('#sheetBody'), f = document.createElement('div');
              f.id = '__fill'; f.style.height = '2000px'; b.appendChild(f); b.scrollTop = 120; })()""")
            mid = await touch_drag(p, "#sheetBody", 220, at=0.3, peek=8)
            await asyncio.sleep(0.4)
            scrolled = await js("[$('#sheet').classList.contains('open'), $('#sheetBody').scrollTop]")
            print("  lista desplazada: hoja en %s, abierta/scroll %s" % (ty(mid), scrolled))
            checks.append(("lista sin estar arriba: tirar es scroll, no cierra",
                           ty(mid) == 0 and scrolled[0] is True))

            # con la lista arriba, tirar del cuerpo cierra (como en Android)
            await js("$('#sheetBody').scrollTop = 0")
            await asyncio.sleep(0.2)
            await touch_drag(p, "#sheetBody", 220, at=0.3)
            await asyncio.sleep(0.5)
            body = await js("$('#sheet').classList.contains('open')")
            print("  lista arriba, cuerpo 220 px, abierta:", body)
            checks.append(("con la lista arriba, tirar del cuerpo cierra", body is False))

            # desde la barrita, un arrastre largo cierra
            await js("menuSheet()")
            await asyncio.sleep(0.4)
            await touch_drag(p, "#sheet .grab", 220)
            await asyncio.sleep(0.5)
            closed = await js("$('#sheet').classList.contains('open')")
            checks.append(("un arrastre largo cierra la hoja", closed is False))

            # la cabecera con el titulo, igual
            await js("menuSheet()")
            await asyncio.sleep(0.4)
            await touch_drag(p, "#sheet .sbar", 220)
            await asyncio.sleep(0.5)
            byBar = await js("$('#sheet').classList.contains('open')")
            checks.append(("arrastrar desde el titulo tambien cierra", byBar is False))

            # la hoja de estadisticas, igual
            await js("statsSheet({output:10,input:100,total:110,cacheRead:0,"
                     "reasoning:0,cost:0,genTps:5,promptTps:100})")
            await asyncio.sleep(0.35)
            await touch_drag(p, "#statsheet .grab", 220)
            await asyncio.sleep(0.5)
            stClosed = await js("$('#statsheet').classList.contains('open')")
            checks.append(("la hoja de estadisticas tambien se arrastra",
                           stClosed is False))

            # tocar fuera de la hoja la cierra
            await js("menuSheet()")
            await asyncio.sleep(0.4)
            await p.cmd("Input.dispatchTouchEvent", type="touchStart",
                        touchPoints=[{"x": 200, "y": 40}])
            await p.cmd("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])
            await asyncio.sleep(0.5)
            outside = await js("$('#sheet').classList.contains('open')")
            checks.append(("tocar fuera de la hoja la cierra", outside is False))

            # la barra: deslizar a la izquierda la cierra
            await js("openRail()")
            await asyncio.sleep(0.4)
            openedRail = await js("$('#rail').classList.contains('on')")
            await js("__drag('#rail', 150, 300, -160, 0)")
            await asyncio.sleep(0.5)
            railClosed = await js("$('#rail').classList.contains('on')")
            print("  barra: abierta=%s -> tras deslizar=%s"
                  % (openedRail, railClosed))
            checks += [
                ("la barra se abre para la prueba", openedRail is True),
                ("deslizar a la izquierda la cierra", railClosed is False),
            ]

            # deslizar poco no la cierra
            await js("openRail()")
            await asyncio.sleep(0.4)
            await js("__drag('#rail', 150, 300, -30, 0)")
            await asyncio.sleep(0.4)
            stays = await js("$('#rail').classList.contains('on')")
            print("  barra tras deslizar 30px:", stays)
            checks.append(("un deslizamiento corto no cierra la barra",
                           stays is True))
    return checks


raise SystemExit(report(asyncio.run(main())))
