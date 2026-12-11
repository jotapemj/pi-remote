"""Saludo de la sesion vacia (v0.137.0), como la app Android:

- con proyecto y el chat vacio: cubo ambar de 40 px encima, a 16 px, y una
  sola linea de 21/27 px en Source Serif a 400 (sea cual sea la fuente del
  chat) y color tinta; centrado, 40 px sobre el centro, margen lateral 28;
- entra con fundido y subida (greetIn, 520 ms);
- franjas 6-12 / 12-20 / 20-24 / 0-6 y fuentes: dia de la semana, fin de
  semana y saludo clasico, con sus porcentajes;
- nunca repite seguido el saludo;
- se va al llegar un mensaje; sesion nueva y volver a primer plano: otro.
"""
import asyncio
import json

from harness import Bridge, FakeProject, Page, report

LOOK = """(() => {
  const g = $('#greet');
  if(!g) return null;
  const cs = e => getComputedStyle(e);
  const cube = g.querySelector('.cubemask'), line = g.querySelector('.gl span:last-child');
  const cr = cube.getBoundingClientRect(), lr = line.getBoundingClientRect();
  const m = main.getBoundingClientRect();
  return {shown: cs(g).display !== 'none' && lr.width > 0,
          cube: [Math.round(cr.width), Math.round(cr.height), cs(cube).color],
          gap: Math.round(lr.top - cr.bottom), above: cr.bottom <= lr.top,
          line: [line.textContent, cs(line).fontSize, cs(line).lineHeight,
                 cs(line).fontWeight, cs(line).color, cs(line).fontFamily],
          sub: !!g.querySelector('p'),
          anim: cs(g.firstElementChild).animationName,
          dur: cs(g.firstElementChild).animationDuration,
          center: Math.abs((lr.left + lr.width / 2) - (m.left + m.width / 2)) < 2,
          lift: Math.round((m.top + m.height / 2) - (cr.top + lr.bottom) / 2),
          side: Math.round(g.getBoundingClientRect().left - m.left)};
})()"""

# fuentes por franja con Date y Math.random fijados (getDay: 0 = domingo)
SRC = """((y, mo, d, h, rolls) => {
  const RD = Date, RR = Math.random;
  window.Date = class extends RD { constructor(...a){ super(...(a.length ? a : [y, mo, d, h, 0])); } };
  let i = 0; Math.random = () => rolls[i++ % rolls.length];
  greetLast = '';
  try { return greetPick(); } finally { window.Date = RD; Math.random = RR; }
})"""

COLOR = """(v => { const s = document.createElement('span'); s.style.color = v;
  document.body.appendChild(s); const c = getComputedStyle(s).color; s.remove(); return c; })"""

