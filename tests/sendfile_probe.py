"""Ficheros que el agente pasa al chat (extensions/send_file.ts).

La extension solo devuelve rutas en details.files; el puente hace la tarjeta
(clave, nombre, tamano, tipo), la sirve por /api/dl/<clave> con token y
Range, y el cliente la pinta como cuadrado de 120 px junto a las imagenes:
- unidad: files_of (tipos, ausente, clave estable) y el historial;
- HTTP: sin token 403, Range 206 con los bytes justos, descarga como
  adjunto, HTML nunca en linea, miniatura JPEG de la imagen;
- en la pagina: tira con 4 cuadrados + la imagen, rotulo del tramo, hoja alta
  con el reproductor (duracion leida del WAV), PDF en el visor, imagen al
  lightbox, y el audio se calla al cerrar la hoja.
"""
import asyncio
import json
import math
import os
import shutil
import subprocess
import struct
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import wave
from collections import deque

from harness import ROOT, URL, Bridge, FakeProject, Page, report, TOKEN

sys.path.insert(0, str(ROOT))
import pi_web_bridge as B          # noqa: E402

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000b4944415478da63fccf00000301010018dd8db00000"
    "000049454e44ae426082")


def make_pdf(path):
    """PDF minimo valido: pagina 1 vertical con un rectangulo rojo, pagina
    2 apaisada con uno azul. Tabla xref con los offsets reales."""
    pages = [(300, 400, b"1 0 0 rg 50 50 200 300 re f"),
             (500, 300, b"0 0 1 rg 40 40 420 220 re f")]
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            ("<< /Type /Pages /Kids [%s] /Count %d >>" % (
                " ".join("%d 0 R" % (3 + 2 * i) for i in range(len(pages))),
                len(pages))).encode()]
    for i, (w, h, ops) in enumerate(pages):
        objs.append(("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] "
                     "/Contents %d 0 R >>" % (w, h, 4 + 2 * i)).encode())
        objs.append(b"<< /Length %d >>\nstream\n" % len(ops) + ops
                    + b"\nendstream")
    out = bytearray(b"%PDF-1.4\n")
    offs = []
    for n, body in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % n + body + b"\nendobj\n"
    x = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for o in offs:
        out += b"%010d 00000 n \n" % o
    out += (b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
            % (len(objs) + 1, x))
    with open(path, "wb") as f:
        f.write(out)


def make_files(d):
    with wave.open(os.path.join(d, "song.wav"), "wb") as w:     # 2 s, 440 Hz
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)
        w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(
            2 * math.pi * 440 * i / 8000))) for i in range(16000)))
    make_pdf(os.path.join(d, "doc.pdf"))
    from PIL import Image
    Image.new("RGB", (800, 600), (30, 160, 90)).save(os.path.join(d, "pic.png"))
    with open(os.path.join(d, "page.html"), "w", encoding="utf-8") as fh:
        fh.write("<script>alert(1)</script>")


def get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), b""


def id3_frame(fid, enc, txt):
    body = bytes([enc]) + txt
    return fid.encode() + len(body).to_bytes(4, "big") + b"\0\0" + body


def make_mp3(path, vbr=False):
    """ID3v2.3 (titulo en UTF-16, artista latin-1, album UTF-8) y frames
    MPEG1 capa III a 128 kbps, 44,1 kHz, estereo conjunto, cuerpo en cero."""
    fr = (id3_frame("TIT2", 1, "Canci\u00f3n".encode("utf-16"))
          + id3_frame("TPE1", 0, b"Banda") + id3_frame("TALB", 3, b"Disco"))
    sz = len(fr)
    syncsafe = bytes([(sz >> 21) & 127, (sz >> 14) & 127, (sz >> 7) & 127,
                      sz & 127])
    frame = bytearray(b"\xff\xfb\x90\x64" + bytes(413))
    if vbr:
        frame[4 + 32:4 + 36] = b"Xing"
    with open(path, "wb") as fh:
        fh.write(b"ID3\x03\x00\x00" + syncsafe + fr + bytes(frame) * 20)


