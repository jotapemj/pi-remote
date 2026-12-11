"""Voz (lectura en alto, v0.124.0). Con PI_TTS_FAKE el puente simula la
instalacion (sin bajar 360 MB) y sintetiza un tono por frase, asi que se mide
todo el camino: pagina de Funciones, dialogo de descarga, progreso, play al
pie de la respuesta, reproduccion frase a frase y parar. Y el texto que se lee
(sin codigo, tablas ni rutas largas), contra pi_tts directamente.
"""
import asyncio
import json
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from harness import PORT, TOKEN, Bridge, Page, report

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pi_tts  # noqa: E402

TTS_DIR = Path(__file__).resolve().parent / "_tts_probe"
ANSWER = ("Primera frase de prueba, con una coma en medio para cortar. "
          "Segunda frase aqui.\n\n```python\nprint('no se lee')\n```\n\n"
          "Otro parrafo final.")


def send(o):
    return "ws.onmessage({data: %s})" % json.dumps(json.dumps(o))


def http(method, path, body=None):
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (PORT, path),
                                 method=method,
                                 data=json.dumps(body).encode() if body else None,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""


async def tap(p, sel):
    """Clic de raton de verdad (CDP): play() exige un gesto del usuario."""
    x, y = await p.js("(r => [r.x + r.width / 2, r.y + r.height / 2])"
                      "(document.querySelector('%s').getBoundingClientRect())" % sel)
    for t in ("mousePressed", "mouseReleased"):
        await p.cmd("Input.dispatchMouseEvent", type=t, x=x, y=y,
                    button="left", clickCount=1)


def text_checks():
    lang, parts = pi_tts.speech_parts(
        "Mira `C:\\Users\\x\\proj\\src\\main.py` y [la doc](https://x.org).\n\n"
        "| a | b |\n|---|---|\n| 1 | 2 |\n\n```js\nalert(1)\n```\n\n"
        "- uno\n- dos **negrita** ≈ 10 %")
    said = " ".join(s for s, _ in parts)
    print("  texto: %s %r" % (lang, said))
    en, _ = pi_tts.speech_parts("The bridge is running and the model is "
                                "loaded in this PC.")
    mix = pi_tts.mixed_phonemes(lambda t, l: "<%s:%s>" % (l[:2], t),
                                "OK, el permission gate de pi-guardrails lee y coordina.")
    print("  mezcla: %s" % mix)
    return [
        ("texto: espanol detectado", lang == "es"),
        ("ingles dentro del espanol: OK y gate con fonemas ingleses",
         "<en:OK,>" in mix and "<en:permission gate>" in mix
         and "<en:guardrails>" in mix),
        ("y el espanol sigue en espanol (lee, coordina)",
         "<es:lee y coordina.>" in mix),
        ("texto: ruta larga -> solo el fichero", "main.py" in said
         and "Users" not in said),
        ("texto: sin enlace, sin tabla, sin codigo", "x.org" not in said
         and "| a" not in said and "alert" not in said),
        ("texto: sin marcas y con simbolos en palabras", "**" not in said
         and "aproximadamente" in said),
        ("texto: el ultimo trozo cierra parrafo", parts[-1][1] is True),
        ("texto: ingles detectado", en == "en"),
    ]


