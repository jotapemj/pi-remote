"""Visuales (v0.143.0). Con el interruptor, pi arranca con -e visuals.ts
(una linea en el prompt, sin herramienta) y el chat pinta cada ```svg.

- apagado por defecto: pi sin la extension y el svg se ve como codigo;
- encendido: el puente lo guarda y el pi siguiente carga la extension;
- el dibujo se ve (pixel), escala por viewBox y sigue al tema (currentColor);
- lista blanca: fuera script, style, foreignObject, enlaces, on* y url()
  externos; los id llevan prefijo y sus url(#id) lo siguen;
- un svg roto se queda en codigo; mientras llega, barras y no <svg crudo;
- copiar copia el fuente.
"""
import asyncio
import json
import os

from harness import Bridge, FakeProject, Page, report


async def until(js, cond, t=10.0):
    end = asyncio.get_event_loop().time() + t
    while asyncio.get_event_loop().time() < end:
        if await js(cond):
            return True
        await asyncio.sleep(0.15)
    return False

GOOD = ('<svg viewBox="0 0 200 100" xmlns="http://www.w3.org/2000/svg">'
        '<defs><marker id="a" markerWidth="6" markerHeight="6" refX="3" refY="3">'
        '<path d="M0,0 L6,3 L0,6z" fill="currentColor"/></marker></defs>'
        '<rect x="10" y="10" width="180" height="80" rx="8" fill="none"'
        ' stroke="currentColor" stroke-width="4"/>'
        '<line x1="20" y1="50" x2="150" y2="50" stroke="currentColor"'
        ' marker-end="url(#a)"/>'
        '<text x="100" y="40" fill="currentColor" text-anchor="middle">Mando</text></svg>')
EVIL = ('<svg viewBox="0 0 100 100" onload="window.__pwn=1">'
        '<script>window.__pwn=2</script><style>body{display:none}</style>'
        '<foreignObject><div>x</div></foreignObject>'
        '<a href="javascript:window.__pwn=3"><rect width="10" height="10"/></a>'
        '<rect width="50" height="50" fill="url(http://evil.example/x)"'
        ' onclick="window.__pwn=4"/><circle cx="70" cy="70" r="20"/></svg>')

RENDER = """((text, streaming) => {
  feed.innerHTML = ''; nodes.clear();
  render({id: 1, kind: 'assistant', streaming, text});
  const said = document.querySelector('.said'), v = said.querySelector('.svgv');
  const svg = v && v.querySelector('svg');
  const r = svg ? svg.getBoundingClientRect() : null;
  return {svg: !!svg, code: !!said.querySelector('.cwrap pre'),
    skel: !!said.querySelector('.tskel'), raw: said.textContent.includes('<svg'),
    w: r ? Math.round(r.width) : 0, h: r ? Math.round(r.height) : 0,
    html: svg ? svg.outerHTML : '', src: v ? v.querySelector('code').textContent : '',
    ink: svg ? getComputedStyle(svg.querySelector('rect') || svg).stroke : '',
    page: getComputedStyle(said).color};
})"""


