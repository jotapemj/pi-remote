"""Enlace con el puente (v0.134.0). Android congela la PWA en segundo plano y
el socket muere; al volver no debe verse nada si reconecta rapido:

- reconectar a la misma conversacion no repinta: los nodos del chat son los
  mismos objetos DOM (marcados antes del corte), el titulo no cambia y la
  nube de "sin enlace" no llega a salir (corte < 1,5 s);
- al volver a primer plano se pregunta (ping): con pong no se toca nada; sin
  pong a tiempo se rehace el socket ya, tambien sin repintar;
- el snapshot se funde: lo cambiado se corrige, lo nuevo se anade al final,
  lo que ya no esta se va; otra sesion rehace entero;
- arrancando sin snapshot nunca dice "sin proyecto": mientras conecta, el
  titulo respira sin tope (ninguna tarjeta); solo si el socket cayo y van
  8 s, "Sin enlace" con reintento;
- con el puente caido sale una nube tachada roja antes del engranaje (la
  linea bajo el titulo sigue con el proyecto), el chat se atenua, y al
  volver la nube se va; enviar sin enlace no pierde el texto.
"""
import asyncio
import json
import os


def hexrgb(h):
    h = h.lstrip("#")
    return "rgb(%d, %d, %d)" % tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))

from harness import Bridge, FakeProject, Page, report

SHOT = os.environ.get("PI_SHOT")

MARK = """(() => { let n = 0;
  for(const el of nodes.values()){ el.__mark = 1; n++; }
  return n; })()"""
MARKED = """(() => { const v = [...nodes.values()];
  return {n: v.length, kept: v.filter(e => e.__mark).length,
          title: $('#title').textContent, ws: ws.__tag || null}; })()"""
CARD = """(() => {
              const keep = {firstSnap, state, linkDownAt, linkFails};
              firstSnap = true; state = {}; feed.innerHTML = ''; nodes.clear();
              const sp = $('#spin'); if(sp) sp.remove();   // el titulo respirando la tapa a proposito
              const at = (ms, f) => { linkDownAt = Date.now() - ms; linkFails = f; emptyState(false);
                                 const el = $('#nostate'); return el ? el.textContent : null; };
              const r = {slow: at(20000, 0), early: at(2000, 1), off: at(9000, 1)};
              if(window.__keepCard) return r;
              firstSnap = keep.firstSnap; state = keep.state; linkDownAt = keep.linkDownAt;
              linkFails = keep.linkFails;
              const el = $('#nostate'); if(el) el.remove();
              return r; })()"""

LINK = """(() => ({pill: !$('#linkCloud').hidden && !!$('#linkCloud svg'),
  cloudColor: getComputedStyle($('#linkCloud')).color,
  coral: getComputedStyle(document.documentElement).getPropertyValue('--coral').trim(),
  label: $('#linkCloud').getAttribute('aria-label'),
  beforeGear: $('#linkCloud').nextElementSibling === $('#menuBtn'),
  offline: document.body.classList.contains('offline'),
  text: $('#sub').textContent, color: getComputedStyle($('#sub')).color}))()"""

# snapshot simulado de la misma conversacion
SNAP = """((items) => {
  ws.onmessage({data: JSON.stringify({type:'snapshot', items,
    state: Object.assign({}, state), cwd: CWD})});
  return [...nodes.values()].map(e => [e.__item.id, e.__item.text, !!e.__mark]);
})"""


async def wait_for(p, expr, secs=8.0):
    for _ in range(int(secs / 0.2)):
        if await p.js(expr):
            return True
        await asyncio.sleep(0.2)
    return False


async def stable(p, quiet=1.5):
    """Espera a que el turno del fake deje de producir items."""
    last, still = -1, 0.0
    while still < quiet:
        n = await p.js("nodes.size + ':' + state.running")
        still = still + 0.25 if n == last else 0.0
        last = n
        await asyncio.sleep(0.25)


