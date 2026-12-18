"""Archivos del movil al PC (menu + > Archivos).

El cliente sube cada archivo al elegirlo (POST /api/upload, cuerpo crudo) a
la carpeta de subidas, FUERA del proyecto; al enviar, el prompt lleva las
claves y el puente pega las rutas al final en un bloque [Attached files]:
- unidad: nombres seguros, carpeta por proyecto, bloque ida y vuelta,
  solo claves de subidas, el historial rehace las fichas;
- HTTP: sin token 403, sin proyecto 409, guarda los bytes fuera del
  proyecto, nombres repetidos y con ruta, tope 413;
- en la pagina: fila del menu, ficha con progreso, aviso al pasar el tope,
  no envia con subidas a medias, burbuja con el cuadrado y lo que llega a pi.
"""
import asyncio
import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from collections import deque

from harness import ROOT, URL, Bridge, FakeProject, Page, report, TOKEN

UP = tempfile.mkdtemp(prefix="pi-upload-")
os.environ["PI_UPLOAD_DIR"] = UP          # antes de importar el puente
sys.path.insert(0, str(ROOT))
import pi_web_bridge as B          # noqa: E402

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
MAX = 4096                                # tope del puente en esta prueba
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000b4944415478da63fccf00000301010018dd8db00000"
    "000049454e44ae426082")


def post(url, body, headers=None):
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, None