async def main():
    checks = []
    with Bridge(), FakeProject() as proj:
        async with Page(collect_errors=True) as p:
            js = p.js
            await p.go()
            await asyncio.sleep(0.8)
            await js("setLang('es'); send({type:'open_project', path:%s})"
                     % json.dumps(proj.path))
            await until(js, "state.cwd && !state.loading")
            off = await js("[state.visuals, state.visualsLive]")
            msg = "Botonera:\n\n```svg\n" + GOOD + "\n```\n\nFin."
            s0 = await js(RENDER + "(%s, false)" % json.dumps(msg))

            # interruptor en Funciones, con su dialogo
            await js("menuSheet(); goPage('functions')")
            await asyncio.sleep(0.6)
            sw0 = await js("$('#visualsSw').getAttribute('aria-checked')")
            await js("$('#visualsSw').click()")
            await asyncio.sleep(0.3)
            dlg = await js("[$('#modalTitle').textContent, $('#modalBody').textContent,"
                           " $('#modalOk').textContent]")
            await js("$('#modalOk').click()")
            on = await until(js, "state.visuals === true", 4)
            await js("$('#sheet').classList.remove('open');"
                     " send({type:'open_project', path:%s})"
                     % json.dumps(os.path.dirname(proj.path)))
            live = await until(js, "state.visualsLive === true", 8)
            print("  interruptor:", off, sw0, dlg, on, live)
            checks += [
                ("apagado por defecto: sin extension y el svg como codigo",
                 off == [False, False] and sw0 == "false"
                 and s0["code"] and not s0["svg"]),
                ("el dialogo dice que no anade herramienta",
                 dlg[0] == "Visuales" and "No añade ninguna herramienta" in dlg[1]
                 and dlg[2] == "Activar"),
                ("encendido, el puente lo guarda", on),
                ("y el pi siguiente arranca con visuals.ts", live),
            ]

            s = await js(RENDER + "(%s, false)" % json.dumps(msg))
            if os.environ.get("PI_SHOT"):
                await p.shot(os.path.join(os.environ["PI_SHOT"], "visuals.png"))
            print("  dibujo:", {k: s[k] for k in ("svg", "w", "h", "ink", "page")})
            checks += [
                ("encendido: dibujo, no codigo", s["svg"] and not s["code"]),
                ("se ve y escala por viewBox (2:1, como mucho 200 px)",
                 150 <= s["w"] <= 200 and abs(s["w"] - 2 * s["h"]) <= 2),
                ("currentColor sigue a la tinta del tema", s["ink"] == s["page"]),
                ("id con prefijo y su url(#id) lo sigue",
                 'id="a"' not in s["html"]
                 and any(f'id="{x}"' in s["html"] and f'url(#{x})' in s["html"]
                         for x in __import__("re").findall(r'id="(v\d+-a)"', s["html"]))),
                ("copiar lleva el fuente", s["src"] == GOOD),
            ]

            e = await js(RENDER + "(%s, false)" % json.dumps("```svg\n" + EVIL + "\n```"))
            await asyncio.sleep(0.3)
            pwn = await js("window.__pwn || 0")
            low = e["html"].lower()
            vis = await js("getComputedStyle(document.body).display")
            print("  malo:", e["html"])
            checks += [
                ("lista blanca: fuera script, style, foreignObject y enlaces",
                 e["svg"] and not any(t in low for t in
                                      ("<script", "<style", "foreignobject", "<a ", "href"))),
                ("fuera on* y url() externos; lo bueno se queda",
                 "onload" not in low and "onclick" not in low and "evil" not in low
                 and "<circle" in low),
                ("nada se ejecuta ni toca la pagina", pwn == 0 and vis != "none"),
            ]

            b = await js(RENDER + "(%s, false)" % json.dumps("```svg\n<svg><rect></svg\n```"))
            st = await js(RENDER + "(%s, true)"
                          % json.dumps("Mira:\n\n```svg\n<svg viewBox=\"0 0 10 10\"><rect"))
            x = await js(RENDER + "(%s, false)"
                         % json.dumps("```xml\n" + GOOD + "\n```"))
            checks += [
                ("svg roto: se queda en codigo", b["code"] and not b["svg"]),
                ("mientras llega: barras, sin <svg crudo",
                 st["skel"] and not st["raw"] and not st["svg"]),
                ("```xml que empieza por <svg tambien se dibuja", x["svg"]),
            ]

            # modo Block: el svg trae lineas en blanco; nada de codigo a trozos
            part = ("Botonera:\n\n```svg\n<svg viewBox=\"0 0 10 10\">\n<!-- fondo -->\n"
                    "<rect width=\"10\" height=\"10\"/>\n\n<!-- mando -->\n<circle r=\"2\"/>\n\n<text>")
            blk = await js("""((text) => {
              const keep = motion; motion = 'block';
              feed.innerHTML = ''; nodes.clear();
              render({id: 2, kind: 'assistant', streaming: true, text});
              const el = nodes.get(2); renderBlock(el);
              const said = el.querySelector('.said');
              const r = {skel: !!said.querySelector('.tskel'),
                raw: /<svg|<rect|fondo|```/.test(said.textContent),
                prose: el.querySelectorAll('[data-body] > p').length === 1,
                html: el.querySelector('[data-body]').innerHTML.slice(0, 200)};
              motion = keep; return r; })(%s)""" % json.dumps(part))
            print("  block:", blk)
            checks.append(("modo Block: barras, ni ``` ni codigo del svg a trozos",
                           blk["skel"] and not blk["raw"] and blk["prose"]))

            # <style> del dibujo: a cada elemento, nunca a la pagina
            STY = ('<svg viewBox="0 0 100 40"><style>.btn{fill:#0f5c4a;stroke:#7fe0c0}'
                   ' .lbl{fill:#ffffff} body{display:none} rect.bad{fill:url(http://evil.example/a)}'
                   ' svg{font-size:9px}</style>'
                   '<rect class="btn" width="40" height="20"/>'
                   '<rect class="bad" x="50" width="40" height="20"/>'
                   '<text class="lbl" x="5" y="15">On</text></svg>')
            st2 = await js("""((text) => {
              feed.innerHTML = ''; nodes.clear();
              render({id: 3, kind: 'assistant', streaming: false, text});
              const svg = document.querySelector('.svgv svg');
              const [btn, bad] = svg.querySelectorAll('rect'), lbl = svg.querySelector('text');
              return {btn: getComputedStyle(btn).fill, stroke: getComputedStyle(btn).stroke,
                lbl: getComputedStyle(lbl).fill, bad: getComputedStyle(bad).fill,
                html: svg.outerHTML, styles: document.querySelectorAll('.said style').length,
                body: getComputedStyle(document.body).display};
            })(%s)""" % json.dumps("```svg\n" + STY + "\n```"))
            print("  style:", {k: v for k, v in st2.items() if k != "html"})
            checks += [
                ("las clases del <style> pintan sus elementos (no negro)",
                 st2["btn"] == "rgb(15, 92, 74)" and st2["stroke"] == "rgb(127, 224, 192)"
                 and st2["lbl"] == "rgb(255, 255, 255)"),
                ("el <style> no entra en la pagina ni la toca",
                 st2["styles"] == 0 and st2["body"] != "none"),
                ("una regla con url() externo no pasa",
                 "evil" not in st2["html"].lower()),
            ]
            # reabrir: el snapshot pinta los items ANTES de asignar el state
            # (visuals aun false); al llegar el estado, los dibujos vuelven
            ro = await js("""((text) => {
              const keep = state;
              state = Object.assign({}, keep, {visuals: false}); visualsSync();
              feed.innerHTML = ''; nodes.clear();
              ws.onmessage({data: JSON.stringify({type: 'snapshot', cwd: CWD,
                items: [{id: 50, kind: 'assistant', text}],
                state: Object.assign({}, keep, {visuals: true})})});
              const r = {svg: !!document.querySelector('.svgv svg'),
                         code: !!document.querySelector('.cwrap pre')};
              return r; })(%s)""" % json.dumps(msg))
            print("  reabrir:", ro)
            checks.append(("al reabrir, los dibujos se pintan (no codigo)",
                           ro["svg"] and not ro["code"]))
            checks.append(("sin errores en la pagina", not p.problems))
            if p.problems:
                print("  problemas:", p.problems)
    return checks


if __name__ == "__main__":
    raise SystemExit(report(asyncio.run(main())))
