"""Modo suave (v0.144.0), port del de Android. Un frente avanza a velocidad
continua por lo recibido; lo de delante no se ve y los 24 caracteres de
detras funden. Se mide con deltas reales por el manejador del socket:

- el frente nunca retrocede ni salta (no reempieza en cada delta);
- va unos 0,25 s por detras de lo que llega, a 200 c/s y a 40 c/s;
- borde de fundido de 24 por bloque (3-4 palabras): lo ya escrito, al 100 %;
- la vineta de un item sale con su primera letra, no antes;
- la altura crece con muelle: sin saltos de una linea entera por frame;
- al acabar el turno sigue hasta fundir lo ultimo y deja la burbuja final.
"""
import asyncio
import json

from harness import Bridge, FakeProject, Page, report

TEXT = ("Primero un parrafo de prosa normal que ocupa un par de lineas en el "
        "movil, con `codigo` en linea por medio.\n\n"
        "- uno de la lista\n- dos de la lista\n- tres de la lista\n\n"
        "Y un cierre con bastante texto para que el frente tenga que "
        "recorrer varias lineas mientras sigue llegando el resto.")

RUN = r"""(async (text, cps, id) => {
  const feedMsg = m => ws.onmessage({data: JSON.stringify(m)});
  feed.innerHTML = ''; nodes.clear();
  feedMsg({type: 'item', item: {id, kind: 'assistant', streaming: true, text: ''}});
  const el = nodes.get(id), S = [];
  let sent = 0, done = false, t0 = performance.now();
  const tick = () => {
    const it = el.__item, s = it && it._sm, body = el.querySelector('[data-body]');
    if(s && body){
      const mids = [...body.querySelectorAll('.rv')]
        .filter(x => +x.style.opacity > 0 && +x.style.opacity < 1)
        .reduce((n, x) => n + x.textContent.length, 0);
      const lis = [...body.querySelectorAll('li')];
      S.push({t: performance.now() - t0, len: s.total, front: s.front,
        rate: s.rate, h: parseFloat(el.style.height) || 0, nat: body.offsetHeight,
        mids, firstRv: !!(body.firstElementChild && body.firstElementChild.querySelector('.rv')),
        li: lis.map(l => [getComputedStyle(l).display, l.textContent.length > 0,
                          !!l.querySelector('.rv')]),
        codebg: (body.querySelector('p code') || {style: {}}).style.background || ''});
    }
    if(!done) requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
  // deltas cada 50 ms al ritmo pedido
  const per = Math.max(1, Math.round(cps / 20));
  while(sent < text.length){
    await new Promise(r => setTimeout(r, 50));
    const d = text.slice(sent, sent + per); sent += d.length;
    feedMsg({type: 'delta', id, delta: d});
  }
  const tEnd = performance.now() - t0;
  feedMsg({type: 'patch', id, fields: {streaming: false, text}});
  const after = revealing.has(el);
  const w0 = performance.now();
  while(revealing.has(el) && performance.now() - w0 < 3000)
    await new Promise(r => setTimeout(r, 20));
  const tail = performance.now() - w0;
  await new Promise(r => setTimeout(r, 100));
  done = true;
  return {S, tEnd, after, tail, final: {rv: el.querySelectorAll('.rv').length,
    h: el.style.height, text: el.querySelector('.said').textContent.includes('cierre')}};
})"""


def steps(S):
    f = [x["front"] for x in S]
    d = [b - a for a, b in zip(f, f[1:])]
    return f, d


async def main():
    checks = []
    with Bridge(), FakeProject():
        async with Page(port=9331, mobile=True, width=390, height=844) as p:
            js = p.js
            await p.go()
            await asyncio.sleep(0.8)
            await js("setMotion('smooth')")
            for cps, id_ in ((200, 9001), (40, 9002)):
                txt = TEXT if cps == 200 else TEXT[:260]
                r = await js(RUN + "(%s, %d, %d)" % (json.dumps(txt), cps, id_))
                S = [x for x in r["S"] if x["t"] < r["tEnd"]]
                f, d = steps(r["S"])
                mid = S[len(S) // 3:]
                # retraso en segundos: lo que falta / ritmo
                lags = [(x["len"] - x["front"]) / max(x["rate"], 1) for x in mid]
                lag = sorted(lags)[len(lags) // 2] if lags else 0
                back = min(d) if d else 0
                pos = sorted(x for x in d if x > 0)
                big = max(pos) if pos else 0
                med = pos[len(pos) // 2] if pos else 1
                hs = [x["h"] for x in r["S"] if x["h"]]
                hj = max((abs(b - a) for a, b in zip(hs, hs[1:])), default=0)
                print(f"  {cps} c/s: frames {len(r['S'])} retraso {lag:.2f} s "
                      f"paso max {big:.1f} mediana {med:.1f} retroceso {back:.2f} "
                      f"salto alto {hj:.1f}px mids max {max(x['mids'] for x in r['S'])} "
                      f"cola {r['tail']:.0f} ms final {r['final']}")
                checks += [
                    (f"{cps} c/s: el frente nunca retrocede", back >= -1e-6),
                    (f"{cps} c/s: sin tirones (paso max < 4x la mediana)", big < 4 * med + 1),
                    (f"{cps} c/s: unos 0,25 s por detras de lo que llega", 0.1 <= lag <= 0.5),
                    # 24 por bloque; al cruzar de un bloque a otro suman unos pocos
                    (f"{cps} c/s: borde de fundido estrecho (<= 30 c, 3-4 palabras)",
                     max(x["mids"] for x in r["S"]) <= 30),
                    (f"{cps} c/s: la altura crece con muelle (< 8 px por frame)", hj < 8),
                    (f"{cps} c/s: al acabar sigue fundiendo y cierra en < 1,5 s",
                     r["after"] and r["tail"] < 1500),
                    (f"{cps} c/s: burbuja final sin spans ni alto fijo",
                     r["final"]["rv"] == 0 and r["final"]["h"] == "" and r["final"]["text"]),
                ]
                if cps == 200:
                    late = [x for x in S if x["front"] > 200]
                    checks.append(("lo ya escrito queda al 100 % (primer parrafo sin fundido)",
                                   late and not any(x["firstRv"] for x in late)))
                    hid = any(any(d_ == "none" for d_, _, _ in x["li"]) for x in S)
                    checks.append(("items de lista aun no alcanzados: ocultos", hid))
                    checks.append(("el recuadro del codigo en linea llega hasta el frente",
                                   any("linear-gradient" in x["codebg"]
                                       or x["codebg"] == "transparent" for x in S)))
    return checks


if __name__ == "__main__":
    raise SystemExit(report(asyncio.run(main())))