def unit():
    names = {n: B.safe_name(n) for n in
             ["../a/b:c?.txt", "CON.txt", "", "  nota. ", "x" * 200 + ".pdf",
              "C:\\Users\\u\\foto.jpg"]}
    print("  nombres:", names)
    proj = tempfile.mkdtemp(prefix="pi-proj-")
    d1, d2 = B.upload_dir(proj), B.upload_dir(proj + os.sep)
    msg = B.with_uploads("mira esto", [{"path": "C:\\x\\a.txt"},
                                       {"path": "C:\\x\\b c.pdf"}])
    os.makedirs(d1, exist_ok=True)
    real = os.path.join(d1, "real.txt")
    open(real, "w").write("hola")
    txt, cards = B.split_uploads(B.with_uploads("ver", [{"path": real}]))
    only, cards2 = B.split_uploads(B.with_uploads("", [{"path": real}]))
    mid = "antes\n\n[Attached files]\nC:\\x.txt\n\ny luego texto"
    # una clave de un fichero que NO es subida no cuela
    out = os.path.join(proj, "secreto.txt")
    open(out, "w").write("no")
    k_out = B.file_card({"path": out})["key"]
    k_up = B.file_card({"path": real})["key"]
    got = B.upload_cards([k_out, k_up, "zz", 5])

    class Stub:
        state, log, seq, cur = {}, deque(), 0, None
        emit = staticmethod(lambda p: None)
        snapshot = staticmethod(lambda: {})
        release_held = staticmethod(lambda: None)
        load_history = B.Bridge.load_history
        _load_history = B.Bridge._load_history
        hist_lock, gen, hist_gen, preview_gen = threading.Lock(), 0, -1, -1
    b = Stub()
    b.load_history([{"role": "user",
                     "content": B.with_uploads("lee esto", [{"path": real}])},
                    {"role": "user",
                     "content": B.with_uploads("", [{"path": real}])}])
    us = [i for i in b.log if i.get("kind") == "user"]
    print("  historial:", us)
    # foto: va como imagen y su original en el bloque; ficha solo del resto
    png = os.path.join(d1, "foto.png")
    open(png, "wb").write(PNG)
    b2 = Stub()
    b2.log = deque()
    img_block = {"type": "image", "data": "aGk=", "mimeType": "image/png"}
    b2.load_history([
        {"role": "user", "content": [
            {"type": "text", "text": B.with_uploads("guardala", [{"path": png}])},
            img_block]},
        {"role": "user", "content": [
            {"type": "text", "text": B.with_uploads(
                "las dos", [{"path": real}, {"path": png}])}, img_block]}])
    u2 = [i for i in b2.log if i.get("kind") == "user"]
    print("  historial con foto:", [(i["text"], [f["name"] for f in i.get("files", [])])
                                     for i in u2])
    return [
        ("nombres: sin ruta, sin caracteres de Windows, reservados y largos",
         names["../a/b:c?.txt"] == "b_c_.txt"
         and names["CON.txt"] == "_CON.txt" and names[""] == "file"
         and names["  nota. "] == "nota"
         and names["x" * 200 + ".pdf"].endswith(".pdf")
         and len(names["x" * 200 + ".pdf"]) == 120
         and names["C:\\Users\\u\\foto.jpg"] == "foto.jpg"),
        ("carpeta por proyecto, estable y fuera de el",
         d1 == d2 and str(d1).startswith(UP)
         and not str(d1).startswith(proj)),
        ("el bloque: texto, cabecera y una ruta por linea",
         msg == "mira esto\n\n[Attached files]\nC:\\x\\a.txt\nC:\\x\\b c.pdf"),
        ("y vuelta: texto limpio y fichas",
         txt == "ver" and len(cards) == 1 and cards[0]["name"] == "real.txt"
         and only == "" and len(cards2) == 1),
        ("un bloque a mitad de texto no se toca",
         B.split_uploads(mid) == (mid, [])),
        ("solo valen claves de ficheros subidos",
         [c["name"] for c in got] == ["real.txt"]),
        ("foto: sin ficha repetida, y el resto si",
         len(u2) == 2 and u2[0]["text"] == "guardala"
         and not u2[0].get("files") and len(u2[0]["images"]) == 1
         and [f["name"] for f in u2[1]["files"]] == ["real.txt"]),
        ("el historial rehace las fichas y quita el bloque",
         len(us) == 2 and us[0]["text"] == "lee esto"
         and us[0]["files"][0]["name"] == "real.txt"
         and us[1]["text"] == "" and len(us[1]["files"]) == 1
         and "path" not in us[0]["files"][0]),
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
    api = base + "/api/upload?token=" + TOKEN + "&name="
    with Bridge(extra={"PI_UPLOAD_DIR": UP, "PI_UPLOAD_MAX": str(MAX)}), \
            FakeProject() as proj:
        no_tok = post(base + "/api/upload?name=a.txt", b"x")
        async with Page(collect_errors=True) as p:
            js = p.js
            await p.go()
            await asyncio.sleep(0.8)
            await js("setLang('es'); send({type:'open_project', path:%s})"
                     % json.dumps(proj.path))
            await until(js, "state.cwd && !state.loading")

            # HTTP
            a = post(api + "notas.txt", b"uno")
            a2 = post(api + "notas.txt", b"dos")
            ev = post(api + urllib.request.quote("..\\..\\evil.txt"), b"e")
            big = post(api + "big.bin", b"x" * (MAX + 1))
            d = B.upload_dir(proj.path)
            on_disk = sorted(os.listdir(d)) if os.path.isdir(d) else []
            print("  http:", no_tok, a, a2, ev, big[0], on_disk)
            checks += [
                ("sin token, 403", no_tok[0] == 403),
                ("sube: ficha con nombre, tamano y clave",
                 a[0] == 200 and a[1]["name"] == "notas.txt"
                 and a[1]["size"] == 3 and len(a[1]["key"]) == 20),
                ("nombre repetido: (2), sin pisar",
                 a2[0] == 200 and a2[1]["name"] == "notas (2).txt"
                 and open(os.path.join(d, "notas.txt"), "rb").read() == b"uno"),
                ("una ruta en el nombre no sale de la carpeta",
                 ev[0] == 200 and ev[1]["name"] == "evil.txt"
                 and os.path.isfile(os.path.join(d, "evil.txt"))),
                ("pasado el tope, 413 y nada a medias en disco",
                 big[0] == 413 and on_disk == ["evil.txt", "notas (2).txt",
                                               "notas.txt"]),
                ("nada cae dentro del proyecto",
                 not any(n in os.listdir(proj.path)
                         for n in ("notas.txt", "evil.txt"))),
            ]

            # menu +
            await js("$('#slashBtn').click()")
            await asyncio.sleep(0.4)
            menu = await js("""[...document.querySelectorAll('#plusMenu .pmi')]
              .filter(b => !b.hidden).map(b => [b.dataset.act, b.textContent.trim(),
               !!b.querySelector('svg path')])""")
            await js("plusOpen(false)")
            print("  menu:", menu)
            checks.append(("el + tiene Archivos, con icono, al final",
                           menu and menu[-1][0] == "files"
                           and menu[-1][1] == "Archivos" and menu[-1][2]))

            # ficha: sube y queda con su tamano
            await js("addFile(new File(['hola mundo'], 'informe.txt'))")
            first = await js("$('#thumbsIn .fchip .fcs').textContent")
            done = await until(js, "pendingFiles.length === 1 && !!pendingFiles[0].card", 6)
            chip = await js("""(() => { const c = $('#thumbsIn .fchip');
              return c && {n: c.querySelector('.fcn').textContent,
                s: c.querySelector('.fcs').textContent,
                up: c.classList.contains('up'), w: Math.round(c.getBoundingClientRect().width),
                open: $('#thumbs').classList.contains('open')}; })()""")
            # tope en el cliente: aviso, sin ficha
            await js("addFile(new File([new Uint8Array(UPLOAD_MAX + 1)], 'enorme.iso'))")
            await asyncio.sleep(0.3)
            big_note = await js("[...document.querySelectorAll('.note')].pop().textContent")
            nchips = await js("document.querySelectorAll('#thumbsIn .fchip').length")
            # con una subida a medias: aro al 40 %, fondo oscuro, enviar apagado
            notes0 = await js("document.querySelectorAll('.note').length")
            await js("window.__c = pendingFiles[0].card; pendingFiles[0].card = null;"
                     " pendingFiles[0].pct = 40; fileChip(pendingFiles[0])")
            await asyncio.sleep(0.5)
            mid = await js("""(() => { const c = $('#thumbsIn .fchip'), s = $('#send');
              const rf = c.querySelector('.upr .rf');
              return {up: c.classList.contains('up'),
                ring: +getComputedStyle(c.querySelector('.upr')).opacity,
                off: parseFloat(getComputedStyle(rf).strokeDashoffset),
                bg: getComputedStyle(c).backgroundColor,
                icon: +getComputedStyle(c.querySelector('.fci')).opacity,
                wait: s.classList.contains('upwait'),
                pe: getComputedStyle(s).pointerEvents}; })()""")
            await js("box.value = 'mira'; submit()")
            await asyncio.sleep(0.3)
            notes1 = await js("document.querySelectorAll('.note').length")
            held = await js("box.value")
            await js("pendingFiles[0].card = window.__c; fileChip(pendingFiles[0])")
            await asyncio.sleep(0.4)
            after = await js("""({wait: $('#send').classList.contains('upwait'),
              bg: getComputedStyle($('#thumbsIn .fchip')).backgroundColor})""")
            print("  ficha:", chip, big_note, nchips, mid, after, held)
            shot = os.environ.get("PI_SHOT")       # carpeta: capturas a ojo
            if shot:
                await p.shot(os.path.join(shot, "upload_chip.png"))
            checks += [
                ("la ficha sube y muestra el tamano",
                 done and chip and chip["n"] == "informe.txt"
                 and chip["s"] == "10 B" and not chip["up"] and chip["open"]),
                ("ficha ancha, no el cuadrado de 56 px", chip and chip["w"] > 120),
                ("sin porcentaje: desde el principio, el tamano",
                 first == "10 B"),
                ("mas de 100 MB: aviso con el nombre, sin ficha",
                 big_note == "enorme.iso pasa de 100 MB" and nchips == 1),
                ("subiendo: aro visible al 40 % en lugar del icono",
                 mid["up"] and mid["ring"] == 1 and abs(mid["off"] - 60) < 0.5
                 and mid["icon"] == 0),
                ("subiendo: fondo de la ficha mas oscuro",
                 mid["bg"] != after["bg"]),
                ("subiendo: enviar apagado, sin aviso, el texto se queda",
                 mid["wait"] and mid["pe"] == "none" and notes1 == notes0
                 and held == "mira"),
                ("al terminar, enviar vuelve", not after["wait"]),
            ]

            # enviar: burbuja con el cuadrado y rutas al final del prompt
            await js("submit()")
            got = await until(js, "[...document.querySelectorAll('.said')]"
                                  ".some(e => e.textContent.includes('RECIBIDO'))", 8)
            res = await js("""(() => {
              const u = [...document.querySelectorAll('.msg.mine')].pop();
              const s = [...document.querySelectorAll('.said')].pop().textContent;
              return {tiles: [...u.querySelectorAll('.ufiles .ftile .fname')].map(e => e.textContent),
                      text: u.querySelector('.utext') ? u.querySelector('.utext').textContent : '',
                      said: s, open: $('#thumbs').classList.contains('open'),
                      left: pendingFiles.length}; })()""")
            print("  envio:", json.dumps(res, ensure_ascii=False))
            if shot:
                await p.shot(os.path.join(shot, "upload_sent.png"))
            raw = res["said"].split("RECIBIDO:0:", 1)[-1].strip()
            try:
                sent = json.loads(raw)
            except ValueError:
                sent = ""
            path = os.path.join(str(d), "informe.txt")
            checks += [
                ("la burbuja: el texto y el cuadrado del archivo",
                 got and res["tiles"] == ["informe.txt"] and res["text"] == "mira"),
                ("a pi le llega el texto y la ruta absoluta al final",
                 sent == "mira\n\n[Attached files]\n" + path),
                ("la fila de fichas se vacia", not res["open"] and res["left"] == 0),
            ]
            # tocar el cuadrado abre la hoja del fichero
            await js("[...document.querySelectorAll('.ufiles .ftile')].pop().click()")
            sheet = await until(js, "sheetPage === 'sentfile'", 4)
            checks.append(("tocar el cuadrado abre su hoja", sheet))
            await js("$('#sheet').classList.remove('open')")

            # imagen: la ve el modelo Y su original queda en el PC
            await js("filesToImages([new File([Uint8Array.from(atob(%s), c => c.charCodeAt(0))],"
                     " 'captura.png', {type: 'image/png'})])"
                     % json.dumps(__import__("base64").b64encode(PNG).decode()))
            iup = await until(js, "pendingImages.length === 1 && pendingImages[0].up"
                                  " && !!pendingImages[0].up.card", 6)
            await js("box.value = 'guardala en el escritorio'; submit()")
            got2 = await until(js, "[...document.querySelectorAll('.said')]"
                                   ".some(e => e.textContent.includes('RECIBIDO:1:'))", 8)
            r2 = await js("""(() => {
              const u = [...document.querySelectorAll('.msg.mine')].pop();
              const s = [...document.querySelectorAll('.said')].pop().textContent;
              return {imgs: u.querySelectorAll('.uimgs img').length,
                      tiles: u.querySelectorAll('.ftile').length, said: s}; })()""")
            try:
                sent2 = json.loads(r2["said"].split("RECIBIDO:1:", 1)[-1].strip())
            except ValueError:
                sent2 = ""
            ipath = os.path.join(str(d), "captura.png")
            print("  imagen:", iup, r2["imgs"], r2["tiles"], repr(sent2))
            checks += [
                ("imagen: el original se sube al elegirla", iup),
                ("a pi le llegan la imagen y su ruta",
                 got2 and sent2 == "guardala en el escritorio\n\n[Attached files]\n"
                 + ipath),
                ("los bytes guardados son los originales",
                 os.path.isfile(ipath) and open(ipath, "rb").read() == PNG),
                ("en la burbuja, solo la imagen (sin ficha)",
                 r2["imgs"] == 1 and r2["tiles"] == 0),
            ]
            checks.append(("sin errores en la pagina", not p.problems))
            if p.problems:
                print("  problemas:", p.problems)
    return checks


async def main():
    return unit() + await in_page()


raise SystemExit(report(asyncio.run(main())))
