"""Cambios portados de la app Android (v0.143.0):

- fence abierto con el lenguaje a medias ("```s", "```sv"): barras ya;
- modo suave: el frente cuenta lo que se ve (el svg que llega vale 1) y, con
  barras al final, el parrafo previo termina de fundir y no parpadea;
- modo suave tambien en el razonamiento abierto;
- boton al final del razonamiento que lo pliega;
- el brillo de "Pensando" va de derecha a izquierda; el de las herramientas no;
- sugerencias: al enviar se pliegan y lo que llega espera a que acaben;
- copiar un dibujo: dialogo con codigo o PNG (2x el viewBox);
- lista numerada partida por lineas en blanco: cada trozo con su numero.
"""
import asyncio
import json

from harness import Bridge, FakeProject, Page, report

SVG = '<svg viewBox="0 0 200 100"><rect width="200" height="100" fill="currentColor"/></svg>'
BIG = ('<svg viewBox="0 0 200 100">'
       + ''.join('<rect x="%d" y="10" width="12" height="80" fill="currentColor"/>' % (i * 16)
                 for i in range(12)) + '</svg>')


async def main():
    checks = []
    with Bridge(), FakeProject():
        async with Page(collect_errors=True) as p:
            js = p.js
            await p.go()
            await asyncio.sleep(0.8)
            await js("setLang('es'); state.visuals = true")

            # 1. lenguaje a medias
            fence = await js("""(() => ['```', '```s', '```sv', '```svg', '```py', '```j']
              .map(f => mdLive('Mira:\\n\\n' + f, true).includes('tskel')))()""")
            print("  fence:", fence)
            checks.append(("```s y ```sv ya dan barras; ```py y ```j no",
                           fence == [True, True, True, True, False, False]))

            # 2-3. parrafo y luego un svg que llega: el parrafo acaba entero
            sv = await js(r"""(async () => {
              const feedMsg = m => ws.onmessage({data: JSON.stringify(m)});
              setMotion('smooth');
              feed.innerHTML = ''; nodes.clear();
              const para = 'Un parrafo previo con bastante texto para fundir antes del dibujo.';
              feedMsg({type: 'item', item: {id: 700, kind: 'assistant', streaming: true, text: ''}});
              const el = nodes.get(700);
              for(let i = 0; i < para.length; i += 8){
                feedMsg({type: 'delta', id: 700, delta: para.slice(i, i + 8)});
                await new Promise(r => setTimeout(r, 40));
              }
              const svg = '\n\n```svg\n' + %s;
              const seen = [];
              for(let i = 0; i < svg.length; i += 20){
                feedMsg({type: 'delta', id: 700, delta: svg.slice(i, i + 20)});
                await new Promise(r => setTimeout(r, 40));
                const p = el.querySelector('[data-body] > p');
                seen.push(p ? getComputedStyle(p).display : 'gone');
              }
              await new Promise(r => setTimeout(r, 1500));
              const p = el.querySelector('[data-body] > p');
              const r = {seen, rv: p ? p.querySelectorAll('.rv').length : -1,
                skel: !!el.querySelector('.tskel'),
                skelShown: el.querySelector('.tskel')
                  ? getComputedStyle(el.querySelector('.tskel')).display : '',
                total: el.__item._sm && el.__item._sm.total,
                raw: el.__item.text.length};
              feedMsg({type: 'delta', id: 700, delta: '\n```\n\nFin.'});
              feedMsg({type: 'patch', id: 700, fields: {streaming: false}});
              const w0 = performance.now();
              while(revealing.has(el) && performance.now() - w0 < 3000)
                await new Promise(r => setTimeout(r, 20));
              r.svgEnd = !!el.querySelector('.svgv svg');
              return r; })()""" % json.dumps(BIG))
            print("  svg en suave:", {k: v for k, v in sv.items() if k != "seen"},
                  "ocultos:", sv["seen"].count("none"))
            checks += [
                ("suave: el frente cuenta lo visible (svg que llega = 1, no su codigo)",
                 sv["total"] is not None and sv["total"] < 80 < sv["raw"]),
                ("suave: el parrafo previo no se oculta mientras llega el dibujo",
                 "none" not in sv["seen"][3:]),
                ("suave: con barras al final el parrafo termina de fundir",
                 sv["rv"] == 0 and sv["skel"] and sv["skelShown"] != "none"),
                ("suave: al cerrar, el dibujo", sv["svgEnd"]),
            ]

            # 5-7. razonamiento: suave si esta abierto, boton de cerrar, brillo
            th = await js(r"""(async () => {
              const feedMsg = m => ws.onmessage({data: JSON.stringify(m)});
              feed.innerHTML = ''; nodes.clear();
              feedMsg({type: 'item', item: {id: 800, kind: 'thinking', streaming: true, text: 'Miro '}});
              const el = nodes.get(800), d = el.querySelector('details.think');
              d.open = true;
              const txt = 'el fichero de configuracion y despues las pruebas una a una.';
              let rv = 0;
              for(let i = 0; i < txt.length; i += 6){
                feedMsg({type: 'delta', id: 800, delta: txt.slice(i, i + 6)});
                await new Promise(r => setTimeout(r, 40));
                rv = Math.max(rv, el.querySelectorAll('.tinn .rv').length);
              }
              const head = el.querySelector('.tinn').textContent.startsWith('Miro');
              const lab = getComputedStyle(el.querySelector('.tlabel')).animationName;
              const btn = el.querySelector('.tbody > .tclose');
              const aria = btn && btn.getAttribute('aria-label');
              btn.click();
              await new Promise(r => setTimeout(r, 450));
              const closed = !el.querySelector('details.think').open;
              // en un tramo de herramientas: pensando al reves, la herramienta no
              const a = stepNow({kind: 'thinking', streaming: true});
              const b = stepNow({kind: 'tool', name: 'bash', status: 'running', args: {command: 'ls'}});
              return {rv, head, lab, aria, closed,
                gThink: /class="shine rev"/.test(a), gTool: /shine/.test(b)}; })()""")
            print("  razonamiento:", th)
            checks += [
                ("razonamiento abierto: funde como la respuesta", th["rv"] > 0),
                ("lo que ya habia al abrir sale de golpe", th["head"]),
                ("pensando: brillo de derecha a izquierda", th["lab"] == "tshineR"),
                ("al final, boton que pliega el razonamiento",
                 th["aria"] == "Ocultar razonamiento" and th["closed"]),
                ("en el tramo: pensando al reves, la herramienta igual",
                 th["gThink"] and not th["gTool"]),
            ]

            # 9. al enviar, las sugerencias se pliegan antes del mensaje
            fo = await js(r"""(async () => {
              feed.innerHTML = ''; nodes.clear();
              render({id: 900, kind: 'assistant', streaming: false, text: 'Hecho.'});
              render({id: 901, kind: 'suggest', items: ['Uno', 'Dos', 'Tres']});
              sugFold();
              ws.onmessage({data: JSON.stringify({type: 'item',
                item: {id: 902, kind: 'user', text: 'Uno'}})});
              const during = {user: nodes.has(902), sug: !!feed.querySelector('.suggests')};
              await new Promise(r => setTimeout(r, 380));
              return {during, user: nodes.has(902), sug: !!feed.querySelector('.suggests')}; })()""")
            print("  plegado:", fo)
            checks.append(("sugerencias: se pliegan y despues entra el mensaje",
                           fo["during"] == {"user": False, "sug": True}
                           and fo["user"] and not fo["sug"]))

            # 10. copiar un dibujo: codigo o imagen
            cp = await js(r"""(async () => {
              feed.innerHTML = ''; nodes.clear();
              render({id: 950, kind: 'assistant', streaming: false, text: '```svg\n' + %s + '\n```'});
              navigator.clipboard.writeText = t => { window.__copied = t; return Promise.resolve(); };
              document.querySelector('.svgv .copyb').click();
              await new Promise(r => setTimeout(r, 300));
              const title = $('#modalTitle').textContent;
              const rows = [...document.querySelectorAll('#modalBody .mrow')].map(b => b.textContent);
              document.querySelector('#modalBody .mrow').click();
              await new Promise(r => setTimeout(r, 200));
              const blob = await svgPng(document.querySelector('.svgv svg'));
              const bmp = await createImageBitmap(blob);
              const c = new OffscreenCanvas(bmp.width, bmp.height), x = c.getContext('2d');
              x.drawImage(bmp, 0, 0);
              const px = [...x.getImageData(200, 100, 1, 1).data];
              const ink = getComputedStyle(document.querySelector('.svgv svg')).color;
              return {title, rows, copied: window.__copied, type: blob.type,
                w: bmp.width, h: bmp.height, px, ink}; })()""" % json.dumps(SVG))
            print("  copiar:", cp)
            checks += [
                ("copiar un dibujo: dialogo con codigo e imagen",
                 cp["title"] == "Copiar SVG" and cp["rows"] == ["Código SVG", "Imagen renderizada"]),
                ("codigo SVG: el fuente tal cual", cp["copied"] == SVG),
                ("imagen: PNG a 2x del viewBox con la tinta del tema",
                 cp["type"] == "image/png" and cp["w"] == 400 and cp["h"] == 200
                 and cp["px"][3] == 255
                 and "rgb(%d, %d, %d)" % tuple(cp["px"][:3]) == cp["ink"]),
            ]

            # 12. lista numerada con lineas en blanco
            ol = await js("""(() => { const d = document.createElement('div');
              d.innerHTML = md('1. uno\\n\\n2. dos\\n\\n3. tres');
              return [...d.querySelectorAll('ol')].map(o => o.start); })()""")
            print("  ol:", ol)
            checks.append(("lista numerada partida: 1, 2, 3 (no 1, 1, 1)", ol == [1, 2, 3]))
            checks.append(("sin errores en la pagina", not p.problems))
            if p.problems:
                print("  problemas:", p.problems)
    return checks


if __name__ == "__main__":
    raise SystemExit(report(asyncio.run(main())))