async def main():
    checks = text_checks()
    shutil.rmtree(TTS_DIR, ignore_errors=True)
    extra = {"PI_TTS_FAKE": "1", "PI_TTS_DIR": str(TTS_DIR)}
    with Bridge(extra=extra):
        # sin token no hay voz
        st, _ = http("POST", "/api/tts?token=bad", {"text": "hola"})
        st2, _ = http("GET", "/api/tts/nokey/0?token=" + TOKEN)
        checks += [("POST /api/tts sin token: 403", st == 403),
                   ("frase de una clave que no existe: 404", st2 == 404)]
        async with Page(port=9460, collect_errors=True) as p:
            js = p.js
            await p.go()
            await asyncio.sleep(0.6)
            # un turno entero: lo dicho antes del comando, el comando, el
            # razonamiento, una nota de tarea en segundo plano y lo ultimo
            turn = [{"id": 890, "kind": "user", "text": "Pregunta vieja"},
                    {"id": 891, "kind": "assistant", "text": "Turno viejo.",
                     "streaming": False},
                    {"id": 895, "kind": "user", "text": "Pregunta"},
                    {"id": 896, "kind": "assistant", "streaming": False,
                     "text": "Dicho antes del comando."},
                    {"id": 897, "kind": "tool", "name": "bash", "status": "done",
                     "args": {"command": "ls secreto_tool"}, "output": "x"},
                    {"id": 898, "kind": "thinking", "text": "pensar secreto",
                     "streaming": False},
                    {"id": 899, "kind": "note", "text": "nota secreta"}]
            await js("state.running=false;" + ";".join(
                send({"type": "item", "item": x}) for x in turn) + ";" + send(
                {"type": "item", "item": {"id": 900, "kind": "assistant",
                 "text": ANSWER, "streaming": False}}) + ";placeActions()")
            await asyncio.sleep(0.2)
            n0 = await js("document.querySelectorAll('.mact.play').length")
            checks.append(("apagada: sin play en la respuesta", n0 == 0))

            # Funciones -> Voz
            await js("menuSheet(); goPage('functions')")
            await asyncio.sleep(0.5)
            card = await js("[...document.querySelectorAll('#sheetBody .pick')]"
                            ".some(b => b.textContent.includes(T('voice')))")
            await js("goPage('voice')")
            await asyncio.sleep(0.5)
            pg = await js("(()=>{const b=document.querySelector('#sheetBody');"
                          "return {sw:b.querySelector('.sw').getAttribute('aria-checked'),"
                          " voices:b.querySelectorAll('.mrow.tvoice').length,"
                          " speeds:b.querySelectorAll('.mrow.tspeed').length,"
                          " small:b.querySelectorAll('small').length,"
                          " sel:[...b.querySelectorAll('.mrow.sel')].map(x=>x.textContent)};})()")
            print("  pagina: %s" % pg)
            checks += [
                ("Funciones tiene la card Voz", card),
                ("pagina Voz: interruptor apagado, 2 voces, 4 velocidades",
                 pg["sw"] == "false" and pg["voices"] == 2 and pg["speeds"] == 4),
                ("sin textos pequenos explicando", pg["small"] == 0),
                ("por defecto: femenina y 1x", len(pg["sel"]) == 2
                 and "1×" in pg["sel"][1]),
            ]

            # encender: dialogo de descarga -> instala con progreso
            await js("document.querySelector('#sheetBody .sw').click()")
            await asyncio.sleep(0.3)
            dlg = await js("(()=>{const m=document.querySelector('#modal');"
                           "return m && m.classList.contains('open') ?"
                           " m.textContent : ''})()")
            await js("document.querySelector('#modalOk').click()")
            seen_bar, t0 = False, time.time()
            while time.time() - t0 < 8:
                r = await js("({ready: !!(state.tts && state.tts.ready),"
                             " bar: !!document.querySelector('#sheetBody .ttsbar:not([hidden])')})")
                seen_bar = seen_bar or r["bar"]
                if r["ready"]:
                    break
                await asyncio.sleep(0.1)
            await asyncio.sleep(0.3)
            after = await js("(()=>{const b=document.querySelector('#sheetBody');"
                             "return {sw:b.querySelector('.sw').getAttribute('aria-checked'),"
                             " bar:!!b.querySelector('.ttsbar:not([hidden])'),"
                             " on:localStorage.getItem('pi.tts')};})()")
            print("  dialogo=%r tras instalar=%s" % (dlg[:80], after))
            checks += [
                ("al encender: dialogo que avisa de la descarga",
                 "360" in dlg),
                ("se ve el progreso mientras baja", seen_bar),
                ("instalada: interruptor encendido, sin barra",
                 r["ready"] and after["sw"] == "true" and not after["bar"]
                 and after["on"] == "1"),
            ]

            # voz masculina y 1.2x: se guardan
            await js("[...document.querySelectorAll('#sheetBody .mrow.tvoice')][1].click();"
                     "[...document.querySelectorAll('#sheetBody .mrow.tspeed')][2].click()")
            prefs = await js("[localStorage.getItem('pi.ttsVoice'),"
                             " localStorage.getItem('pi.ttsSpeed')]")
            checks.append(("masculina y 1.2x guardadas",
                           prefs == ["male", "1.2"]))

            # play al pie de la respuesta: suena frase a frase y vuelve
            await js("$('#sheet').classList.remove('open'); placeActions()")
            await asyncio.sleep(0.3)
            await js("window.__said = null; const _f = window.fetch;"
                     "window.fetch = (u, o) => { if(String(u).startsWith('/api/tts?'))"
                     " __said = JSON.parse(o.body).text; return _f(u, o); };"
                     "window.__plays = [];"
                     "const _p = HTMLMediaElement.prototype.play;"
                     "HTMLMediaElement.prototype.play = function(){"
                     " if(this.src.includes('/api/tts/')) __plays.push(this.src);"
                     " return _p.call(this); };"
                     "window.__msh = {}; if('mediaSession' in navigator){"
                     " const _h = navigator.mediaSession.setActionHandler"
                     ".bind(navigator.mediaSession);"
                     " navigator.mediaSession.setActionHandler = (a, f) =>"
                     " { __msh[a] = f; return _h(a, f); }; }")
            n1 = await js("document.querySelectorAll('.mact.play').length")
            await tap(p, ".mact.play")
            await asyncio.sleep(0.8)
            said = await js("__said")
            print("  leido: %r" % said)
            mid = await js("({on: document.querySelector('.mact.play')"
                           ".classList.contains('on'), plays: __plays.length,"
                           " n: tts.n})")
            t0 = time.time()
            while time.time() - t0 < 12:
                if not await js("tts.id != null"):
                    break
                await asyncio.sleep(0.2)
            end = await js("({on: document.querySelector('.mact.play')"
                           ".classList.contains('on'), plays: __plays.length,"
                           " uniq: new Set(__plays.map(u => u.split('?')[0])).size})")
            print("  play: mid=%s end=%s" % (mid, end))
            checks += [
                ("encendida y lista: play en la respuesta", n1 == 1),
                ("lee el turno entero (lo de antes del comando y lo ultimo)",
                 "Dicho antes del comando." in (said or "")
                 and "Otro parrafo final." in (said or "")),
                ("sin comandos, razonamiento, notas ni turnos viejos",
                 not any(w in (said or "") for w in
                         ("secreto", "Turno viejo", "Pregunta"))),
                ("al pulsar: suena y el boton pasa a parar",
                 mid["on"] and mid["plays"] >= 1),
                ("se leen todas las frases, en orden y sin repetir",
                 end["uniq"] == mid["n"] and mid["n"] >= 3),
                ("al acabar, el boton vuelve a play", not end["on"]),
            ]

            # pulsar otra vez a mitad: para ya
            await tap(p, ".mact.play")
            await asyncio.sleep(0.6)
            await tap(p, ".mact.play")
            await asyncio.sleep(0.2)
            stop = await js("({on: document.querySelector('.mact.play')"
                            ".classList.contains('on'), id: tts.id,"
                            " playing: [...tts.A].some(a => !a.paused)})")
            checks.append(("pulsar a mitad lo para",
                           not stop["on"] and stop["id"] is None
                           and not stop["playing"]))

            # controles del sistema (Media Session), como en Android
            await js("setLang('es')")
            await tap(p, ".mact.play")
            await asyncio.sleep(0.6)
            ms = await js("""(async () => { const m = navigator.mediaSession.metadata;
              const a = m && m.artwork[0];
              const r = a ? await fetch(a.src) : null;
              const b = r && r.ok ? await r.blob() : null;
              return {title: m && m.title, artist: m && m.artist,
                      art: a && [a.src.replace(location.origin, ''), a.sizes, a.type],
                      artOk: !!b && b.type === 'image/png' && b.size > 1000,
                      st: navigator.mediaSession.playbackState,
                      pause: typeof __msh.pause, stop: typeof __msh.stop}; })()""")
            await js("__msh.pause()")
            await asyncio.sleep(0.2)
            off = await js("({id: tts.id, playing: [...tts.A].some(a => !a.paused),"
                           " meta: navigator.mediaSession.metadata,"
                           " st: navigator.mediaSession.playbackState})")
            await tap(p, ".mact.play")
            await asyncio.sleep(0.6)
            await js("__msh.stop()")
            await asyncio.sleep(0.2)
            off2 = await js("tts.id === null && ![...tts.A].some(a => !a.paused)")
            print("  media session:", ms, off)
            checks += [
                ("sistema: 'Leyendo en voz alta' de 'pi remote'",
                 ms["title"] == "Leyendo en voz alta" and ms["artist"] == "pi remote"
                 and ms["st"] == "playing"),
                ("sistema: el cubo blanco 512 px, servido",
                 ms["art"] == ["/icons/icon-media.png", "512x512", "image/png"]
                 and ms["artOk"]),
                ("pausar desde el sistema para la lectura y quita los controles",
                 off["id"] is None and not off["playing"] and off["meta"] is None
                 and off["st"] == "none"),
                ("parar desde el sistema tambien", off2),
            ]

            # recargar: la instalacion sigue (vive en disco)
            await p.go()
            await asyncio.sleep(0.6)
            ready = await js("!!(state.tts && state.tts.ready)")
            checks.append(("tras recargar sigue instalada", ready))
            problems = [x for x in p.problems if "favicon" not in x[1]]
            checks.append(("sin fallos en consola", not problems))
            if problems:
                print("  consola: %s" % problems[:3])
    shutil.rmtree(TTS_DIR, ignore_errors=True)
    return checks


raise SystemExit(report(asyncio.run(main())))
