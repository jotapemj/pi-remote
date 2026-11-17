"""Animacion de generacion, modo "block": el texto no se muestra hasta que el
parrafo esta completo (hasta el ultimo doble salto de linea; al terminar el
mensaje, todo). Cada parrafo completo se teclea muy rapido (.typing mientras
dura, tope ~450 ms) y el parrafo en curso queda oculto. Se mide a mitad del
tecleado (texto parcial) y al acabar (texto entero, sin .typing).
"""
import asyncio
import json

from harness import Bridge, Page, report

BODY = ("(()=>{const b=nodes.get(5).querySelector('[data-body]');"
        "return {tc:b.textContent, n:b.children.length,"
        " typing:[...b.children].map(c=>c.classList.contains('typing'))};})()")


def send(o):
    return "ws.onmessage({data: %s})" % json.dumps(json.dumps(o))


async def main():
    checks = []
    with Bridge():
        async with Page(port=9410, collect_errors=True) as p:
            js = p.js
            await p.go()
            await asyncio.sleep(0.4)          # deja asentar el snapshot inicial
            await js("setMotion('block')")
            await js("state={running:true,waiting:false,alive:true,cwd:'C:/x',"
                     "sessionName:'s',model:'m',thinking:'x',context:null,"
                     "queue:{steering:[],followUp:[]},recent:[]};"
                     "feed.innerHTML=''; nodes.clear(); paint()")

            # el primer delta llega como item (asi lo emite el puente)
            await js(send({"type": "item", "item": {"id": 5, "kind": "assistant",
                     "text": "Hello ", "streaming": True}}))
            await asyncio.sleep(0.02)
            t1 = await js("(nodes.get(5)||{}).textContent||''")

            # mas texto del parrafo en curso, aun sin cerrar: sigue oculto
            await js(send({"type": "delta", "id": 5, "delta": "world."}))
            await asyncio.sleep(0.02)
            t2 = await js("(nodes.get(5)||{}).textContent||''")

            # cierra el parrafo con doble salto: empieza a teclearse
            long = " ".join(["palabra"] * 60)          # ~480 chars: tope de tiempo
            await js(send({"type": "delta", "id": 5, "delta": " " + long + "\n\n"}))
            await asyncio.sleep(0.12)
            mid = await js(BODY)
            await asyncio.sleep(0.6)
            r3 = await js(BODY)

            # segundo parrafo en curso: no se muestra hasta cerrarse
            await js(send({"type": "delta", "id": 5, "delta": "Second para "}))
            await js(send({"type": "delta", "id": 5, "delta": "here."}))
            await asyncio.sleep(0.02)
            t4 = await js("nodes.get(5).querySelector('[data-body]').textContent")

            # message_end: patch con el texto completo -> el 2o se teclea
            full = "Hello world. " + long + "\n\nSecond para here."
            await js(send({"type": "patch", "id": 5,
                     "fields": {"text": full, "streaming": False}}))
            await asyncio.sleep(0.03)
            r5a = await js(BODY)
            await asyncio.sleep(0.4)
            r5 = await js(BODY)

            print("  t1=%r t2=%r t4=%r" % (t1, t2, t4[:40]))
            for k, v in (("mid", mid), ("r3", r3), ("r5a", r5a), ("r5", r5)):
                print("  %s: n=%d typing=%s len=%d" % (k, v["n"], v["typing"], len(v["tc"])))
            checks += [
                ("parrafo en curso oculto tras el 1er delta", t1.strip() == ""),
                ("mas texto sin cerrar: sigue oculto", t2.strip() == ""),
                ("a mitad: se esta tecleando (texto parcial, .typing)",
                 mid["typing"] == [True] and mid["tc"].startswith("Hello")
                 and 10 < len(mid["tc"]) < len(r3["tc"])),
                ("acabado en <0.75 s: parrafo entero, sin .typing",
                 r3["tc"].strip().endswith("palabra") and r3["n"] == 1
                 and r3["typing"] == [False]),
                ("el 2o parrafo en curso no se muestra aun",
                 "Second" not in t4 and "Hello world." in t4),
                ("al cerrar: el ya visto entero, el nuevo tecleandose",
                 r5a["typing"] == [False, True]
                 and "Second para here." not in r5a["tc"]),
                ("message_end muestra los dos parrafos",
                 "Hello world." in r5["tc"] and "Second para here." in r5["tc"]
                 and r5["n"] == 2),
                ("y al acabar nada queda tecleando", r5["typing"] == [False, False]),
                ("sin errores de consola", not p.problems),
            ]
    return checks


raise SystemExit(report(asyncio.run(main())))
