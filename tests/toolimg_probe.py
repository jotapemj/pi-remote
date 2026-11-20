"""Imagen que devuelve una herramienta (p.ej. `read` de un png): el puente
reenvia el ImageContent del tool result, y el cliente pinta una miniatura en
la caja de la herramienta que, al pulsarla, se abre a pantalla (lightbox).
Un mimeType no-imagen no se pinta. Sin agente real: fake_pi devuelve la imagen.
"""
import asyncio
import json
import re

import websockets

import urllib.error
import urllib.request

from harness import Bridge, FakeProject, Page, report, WS_URL, PORT, TOKEN

PNG = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR42mP8"
       "z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


async def passthrough():
    """El puente saca la imagen del tool result y la cuelga del item."""
    tools = {}
    with FakeProject() as proj, Bridge():
        async with websockets.connect(WS_URL) as ws:
            await ws.recv()                       # snapshot
            await ws.send(json.dumps({"type": "open_project",
                                      "path": proj.path}))
            await asyncio.sleep(1.2)
            await ws.send(json.dumps({"type": "prompt", "message": "readimg"}))
            end = asyncio.get_event_loop().time() + 6
            while asyncio.get_event_loop().time() < end:
                try:
                    m = json.loads(await asyncio.wait_for(ws.recv(), 2))
                except asyncio.TimeoutError:
                    break
                if m.get("type") == "item":
                    it = m["item"]
                    if it.get("kind") == "tool":
                        tools[it["id"]] = it
                elif m.get("type") == "patch" and m["id"] in tools:
                    tools[m["id"]].update(m["fields"])
    read = next((t for t in tools.values() if t.get("name") == "read"), None)
    imgs = (read or {}).get("images") or []
    print("  puente: tool=%s imgs=%s mime=%s"
          % (bool(read), len(imgs), imgs[0]["mimeType"] if imgs else None))
    return [
        ("el puente reenvia la imagen del tool result",
         read is not None and len(imgs) == 1),
        ("con su mimeType y datos",
         bool(imgs) and imgs[0]["mimeType"] == "image/png"
         and imgs[0]["data"] == PNG),
        ("y conserva el texto de la salida",
         bool(read) and "Read image file" in (read.get("output") or "")),
    ]


async def big_image():
    """Una captura gorda (sobre IMG_CAP) no se pierde: viaja por URL, el
    puente la sirve con token, y el cliente la pinta bajo el tramo."""
    tools = {}
    checks = []
    with FakeProject() as proj, Bridge():
        async with websockets.connect(WS_URL, max_size=None) as ws:
            await ws.recv()
            await ws.send(json.dumps({"type": "open_project",
                                      "path": proj.path}))
            await asyncio.sleep(1.2)
            await ws.send(json.dumps({"type": "prompt",
                                      "message": "readimg big"}))
            end = asyncio.get_event_loop().time() + 8
            while asyncio.get_event_loop().time() < end:
                try:
                    m = json.loads(await asyncio.wait_for(ws.recv(), 2))
                except asyncio.TimeoutError:
                    break
                if m.get("type") == "item" and m["item"].get("kind") == "tool":
                    tools[m["item"]["id"]] = m["item"]
                elif m.get("type") == "patch" and m["id"] in tools:
                    tools[m["id"]].update(m["fields"])
        read = next((t for t in tools.values() if t.get("name") == "read"), {})
        im = (read.get("images") or [{}])[0]
        url = im.get("url") or ""
        base = "http://127.0.0.1:%d" % PORT
        def get(u):
            try:
                with urllib.request.urlopen(base + u, timeout=5) as r:
                    return r.status, r.headers.get("content-type"), r.read()
            except urllib.error.HTTPError as e:
                return e.code, None, b""
        ok = get(url + "?token=" + TOKEN) if url else (0, None, b"")
        bad = get(url + "?token=nope") if url else (0, None, b"")
        th = get(url + "?token=" + TOKEN + "&thumb=1") if url else (0, None, b"")
        print("  miniatura: %s %s %d bytes" % (th[0], th[1], len(th[2])))
        print("  grande: url=%s data=%s -> %s %s %d bytes, sin token %s"
              % (url, "data" in im, ok[0], ok[1], len(ok[2]), bad[0]))
        checks += [
            ("imagen gorda: viaja por URL, no en linea",
             url.startswith("/api/img/") and "data" not in im),
            ("el puente la sirve entera, como PNG",
             ok[0] == 200 and ok[1] == "image/png"
             and ok[2][:4] == b"\x89PNG" and len(ok[2]) > 1_000_000),
            ("sin token, 403", bad[0] == 403),
            ("la miniatura es un JPEG pequeno (no los megas)",
             th[0] == 200 and th[1] == "image/jpeg"
             and 0 < len(th[2]) < 150_000),
        ]

        async with Page(port=9376) as p:
            await p.go()
            await asyncio.sleep(1.5)
            await p.js("groupToolRun(false)")
            ld = False
            for _ in range(40):
                ld = await p.js("(() => { const i = document.querySelector("
                                "'.toolgroup > .gimgs .tim');"
                                " return !!i && i.complete"
                                " && i.src.includes('thumb=1')"
                                " && i.naturalHeight === 360; })()")
                if ld:
                    break
                await asyncio.sleep(0.15)
            print("  pagina: miniatura cargada por URL=%s" % ld)
            checks.append(("la pagina pinta la miniatura (360 px) bajo el tramo",
                           ld))
            await p.js("$('.toolgroup > .gimgs .tim').click()")
            full = False
            for _ in range(40):
                full = await p.js("!$('#lightbox').hidden"
                                  " && !$('#lightbox img').src.includes('thumb=1')"
                                  " && $('#lightbox img').complete"
                                  " && $('#lightbox img').naturalWidth === 1000")
                if full:
                    break
                await asyncio.sleep(0.15)
            print("  al tocar: entera en el lightbox=%s" % full)
            checks.append(("al tocarla se abre la imagen entera", full))
            checks.append(("sin errores de consola (grande)", not p.problems))
    return checks


