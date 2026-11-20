"""Historial al instante al abrir una sesion de otro proyecto.

pi tarda 3-5 s en arrancar (carga extensiones). El puente lee el .jsonl de
la sesion y la pinta ya (session_preview): rama activa desde la ultima
entrada por parentId, nombre de session_info. Cuando pi responde, su
get_messages reemplaza la vista previa. Un prompt enviado durante la
previa espera al historial real (held) y luego sale.
fake_pi con PI_FAKE_BOOT=3 hace de pi lento.
"""
import asyncio
import json
import os
import tempfile
import time

from harness import Bridge, FakeProject, Page, report


def entry(i, parent, kind, **kw):
    e = {"type": kind, "id": "e%d" % i,
         "parentId": ("e%d" % parent) if parent else None,
         "timestamp": "2026-11-19T10:00:%02d.000Z" % i}
    e.update(kw)
    return e


def msg(i, parent, role, text):
    content = text if role == "user" else [{"type": "text", "text": text}]
    return entry(i, parent, "message", message={
        "role": role, "content": content, "timestamp": 1763546400000 + i})


def session_file(cwd):
    lines = [
        {"type": "session", "version": 3, "id": "s1", "cwd": cwd,
         "timestamp": "2026-11-19T10:00:00.000Z"},
        msg(1, None, "user", "pregunta desde el disco"),
        msg(2, 1, "assistant", "respuesta desde el disco"),
        msg(3, 2, "user", "rama abandonada"),            # rama vieja
        msg(4, 3, "assistant", "respuesta de la rama abandonada"),
        msg(5, 2, "user", "rama activa"),                # rama viva
        msg(6, 5, "assistant", "ultima respuesta de la rama activa"),
        entry(7, 6, "session_info", name="Sesion del disco"),
    ]
    fd, path = tempfile.mkstemp(suffix=".jsonl", prefix="pi-preview-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        for ln in lines:
            f.write(json.dumps(ln) + "\n")
    return path


FEED = "document.querySelector('#feed').textContent"


async def main():
    checks = []
    with FakeProject() as proj, Bridge(extra={"PI_FAKE_BOOT": "3"}):
        sess = session_file(proj.path)
        try:
            async with Page() as p:
                js = p.js
                await p.go()
                await asyncio.sleep(0.8)
                # cada mensaje que llega, en orden: un `cleared` tras la previa
                # es el blanco con splash que vio JP (dura poco: el sondeo no
                # lo pilla, el registro si)
                await js("window.__msgs = []; const om = ws.onmessage;"
                         " ws.onmessage = e => { try { window.__msgs.push("
                         "JSON.parse(e.data).type); } catch(_){} om(e); }")
                t0 = time.time()
                await js("send({type:'open_project', path:%s, session:%s})"
                         % (json.dumps(proj.path), json.dumps(sess)))
                seen = None
                for _ in range(60):
                    if "respuesta desde el disco" in (await js(FEED) or ""):
                        seen = time.time() - t0
                        break
                    await asyncio.sleep(0.05)
                feed = await js(FEED) or ""
                title = await js("$('#title').textContent")
                print("  previa en %s s, titulo=%r" % (
                    None if seen is None else round(seen, 2), title))
                checks += [
                    ("el historial sale del disco sin esperar a pi (< 1.5 s)",
                     seen is not None and seen < 1.5),
                    ("solo la rama activa",
                     "rama activa" in feed
                     and "ultima respuesta de la rama activa" in feed
                     and "rama abandonada" not in feed),
                    ("el titulo ya es el nombre de la sesion",
                     "Sesion del disco" in (title or "")),
                ]

                # un prompt durante la previa espera al historial real
                await js("send({type:'prompt', message:'hola durante la carga'})")
                await asyncio.sleep(0.5)
                early = await js("[...document.querySelectorAll('.turn')]"
                                 ".filter(t => t.__item && t.__item.kind"
                                 " === 'user').map(t => t.__item.text)")
                real, empty, notes = None, 0, set()
                for _ in range(240):
                    st = await js("[document.querySelector('#feed').textContent,"
                                  " document.querySelectorAll('#feed .turn').length,"
                                  " [...document.querySelectorAll('#feed .note')]"
                                  ".map(n => n.textContent)]")
                    if st[1] == 0:
                        empty += 1           # el chat se quedo en blanco
                    notes.update(st[2])
                    if "primer encargo de la sesion" in (st[0] or ""):
                        real = time.time() - t0
                        break
                    await asyncio.sleep(0.05)
                await asyncio.sleep(1.5)
                types = await js("window.__msgs")
                first = types.index("snapshot") if "snapshot" in types else 0
                after_prev = types[first + 1:]
                print("  tras la previa:", [t for t in after_prev
                                            if t in ("cleared", "snapshot")])
                feed2 = await js(FEED) or ""
                users = await js("[...document.querySelectorAll('.turn')]"
                                 ".filter(t => t.__item && t.__item.kind"
                                 " === 'user').map(t => t.__item.text)")
                print("  real en %s s; vacio %d veces; notas=%s; usuario antes=%s"
                      " despues=%s" % (None if real is None else round(real, 1),
                                       empty, sorted(notes), early, users[-2:]))
                checks += [
                    ("pi responde despues (arranque lento simulado)",
                     real is not None and real > 2.5),
                    ("su get_messages reemplaza la previa",
                     "respuesta desde el disco" not in feed2),
                    ("sin pasar por el chat vacio (ni el splash) en medio",
                     empty == 0 and after_prev.count("cleared") == 0),
                    ("sin la nota de carpeta abajo",
                     not any("project" in n for n in notes)),
                    ("el prompt espera al historial real",
                     "hola durante la carga" not in early),
                    ("y luego sale sobre la sesion ya pintada",
                     "hola durante la carga" in users),
                ]
                checks.append(("sin errores de consola", not p.problems))
        finally:
            os.unlink(sess)

    # --- pi da lo mismo que el disco (lo normal): ni repinta ni parpadea
    with FakeProject() as proj, Bridge(extra={"PI_FAKE_BOOT": "3",
                                              "PI_FAKE_SESSION_MSGS": "1"}):
        sess = session_file(proj.path)
        try:
            async with Page() as p:
                js = p.js
                await p.go()
                await asyncio.sleep(0.8)
                await js("window.__msgs = []; const om = ws.onmessage;"
                         " ws.onmessage = e => { try { window.__msgs.push("
                         "JSON.parse(e.data).type); } catch(_){} om(e); }")
                await js("send({type:'open_project', path:%s, session:%s})"
                         % (json.dumps(proj.path), json.dumps(sess)))
                for _ in range(60):
                    if "rama activa" in (await js(FEED) or ""):
                        break
                    await asyncio.sleep(0.05)
                # marca en los nodos pintados: si se repinta, se pierde
                await js("document.querySelectorAll('#feed .turn')"
                         ".forEach(t => t.__mark = 1)")
                n0 = await js("document.querySelectorAll('#feed .turn').length")
                await asyncio.sleep(4.5)      # pi (3 s de arranque) ya respondio
                types = await js("window.__msgs")
                first = types.index("snapshot")
                after = [t for t in types[first + 1:]
                         if t in ("cleared", "snapshot")]
                kept = await js("[...document.querySelectorAll('#feed .turn')]"
                                ".filter(t => t.__item).every(t => t.__mark === 1)")
                n1 = await js("document.querySelectorAll('#feed .turn').length")
                print("  igual: tras la previa=%s nodos %d -> %d intactos=%s"
                      % (after, n0, n1, kept))
                checks += [
                    ("pi da lo mismo: no se reenvia el chat (sin parpadeo)",
                     after == []),
                    ("los nodos pintados siguen siendo los mismos",
                     kept and n0 == n1 and n0 > 0),
                    ("sin errores de consola (igual)", not p.problems),
                ]
        finally:
            os.unlink(sess)
    return checks


raise SystemExit(report(asyncio.run(main())))