def make_flac(path):
    si = bytearray(34)
    si[10:14] = bytes([0x0B, 0xB8, 0x02, 0xF0])   # 48000 Hz, 2 canales, 16 b
    vc = (len(b"test").to_bytes(4, "little") + b"test"
          + (2).to_bytes(4, "little")
          + b"".join(len(x).to_bytes(4, "little") + x
                     for x in (b"TITLE=Tema", b"ARTIST=Grupo")))
    with open(path, "wb") as fh:
        fh.write(b"fLaC" + b"\x00" + (34).to_bytes(3, "big") + bytes(si)
                 + b"\x84" + len(vc).to_bytes(3, "big") + vc)


def meta_unit():
    d = tempfile.mkdtemp(prefix="pi-meta-")
    make_files(d)
    make_mp3(os.path.join(d, "a.mp3"))
    make_mp3(os.path.join(d, "v.mp3"), vbr=True)
    make_flac(os.path.join(d, "a.flac"))
    open(os.path.join(d, "a.ogg"), "wb").write(b"OggS" + bytes(100))
    m = {n: B.audio_meta(os.path.join(d, n))
         for n in ("a.mp3", "v.mp3", "a.flac", "song.wav", "a.ogg")}
    print("  metadatos:", json.dumps(m, ensure_ascii=False))
    return [
        ("MP3: etiquetas ID3 en tres codificaciones",
         m["a.mp3"].get("title") == "Canci\u00f3n"
         and m["a.mp3"].get("artist") == "Banda"
         and m["a.mp3"].get("album") == "Disco"),
        ("MP3: formato, 128 kbps, 44,1 kHz, estereo",
         m["a.mp3"].get("format") == "MP3" and m["a.mp3"].get("bitrate") == 128
         and m["a.mp3"].get("sampleRate") == 44100
         and m["a.mp3"].get("channels") == 2),
        ("MP3 VBR: sin bitrate de cabecera (el cliente pone el medio)",
         "bitrate" not in m["v.mp3"] and m["v.mp3"].get("sampleRate") == 44100),
        ("FLAC: 48 kHz, estereo y comentarios Vorbis",
         m["a.flac"] == {"format": "FLAC", "sampleRate": 48000, "channels": 2,
                         "title": "Tema", "artist": "Grupo"}),
        ("WAV: 128 kbps, 8 kHz, mono",
         m["song.wav"] == {"format": "WAV", "sampleRate": 8000, "channels": 1,
                           "bitrate": 128}),
        ("otro formato: solo el formato", m["a.ogg"] == {"format": "OGG"}),
    ]


def unit():
    d = tempfile.mkdtemp(prefix="pi-sendfile-")
    make_files(d)
    fl = [{"path": os.path.join(d, n), "name": n, "size": 1}
          for n in ("song.wav", "doc.pdf", "pic.png", "page.html", "x.mp3")]
    res = {"details": {"files": fl}}
    cards = B.files_of("send_file", res)
    kinds = [c["kind"] for c in cards]
    again = B.files_of("send_file", res)
    print("  tarjetas:", kinds, [c.get("missing") for c in cards])
    # historial: la llamada grabada vuelve a dar sus tarjetas
    class Stub:
        state, log, seq, cur = {}, deque(), 0, None
        emit = staticmethod(lambda p: None)
        snapshot = staticmethod(lambda: {})
        release_held = staticmethod(lambda: None)
        load_history = B.Bridge.load_history
        _load_history = B.Bridge._load_history
        hist_lock, gen, hist_gen, preview_gen = threading.Lock(), 0, -1, -1
    b = Stub()
    b.load_history([
        {"role": "user", "content": "pasame el audio"},
        {"role": "assistant", "content": [{"type": "toolCall", "id": "s1",
         "name": "send_file", "arguments": {"paths": ["song.wav"]}}]},
        {"role": "toolResult", "toolCallId": "s1", "toolName": "send_file",
         "content": [{"type": "text", "text": "ok"}],
         "details": {"files": fl[:1]}}])
    hist = [i for i in b.log if i.get("kind") == "tool"]
    hf = hist[0].get("files") if hist else None
    return [
        ("tipos: audio, pdf, imagen, otro (HTML) y uno que no esta",
         kinds == ["audio", "pdf", "image", "other", "audio"]),
        ("el que no esta sale marcado", cards[4].get("missing") is True
         and not any(c.get("missing") for c in cards[:4])),
        ("tamano real, no el que dice la extension",
         cards[0]["size"] == os.path.getsize(fl[0]["path"])),
        ("clave estable entre llamadas",
         [c["key"] for c in cards] == [c["key"] for c in again]),
        ("otra herramienta no da tarjetas",
         B.files_of("read", res) == []),
        ("el historial rehace la tarjeta",
         bool(hf) and hf[0]["name"] == "song.wav" and hf[0]["kind"] == "audio"),
    ]


