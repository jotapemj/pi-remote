"""Salud del modelo (v0.144.0).

El puente sondea GET {baseUrl}/models de cada provider de models.json y lo
deja en state.health. Se mide:

- un endpoint vivo y uno cerrado salen como tales;
- en los selectores, punto rojo fijo solo en lo que no contesta;
- elegir un modelo caido pide confirmacion (cancelar no lo cambia);
- caido el modelo en uso: aviso de borde coral delante del nombre (el
  nombre no cambia de color) y enviar apagado, el texto no sale de la caja;
  un comando / si pasa;
- al volver: fuera el aviso, sin fundido a verde;
- pi reintentando contra un modelo caido: el puente corta los reintentos.
"""
import asyncio
import json
import os
import socket
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from harness import Bridge, FakeProject, Page, report


class Models(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'{"object":"list","data":[{"id":"qwen3-8b"}]}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Server:
    def __init__(self, port):
        self.port, self.srv = port, None

    def start(self):
        ThreadingHTTPServer.allow_reuse_address = True
        self.srv = ThreadingHTTPServer(("127.0.0.1", self.port), Models)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


def rgb(s):
    """rgb(r, g, b) o color(srgb r g b) (lo que da color-mix) a 0-255."""
    inner = s[s.index("(") + 1:s.index(")")]
    if inner.startswith("srgb"):
        return tuple(round(float(x) * 255) for x in inner.split()[1:4])
    return tuple(int(x) for x in inner.split(",")[:3])


async def until(js, expr, secs=8):
    t0 = time.time()
    while time.time() - t0 < secs:
        if await js(expr):
            return True
        await asyncio.sleep(0.15)
    return False


async def main():
    checks = []
    up, dead = free_port(), free_port()
    srv = Server(up)
    srv.start()
    td = tempfile.mkdtemp(prefix="pi_health_")
    models = Path(td) / "models.json"
    models.write_text(json.dumps({"providers": {
        "local": {"baseUrl": "http://127.0.0.1:%d/v1" % up, "api": "openai-completions",
                  "models": [{"id": "qwen3-8b"}]},
        "swift": {"baseUrl": "http://127.0.0.1:%d/v1" % dead, "api": "openai-completions",
                  "models": [{"id": "swift-27b"}]},
    }}), encoding="utf-8")
    env = {"PI_MODELS_JSON": str(models), "PI_HEALTH_EVERY": "1",
           "PI_HEALTH_TIMEOUT": "1"}
    try:
        with Bridge(extra=env), FakeProject() as proj:
            async with Page(collect_errors=True) as p:
                js = p.js
                await p.go()
                await asyncio.sleep(0.8)
                await js("setLang('es')")
                await js("send({type:'open_project', path:%s})" % json.dumps(proj.path))
                await until(js, "!!state.cwd && state.modelProvider === 'local'")
                ok = await until(js, "state.health && state.health.local === true"
                                     " && state.health.swift === false")
                h = await js("state.health")
                print("  health:", h)
                checks.append(("vivo y cerrado salen como tales", ok))

                base = await js("""[getComputedStyle($('#cmeta .cmm')).color,
                  $('#cmeta .cmm').textContent, $('#send').classList.contains('mdown')]""")
                print("  compositor normal:", base)
                checks.append(("modelo en uso vivo: color de siempre, enviar activo",
                               base[1] != "" and base[2] is False))

                # selector: punto solo en el caido
                rows = await js(r"""(async () => {
                  models = []; sheetPage = 'modelList';
                  $('#sheet').classList.add('open');
                  paintSheet('modelList');          // pide la lista a pi
                  await new Promise(r => setTimeout(r, 900));
                  return [...document.querySelectorAll('#sheetBody .mrow')].map(b => {
                    const d = b.querySelector('.hdot');
                    const cs = d && getComputedStyle(d);
                    return [b.dataset.hprov, cs ? cs.display : 'none',
                            cs ? cs.backgroundColor : '', cs ? cs.animationName : ''];
                  }); })()""")
                print("  filas:", rows)
                sw = [r for r in rows if r[0] == "swift"]
                lo = [r for r in rows if r[0] == "local"]
                coral = await js("getComputedStyle(document.documentElement)"
                                 ".getPropertyValue('--coral').trim()")
                checks += [
                    ("selector: punto en el que no contesta",
                     bool(sw) and sw[0][1] == "block"),
                    ("y es fijo (no late) y coral",
                     bool(sw) and sw[0][3] == "none" and coral != ""),
                    ("el que contesta, sin punto", bool(lo) and lo[0][1] == "none"),
                ]

                # elegir el caido: confirmacion; cancelar no lo cambia
                pick = await js(r"""(async () => {
                  window.__sent = [];
                  const o = ws.send.bind(ws);
                  ws.send = d => { try { window.__sent.push(JSON.parse(d)); } catch(e){} o(d); };
                  document.querySelector('#sheetBody .mrow[data-hprov="swift"]').click();
                  await new Promise(r => setTimeout(r, 300));
                  const open = $('#modal').classList.contains('open');
                  const title = $('#modalTitle').textContent, okt = $('#modalOk').textContent;
                  $('#modalNo').click();
                  await new Promise(r => setTimeout(r, 300));
                  const after = __sent.filter(m => m.type === 'set_model').length;
                  document.querySelector('#sheetBody .mrow[data-hprov="swift"]').click();
                  await new Promise(r => setTimeout(r, 300));
                  $('#modalOk').click();
                  await new Promise(r => setTimeout(r, 300));
                  const sm = __sent.filter(m => m.type === 'set_model');
                  return {open, title, okt, after, sent: sm.length,
                          prov: sm.length ? sm[0].provider : null}; })()""")
                print("  elegir caido:", pick)
                checks += [
                    ("elegir un modelo caido pide confirmacion",
                     pick["open"] and pick["title"] == "El modelo no responde"
                     and pick["okt"] == "Usar igual"),
                    ("cancelar no lo cambia; aceptar si",
                     pick["after"] == 0 and pick["sent"] == 1 and pick["prov"] == "swift"),
                ]
                # de vuelta al modelo vivo
                await js("send({type: 'set_model', provider: 'local', modelId: 'qwen3-8b'});"
                         " $('#sheet').classList.remove('open')")
                await until(js, "state.modelProvider === 'local'")

                # se cae el modelo en uso
                srv.stop()
                ok = await until(js, "state.health.local === false")
                await asyncio.sleep(0.8)
                down = await js(r"""(() => { const m = $('#cmeta .cmm'), w = $('#cmeta .cmw');
                  const r = w.getBoundingClientRect(), n = m.getBoundingClientRect();
                  return [getComputedStyle(w).display, getComputedStyle(w).color,
                    $('#send').classList.contains('mdown'),
                    getComputedStyle($('#send')).pointerEvents,
                    getComputedStyle(m).color, r.width, r.right <= n.left + 0.5,
                    !!w.querySelector('svg'), w.getAttribute('aria-label')]; })()""")
                coral_rgb = await js("""(() => { const s = document.createElement('span');
                  s.style.color = 'var(--coral)'; document.body.appendChild(s);
                  const c = getComputedStyle(s).color; s.remove(); return c; })()""")
                print("  caido:", down, "coral:", coral_rgb)
                checks += [
                    ("caido: aviso coral delante del nombre",
                     ok and down[0] != "none" and down[1] == coral_rgb and down[5] > 8
                     and down[6] and down[7] and down[8] == "No responde"),
                    ("el nombre conserva su color", down[4] == base[0]),
                    ("y enviar apagado", down[2] is True and down[3] == "none"),
                ]
                sub = await js(r"""(async () => {
                  __sent.length = 0;
                  box.value = 'hola'; submit();
                  await new Promise(r => setTimeout(r, 200));
                  const kept = box.value;
                  box.value = '/name prueba'; submit();
                  await new Promise(r => setTimeout(r, 200));
                  return {kept, prompts: __sent.filter(m => m.type === 'prompt').length,
                          other: __sent.map(m => m.type)}; })()""")
                print("  enviar caido:", sub)
                checks.append(("caido: el texto no sale de la caja; un comando / si",
                               sub["kept"] == "hola" and sub["prompts"] == 0
                               and len(sub["other"]) > 0))

                # vuelve: menta y luego el color de siempre
                srv.start()
                ok = await until(js, "state.health.local === true")
                await asyncio.sleep(0.2)
                back = await js("[getComputedStyle($('#cmeta .cmw')).display,"
                                " getComputedStyle($('#cmeta .cmm')).color,"
                                " $('#send').classList.contains('mdown')]")
                print("  vuelve:", back)
                checks.append(("al volver: fuera el aviso, sin verde, enviar activo",
                               ok and back[0] == "none" and back[1] == base[0]
                               and back[2] is False))

                # sin enlace con el puente: el modelo tambien se tine
                lk = await js(r"""(async () => {
                  linkDownAt = Date.now() - 10000; paintLink();
                  const a = [$('#cmeta .cmw').hidden, $('#send').classList.contains('mdown')];
                  linkUp();
                  await new Promise(r => setTimeout(r, 100));
                  return a.concat([$('#cmeta .cmw').hidden]); })()""")
                print("  sin enlace:", lk)
                checks.append(("sin enlace: tambien el aviso, y se va al volver",
                               lk[0] is False and lk[1] is True and lk[2] is True))

                # pi reintenta contra un modelo caido: el puente lo corta
                srv.stop()
                await until(js, "state.health.local === false")
                t0 = time.time()
                await js("ws.send(JSON.stringify({type: 'prompt', message: 'retryfail'}))")
                await asyncio.sleep(0.5)
                done = await until(js, "!state.running", 10)
                took = time.time() - t0
                notes = await js("[...document.querySelectorAll('#feed .note')]"
                                 ".map(n => n.textContent).filter(t => /reintent|retry/i.test(t)).length")
                print("  reintentos: %.1f s, notas %s" % (took, notes))
                checks.append(("reintentos contra un modelo caido: cortados al primero",
                               done and took < 4.5 and notes <= 1))
                checks.append(("sin errores en la pagina", not p.problems))
                if p.problems:
                    print("  problemas:", p.problems)
    finally:
        try:
            srv.stop()
        except Exception:
            pass
        try:
            models.unlink()
            os.rmdir(td)
        except OSError:
            pass
    return checks


if __name__ == "__main__":
    raise SystemExit(report(asyncio.run(main())))