async def main():
    checks = []
    with Bridge(), FakeProject() as proj:
        async with Page(port=9338) as p:
            js = p.js
            await p.go()
            await js("setLang('es'); localStorage.setItem('pi.font', 'jakarta')")
            await js("send({type:'open_project', path:%s})" % json.dumps(proj.path))
            for _ in range(40):
                if await js("!!state.cwd && !$('#spin')"):
                    break
                await asyncio.sleep(0.25)
            await asyncio.sleep(1.5)
            # sesion vacia (fake_pi no vacia la suya): chat sin nada y sin telon
            await js("feed.innerHTML = ''; nodes.clear();"
                     " const sp = $('#spin'); if(sp) sp.remove(); greet(true)")
            await asyncio.sleep(0.8)           # fin de la entrada (520 ms)
            g = await js(LOOK)
            print("   saludo:", g)
            amber = await js(COLOR + "('var(--amber)')")
            ink = await js(COLOR + "('var(--ink)')")
            checks += [
                ("la sesion vacia saluda, centrado", bool(g and g["shown"] and g["center"])),
                ("cubo de 40 px en ambar, encima del saludo",
                 g["cube"][:2] == [40, 40] and g["cube"][2] == amber and g["above"]),
                ("a 16 px del texto", g["gap"] == 16),
                ("saludo 21/27 px, peso 400, color tinta",
                 g["line"][1:5] == ["21px", "27px", "400", ink]),
                ("en Source Serif aunque el chat use otra",
                 g["line"][5].startswith('"Source Serif 4"')),
                ("una sola linea, sin subtitulo", g["sub"] is False),
                ("40 px sobre el centro del chat", abs(g["lift"] - 40) <= 1),
                ("margen lateral de 28 px", g["side"] == 28),
                ("entra con fundido y subida (520 ms)",
                 g["anim"] == "greetIn" and g["dur"] == "0.52s"),
                ("textos del idioma activo",
                 await js("Object.values(GREET.es).flat(2).includes(%s)"
                          % json.dumps(g["line"][0]))),
            ]
            # fuentes por franja (2026-12-07 es lunes; 12 sabado; 11 viernes)
            run = lambda *a: js("(%s)(%s)" % (SRC, ",".join(json.dumps(x) for x in a)))
            G = await js("GREET.es")
            for k, v in [("morning", "¡Buenos días!"), ("afternoon", "Buenas tardes"),
                         ("evening", "Buenas noches"), ("late", "¿Trasnochando?")]:
                checks.append(("clasico de %s: %s" % (k, v), G[k][0] == v))
            day_mon = await run(2026, 11, 7, 9, [0.10, 0.0])         # 10 < 40: dia
            band_mon = await run(2026, 11, 7, 9, [0.90, 0.10])       # banda, clasico
            var_mon = await run(2026, 11, 7, 9, [0.90, 0.90, 0.0])   # banda, variante
            wk_sat = await run(2026, 11, 12, 15, [0.20, 0.0])        # tarde finde 20 < 35
            day_aft = await run(2026, 11, 7, 15, [0.80, 0.0])        # tarde 80 >= 75: dia
            fri_eve = await run(2026, 11, 11, 21, [0.10, 0.0])       # viernes noche: dia
            wk_eve = await run(2026, 11, 13, 21, [0.10, 0.0])        # domingo noche: finde
            late = await run(2026, 11, 12, 3, [0.10, 0.10])          # madrugada: banda
            print("   lunes 9h:", day_mon, "|", band_mon, "|", var_mon)
            print("   sab 15h:", wk_sat, " lun 15h:", day_aft, " vie 21h:", fri_eve,
                  " dom 21h:", wk_eve, " 3h:", late)
            checks += [
                ("manana: 40 % la frase del dia", day_mon in G["day"][1]),
                ("el resto, la de manana (el clasico el 40 %)", band_mon == G["morning"][0]),
                ("y si no, una de las demas de manana", var_mon in G["morning"][1:]),
                ("tarde de finde: 35 % la de fin de semana", wk_sat in G["weekend"]),
                ("tarde cualquiera: 25 % la frase del dia", day_aft in G["day"][1]),
                ("viernes noche: 30 % la frase del dia", fri_eve in G["day"][5]),
                ("noche de finde: 25 % la de fin de semana", wk_eve in G["weekend"]),
                ("madrugada: solo la de madrugada", late in G["late"]),
            ]

            rep = await js("""(() => { greetLast = ''; let prev = greetPick(), bad = 0;
              for(let i = 0; i < 200; i++){ const c = greetPick();
                if(c === prev) bad++; prev = c; }
              return bad; })()""")
            checks.append(("200 seguidos sin repetir el saludo", rep == 0))

            # volver a primer plano: otro saludo
            await js("greet(true)")            # greetLast vuelve a ser lo pintado
            before = await js("$('#greet').textContent")
            await js("document.dispatchEvent(new Event('visibilitychange'))")
            await asyncio.sleep(0.1)
            after = await js("$('#greet').textContent")
            checks.append(("al volver a primer plano, otro saludo", before != after))

            # un mensaje: fuera el saludo
            await js("render({id: 99901, kind: 'user', text: 'hola'})")
            await asyncio.sleep(0.1)
            gone = await js("getComputedStyle($('#greet')).display")
            checks.append(("con un mensaje en el chat no se ve", gone == "none"))
            await js("feed.innerHTML = ''; nodes.clear()")
    return checks


raise SystemExit(report(asyncio.run(main())))
