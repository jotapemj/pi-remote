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
    said = " ".join(s for s, _ in parts).replace(pi_tts.EN_MARK, "")
    print("  texto: %s %r" % (lang, said))
    en, _ = pi_tts.speech_parts("The bridge is running and the model is "
                                "loaded in this PC.")
    mix = pi_tts.mixed_phonemes(lambda t, l: "<%s:%s>" % (l[:2], t),
                                "OK, el permission gate de pi-guardrails lee y coordina.")
    print("  mezcla: %s" % mix)
    # lo que espeak deletrea por su nombre ("Japanese letter" por caracter)
    _, rare = pi_tts.speech_parts(
        "Kanji \u65e5\u672c\u8a9e, kana \u306b\u307b\u3093, ruso \u041f\u0440\u0438\u0432\u0435\u0442,"
        " tai \u0e2a\u0e27\u0e31\u0e2a, coreano \ud55c\uad6d."
        " \u2713 Hecho \u2717 \u2605 \u2022 a \u00b7 b \u25b6 \U0001F468\u200d\U0001F4BB fin."
        " V \u2264 5 \u00b1 1, 4,7 k\u03a9, 100 \u00b5F, issue #12, x^2, \u00bd, \u22125 V \u00a9.")
    rare = " ".join(x for x, _ in rare)
    _, en_sym = pi_tts.speech_parts(
        "The value is \u2264 5 V and \u2260 0 for the 4.7 k\u03a9 part.")
    en_sym = " ".join(x for x, _ in en_sym)
    print("  raros: %s | %s" % (ascii(rare), ascii(en_sym)))
    foreign = [c for c in rare if ord(c) > 0x24f and c not in "\u2026\u201c\u201d"]
    # normalizacion: cada regla, en es y en (lo que da el corpus real)
    def say(t):
        return " ".join(x for x, _ in pi_tts.speech_parts(t)[1]).replace(pi_tts.EN_MARK, "")
    N = [
        ("unidades es", "Mide 100 mA, 3,3 V, 16 MHz, 1 s, 300ms, 16px y 2 GB/s.",
         ["100 miliamperios", "3,3 voltios", "16 megahercios", "1 segundo",
          "300 milisegundos", "16 p\u00edxeles", "2 gigas por segundo"]),
        ("unidades en", "The board draws 100 mA at 3.3 V and runs at 16 MHz for 1 s.",
         ["100 milliamps", "3.3 volts", "16 megahertz", "1 second"]),
        ("versiones y decimales", "Sube a la v0.139.0, Node 20.11.1 y el 0.5 de 18.290.",
         ["versi\u00f3n 0 punto 139 punto 0", "20 punto 11 punto 1", "0 punto 5", "18.290"]),
        ("fechas es", "El 2026-12-14 y el 14/12/2026 son el mismo d\u00eda.",
         ["14 de diciembre de 2026"]),
        ("fechas en", "It shipped on 2026-12-14 and the 12/14/2026 build is the same.",
         ["December 14, 2026"]),
        ("rangos, negativos, veces", "Entre 5-10 V, a -40 \u00b0C, va 2x m\u00e1s r\u00e1pido, x4 y x86.",
         ["5 a 10 voltios", "menos 40 grados cent\u00edgrados", "2 veces", "por 4", "x86"]),
        ("barras", "Pasan 8/8 a 30 t/s, antes/despu\u00e9s y src/main.py.",
         ["8 de 8", "30 tokens por segundo", "antes o despu\u00e9s", "main punto pie"]),
        ("comparadores", "Si a >= 3 y b != c, entonces a -> b.",
         ["mayor o igual que 3", "distinto de c", " a b"]),
        ("abreviaturas", "Esto vs. aquello, p. ej. el n\u00ba 3, la 1er vez.",
         ["frente a aquello", "por ejemplo", "n\u00famero 3", "primer vez"]),
        ("siglas", "El USB, la UI, el GPIO, la API, el JSON, la RAM, el ESP32 y el MOSFET.",
         ["U S B", "U I", "G P I O", "API", "yeison", "RAM", "E S P 32", "MOSFET"]),
        ("formatos", "Abre el .jsonl, foto.png, notas.docx, placa.kicad_pcb y modelo.gguf.",
         ["punto jason L", "foto punto P N G", "notas punto doc X",
          "placa punto kicad P C B", "modelo punto G G U F"]),
        ("formato no listado y version en fichero",
         "Sube app-3.6.0.apk y la fuente Medium.woff2 o dato.xyzq.",
         ["app versi\u00f3n 3 punto 6 punto 0 punto A P K", "Medium punto woff 2",
          "dato punto"]),
        ("hexadecimal en silencio", "En 0x20, 0x8052A318 y 8002EA08 est\u00e1 el fallo.",
         ["En, y est\u00e1 el fallo."]),
        ("mayusculas: frase gritada", "AQU\u00cd EST\u00c1 EL MURO. ESTO ES MUY IMPORTANTE.",
         ["aqu\u00ed est\u00e1 el muro.", "esto es muy importante."]),
        ("mayusculas: lista de siglas", "Usa DVD, DSP, AI y luego el SO.",
         ["D V D, D S P, A I", "el S O"]),
        ("mayusculas: palabra corta", "OJO: SOLO esto, el USB no.",
         ["ojo: solo esto", "U S B"]),
        ("mayusculas en ingles", "THIS IS THE WALL and the PWA works.",
         ["this is the wall", "P W A"]),
        ("tabla: se avisa", "Mira:\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\nFin.",
         ["Ver tabla en el chat."]),
        ("codigo: se avisa", "Mira:\n\n```py\nprint(1)\n```\n\nFin.",
         ["Mira: Ver c\u00f3digo en el chat. Fin."]),
        ("codigo en", "Look at this:\n\n```\nx = 1\n```\n\nThe end is here.",
         ["See the code in the chat."]),
        ("tabla en", "Look at this:\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\nThe end is here.",
         ["See the table in the chat."]),
    ]
    norm = []
    for name, src, want in N:
        got = say(src)
        miss = [w for w in want if w not in got]
        print("  %s: %s%s" % (name, ascii(got), "  FALTA " + ascii(miss) if miss else ""))
        norm.append(("norm: " + name, not miss))
    # en ingles se lee lo que es codigo
    mk = pi_tts.speech_parts("Llama a localStorage desde run_test con --allow-delete.")[1][0][0]
    norm.append(("norm: identificadores y flags marcados en ingles",
                 all(pi_tts.EN_MARK + w in mk for w in
                     ("local", "Storage", "run", "test", "allow", "delete"))))
    # secretos: silencio
    sec = say("Conecta a 10.9.8.7:8080 con user@host, escribe a a@b.com,"
              " password: hunter2 y el commit 9e2ea0a, token ab12cd34ef56gh78ij90kl12mn,"
              " monta yo:clave99@/srv y escanea 10.1.2.x y 10.1.2.0/24.")
    print("  secretos: %s" % ascii(sec))
    norm.append(("norm: secretos en silencio",
                 not any(x in sec for x in ("10.9", "8080", "user", "host", "a@b",
                                            "hunter2", "9e2ea0a", "ab12cd", "clave99", "srv",
                                            "10.1"))))
    code = say("Pon `x = f(a)` y `$env:PI` pero `run.py` se lee.")
    norm.append(("norm: codigo en linea con simbolos, fuera; simple, se lee",
                 "env" not in code and "f(" not in code and "run punto pie" in code))
    return norm + [
        ("raros: fuera escrituras no latinas, emojis y adornos",
         foreign == [] and "Kanji, kana, ruso, tai, coreano." in rare
         and "Hecho" in rare and "fin" in rare),
        ("raros: simbolos utiles en palabras",
         "menor o igual que 5 m\u00e1s menos 1" in rare
         and "kiloohmios" in rare and "100 microfaradios" in rare
         and "n\u00famero 12" in rare and "un medio" in rare
         and "menos 5 voltios" in rare and "^" not in rare and "#" not in rare),
        ("raros: en ingles tambien en palabras",
         "less than or equal to 5" in en_sym and "not equal to 0" in en_sym
         and "kilohms" in en_sym),
        ("texto: espanol detectado", lang == "es"),
        ("ingles dentro del espanol: OK y gate con fonemas ingleses",
         "<en:OK,>" in mix and "<en:permission gate>" in mix
         and "<en:guardrails>" in mix),
        ("y el espanol sigue en espanol (lee, coordina)",
         "<es:lee y coordina.>" in mix),
        ("texto: ruta larga -> solo el fichero", "main punto pie" in said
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