async def in_page():
    checks = []
    with Bridge():
        async with Page(port=9375) as p:
            js = p.js
            await p.go()
            await js("setLang('es')")

            # una herramienta read con imagen -> miniatura en la caja
            await js("feed.innerHTML=''; nodes.clear();"
                     " render({id:1, kind:'tool', name:'read', status:'done',"
                     " args:{path:'shot.png'},"
                     " output:'Read image file [image/png]',"
                     " images:[{type:'image', data:'%s',"
                     " mimeType:'image/png'}]});"
                     " document.querySelector('.tool').open = true" % PNG)
            await asyncio.sleep(0.1)
            th = await js("(() => {"
                          " const t = document.querySelector('.toolimgs .tim');"
                          " return [document.querySelectorAll('.toolimgs .tim')"
                          ".length, t ? t.src.startsWith("
                          "'data:image/png;base64,') : false,"
                          "  getComputedStyle(t).cursor];})()")
            print("  miniatura: n=%s dataURI=%s cursor=%s" % tuple(th))
            checks += [
                ("la caja de la herramienta pinta la miniatura",
                 th[0] == 1 and th[1] is True),
                ("con cursor de ampliar", "zoom" in (th[2] or "")),
            ]

            # al pulsarla, se abre el lightbox con esa imagen
            lb0 = await js("$('#lightbox').hidden")
            await js("document.querySelector('.toolimgs .tim').click()")
            await asyncio.sleep(0.1)
            lb = await js("[$('#lightbox').hidden,"
                          " $('#lightbox').classList.contains('open'),"
                          " $('#lightbox img').src.startsWith("
                          "'data:image/png;base64,')]")
            print("  lightbox: antes_oculto=%s -> oculto=%s open=%s img=%s"
                  % (lb0, lb[0], lb[1], lb[2]))
            checks += [
                ("empieza oculto", lb0 is True),
                ("al pulsar la miniatura se abre a pantalla",
                 lb[0] is False and lb[1] is True and lb[2] is True),
            ]

            # la imagen deja el gesto al JS (pinch-zoom manual)
            ta = await js("getComputedStyle($('#lightbox img')).touchAction")
            checks.append(("la imagen deja el gesto al JS (touch-action none)",
                           ta == "none"))

            # el boton X lo cierra (en movil, tocar fuera no cierra)
            xok = await js("!!$('#lbClose') && $('#lbClose').children.length > 0")
            await js("$('#lbClose').click()")
            await asyncio.sleep(0.25)
            closed = await js("$('#lightbox').hidden")
            print("  X existe=%s -> cierra=%s" % (xok, closed))
            checks += [
                ("hay boton X para cerrar", xok is True),
                ("la X cierra el lightbox", closed is True),
            ]

            # arrastrar abajo cierra, y al soltar la imagen NO salta al centro
            # (ese salto seco era el glitch): debe seguir desplazada abajo
            await js("document.querySelector('.toolimgs .tim').click()")
            await asyncio.sleep(0.1)
            # el inline es determinista (no depende del frame de la transicion):
            # tras soltar debe quedar translateY grande (desliza), no 0 (glitch)
            tr = await js("(() => {"
                          " const lb = $('#lightbox');"
                          " const mk = (x,y) => new Touch({identifier:1,"
                          "  target:lb, clientX:x, clientY:y});"
                          " const ev = (ty,t) => lb.dispatchEvent("
                          "  new TouchEvent(ty, {touches: ty==='touchend'?[]:[t],"
                          "  changedTouches:[t], bubbles:true, cancelable:true}));"
                          " ev('touchstart', mk(200,100));"
                          " ev('touchmove',  mk(200,320));"
                          " ev('touchend',   mk(200,320));"
                          " return lb.querySelector('img').style.transform;})()")
            m = re.search(r"translateY\((\d+(?:\.\d+)?)px\)", tr or "")
            ty = float(m.group(1)) if m else -1
            await asyncio.sleep(0.3)
            gone = await js("$('#lightbox').hidden")
            print("  swipe-down: transform=%r translateY=%s -> oculto=%s"
                  % (tr, ty, gone))
            checks += [
                ("al soltar la imagen desliza abajo, no salta al centro",
                 ty > 90),
                ("y el arrastre abajo cierra", gone is True),
            ]

            # un mimeType no-imagen no se pinta
            await js("feed.innerHTML=''; nodes.clear();"
                     " render({id:2, kind:'tool', name:'read', status:'done',"
                     " args:{path:'x'}, output:'x',"
                     " images:[{type:'image', data:'AAAA',"
                     " mimeType:'text/html'}]});"
                     " document.querySelector('.tool').open = true")
            await asyncio.sleep(0.1)
            noimg = await js("document.querySelectorAll('.toolimgs .tim').length")
            print("  no-imagen: tim=%s" % noimg)
            checks.append(("un mimeType no-imagen no se pinta", noimg == 0))

            # en un tramo plegado (lo normal en vivo y en el historial): la
            # imagen sale FUERA del pliegue, bajo la fila, y dentro no se repite
            await js("feed.innerHTML=''; nodes.clear();"
                     " render({id:3, kind:'tool', name:'bash', status:'done',"
                     " args:{command:'shot.py'}, output:'ok'});"
                     " render({id:4, kind:'tool', name:'read', status:'done',"
                     " args:{path:'frame.png'}, output:'Read image file',"
                     " images:[{type:'image', data:'%s',"
                     " mimeType:'image/png'}]});"
                     " groupToolRun(false);"
                     " render({id:5, kind:'assistant', streaming:false,"
                     " text:'Sale una cinematica.'})" % PNG)
            await asyncio.sleep(0.2)
            g = await js("(() => { const g = $('.toolgroup'),"
                         " s = g && g.querySelector(':scope > .gimgs'),"
                         " im = s && s.querySelector('.tim'),"
                         " hd = g.querySelector('.ghead').getBoundingClientRect(),"
                         " r = im && im.getBoundingClientRect(),"
                         " inner = g.querySelector('.gbody .cout.timgs');"
                         " return {collapsed: g.classList.contains('collapsed'),"
                         " n: s ? s.querySelectorAll('.tim').length : 0,"
                         " visible: !!r && r.height > 0,"
                         " square: !!r && Math.abs(r.width - r.height) < 1"
                         "  && r.height <= 130"
                         "  && getComputedStyle(im).objectFit === 'cover',"
                         " below: !!r && r.top >= hd.bottom - 1,"
                         " innerHidden: !inner ||"
                         "  getComputedStyle(inner).display === 'none',"
                         " beforeText: g.nextElementSibling &&"
                         "  g.nextElementSibling.textContent.includes('cinematica')};"
                         " })()")
            print("  tramo plegado:", g)
            checks += [
                ("tramo plegado: la imagen se ve sin desplegar",
                 g["collapsed"] is True and g["n"] == 1 and g["visible"]),
                ("va bajo la fila del tramo y antes del texto",
                 g["below"] and g["beforeText"]),
                ("dentro del tramo no se repite", g["innerHidden"]),
                ("miniatura cuadrada recortada, sin estirar el chat",
                 g["square"]),
            ]
            await js("$('#lightbox').hidden = true;"
                     " $('.toolgroup > .gimgs .tim').click()")
            await asyncio.sleep(0.15)
            lbg = await js("!$('#lightbox').hidden")
            checks.append(("tocarla la abre a pantalla", lbg is True))

            checks.append(("sin errores de consola", not p.problems))
    return checks


async def main():
    checks = await passthrough()
    checks += await in_page()
    checks += await big_image()
    return checks


raise SystemExit(report(asyncio.run(main())))