async def main():
    checks = []
    with Bridge() as br, FakeProject() as proj:
        async with Page() as p:
            await p.go()
            await asyncio.sleep(0.8)
            await p.js("setLang('es')")
            await p.js("send({type:'open_project', path:%s})" % json.dumps(str(proj.dir)))
            await wait_for(p, "!!state.cwd")
            await p.js("send({type:'prompt', message:'hola'})")
            await wait_for(p, "[...nodes.values()].some(e => e.__item.kind === 'assistant') && !state.running")
            await stable(p)

            # --- corte y vuelta rapida: sin repintar, sin pastilla
            n = await p.js(MARK)
            before = await p.js(MARKED)
            await p.js("""(() => { window.__seen = false;
              window.__probe = setInterval(() => { if(!$('#linkCloud').hidden
                || document.body.classList.contains('offline')) __seen = true; }, 50);
              ws.__tag = 'viejo'; ws.close(); })()""")
            back = await wait_for(p, "ws.readyState === 1 && !ws.__tag && linkDownAt === 0")
            await asyncio.sleep(0.4)
            after = await p.js(MARKED)
            seen = await p.js("(clearInterval(__probe), __seen)")
            print("   corte:", n, before, after, "pastilla vista:", seen)
            checks += [
                ("hay chat que conservar", n >= 2),
                ("tras el corte vuelve a conectar solo", back),
                ("reconectar no repinta: los mismos nodos", after["n"] == n and after["kept"] == n),
                ("el titulo no cambia (antes ponia reconectando)", after["title"] == before["title"]),
                ("un corte corto no ensena la pastilla ni atenua", seen is False),
            ]

            # --- volver a primer plano con el socket vivo: pong, nada cambia
            await p.js("ws.__tag = 'vivo'; checkLink()")
            await asyncio.sleep(2.2)
            live = await p.js(MARKED)
            checks.append(("al volver con socket vivo, el pong lo deja igual",
                           live["ws"] == "vivo" and live["kept"] == n))

            # --- socket zombi: el ping no sale, sin pong se rehace ya
            await p.js("ws.__tag = 'zombi'; ws.send = () => {}; checkLink()")
            relinked = await wait_for(p, "ws.readyState === 1 && !ws.__tag && linkDownAt === 0", 6)
            await asyncio.sleep(0.4)
            z = await p.js(MARKED)
            print("   zombi:", z)
            checks += [
                ("socket zombi: sin pong se reconecta en el acto", relinked),
                ("y tampoco repinta", z["n"] == n and z["kept"] == n),
            ]

            # --- al volver, un intento colgado "conectando" (de un reintento en
            # segundo plano) no se espera: uno nuevo ya; y el contador no
            # arrastra el rato que la app estuvo fuera
            await p.js("""(() => { ws.onopen = ws.onclose = ws.onmessage = null; ws.close();
              ws = {readyState: 0, close(){}, send(){}, __tag: 'colgado'};
              linkDownAt = Date.now() - 120000; checkLink(); })()""")
            fresh = await p.js("({tag: ws.__tag || null, ms: linkMs()})")
            hung = await wait_for(p, "ws.readyState === 1 && linkDownAt === 0", 4)
            print("   colgado:", fresh, hung)
            checks += [
                ("al volver, un intento colgado se cambia por uno nuevo en el acto",
                 fresh["tag"] is None and hung),
                ("el contador no cuenta el rato en segundo plano", fresh["ms"] < 1000),
            ]
            # --- un intento que no abre en 3 s se tira y se reintenta
            await p.js("""(() => { const Real = WebSocket; let n = 0;
              window.__real = Real;
              window.WebSocket = function(u){ if(n++ === 0) return {readyState: 0, close(){}, send(){}};
                                               return new Real(u); };
              relink(); })()""")
            await asyncio.sleep(1.0)
            early = await p.js("ws.readyState")
            timed = await wait_for(p, "ws.readyState === 1 && linkDownAt === 0", 6)
            await p.js("window.WebSocket = __real")
            z2 = await p.js(MARKED)
            checks += [
                ("intento sin abrir: a los 3 s se reintenta solo", early == 0 and timed),
                ("y el chat sigue sin repintar", z2["kept"] == n),
            ]

            # --- fusion del snapshot
            base = await p.js("[...nodes.values()].map(e => e.__item)")
            items = [dict(i) for i in base if i["id"] > 0]
            last = items[-1]
            changed = dict(last, text=(last.get("text") or "") + " corregido")
            nid = max(i["id"] for i in items) + 1
            new = {"id": nid, "kind": "assistant", "text": "nuevo", "t": last.get("t", 0)}
            r = await p.js(SNAP + "(%s)" % json.dumps(items[:-1] + [changed, new]))
            print("   fusion:", r)
            checks += [
                ("fusion: lo cambiado se corrige en su nodo",
                 any(x[0] == last["id"] and x[1].endswith("corregido") and x[2] for x in r)),
                ("fusion: lo nuevo entra al final", r[-1][0] == nid and r[-1][1] == "nuevo"),
                ("fusion: lo demas intacto", all(x[2] for x in r[:-1])),
            ]
            r = await p.js(SNAP + "(%s)" % json.dumps([i for i in items if i["id"] != items[0]["id"]]
                                                       + [changed, new]))
            checks.append(("fusion: lo que ya no esta se va",
                           items[0]["id"] not in [x[0] for x in r]))
            other = await p.js("""((items) => {
              const st = Object.assign({}, state, {sessionFile: 'otra.jsonl'});
              ws.onmessage({data: JSON.stringify({type:'snapshot', items, state: st, cwd: CWD})});
              return [...nodes.values()].some(e => e.__mark);
            })(%s)""" % json.dumps(items))
            checks.append(("otra sesion: se rehace entero", other is False))

            # --- tarjeta de arranque: nunca "sin proyecto" sin snapshot
            card = await p.js(CARD)
            print("   tarjeta:", card)
            if SHOT:                       # la tarjeta "sin enlace", pintada
                await p.js("window.__keepCard = 1")
                await p.js(CARD)
                await asyncio.sleep(0.4)
                await p.shot(SHOT.replace(".png", "_card.png"))
                await p.js("location.reload()")
                await asyncio.sleep(2.5)
            checks += [
                ("conectando sin fallos, aunque tarde 20 s: sin tarjeta (respira el titulo)",
                 card["slow"] is None),
                ("un fallo reciente aun no saca la tarjeta", card["early"] is None),
                ("sin respuesta a los 8 s: Sin enlace con reintento",
                 "Sin enlace" in (card["off"] or "") and "reintento" in (card["off"] or "")),
            ]

            # --- puente caido con el chat pintado
            br.proc.terminate()
            br.proc.wait(10)
            shown = await wait_for(p, "linkShown && !$('#linkCloud').hidden", 6)
            await asyncio.sleep(1.2)
            lk = await p.js(LINK)
            if SHOT:
                await p.shot(SHOT)
            kept = await p.js("box.value = 'no te pierdas'; submit(); box.value")
            print("   caido:", lk, "caja:", kept)
            checks += [
                ("puente caido: nube tachada antes del engranaje, 'Sin enlace'",
                 shown and lk["pill"] and lk["beforeGear"] and lk["label"] == "Sin enlace"),
                ("la nube en --coral; la linea sigue con el proyecto",
                 lk["cloudColor"] == hexrgb(lk["coral"])
                 and lk["text"].startswith("pi-probe-project")),
                ("y el chat atenuado", lk["offline"]),
                ("enviar sin enlace no pierde el texto", kept == "no te pierdas"),
            ]
            # al volver el enlace, la linea vuelve al nombre del proyecto
            await p.js("linkUp()")
            await asyncio.sleep(0.35)          # salida de la nube: 200 ms
            back = await p.js("""({cls: !$('#linkCloud').hidden, text: $('#sub').textContent,
                      off: document.body.classList.contains('offline')})""")
            print("   vuelta:", back)
            checks.append(("al volver, la nube se va y la linea sigue con el proyecto",
                           not back["cls"] and not back["off"]
                           and back["text"].startswith("pi-probe-project")))
            await p.drain(0.3)
    return checks


raise SystemExit(report(asyncio.run(main())))
