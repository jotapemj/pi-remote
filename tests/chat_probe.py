"""Chats (v0.138.0): conversacion normal, sin proyecto.

- rail: Nuevo chat (primario) + fantasma; Anadir proyecto secundario;
  secciones Recientes, Chats, Proyectos en ese orden;
- recientes mezclan proyectos y chats, con icono </> o dos bocadillos;
- Chats: los 5 ultimos y "Ver todos" (busqueda solo de chats);
- Nuevo chat arranca un pi ligero en la carpeta de chats: sin extensiones,
  skills, MCP ni AGENTS, prompt propio por fichero, sin -e del puente;
  el chat no entra en la lista de proyectos;
- en un chat: debajo del titulo "Chat", sin boton de cambios; el slash sin
  lo de proyecto ni depuracion; en incognito ademas sin /name /export /fork;
- el fantasma: --no-session, "Incognito", fantasma encendido;
- con un turno en marcha, cambiar de conversacion avisa antes.
- incognito con mensajes: salir (otro chat, sesion, proyecto) avisa que
  se descarta; cancelar se queda.
"""
import asyncio
import json
import os
import tempfile
from pathlib import Path

from harness import Bridge, FakeProject, Page, report

ARGV = Path(tempfile.gettempdir()) / ("_chat_argv_%d.jsonl" % os.getpid())

SPY = """window.__sent = []; if(!ws.__spy){ const o = ws.send.bind(ws);
  ws.send = s => { try { const m = JSON.parse(s);
    if(m.type === 'open_project' || m.type === 'new_session') __sent.push(m); } catch(e){}
    return o(s); }; ws.__spy = 1; }"""


def last_argv():
    try:
        return json.loads(ARGV.read_text(encoding="utf-8").strip().splitlines()[-1])
    except (OSError, IndexError, ValueError):
        return []


async def wait(js, cond, t=10):
    for _ in range(int(t / 0.2)):
        if await js(cond):
            return True
        await asyncio.sleep(0.2)
    return False


