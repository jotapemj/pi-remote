"""Dictado. Con PI_STT_FAKE el puente simula la instalacion de
faster-whisper y transcribe con un texto fijo ("hola" por segundo); el motor
remoto va contra un servidor OpenAI falso levantado aqui. El micro es un
oscilador de la propia pagina (getUserMedia sustituido) que suena 1,2 s y
calla 1,2 s, y pasa por el AudioWorklet de verdad.

Se mide: la sesion en vivo en Python (cortes en las pausas, silencio sin
texto, reintentos sin duplicar), ajustes (seccion Dictado, descarga con
progreso, modelos, idioma, servidor propio), el micro en el compositor,
grabar (dos filas, X, parar, enviar, onda pintada, texto en vivo tenue),
cancelar, parar (texto solido al final de lo escrito), enviar grabando,
mantener (suelta para enviar, arrastrar a la X borra) y la clave que nunca
vuelve al cliente.
"""
import asyncio
import cgi
import io
import json
import os
import shutil
import sys
import threading
import urllib.error
import urllib.request
from array import array
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from harness import PORT, TOKEN, VOICEMSG_PATH, Bridge, FakeProject, Page, report

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ["PI_STT_FAKE"] = "1"
os.environ["PI_STT_FAKE_GPU"] = "3000"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pi_stt  # noqa: E402

STT_DIR = Path(__file__).resolve().parent / ("_stt_probe_%d" % os.getpid())
SEEN = []


class Fake(BaseHTTPRequestHandler):
    """Un /v1/audio/transcriptions como el de OpenAI."""

    def do_POST(self):
        n = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(n)
        env = {"REQUEST_METHOD": "POST",
               "CONTENT_TYPE": self.headers.get("content-type", ""),
               "CONTENT_LENGTH": str(n)}
        form = cgi.FieldStorage(fp=io.BytesIO(raw), environ=env)
        f = form["file"] if "file" in form else None
        SEEN.append({"path": self.path,
                     "auth": self.headers.get("authorization"),
                     "model": form.getvalue("model"),
                     "language": form.getvalue("language"),
                     "fname": getattr(f, "filename", None),
                     "size": len(f.value) if f is not None else 0})
        body = json.dumps({"text": " remoto ok "}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def http(method, path, data=b"", ctype="audio/webm"):
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (PORT, path),
                                 method=method, data=data,
                                 headers={"Content-Type": ctype})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {}


def tone(sec, amp=8000):
    import math
    n = int(sec * pi_stt.RATE)
    return array("h", (int(amp * math.sin(i * .2)) for i in range(n))).tobytes()


def silence(sec):
    return bytes(int(sec * pi_stt.RATE) * 2)