async def until(js, cond, t=10.0):
    end = asyncio.get_event_loop().time() + t
    while asyncio.get_event_loop().time() < end:
        if await js(cond):
            return True
        await asyncio.sleep(0.15)
    return False


async def in_page():
    checks = []
    base = URL.split("/?")[0]
    with Bridge(), FakeProject() as proj:
        make_files(proj.path)
        async with Page(collect_errors=True) as p:
            js = p.js
            await p.go()
            await asyncio.sleep(0.8)
            await js("setLang('es'); send({type:'open_project', path:%s})"
                     % json.dumps(proj.path))
            await until(js, "state.cwd && !state.loading")
            # pi viene limpio: sin pedirlo, ni herramienta ni instrucciones
            off = await js("[state.sendFile, state.sendFileLive]")
            await js("menuSheet(); goPage('functions')")
            await asyncio.sleep(0.6)
            sw0 = await js("$('#sendFileSw').getAttribute('aria-checked')")
            await js("$('#sendFileSw').click()")
            await asyncio.sleep(0.3)
            dlg = await js("[$('#modalTitle').textContent,"
                           " $('#modalBody') ? $('#modalBody').textContent : '',"
                           " $('#modalExtra').hidden ? null : $('#modalExtra').textContent,"
                           " $('#modalOk').textContent]")
            await js("$('#modalOk').click()")
            on = await until(js, "state.sendFile === true", 4)
            # el siguiente pi arranca con -e send_file.ts
            # (abrir el mismo proyecto no relanza pi: se pasa por el padre)
            await js("$('#sheet').classList.remove('open');"
                     " send({type:'open_project', path:%s})"
                     % json.dumps(os.path.dirname(proj.path)))
            live = await until(js, "state.sendFileLive === true", 8)
            await js("send({type:'open_project', path:%s})" % json.dumps(proj.path))
            await until(js, "state.cwd === %s && !state.loading"
                        % json.dumps(proj.path), 8)
            print("  interruptor:", off, sw0, dlg, on, live)
            checks += [
                ("por defecto apagado: pi arranca sin send_file",
                 off == [False, False] and sw0 == "false"),
                ("el dialogo lo explica con el texto de JP",
                 dlg[0] == "Enviar ficheros" and "Esta función da instrucciones"
                 " y una herramienta al agente para poder enviar y visualizar"
                 " ficheros en la conversación." in "".join(x or "" for x in dlg)),
                ("con Reiniciar ahora y Activar",
                 dlg[2] == "Reiniciar ahora" and dlg[3] == "Activar"),
                ("encendido, el puente lo guarda", on),
                ("y el pi siguiente arranca con la extension", live),
            ]
            await js("send({type:'prompt', message:'sendfile'})")
            ok = await until(js, "document.querySelectorAll('.gimgs .ftile')"
                                 ".length === 4", 10)
            await until(js, "state.running === false", 10)
            strip = await js("""(() => {
              const g = document.querySelector('.gimgs');
              const t = [...g.querySelectorAll('.ftile')];
              const im = g.querySelector('img.tim');
              const r = t[0].getBoundingClientRect();
              return {kinds: t.map(x => [...x.classList].find(c => c.startsWith('k-'))),
                      gone: t.map(x => x.classList.contains('gone')),
                      names: t.map(x => x.querySelector('.fname').textContent),
                      w: Math.round(r.width), h: Math.round(r.height),
                      img: im ? im.getAttribute('src') : null,
                      full: im ? im.dataset.full : null,
                      label: g.closest('.toolgroup').querySelector('.gn').textContent,
                      keys: [...SENT.keys()]};})()""")
            print("  tira:", json.dumps(strip, ensure_ascii=False))
            shot = os.environ.get("PI_SHOT")       # carpeta: capturas a ojo
            if shot:
                await js("main.scrollTop = main.scrollHeight")
                await asyncio.sleep(0.4)
                await p.shot(os.path.join(shot, "sendfile_strip.png"))
            checks += [
                ("cuatro cuadrados de fichero y la imagen como miniatura",
                 ok and strip["kinds"] == ["k-audio", "k-pdf", "k-other", "k-audio"]
                 and bool(strip["img"]) and "thumb=1" in strip["img"]),
                ("cuadrados de 120 px, como las imagenes",
                 strip["w"] == 120 and strip["h"] == 120),
                ("el que ya no esta, tachado", strip["gone"] == [False, False, False, True]),
                ("rotulo del tramo: envio 5 ficheros",
                 "envió 5 ficheros" in strip["label"].lower()),
            ]

            # HTTP: lo sirve el puente, con token y Range
            key = {k: v for k, v in zip(strip["names"], await js(
                "[...document.querySelectorAll('.gimgs .ftile')].map(x => x.dataset.fkey)"))}
            wav = key["song.wav"]
            tok = "?token=" + TOKEN
            no = get(base + "/api/dl/" + wav)
            full = get(base + "/api/dl/" + wav + tok)
            part = get(base + "/api/dl/" + wav + tok, {"Range": "bytes=10-19"})
            att = get(base + "/api/dl/" + wav + tok + "&dl=1")
            htm = get(base + "/api/dl/" + key["page.html"] + tok)
            th = get(base + strip["img"])
            bad = get(base + "/api/dl/" + "0" * 20 + tok)
            mw = get(base + "/api/dl/" + wav + tok + "&meta=1")
            mp = get(base + "/api/dl/" + key["doc.pdf"] + tok + "&meta=1")
            raw = open(os.path.join(proj.path, "song.wav"), "rb").read()
            print("  http:", no[0], full[0], full[1].get("content-type"),
                  part[0], att[1].get("content-disposition"),
                  htm[1].get("content-type"), th[1].get("content-type"),
                  len(th[2]), bad[0])
            checks += [
                ("sin token, 403", no[0] == 403),
                ("con token, el fichero entero y en linea",
                 full[0] == 200 and full[2] == raw
                 and full[1].get("content-type", "").startswith("audio/wav")
                 and "inline" in full[1].get("content-disposition", "")),
                ("Range: 206 con los bytes justos (el audio puede saltar)",
                 part[0] == 206 and part[2] == raw[10:20]),
                ("descargar: adjunto con su nombre",
                 "attachment" in att[1].get("content-disposition", "")
                 and "song.wav" in att[1].get("content-disposition", "")),
                ("un HTML nunca en linea: octet-stream y adjunto",
                 htm[1].get("content-type") == "application/octet-stream"
                 and "attachment" in htm[1].get("content-disposition", "")),
                ("miniatura JPEG pequena de la imagen",
                 th[0] == 200 and th[1].get("content-type") == "image/jpeg"
                 and 0 < len(th[2]) < 60000),
                ("clave desconocida, 404", bad[0] == 404),
                ("meta=1 da los datos del audio en JSON",
                 mw[0] == 200 and json.loads(mw[2]).get("format") == "WAV"),
                ("y nada de un fichero que no es audio",
                 mp[0] == 200 and json.loads(mp[2]) == {}),
            ]

            # audio: hoja alta con el reproductor, lee la duracion
            await js("document.querySelector('.ftile.k-audio').click()")
            await until(js, "sheetPage === 'sentfile'", 5)
            dur = await until(js, "$('.aplayer .adur') && "
                                  "$('.aplayer .adur').textContent === '0:02'", 8)
            await until(js, "$('.aplayer .atech').textContent !== ''", 5)
            await asyncio.sleep(0.5)            # la hoja termina de subir
            lay = await js("""(() => {
              const R = q => $(q).getBoundingClientRect();
              const card = R('#sheet .card'), seek = R('.aplayer .aseek'),
                    spd = R('.aplayer .aspeed'), ctl = R('.aplayer .actl'),
                    cov = R('.aplayer .acover'), dl = R('#sheetBody .fdl');
              const ff = q => getComputedStyle($(q)).fontFamily;
              const sp = getComputedStyle($('.aplayer .aspeed'));
              return {
                tech: [...document.querySelectorAll('.aplayer .atech > div')].map(e => e.textContent),
                techTops: [...document.querySelectorAll('.aplayer .atech > div')].map(e => Math.round(e.getBoundingClientRect().top)),
                name: $('.aplayer .aname').textContent,
                art: $('.aplayer .aart').textContent,
                speedRight: spd.left >= seek.right,
                speedMid: Math.abs((spd.top + spd.bottom) / 2 - (seek.top + seek.bottom) / 2),
                speedBg: sp.backgroundColor === getComputedStyle($('#sheet .card')).backgroundColor,
                speedBorder: sp.borderTopStyle === 'solid',
                bottomGap: Math.round(card.bottom - ctl.bottom),
                coverAbove: cov.bottom < seek.top,
                ctlBelow: ctl.top > seek.bottom,
                fonts: [ff('.aplayer .atimes'), ff('.aplayer .askip'), ff('.aplayer .aspeed')],
                dlText: $('#sheetBody .fdl').textContent.trim(),
                dlIcon: !!$('#sheetBody .fdl svg'),
                dlLabel: $('#sheetBody .fdl').getAttribute('aria-label'),
                dlBg: getComputedStyle($('#sheetBody .fdl')).backgroundColor === sp.backgroundColor,
                dlSize: [Math.round(dl.width), Math.round(dl.height)],
                over: [$('#sheetBody').scrollWidth - $('#sheetBody').clientWidth,
                       $('#sheetBody').scrollHeight - $('#sheetBody').clientHeight]};})()""")
            print("  disposicion:", json.dumps(lay, ensure_ascii=False))
            checks += [
                ("bajo la caratula: formato | bitrate, kHz y canales en lineas",
                 lay["tech"] == ["WAV | 128 kbps", "8 kHz", "mono"]
                 and len(set(lay["techTops"])) == 3),
                ("sin etiquetas: el nombre del fichero y nada de artista",
                 lay["name"] == "song.wav" and lay["art"] == ""),
                ("velocidad a la derecha de la barra, a su altura",
                 lay["speedRight"] and lay["speedMid"] <= 4),
                ("velocidad con marco y el fondo de la hoja",
                 lay["speedBg"] and lay["speedBorder"]),
                ("barra y mandos abajo, caratula arriba (una mano)",
                 lay["coverAbove"] and lay["ctlBelow"] and lay["bottomGap"] < 60),
                ("tiempos, -10/+10 y velocidad sin la mono",
                 not any("Mono" in f for f in lay["fonts"])),
                ("descargar: solo icono, con su nombre accesible",
                 lay["dlText"] == "" and lay["dlIcon"]
                 and lay["dlLabel"] == "Descargar"),
                ("la hoja no desborda (ni scroll lateral ni vertical)",
                 lay["over"] == [0, 0]),
                ("descargar con la estetica de la velocidad",
                 lay["dlBg"] and lay["dlSize"][0] == lay["dlSize"][1] == 34),
            ]
            sh = await js("""(() => {
              const c = $('#sheet .card').getBoundingClientRect();
              return {h: Math.round(c.height), vh: innerHeight,
                      title: $('#sheetTitle').textContent,
                      dl: $('#sheetBody .fdl').getAttribute('href'),
                      play: !!$('.aplayer .aplay svg'),
                      seek: !!$('.aplayer .aseek')};})()""")
            print("  hoja audio:", sh, "duracion", dur)
            if shot:
                await asyncio.sleep(0.4)
                await p.shot(os.path.join(shot, "sendfile_audio.png"))
            # clic de verdad (CDP): sin gesto del usuario Chrome no deja sonar
            r = await js("(() => { const b = $('.aplayer .aplay')"
                         ".getBoundingClientRect(); return [b.x + b.width/2,"
                         " b.y + b.height/2]; })()")
            await asyncio.sleep(0.5)            # la hoja termina de subir
            r = await js("(() => { const b = $('.aplayer .aplay')"
                         ".getBoundingClientRect(); return [b.x + b.width/2,"
                         " b.y + b.height/2]; })()")
            hit = await js("(() => { const e = document.elementFromPoint(%f, %f);"
                           " return e && e.closest('.aplay') ? 'aplay' : (e ? e.className : null); })()"
                           % tuple(r))
            print("  clic en:", r, hit)
            for t in ("mousePressed", "mouseReleased"):
                await p.cmd("Input.dispatchMouseEvent", type=t, x=r[0], y=r[1],
                            button="left", clickCount=1)
            await until(js, "!$('.aplayer audio').paused && $('.aplayer .aplay')"
                            ".getAttribute('aria-label') === 'pause'", 3)
            playing = await js("!$('.aplayer audio').paused")
            icon = await js("$('.aplayer .aplay').getAttribute('aria-label')")
            await js("$('#sheet').classList.remove('open')")
            await asyncio.sleep(0.2)
            paused = await js("$('.aplayer audio').paused")
            print("  sonando:", playing, icon, "tras cerrar pausado:", paused)
            checks += [
                ("tocar el audio abre la hoja casi a pantalla completa",
                 sh["h"] >= 0.9 * sh["vh"] - 2 and sh["title"] == "song.wav"),
                ("con reproductor: play y barra para saltar",
                 sh["play"] and sh["seek"]),
                ("la duracion del audio se lee (0:02)", dur),
                ("boton de descarga como adjunto", "dl=1" in sh["dl"]),
                ("play suena y el boton pasa a pausa",
                 playing is True and icon == "pause"),
                ("al cerrar la hoja el audio se calla", paused is True),
            ]

            # PDF: el mismo visor de la pestana Ficheros
            await js("document.querySelector('.ftile.k-pdf').click()")
            pdf = await until(js, "document.querySelectorAll('.pdfp canvas')"
                                  ".length >= 1", 15)
            checks.append(("el PDF se abre en el visor de PDF.js", pdf))
            await js("$('#sheet').classList.remove('open')")
            await asyncio.sleep(0.3)

            # imagen: al lightbox, la entera
            await js("document.querySelector('.gimgs img.tim').click()")
            await asyncio.sleep(0.3)
            lb = await js("!LB.hidden && LBimg.getAttribute('src')")
            checks.append(("la imagen abre el lightbox con la entera",
                           bool(lb) and "thumb" not in lb and "/api/dl/" in lb))
            print("  problemas:", p.problems)
            checks.append(("sin excepciones ni errores HTTP en la pagina",
                           not p.problems))
    return checks


def ext():
    """La extension con Node de verdad (sendfile_ext.mjs), como bg_probe."""
    npm = os.path.join(os.environ.get("APPDATA", ""), "npm", "node_modules")
    pkg = os.path.join(npm, "@earendil-works", "pi-coding-agent")
    node = shutil.which("node")
    if not (os.path.isdir(pkg) and node):
        return [("hay node y pi instalados", False)]
    r = subprocess.run([node, "tests/sendfile_ext.mjs"], cwd=str(ROOT),
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=60,
                       env=dict(os.environ, PI_PKG=pkg))
    if r.stderr.strip():
        print(r.stderr.strip()[-2000:])
    try:
        return [(n, ok) for n, ok in
                json.loads(r.stdout.strip().splitlines()[-1])]
    except (ValueError, IndexError):
        print(r.stdout[-1500:])
        return [("la extension termina y responde", False)]


async def main():
    return ext() + unit() + meta_unit() + await in_page()


raise SystemExit(report(asyncio.run(main())))