async def main():
    checks = []
    ARGV.unlink(missing_ok=True)
    with FakeProject("chats", sessions=7) as chats, \
            FakeProject("code", sessions=1) as code, \
            Bridge(extra={"PI_CHAT_DIR": chats.path, "PI_FAKE_ARGV": str(ARGV)}):
        async with Page(port=9351, collect_errors=True) as p:
            js = p.js
            await p.go()
            await js("setLang('es')")
            await js("send({type:'open_project', path:%s})" % json.dumps(code.path))
            await wait(js, "!!state.cwd && state.alive && !state.loading")
            await asyncio.sleep(0.8)
            proj_argv = last_argv()

            # --- rail
            await js("openRail ? openRail() : $('#railBtn').click()")
            await asyncio.sleep(0.6)
            r = await js("""(() => {
              const vis = el => !!el && !el.hidden && el.offsetParent !== null;
              const y = id => $(id).getBoundingClientRect().top;
              const bg = id => getComputedStyle($(id)).backgroundColor;
              const path = k => (ICONS[k] || '').slice(0, 40);
              const rec = [...$('#chats').querySelectorAll('.sess')].map(b => {
                const d = (b.querySelector('svg path') || {}).getAttribute ?
                  b.querySelector('svg path').getAttribute('d').slice(0, 40) : '';
                return {kind: d === path('kindChat') ? 'chat' : d === path('kindCode') ? 'code' : '?',
                        hint: b.querySelector('small') ? b.querySelector('small').textContent : ''};
              });
              return {order: y('#chatHead') < y('#convHead') && y('#convHead') < y('#projHead'),
                      heads: [$('#chatHead').textContent, $('#convHead').textContent,
                              $('#projHead').textContent],
                      newBg: bg('#newChatBtn'), addBg: bg('#addBtn'),
                      ghost: vis($('#ghostBtn')) && !!$('#ghostBtn svg'),
                      newTxt: $('#newChatBtn').textContent.trim(),
                      convs: [...$('#convs').querySelectorAll('.sess')].map(b => b.textContent.trim()),
                      rec};
            })()""")
            print("   rail:", json.dumps(r, ensure_ascii=False)[:600])
            kinds = {x["kind"] for x in r["rec"]}
            checks += [
                ("orden: Recientes, Chats, Proyectos", r["order"]),
                ("Nuevo chat primario (ambar) y fantasma; Anadir proyecto secundario",
                 r["newTxt"] == "Nuevo chat" and r["ghost"]
                 and r["newBg"] not in ("rgba(0, 0, 0, 0)", "transparent")
                 and r["addBg"] in ("rgba(0, 0, 0, 0)", "transparent")),
                ("recientes con icono: </> de proyecto y bocadillos de chat",
                 kinds == {"chat", "code"} and "?" not in kinds),
                ("un chat en recientes dice 'Chat' donde iria el proyecto",
                 any(x["kind"] == "chat" and x["hint"].startswith("Chat")
                     for x in r["rec"])),
                ("Chats: los 5 ultimos y 'Ver todos'",
                 len(r["convs"]) == 6 and r["convs"][-1] == "Ver todos"),
            ]

            # --- ver todos: la busqueda, solo chats
            await js("[...$('#convs').querySelectorAll('.sess')].pop().click()")
            await asyncio.sleep(0.8)
            sv = await js("""[...$('#searchList').querySelectorAll('.srow')]
                             .map(b => b.querySelector('.sp').textContent)""")
            checks.append(("'Ver todos' lista los 7 chats y nada mas",
                           len(sv) == 7 and set(sv) == {"Chat"}))
            await js("closeSearch()")
            await asyncio.sleep(0.4)

            # --- nuevo chat
            await js(SPY)
            await js("$('#newChatBtn').click()")
            ok = await wait(js, "state.chat === true && !state.loading")
            await asyncio.sleep(0.8)
            a = last_argv()
            st = await js("""({sub: $('#sub').textContent.trim(),
                chatmode: document.body.classList.contains('chatmode'),
                changes: $('#changesBtn').hidden || getComputedStyle($('#changesBtn')).display === 'none',
                recent: (state.recent || []).map(x => x.path), inc: state.incognito})""")
            await js("box.textContent = '/'; box.dispatchEvent(new Event('input'))")
            await asyncio.sleep(0.4)
            cmds = await js("[...document.querySelectorAll('.pal .pi, #palette .row, .cmdrow')]"
                            ".map(e => e.textContent).join(' ')")
            await js("box.textContent = ''; box.dispatchEvent(new Event('input'))")
            vis = await js("CMDS.filter(cmdOk).map(c => c.n)")
            sysf = Path(chats.path) / ".prompt" / "system.md"
            print("   chat argv:", a, "\n   estado:", st)
            want = {"--no-extensions", "--no-skills", "--no-prompt-templates",
                    "--no-mcp", "--no-context-files", "--system-prompt",
                    "--append-system-prompt"}
            checks += [
                ("Nuevo chat abre un chat", ok and st["inc"] is False),
                ("pi ligero: sin extensiones, skills, MCP ni AGENTS; prompt propio",
                 want <= set(a) and "--no-session" not in a),
                ("sin las extensiones del puente (ask_user, tareas, ficheros)",
                 not any(x.endswith((".ts", ".js")) for x in a)
                 and "--no-extensions" not in proj_argv),
                ("prompt del chat en fichero, con la fecha",
                 sysf.is_file() and "Current date:" in sysf.read_text(encoding="utf-8")
                 and str(sysf) in a),
                ("el chat no entra en Proyectos",
                 not any(x.lower() == chats.path.lower() for x in st["recent"])),
                ("cabecera: 'Chat' y sin boton de cambios",
                 st["sub"] == "Chat" and st["chatmode"] and st["changes"]),
                ("slash del chat sin lo de proyecto ni depuracion",
                 not set(vis) & {"bash", "changes", "files", "tasks", "project", "cwd",
                                 "sessdir", "tree", "pend", "state", "ping"}),
                ("slash del chat con lo de conversacion",
                 {"new", "model", "think", "compact", "stats", "name", "export",
                  "fork", "resume", "help"} <= set(vis)),
            ]

            # --- titulo de un chat: "Chat" hasta la primera respuesta
            head = "[$('#title').textContent.trim(), $('#sub').classList.contains('on'), $('#sub').textContent.trim()]"
            await js("state.sessionName = null; feed.innerHTML = ''; nodes.clear(); paint()")
            await asyncio.sleep(0.5)
            t1 = await js(head)
            await js("ws.onmessage({data: JSON.stringify({type: 'item', item: {id: 990001,"
                     " kind: 'assistant', text: 'hola', t: Date.now() / 1000}})})")
            await asyncio.sleep(0.6)
            t2 = await js(head)
            await js("state.sessionName = 'Receta de pan'; paint()")
            await asyncio.sleep(0.6)
            t3 = await js(head)
            print("   titulo chat:", t1, t2, t3)
            checks += [
                ("chat sin nombre ni respuesta: titulo 'Chat', sin linea debajo",
                 t1[0] == "Chat" and t1[1] is False),
                ("responde sin nombre: 'Sesión sin título' con 'Chat' debajo",
                 t2[0] == "Sesión sin título" and t2[1] is True and t2[2] == "Chat"),
                ("llega el nombre: el nombre con 'Chat' debajo",
                 t3[0] == "Receta de pan" and t3[1] is True and t3[2] == "Chat"),
            ]

            # --- incognito
            await js("openRail ? openRail() : $('#railBtn').click()")
            await asyncio.sleep(0.4)
            await js("$('#ghostBtn').click()")
            ok = await wait(js, "state.incognito === true && !state.loading")
            await asyncio.sleep(1.8)          # rail 360 + dibujo 650 + brillo 475
            a2 = last_argv()
            inc = await js("""({title: $('#title').textContent.trim(),
                ghostT: (() => { const g = $('#tGhost').getBoundingClientRect(),
                  t = $('#title').getBoundingClientRect();
                  return g.width > 10 && g.right <= t.left + 1
                    && Math.abs((g.top + g.bottom) / 2 - (t.top + t.bottom) / 2) < 3; })(),
                rowOp: +getComputedStyle($('#title').parentNode).opacity,
                sub: $('#sub').classList.contains('on'),
                dash: (() => { const c = $('.dashring'),
                  bx = $('#box').getBoundingClientRect(), cb = c.getBoundingClientRect();
                  // fila de arriba del canvas: rayas = muchos saltos pintado/vacio
                  const g = c.getContext('2d'), d = g.getImageData(0, 0, c.width, 1).data;
                  let flips = 0, prev = false;
                  for(let x = 0; x < c.width; x++){ const p = d[x * 4 + 3] > 20;
                    if(p !== prev) flips++; prev = p; }
                  return {shown: getComputedStyle(c).display !== 'none',
                    fit: Math.abs(cb.left - bx.left) < 1 && Math.abs(cb.width - bx.width) < 1
                      && Math.abs(cb.height - bx.height) < 1,
                    flips, border: getComputedStyle($('#box')).borderTopColor}; })(),
                on: $('#ghostBtn').classList.contains('on'), sent: __sent})""")
            ivis = await js("CMDS.filter(cmdOk).map(c => c.n)")
            # animacion del borde: salir enciende la ola abajo y recoge hacia
            # arriba; entrar dibuja con la ola y la apaga abajo
            st = "dashRing.state()"
            vis_ = "getComputedStyle($('.dashring')).display !== 'none'"
            await js("void dashRing.set(false)")
            await asyncio.sleep(0.2)
            o1 = await js(st)                    # encendiendo: dash 1, shine sube
            await asyncio.sleep(0.45)
            o2 = await js(st)                    # recogiendo
            await asyncio.sleep(0.6)
            o3 = await js("[%s, %s]" % (vis_, st))
            await js("void dashRing.set(true)")
            await asyncio.sleep(0.3)
            i1 = await js("[%s, %s]" % (st, vis_))
            await asyncio.sleep(0.5)
            i2 = await js(st)                    # dibujado, brillo apagandose
            await asyncio.sleep(0.6)
            i3 = await js("[%s, document.body.classList.contains('dashon')]" % st)
            print("   anillo salir:", o1, o2, o3)
            print("   anillo entrar:", i1, i2, i3)
            print("   incognito argv:", a2[-1], inc["title"], inc["sub"], inc["dash"], inc["rowOp"])
            checks += [
                ("el fantasma abre un chat incognito: --no-session",
                 ok and "--no-session" in a2),
                ("incognito: titulo 'Chat incógnito', sin linea debajo, fantasma encendido",
                 inc["title"] == "Chat incógnito" and inc["sub"] is False and inc["on"]),
                ("incognito: slash sin /name, /export ni /fork; /new y /resume siguen",
                 not set(ivis) & {"name", "export", "fork"}
                 and {"new", "resume", "model"} <= set(ivis)),
                ("incognito: salir enciende la ola abajo y luego recoge",
                 o1["dash"] == 1 and 0 < o1["shine"] < 1
                 and 0 < o2["dash"] < 1 and o2["shine"] == 1),
                ("incognito: al acabar de salir el punteado se oculta",
                 o3[0] is False and o3[1]["dash"] == 0),
                ("incognito: entrar dibuja con la ola encendida",
                 0 < i1[0]["dash"] < 1 and i1[0]["shine"] == 1 and i1[1]),
                ("incognito: cerrado, el brillo se apaga y queda el punteado",
                 i2["dash"] == 1 and 0 < i2["shine"] < 1
                 and i3[0]["shine"] == 0 and i3[1] is True),
                ("incognito: fantasma delante del titulo, centrado, bloque visible",
                 inc["ghostT"] is True and inc["rowOp"] == 1),
                ("incognito: punteado pintado en rayas, del tamano del campo, sin borde",
                 inc["dash"]["shown"] and inc["dash"]["fit"] and inc["dash"]["flips"] > 40
                 and inc["dash"]["border"] == "rgba(0, 0, 0, 0)"),
                ("los botones mandan open_project a la carpeta de chats",
                 [m.get("incognito") for m in inc["sent"]] == [False, True]
                 and all(m.get("path") == chats.path or
                         m.get("path", "").lower() == chats.path.lower()
                         for m in inc["sent"])),
            ]

            # --- turno en marcha: cambiar avisa antes
            await js("__sent = []; state.running = true")
            await js("openConv(%s, null)" % json.dumps(code.path))
            await asyncio.sleep(0.4)
            m = await js("[$('#modal').classList.contains('open'), $('#modalTitle').textContent,"
                         " __sent.length]")
            await js("$('#modalNo').click()")
            await asyncio.sleep(0.3)
            none = await js("__sent.length")
            checks += [
                ("turno en marcha: avisa antes de cambiar",
                 m[0] is True and m[1] == "Hay un turno en marcha" and m[2] == 0),
                ("cancelar no cambia nada", none == 0),
            ]

            # --- incognito empezado: salir avisa que se descarta
            await js("state.running = false")
            await js("send({type:'prompt', message:'hola'})")
            started = await wait(js, "incogLive() && !state.running")
            await asyncio.sleep(0.4)
            await js("__sent = []; $('#newChatBtn').click()")
            await asyncio.sleep(0.4)
            d = await js("[$('#modal').classList.contains('open'), $('#modalTitle').textContent,"
                         " $('#modalBody').textContent, $('#modalOk').textContent, __sent.length]")
            await js("$('#modalNo').click()")
            await asyncio.sleep(0.3)
            kept = await js("[__sent.length, state.incognito]")
            await js("$('#ghostBtn').click()")        # nuevo incognito: tambien avisa
            await asyncio.sleep(0.4)
            g = await js("[$('#modal').classList.contains('open'), __sent.length]")
            await js("$('#modalOk').click()")
            await asyncio.sleep(0.4)
            gone = await js("__sent.map(m => m.type)")
            print("   salir de incognito:", d, kept, g, gone)
            checks += [
                ("incognito con mensajes: salir avisa que se descarta",
                 started and d[0] is True and d[1] == "¿Salir del chat incógnito?"
                 and "descartar" in d[2] and d[3] == "Descartar" and d[4] == 0),
                ("cancelar se queda en el incognito", kept == [0, True]),
                ("otro incognito tambien avisa; Descartar lo manda",
                 g == [True, 0] and gone == ["new_session"]),
            ]
            problems = [x for x in p.problems if "favicon" not in x[1]]
            checks.append(("sin fallos en consola", not problems))
            if problems:
                print("   consola:", problems[:3])
    ARGV.unlink(missing_ok=True)
    return checks


raise SystemExit(report(asyncio.run(main())))