def live_checks():
    import time
    cfg = {"engine": "local", "model": "auto"}
    s = pi_stt.Live(cfg, "")
    pcm = tone(1) + silence(1)
    s.feed(0, pcm[:len(pcm) // 2])
    s.feed(len(pcm) // 2, pcm[len(pcm) // 2:])
    dup = s.feed(0, pcm[:1000])                 # reintento: no duplica
    gap = s.feed(len(pcm) + 10, b"\0\0")
    time.sleep(.8)
    v1 = s.view()
    s.feed(len(pcm), tone(1.4))
    time.sleep(.8)
    v2 = s.view()
    fin = s.finish(5)
    q = pi_stt.Live(cfg, "")
    q.feed(0, silence(3))
    time.sleep(.5)
    qf = q.finish(5)
    print("  vivo: %s %s %s %s" % (v1, v2, fin, qf))
    return [
        ("vivo: la pausa cierra el tramo", v1["text"] == "hola" and v1["tent"] == ""),
        ("vivo: el tramo abierto sale provisional", v2["text"] == "hola"
         and v2["tent"].startswith("hola")),
        ("vivo: al cerrar, todo fijo", fin["text"].startswith("hola hola")
         and not fin["error"]),
        ("vivo: reintento sin duplicar, hueco rechazado",
         dup is True and gap is False and len(s.pcm) == len(pcm) + len(tone(1.4))),
        ("vivo: silencio no da texto", qf["text"] == ""),
    ]


def unit_checks():
    return live_checks() + [
        ("endpoint: base /v1 -> /audio/transcriptions",
         pi_stt.endpoint("http://h:8000/v1/") == "http://h:8000/v1/audio/transcriptions"),
        ("endpoint: ruta completa se respeta",
         pi_stt.endpoint("http://h/v1/audio/transcriptions") == "http://h/v1/audio/transcriptions"),
        ("auto con GPU de 3 GB: turbo", pi_stt.auto_model() == "turbo"),
        ("modelo elegido gana al auto", pi_stt.resolve("tiny") == "tiny"),
    ]


# micro falso: un oscilador de la pagina como si fuera la voz
FAKE_MIC = """
window.__gum = 0;
navigator.mediaDevices.getUserMedia = async () => {
  window.__gum++;
  const ac = new AudioContext();
  const o = ac.createOscillator(), g = ac.createGain();
  g.gain.value = window.__mute ? 0 : .5; o.connect(g);
  // micro que tarda (Bluetooth): ceros exactos los primeros __zeroMs
  if(window.__zeroMs){ const z = window.__zeroMs; window.__zeroMs = 0;
    g.gain.value = 0; setTimeout(() => { g.gain.value = .5; }, z); }
  // habla 1,2 s y calla 1,2 s: el puente corta en las pausas
  setInterval(() => { g.gain.value = window.__mute || g.gain.value ? 0 : .5; }, 1200);
  const d = ac.createMediaStreamDestination(); g.connect(d); o.start();
  if(window.__btLabel){ window.__btLabel = 0;
    Object.defineProperty(d.stream.getAudioTracks()[0], 'label', {value: 'Bluetooth headset'}); }
  return d.stream;
};
window.__posts = [];
const _f = window.fetch;
window.fetch = (u, o) => { if(String(u).startsWith('/api/stt')) window.__posts.push(String(u));
                           if(window.__failEnd && String(u).includes('end=1'))
                             return Promise.reject(new TypeError('net'));
                           return _f(u, o); };
window.__sent = [];
const _ws = WebSocket.prototype.send;
WebSocket.prototype.send = function(m){
  try { window.__sent.push(JSON.parse(m)); } catch(e){}
  return _ws.call(this, m); };
"""


async def tap(p, sel):
    x, y = await p.js("(r => [r.x + r.width / 2, r.y + r.height / 2])"
                      "(document.querySelector('%s').getBoundingClientRect())" % sel)
    for t in ("mousePressed", "mouseReleased"):
        await p.cmd("Input.dispatchMouseEvent", type=t, x=x, y=y,
                    button="left", clickCount=1)


async def mouse(p, t, sel, dx=0):
    x, y = await p.js("(r => [r.x + r.width / 2, r.y + r.height / 2])"
                      "(document.querySelector('%s').getBoundingClientRect())" % sel)
    await p.cmd("Input.dispatchMouseEvent", type=t, x=x + dx, y=y,
                button="left", clickCount=1)


async def wait(js, cond, secs=8):
    for _ in range(int(secs * 10)):
        if await js(cond):
            return True
        await asyncio.sleep(.1)
    return False


async def main():
    checks = unit_checks()
    shutil.rmtree(STT_DIR, ignore_errors=True)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    furl = "http://127.0.0.1:%d/v1" % srv.server_address[1]
    extra = {"PI_STT_FAKE": "1", "PI_STT_DIR": str(STT_DIR),
             "PI_STT_FAKE_GPU": "3000"}
    try:
        with Bridge(extra=extra), FakeProject() as proj:
            st, _ = http("POST", "/api/stt/live?sid=abcdefgh1&token=bad", b"xx")
            st2, _ = http("POST", "/api/stt/live?sid=abcdefgh1&token=" + TOKEN, b"xx")
            st3, _ = http("POST", "/api/stt/live?sid=x&token=" + TOKEN, b"xx")
            wk = urllib.request.urlopen("http://127.0.0.1:%d/stt-worklet.js" % PORT,
                                        timeout=5).read()
            checks += [("POST /api/stt/live sin token: 403", st == 403),
                       ("motor local sin instalar: 409", st2 == 409),
                       ("sid raro: 400", st3 == 400),
                       ("el worklet se sirve", b"registerProcessor" in wk)]
            async with Page(port=9470, collect_errors=True) as p:
                js = p.js
                await p.go()
                await asyncio.sleep(.6)
                await js(FAKE_MIC)
                await js("setLang('es'); send({type:'open_project', path:%s})"
                         % json.dumps(proj.path))
                await wait(js, "state.cwd && !state.loading")
                hid = await js("getComputedStyle($('#micBtn')).display")
                checks.append(("apagado: sin micro en el compositor", hid == "none"))

                await js("menuSheet(); goPage('functions')")
                await asyncio.sleep(.4)
                await js("goPage('voice')")
                await asyncio.sleep(.5)
                pg = await js("""(()=>{const b=$('#sheetBody');
                  const c=b.querySelector('.sttcard');
                  return {head:[...b.querySelectorAll('.shead')].map(x=>x.textContent),
                    sw:c && c.querySelector('.sw').getAttribute('aria-checked'),
                    rows:[...b.querySelectorAll('.pick .lblrow')].map(x=>x.textContent)};})()""")
                print("  pagina: %s" % pg)
                checks += [
                    ("Voz tiene la seccion Dictado", "Dictado" in pg["head"]),
                    ("interruptor del dictado apagado", pg["sw"] == "false"),
                    ("filas Proveedor, Modelo e Idioma",
                     any("Proveedor" in r and "Este PC" in r for r in pg["rows"])
                     and any("Modelo" in r and "Automático" in r and "Large v3 Turbo" in r
                             for r in pg["rows"])
                     and any("Idioma" in r and "Detectar" in r for r in pg["rows"])),
                ]

                # encender: dialogo con el modelo, su tamano y CUDA (hay GPU)
                await js("$('#sheetBody .sttcard .sw').click()")
                await asyncio.sleep(.3)
                dlg = await js("$('#modal').classList.contains('open') ? $('#modalBody').textContent : ''")
                dlgA = await js("[$('#modalTitle') ? $('#modalTitle').textContent : '',"
                                " ($('#modalBody a') || {}).href || '']")
                await js("$('#modalOk').click()")
                bar = False
                for _ in range(80):
                    r = await js("({ready: !!(state.stt && state.stt.ready),"
                                 " bar: !!$('#sheetBody .sttcard .ttsbar:not([hidden])')})")
                    bar = bar or r["bar"]
                    if r["ready"]:
                        break
                    await asyncio.sleep(.1)
                await asyncio.sleep(.3)
                on = await js("[$('#sheetBody .sttcard .sw').getAttribute('aria-checked'),"
                              " localStorage.getItem('pi.stt')]")
                print("  dialogo=%r tras instalar=%s" % (dlg[:120], on))
                checks += [
                    ("dialogo: modelo y tamano", "Large v3 Turbo" in dlg and "1620" in dlg),
                    ("dialogo: avisa de CUDA con GPU", "CUDA" in dlg),
                    ("dialogo: titulo y enlace al repo del motor",
                     dlgA[0] == "Dictado por voz"
                     and dlgA[1] == "https://github.com/SYSTRAN/faster-whisper"
                     and "transcribe" not in dlg),
                    ("instalando: barra de progreso", bar),
                    ("instalado: encendido y guardado", on == ["true", "1"]),
                ]

                # el micro aparece en el sitio de enviar
                await js("$('#sheet').classList.remove('open')")
                await asyncio.sleep(.3)
                mic = await js("""(()=>{const m=$('#micBtn').getBoundingClientRect(),
                  f=$('#field').getBoundingClientRect();
                  return {w:m.width, right:Math.round(f.right-m.right)};})()""")
                await js("box.value='x'; slashToggle()")
                await asyncio.sleep(.4)
                mic2 = await js("""(()=>{const m=$('#micBtn').getBoundingClientRect(),
                  s=$('#send').getBoundingClientRect();
                  return Math.round(s.left-m.right);})()""")
                await js("box.value=''; slashToggle()")
                await asyncio.sleep(.3)
                print("  micro: %s junto a enviar: %s" % (mic, mic2))
                checks += [("micro visible donde iria enviar",
                            mic["w"] > 30 and mic["right"] == 9),
                           ("con texto, a la izquierda de enviar", mic2 == 6)]

                # grabar: dos filas, X, parar, enviar y la onda; texto tenue
                h0 = await js("$('#field').getBoundingClientRect().height")
                await tap(p, "#micBtn")
                await wait(js, "$('#field').classList.contains('rec')")
                # texto nuevo: letras a medio fundir, mas opacas a la izquierda
                fade = None
                for _ in range(52):
                    o = await js("[...document.querySelectorAll('#box .sttlive .sn')]"
                                 ".map(e => +getComputedStyle(e).opacity)")
                    mid = [v for v in o if 0 < v < 1]
                    if fade is None and len(mid) >= 3:
                        fade = o
                    await asyncio.sleep(.05)
                print("  fundido: %s" % (fade and [round(v, 2) for v in fade]))
                checks.append(("texto en vivo: entra fundido de izquierda a derecha",
                               bool(fade) and fade[0] >= fade[-1]
                               and all(a >= b - .01 for a, b in zip(fade, fade[1:]))))
                rb = await js("""(()=>{const f=$('#field').getBoundingClientRect(),
                  r=e=>e.getBoundingClientRect(), cv=$('#recBar canvas');
                  let ink=0; if(cv){const g=cv.getContext('2d');
                    const d=g.getImageData(0,0,cv.width,cv.height).data;
                    for(let i=3;i<d.length;i+=4) if(d[i]>0) ink++;}
                  const sp=$('#box .sttlive'), m=r($('#micBtn')), s=r($('#send')),
                    x=r($('#slashBtn'));
                  return {h:f.height, ink, live:sp?sp.textContent:'',
                    liveC:sp?getComputedStyle(sp).color:'',
                    faint:getComputedStyle(document.body).getPropertyValue('--faint'),
                    row:[Math.round(x.top), Math.round(m.top), Math.round(s.top)],
                    low:Math.round(f.bottom-s.bottom),
                    sendOp:getComputedStyle($('#send')).opacity,
                    x:$('#slashBtn').getAttribute('aria-label'),
                    stop:$('#micBtn').getAttribute('aria-label')};})()""")
                print("  grabando: h0=%s %s" % (h0, rb))
                checks += [
                    ("grabando: el compositor crece a dos filas", rb["h"] > h0 + 30),
                    ("grabando: X, parar y enviar en la fila de abajo",
                     len(set(rb["row"])) == 1 and rb["low"] == 9 and rb["sendOp"] == "1"
                     and rb["x"] == "Cancelar" and rb["stop"] == "Parar y transcribir"),
                    ("grabando: la onda se pinta", rb["ink"] > 50),
                    ("grabando: texto en vivo, tenue", rb["live"].strip().startswith("hola")),
                ]
                await tap(p, "#slashBtn")
                await asyncio.sleep(.6)
                c = await js("[$('#field').classList.contains('rec'), box.value,"
                             " $('#recBar').hidden, !!$('#box .sttlive'),"
                             " window.__posts.some(u => u.includes('end=cancel'))]")
                checks.append(("la X cancela: nada escrito, sesion tirada",
                               c == [False, "", True, False, True]))

                # parar: el texto queda solido al final de lo escrito
                await js("box.value = 'Hola'; slashToggle()")
                await asyncio.sleep(.4)        # el micro se desliza
                await tap(p, "#micBtn")
                await wait(js, "$('#field').classList.contains('rec')")
                await asyncio.sleep(1.6)
                await tap(p, "#micBtn")
                waitseen = await wait(js, "$('#send').classList.contains('sttwait')", 3)
                done = await wait(js, "!$('#field').classList.contains('sttwait')")
                v = await js("[box.value, !!$('#box .sttlive'), $('#field').getBoundingClientRect().height]")
                print("  parar: %s" % v)
                checks += [
                    ("parando: enviar apagado hasta el texto", waitseen),
                    ("parado: texto solido tras un espacio, una fila",
                     done and v[0].startswith("Hola hola") and not v[1] and v[2] < h0 + 30),
                    ("sin idioma fijo: lang vacio",
                     await js("window.__posts.at(-1).includes('lang=&')")),
                ]

                # enviar grabando: para, transcribe y envia
                await js("box.value = ''; slashToggle(); window.__sent = []")
                await asyncio.sleep(.4)        # el micro se desliza
                await tap(p, "#micBtn")
                await wait(js, "$('#field').classList.contains('rec')")
                await asyncio.sleep(1.4)
                await tap(p, "#send")
                sent = await wait(js, "window.__sent.some(m => m.type === 'prompt')", 6)
                pm = await js("(window.__sent.find(m => m.type === 'prompt') || {}).message || ''")
                print("  enviar grabando: %r" % pm)
                checks.append(("enviar grabando: sale el mensaje transcrito",
                               sent and pm.startswith("hola")))
                vb = await wait(js, "!!$('#feed .utext.uvoice .uvi')", 3)
                vs = await js("""[(window.__sent.find(m => m.type === 'prompt') || {}).voice,
                  $('#feed .utext.uvoice') ? getComputedStyle($('#feed .utext.uvoice')).fontStyle : '']""")
                checks.append(("enviado tal cual: burbuja con micro y cursiva",
                               vb and vs == [True, "italic"]))
                try:
                    vm = json.loads(VOICEMSG_PATH.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    vm = {}
                checks.append(("marca de voz guardada por sesion (fuera del .jsonl)",
                               len(vm.get("fake.jsonl", [])) >= 1))
                await asyncio.sleep(.5)

                # toque de menos de medio segundo: nada, ni aviso
                await tap(p, "#micBtn")
                await wait(js, "$('#field').classList.contains('rec')")
                await asyncio.sleep(.15)
                n0 = await js("window.__posts.length")
                await tap(p, "#micBtn")
                await asyncio.sleep(.6)
                sh = await js("""[$('#field').classList.contains('rec'),
                  $('#field').classList.contains('sttmsg'), box.value,
                  window.__posts.slice(%d).some(u => u.includes('end=1'))]""" % n0)
                print("  toque corto: %s" % sh)
                checks.append(("toque corto: se tira sin aviso", sh == [False, False, "", False]))

                # Bluetooth conectando: ceros exactos -> 'Esperando Bluetooth...' hasta el audio
                await js("window.__zeroMs = 1500; window.__btLabel = 1")
                await tap(p, "#micBtn")
                await wait(js, "$('#field').classList.contains('rec')")
                await asyncio.sleep(.7)
                w1 = await js("[($('#recBar .hlbl') || {}).textContent, $('#field').classList.contains('sttwarm')]")
                await asyncio.sleep(1.6)
                w2 = await js("[($('#recBar .hlbl') || {}).textContent, $('#field').classList.contains('sttwarm')]")
                await tap(p, "#slashBtn")
                await asyncio.sleep(.5)
                print("  esperando bt: %s -> %s" % (w1, w2))
                checks.append(("bluetooth conectando: rotulo hasta que llega audio",
                               w1 == ["Esperando Bluetooth…", True] and w2 == ["", False]))
                # micro normal con ceros al empezar: sin rotulo (decision JP)
                await js("window.__zeroMs = 1000")
                await tap(p, "#micBtn")
                await wait(js, "$('#field').classList.contains('rec')")
                await asyncio.sleep(.7)
                w3 = await js("[($('#recBar .hlbl') || {}).textContent, $('#field').classList.contains('sttwarm')]")
                await tap(p, "#slashBtn")
                await asyncio.sleep(.5)
                checks.append(("micro sin Bluetooth: sin rotulo de espera", w3 == ["", False]))

                # silencio: 'No se entendio' en el sitio de la onda, rojo, y se va
                await js("window.__mute = true")
                await tap(p, "#micBtn")
                await wait(js, "$('#field').classList.contains('rec')")
                await asyncio.sleep(1.2)
                await tap(p, "#micBtn")
                fl = await wait(js, "!!$('#recBar .sttmsg.on')", 4)
                await asyncio.sleep(.4)
                fv = await js("""(()=>{const m=$('#recBar .sttmsg'), c=m?getComputedStyle(m).color:'';
                  const n=c.match(/[\d.]+/g)||[];
                  return [m?m.textContent:'', m?getComputedStyle(m).opacity:'', +n[0] > +n[1] * 1.6,
                    $('#feed').textContent.includes('No se entendi')];})()""")
                gone2 = await wait(js, "$('#recBar').hidden && !$('#field').classList.contains('sttmsg')", 4)
                print("  silencio: %s %s %s" % (fl, fv, gone2))
                checks.append(("silencio: aviso rojo en la barra, no en el chat",
                               fl and fv == ["No se entendió", "1", True, False] and gone2))
                await js("window.__mute = false")

                # sin enlace al acabar: 'Error de conexion'
                await js("window.__failEnd = true")
                await tap(p, "#micBtn")
                await wait(js, "$('#field').classList.contains('rec')")
                await asyncio.sleep(1.2)
                await tap(p, "#micBtn")
                await wait(js, "!!$('#recBar .sttmsg.on')", 4)
                ce = await js("($('#recBar .sttmsg') || {}).textContent || ''")
                await js("window.__failEnd = false")
                checks.append(("sin enlace: Error de conexion", ce == "Error de conexión"))
                await wait(js, "$('#recBar').hidden", 4)

                # mantener: rotulo, sin parar; arrastrar a la X y soltar borra
                await js("box.value = 'Previo'; slashToggle(); window.__sent = []")
                await asyncio.sleep(.4)        # el micro se desliza
                await mouse(p, "mousePressed", "#micBtn")
                held = await wait(js, "$('#field').classList.contains('hold')", 3)
                await asyncio.sleep(.8)
                hv = await js("""[$('#recBar .hlbl').textContent,
                  getComputedStyle($('#micBtn')).opacity]""")
                await mouse(p, "mouseMoved", "#slashBtn")
                await asyncio.sleep(.3)
                ov = await js("""[$('#field').classList.contains('over'),
                  $('#recBar .hlbl').textContent,
                  getComputedStyle($('#slashBtn')).backgroundColor ===
                  getComputedStyle($('#send')).backgroundColor]""")
                await mouse(p, "mouseReleased", "#slashBtn")
                await asyncio.sleep(.6)
                gone = await js("[$('#field').classList.contains('rec'), box.value,"
                                " window.__sent.some(m => m.type === 'prompt')]")
                print("  mantener: %s %s %s %s" % (held, hv, ov, gone))
                checks += [
                    ("mantener: suelta para enviar, sin boton de parar",
                     held and hv[0] == "Suelta para enviar" and hv[1] == "0"),
                    ("sobre la X: suelta para borrar", ov[0] and ov[1] == "Suelta para borrar"
                     and ov[2] is False),
                    ("soltar en la X borra lo grabado", gone == [False, "Previo", False]),
                ]
                # mantener y soltar en el sitio: envia
                await js("box.value = ''; slashToggle(); window.__sent = []")
                await asyncio.sleep(.4)        # el micro se desliza
                await mouse(p, "mousePressed", "#micBtn")
                await wait(js, "$('#field').classList.contains('hold')", 3)
                await asyncio.sleep(1.2)
                await mouse(p, "mouseReleased", "#micBtn")
                sent = await wait(js, "window.__sent.some(m => m.type === 'prompt')", 6)
                hv2 = await js("(window.__sent.find(m => m.type === 'prompt') || {}).voice")
                checks.append(("mantener y soltar: envia como voz", sent and hv2 is True))
                await asyncio.sleep(.5)

                # modelos: auto + 5; elegir uno sin bajar pide descarga
                await js("menuSheet(); goPage('functions')")
                await asyncio.sleep(.3)
                await js("goPage('voice')")
                await asyncio.sleep(.4)
                await js("goPage('sttModel')")
                await asyncio.sleep(.4)
                ml = await js("[...document.querySelectorAll('#sheetBody .mrow.smodel')].map(b=>b.textContent)")
                await js("[...document.querySelectorAll('#sheetBody .mrow.smodel')][1].click()")
                await asyncio.sleep(.4)
                ask = await js("$('#modal').classList.contains('open') ? $('#modalBody').textContent : ''")
                await js("closeModal ? closeModal() : $('#modal').classList.remove('open')")
                await asyncio.sleep(.3)
                print("  modelos=%s ask=%r" % (ml, ask[:60]))
                checks += [
                    ("modelos: automatico y los 5", len(ml) == 6 and "GPU" in ml[0]
                     and "descargado" in ml[5]),
                    ("modelo sin bajar: pide descarga", "Tiny" in ask and "75" in ask),
                    ("elegido queda guardado", await wait(js, "state.stt.model === 'tiny'", 3)),
                ]

                # idioma de la interfaz
                await js("goBack()")
                await asyncio.sleep(.4)
                await js("goPage('sttLang')")
                await asyncio.sleep(.4)
                await js("[...document.querySelectorAll('#sheetBody .mrow.slang')][1].click()")
                checks.append(("idioma: guardado por aparato",
                               await js("localStorage.getItem('pi.sttLang')") == "ui"))

                # servidor propio: elegirlo abre su pagina; la clave no vuelve
                await js("goBack()")
                await asyncio.sleep(.4)
                await js("goPage('sttWhere')")
                await asyncio.sleep(.4)
                await js("[...document.querySelectorAll('#sheetBody .mrow.swhere')][1].click()")
                opened = await wait(js, "sheetPage === 'sttServer'", 3)
                await asyncio.sleep(.4)
                ph = await js("""[$('#sheetTitle').textContent,
                  getComputedStyle($('#sheetBody .sttf-url input'), '::placeholder').color]""")
                for k, v in (("url", furl), ("rmodel", "whisper-large"), ("key", "sk-probe-123")):
                    await js("(i => { i.value = %s; i.dispatchEvent(new Event('input')); })"
                             "($('#sheetBody .sttf-%s input'))" % (json.dumps(v), k))
                okv = await js("!$('#sheetOk').hidden")
                await js("$('#sheetOk').click()")
                saved = await wait(js, "state.stt.engine === 'remote' && state.stt.url === %s"
                                   % json.dumps(furl), 3)
                leak = await js("JSON.stringify(state).includes('sk-probe')")
                hk = await js("state.stt.hasKey")
                checks += [
                    ("servidor externo: abre su pagina", opened and ph[0] == "Servidor externo"),
                    ("sin foco el ejemplo no pisa al rotulo", ph[1] == "rgba(0, 0, 0, 0)"),
                    ("guardar aparece al cambiar", okv),
                    ("guardado: motor remoto y URL", saved),
                    ("la clave no vuelve al cliente", leak is False and hk is True),
                ]

                # dictar contra el servidor falso
                await js("$('#sheet').classList.remove('open'); box.value=''; slashToggle()")
                await asyncio.sleep(.3)
                await tap(p, "#micBtn")
                await wait(js, "$('#field').classList.contains('rec')")
                await asyncio.sleep(1.6)
                await tap(p, "#micBtn")
                await wait(js, "box.value.startsWith('remoto ok')")
                rv = await js("box.value")
                s0 = SEEN[-1] if SEEN else {}
                print("  remoto: %r %s" % (rv, s0))
                checks += [
                    ("remoto: el texto del servidor", rv.startswith("remoto ok")),
                    ("remoto: ruta, modelo y clave",
                     s0.get("path") == "/v1/audio/transcriptions"
                     and s0.get("model") == "whisper-large"
                     and s0.get("auth") == "Bearer sk-probe-123"),
                    ("remoto: WAV con su idioma",
                     s0.get("fname") == "audio.wav" and s0.get("size", 0) > 5000
                     and s0.get("language") == "es"),
                ]
                checks.append(("sin errores en la pagina", not p.problems))
    finally:
        srv.shutdown()
        shutil.rmtree(STT_DIR, ignore_errors=True)
        VOICEMSG_PATH.unlink(missing_ok=True)
    return checks


raise SystemExit(report(asyncio.run(main())))
