"""Panel de tareas en segundo plano, del lado del puente y de la pagina.

La extension deja las tareas en una carpeta; aqui se fabrican a mano (con
un proceso vivo de verdad para la que corre) en una carpeta temporal:
- la tira muestra las de ESTE proyecto, vivas o recientes, con su estado y
  la ultima linea de salida limpia (sin \\r de barra ni colores);
- tocar una abre su hoja con el log y Parar; parar mata el proceso y la
  apunta como parada sin despertar al agente;
- una de otro proyecto no se ve ni se lee;
- el aviso de la extension (mensaje custom) sale como nota traducida;
- el selector Apagado/Basico/Avanzado de Funciones: encender ofrece
  aplicar las reglas de bash (shellTools.bg_run y bg_watch en la config de
  permission-system) y lo escribe; avanzado avisa del coste;
- una vigilancia (bg_watch) se ve como tal: tira, hoja con eventos, notas;
- el aborto agresivo no toca las tareas ni lo que cuelga de ellas.
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time

from harness import ROOT, Bridge, FakeProject, Page, report

sys.path.insert(0, str(ROOT))
import pi_web_bridge as B          # noqa: E402

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def job(d, jid, cwd, status, pid=0, code=None, ended=None, label=None,
        log="", codefile=None):
    now = time.time() * 1000
    j = {"id": jid, "label": label or "tarea %d" % jid,
         "command": "make %d" % jid, "cwd": cwd, "pid": pid,
         "started": now - 65000, "status": status, "code": code,
         "ended": ended}
    with open(os.path.join(d, "%d.json" % jid), "w", encoding="utf-8") as f:
        json.dump(j, f)
    with open(os.path.join(d, "%d.log" % jid), "w", encoding="utf-8",
              newline="") as f:
        f.write(log)
    if codefile is not None:
        with open(os.path.join(d, "%d.code" % jid), "w") as f:
            f.write(codefile)


def hex_rgb(h):
    h = h.lstrip("#")
    return "rgb(%d, %d, %d)" % tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def unit():
    rows = [(10, 1, 0, "bash"), (11, 10, 0, "make"), (12, 11, 0, "gcc"),
            (20, 1, 0, "otro")]
    keep = B.bg_protected(rows, pids={10})
    note = lambda d: B.Bridge.bg_note(None, {"content": "x", "details": d})
    ev = note({"id": 6, "label": "log", "status": "event", "watch": True,
               "events": 2, "line": "epoch 3"})
    ex = note({"id": 6, "label": "log", "status": "killed", "watch": True,
               "reason": "timeout", "events": 4})
    nz = note({"id": 6, "label": "log", "status": "killed", "watch": True,
               "reason": "noisy"})
    fl = note({"id": 6, "label": "log", "status": "failed", "watch": True,
               "code": 1})
    print("  notas de vigilancia:", [x["key"] for x in (ev, ex, nz, fl)])
    return [("el aborto agresivo respeta la tarea y todo lo que cuelga",
             keep == {10, 11, 12}),
            ("vigilancia: evento, caducada, ruidosa y fallida, cada una su nota",
             [x["key"] for x in (ev, ex, nz, fl)]
             == ["bg_event", "bg_expired", "bg_noisy", "bg_failed"]
             and ev["args"]["line"] == "epoch 3" and ex["args"]["n"] == 4
             and nz["level"] == "warn"),
            ("bg_watch tambien enlaza su fila con la tarea",
             B.bg_task_id("bg_watch", {"details": {"id": 9}}) == 9)]


async def in_page():
    checks = []
    tmp = tempfile.mkdtemp(prefix="pi-bgpanel-")
    jobs = os.path.join(tmp, "jobs")
    os.makedirs(jobs)
    cfg = os.path.join(tmp, "perm.json")
    with open(cfg, "w") as f:
        json.dump({"permission": {"*": "allow"}}, f)
    sleeper = subprocess.Popen([sys.executable, "-c",
                                "import time; time.sleep(120)"])
    try:
        with FakeProject() as proj, Bridge(extra={
                "PI_REMOTE_JOBS": jobs, "PI_REMOTE_PERMCFG": cfg}):
            now = time.time() * 1000
            job(jobs, 1, proj.path, "running", pid=sleeper.pid,
                log="compilando\r 50%\r100%\n\x1b[32mok\x1b[0m: modulo a\n")
            job(jobs, 2, proj.path, "running", pid=999999, codefile="0")
            job(jobs, 3, proj.path, "failed", code=2, ended=now - 1000)
            job(jobs, 4, os.path.join(tmp, "otro"), "running",
                pid=sleeper.pid, log="ajena\n")
            job(jobs, 5, proj.path, "done", code=0, ended=now - 3600e3)
            async with Page() as p:
                js = p.js
                await p.go()
                await asyncio.sleep(0.8)
                await js("setLang('es'); send({type:'open_project', path:%s})"
                         % json.dumps(proj.path))
                line = None
                for _ in range(40):
                    line = await js("""(() => { const b = $('#bgStrip .bgline');
                      return b && !$('#bgStrip').hidden ? {t: b.textContent,
                        h: b.getBoundingClientRect().height,
                        c: getComputedStyle(b).color,
                        mint: getComputedStyle(document.documentElement)
                          .getPropertyValue('--mint').trim(),
                        n: document.querySelectorAll('#bgStrip .bgline').length}
                      : null; })()""")
                    if line:
                        break
                    await asyncio.sleep(0.25)
                print("  linea:", line)
                checks += [
                    ("una sola linea al fondo, no una pastilla por tarea",
                     bool(line) and line["n"] == 1 and 0 < line["h"] < 40),
                    ("solo texto, como Claude: cuantas hay en marcha",
                     bool(line) and line["t"] == "1 tarea en ejecución"),
                    ("en el menta de los enlaces, sin un cuarto acento",
                     bool(line) and line["mint"] != ""
                     and line["c"] == hex_rgb(line["mint"])),
                ]

                ROWS = """[...document.querySelectorAll('#sheetBody .bgrow')]
                  .map(r => ({cls: r.className.split(' ').pop(),
                              t: r.textContent,
                              stop: !!r.querySelector('.bgstop svg')}))"""
                await js("$('#bgStrip .bgline').click()")
                rows = []
                for _ in range(30):
                    rows = await js(ROWS)
                    if rows:
                        break
                    await asyncio.sleep(0.2)
                heads = await js("[...document.querySelectorAll('#sheetBody"
                                 " .bghead')].map(h => h.textContent)")
                for r in rows:
                    print("   ", r)
                print("  secciones:", heads)
                checks += [
                    ("la linea abre la hoja con En ejecucion y Finalizadas",
                     heads == ["En ejecución", "Finalizadas 3"]),
                    ("todo el historial del proyecto, la ultima en acabar arriba",
                     [r["t"][:2] for r in rows] == ["#1", "#2", "#3", "#5"]),
                    ("cada fila con su estado (el .code manda sobre el json)",
                     [r["cls"] for r in rows]
                     == ["running", "done", "failed", "done"]),
                    ("la que corre lleva su boton de parar; las demas no",
                     [r["stop"] for r in rows] == [True, False, False, False]),
                    ("la fallida dice su codigo",
                     len(rows) == 4 and "falló (código 2)" in rows[2]["t"]),
                ]
                if os.environ.get("PI_SHOT"):
                    await asyncio.sleep(0.6)
                    await p.shot(os.environ["PI_SHOT"])

                await js("[...document.querySelectorAll('#sheetBody .bghead')]"
                         ".pop().click()")
                await asyncio.sleep(0.3)
                folded = await js(ROWS)
                checks.append(("Finalizadas se pliega", len(folded) == 1))
                await js("[...document.querySelectorAll('#sheetBody .bghead')]"
                         ".pop().click()")
                await asyncio.sleep(0.3)

                # la viva: su log limpio; atras vuelve a la lista
                await js("$('#sheetBody .bgrow.running').click()")
                log = None
                for _ in range(30):
                    log = await js("(() => { const l = $('.bglog');"
                                   " return l ? l.textContent : null; })()")
                    if log:
                        break
                    await asyncio.sleep(0.2)
                # la hoja de la tarea: nombre y estado arriba, comando en su
                # caja mono con scroll propio y boton de copiar
                SHEET = """(() => { const q = s => document.querySelector(
                  '#sheetBody ' + s); const c = q('.bgcmd');
                  return {tt: q('.bgtt') && q('.bgtt').textContent,
                    stop: !!q('.bgstopb'), copy: !!q('.bgsh .bgcopy'),
                    cmdH: c ? c.getBoundingClientRect().height : 0,
                    ovf: c ? getComputedStyle(c).overflowX : null,
                    mono: c ? /Plex Mono/.test(getComputedStyle(c).fontFamily) : false,
                    heads: [...document.querySelectorAll('#sheetBody .shead')]
                      .map(h => h.textContent.trim())}; })()"""
                sheet = await js(SHEET)
                print("  hoja:", sheet)
                if os.environ.get("PI_SHOT_TASK"):
                    await js("document.querySelector('#sheetBody').scrollTop = 0")
                    await asyncio.sleep(0.4)
                    await p.shot(os.environ["PI_SHOT_TASK"])
                checks += [
                    ("la hoja nombra la tarea y deja pararla",
                     sheet["tt"] == "Tarea #1" and sheet["stop"]),
                    ("comando en caja mono con scroll y copiar",
                     sheet["cmdH"] > 0 and sheet["ovf"] == "auto"
                     and sheet["mono"] and sheet["copy"]),
                    ("secciones Comando y Salida",
                     "Comando" in sheet["heads"] and "Salida" in sheet["heads"]),
                ]

                # comando coloreado como en Claude: orden, cadena, variable,
                # opcion, operador y comentario; texto intacto
                SRC = ("cd \"C:/x y\"; python - <<'EOF' --flag\n"
                       "# nota\necho $HOME | grep -n it's 2>&1 >> log")
                hl = await js("(() => { const d = document.createElement('div');"
                              " d.innerHTML = shHtml(%s);"
                              " const g = c => [...d.querySelectorAll('.' + c)]"
                              ".map(e => e.textContent);"
                              " return {txt: d.textContent, c: g('shc'),"
                              " s: g('shs'), v: g('shv'), o: g('sho'),"
                              " k: g('shk')}; })()" % json.dumps(SRC))
                print("  coloreado:", hl)
                inbox = await js("!!document.querySelector("
                                 "'#sheetBody .bgcmd .shc')")
                checks += [
                    ("coloreado sin tocar el texto", hl["txt"] == SRC),
                    ("ordenes, cadenas, variables, opciones y comentarios",
                     hl["c"] == ["cd", "python", "echo", "grep"]
                     and '"C:/x y"' in hl["s"] and "'EOF'" in hl["s"]
                     and hl["v"] == ["$HOME"] and "--flag" in hl["o"]
                     and "|" in hl["o"] and hl["k"] == ["# nota"]
                     and "2>&1" in hl["o"] and ">>" in hl["o"]),
                    ("la caja del comando de la tarea va coloreada", inbox),
                ]

                # refresco (cada 2 s): el scroll del comando no vuelve a 0
                await js("const st = document.createElement('style');"
                         " st.id = 'narrow';"
                         " st.textContent = '#sheetBody .bgcmd{max-width:60px}';"
                         " document.head.appendChild(st);")
                await asyncio.sleep(0.1)
                await js("$('#sheetBody .bgcmd').scrollLeft = 25")
                sl0 = await js("$('#sheetBody .bgcmd').scrollLeft")
                await js("paintSheet('bgtask')")
                await asyncio.sleep(0.1)
                sl1 = await js("$('#sheetBody .bgcmd').scrollLeft")
                await js("$('#narrow').remove()")
                print("  scroll del comando: %s -> %s" % (sl0, sl1))
                checks.append(("al refrescar, el comando sigue donde estaba",
                               sl0 > 0 and sl1 == sl0))

                # el tiempo avanza cada segundo, sin esperar al refresco
                await js("clearTimeout(bgTimer); bgTimer = 1")   # sin refresco
                t1 = await js("$('#sheetBody .bgts').textContent")
                await asyncio.sleep(1.1)
                t2 = await js("$('#sheetBody .bgts').textContent")
                await asyncio.sleep(1.1)
                t3 = await js("$('#sheetBody .bgts').textContent")
                await js("bgTimer = 0")
                print("  reloj: %r %r %r" % (t1, t2, t3))
                checks.append(("el tiempo de la tarea corre cada segundo",
                               t1 != t2 and t2 != t3))
                await js("$('#sheetBack').click()")
                await asyncio.sleep(0.5)
                back = await js(ROWS)
                checks += [
                    ("tocar la fila abre su log limpio",
                     log == "100%\nok: modulo a"),
                    ("y atras vuelve a la lista", len(back) == 4),
                ]

                # la fila del chat de un bg_run sigue a su tarea (la #1 vive)
                await js("$('#sheet').classList.remove('open');"
                         " send({type:'prompt', message:'bgrunrow'})")
                ROW = """(() => { const b = document.querySelector(
                  '#feed .bgtool'); if(!b) return null;
                  return {t: b.textContent, bg: b.dataset.bg,
                    cls: b.className, shine: !!b.querySelector('.shine'),
                    grouped: !!b.closest('.toolgroup'),
                    groups: document.querySelectorAll('#feed .toolgroup').length,
                    h: b.getBoundingClientRect().height}; })()"""
                row = None
                for _ in range(40):
                    row = await js(ROW)
                    if row and await js("state.running === false"):
                        break
                    await asyncio.sleep(0.25)
                print("  fila:", row)
                checks += [
                    ("la fila de bg_run lleva su tarea y se pinta",
                     bool(row) and row["bg"] == "1" and row["h"] > 0),
                    ("mientras corre: Ejecutando, con brillo",
                     bool(row) and row["t"].startswith("Ejecutando")
                     and row["shine"] and "#1 tarea 1" in row["t"]),
                    ("vive sola: no entra en el tramo plegado de los read",
                     bool(row) and not row["grouped"] and row["groups"] >= 2),
                ]
                await js("$('#feed .bgtool').click()")
                await asyncio.sleep(0.6)
                opened = await js("[sheetPage, bgId, $('#sheet').classList"
                                  ".contains('open')]")
                checks.append(("tocarla abre la salida de su tarea",
                               opened == ["bgtask", 1, True]))
                await js("openBgList()")
                for _ in range(30):
                    if await js(ROWS):
                        break
                    await asyncio.sleep(0.2)

                # parar desde la fila
                await js("$('#sheetBody .bgstop').click()")
                await asyncio.sleep(0.3)
                await js("$('#modalOk').click()")
                dead = False
                for _ in range(40):
                    if not B.pid_alive(sleeper.pid):
                        dead = True
                        break
                    await asyncio.sleep(0.25)
                with open(os.path.join(jobs, "1.json"), encoding="utf-8") as f:
                    j1 = json.load(f)
                await asyncio.sleep(2.5)
                after = await js(ROWS)
                gone = await js("$('#bgStrip').hidden")
                checks += [
                    ("parar mata el proceso de verdad", dead),
                    ("y la apunta como parada, sin despertar al agente",
                     j1["status"] == "killed" and j1.get("notified") is True),
                    ("la hoja la pasa a Finalizadas",
                     not any(r["cls"] == "running" for r in after)
                     and any(r["t"].startswith("#1") and "parada" in r["t"]
                             for r in after)),
                    ("sin nada en marcha, la linea desaparece", gone is True),
                ]
                row2 = await js(ROW)
                checks.append(("la fila del chat pasa a parada, con lo que duro",
                               bool(row2) and row2["t"].startswith("parada")
                               and not row2["shine"]))
                await js("$('#sheet').classList.remove('open')")

                ajena = await js("""new Promise(r => {
                  const om = ws.onmessage;
                  ws.onmessage = e => { const m = JSON.parse(e.data);
                    if(m.type === 'rpc' && m.command === 'bg_log'
                       && m.data.id === 4){ ws.onmessage = om; r(m.data); }
                    else om.call(ws, e); };
                  send({type:'bg_log', id:4}); })""")
                checks.append(("una de otro proyecto no se lee",
                               "error" in ajena and "lines" not in ajena))

                # aviso de la extension: nota traducida
                await js("send({type:'prompt', message:'bgnotify'})")
                nota = None
                for _ in range(30):
                    nota = await js("""(() => { const n = [...document
                      .querySelectorAll('.note')].map(e => e.textContent)
                      .find(t => t.includes('#7')); return n || null; })()""")
                    if nota:
                        break
                    await asyncio.sleep(0.2)
                print("  nota:", nota)
                checks.append(("el aviso de la extension sale como nota traducida",
                               bool(nota) and "tarea #7 build" in nota
                               and "falló (código 2)" in nota))

                # tope de despertares: la extension lo dice (notify con
                # marca) y el chat lo pone en el idioma de la pagina
                await asyncio.sleep(1.0)
                await js("send({type:'prompt', message:'bgwakelimit'})")
                lim = None
                for _ in range(30):
                    lim = await js("""(() => { const n = [...document
                      .querySelectorAll('.note')].map(e => e.textContent)
                      .find(t => t.includes('sucesivas')); return n || null; })()""")
                    if lim:
                        break
                    await asyncio.sleep(0.2)
                print("  tope:", lim)
                checks.append(("al tope sale: Limite de tareas en segundo plano"
                               " sucesivas alcanzado",
                               (lim or "").strip() == "Límite de tareas en "
                               "segundo plano sucesivas alcanzado"))

                # el tope se elige en Funciones: 5, 10, 20, sin limite; va a
                # state.json y a wake.json (la extension lo relee al momento)
                await js("menuSheet(); goPage('functions')")
                await asyncio.sleep(0.4)
                row = await js("""(() => { const b = [...document.querySelectorAll(
                  '#sheetBody .pick')].find(x => x.textContent.includes(
                  'Tareas sucesivas')); return b ? b.textContent : null; })()""")
                await js("""[...document.querySelectorAll('#sheetBody .pick')]
                  .find(x => x.textContent.includes('Tareas sucesivas')).click()""")
                await asyncio.sleep(0.4)
                opts = await js("[...document.querySelectorAll('#sheetBody "
                                ".mrow.bgwrow')].map(b => [b.textContent.trim(),"
                                " b.classList.contains('sel')])")
                await js("[...document.querySelectorAll('#sheetBody .mrow.bgwrow')]"
                         "[1].click()")
                wake = None
                for _ in range(20):
                    await asyncio.sleep(0.2)
                    try:
                        with open(os.path.join(jobs, "wake.json")) as f:
                            wake = json.load(f)
                        break
                    except (OSError, ValueError):
                        pass
                st = await js("state.bgWakeMax")
                print("  fila=%r opciones=%s wake.json=%s state=%s"
                      % (row, opts, wake, st))
                checks += [
                    ("Funciones: fila del tope con su valor (5 por defecto)",
                     bool(row) and "| 5" in row),
                    ("opciones 5, 10, 20 y sin limite; 5 marcada",
                     [o[0] for o in opts] == ["5", "10", "20", "Sin límite"]
                     and opts[0][1] is True),
                    ("elegir 10 lo guarda y lo deja a la extension",
                     wake == {"wakeMax": 10} and st == 10),
                ]
                await js("goBack()")
                await asyncio.sleep(0.4)

                # selector: Apagado / Basico / Avanzado
                MODE = """(() => { const b = [...document.querySelectorAll(
                  '#sheetBody .pick')].find(x => x.textContent.includes(
                  'Tareas en segundo plano')); return b ? b.textContent : null; })()"""
                ROWS_M = ("[...document.querySelectorAll('#sheetBody .mrow.bgmrow')]"
                          ".map(b => [b.textContent.trim(), b.classList.contains('sel')])")
                DLG = """$('#modal').classList.contains('open')
                  ? [$('#modalTitle').textContent, $('#modalBody').textContent,
                     !!$('#bgPermCb'), !!($('#bgPermCb') && $('#bgPermCb').checked)]
                  : null"""

                async def dialog():
                    for _ in range(30):
                        d = await js(DLG)
                        if d:
                            return d
                        await asyncio.sleep(0.2)

                await js("closeModal && closeModal();"
                         " sheetStack=[]; paintSheet('functions');"
                         " $('#sheet').classList.add('open')")
                await asyncio.sleep(0.4)
                row0 = await js(MODE)
                await js("goPage('bgmode')")
                await asyncio.sleep(0.4)
                opts = await js(ROWS_M)
                await js("[...document.querySelectorAll('#sheetBody .mrow.bgmrow')][1].click()")
                d1 = await dialog()
                sel_open = await js(ROWS_M)
                print("  fila=%r opciones=%s dialogo=%s" % (row0, opts, d1))
                checks += [
                    ("Funciones: fila del modo, apagado por defecto",
                     bool(row0) and "| Apagado" in row0),
                    ("tres modos: Apagado, Basico, Avanzado",
                     [o[0] for o in opts] == ["Apagado", "Básico", "Avanzado"]
                     and opts[0][1] is True),
                    ("Basico ofrece aplicar las reglas de bash, marcado",
                     bool(d1) and d1[0] == "Tareas en segundo plano"
                     and d1[2] and d1[3] and "bg_watch" not in d1[1].split("(")[0]),
                    ("con el dialogo abierto la marca no se mueve",
                     [o[1] for o in sel_open] == [True, False, False]),
                ]
                await js("$('#modalOk').click()")
                await asyncio.sleep(1.0)
                with open(cfg, encoding="utf-8") as f:
                    c = json.load(f)
                st = await js("[state.bgTasks, state.bgWatch]")
                sel = await js(ROWS_M)
                checks += [
                    ("acepta: bg_run y bg_watch en shellTools, sin tocar el resto",
                     all(c.get("shellTools", {}).get(k)
                         == {"commandArgument": "command"}
                         for k in ("bg_run", "bg_watch"))
                     and c.get("permission") == {"*": "allow"}),
                    ("y queda en Basico", st == [True, False]
                     and [o[1] for o in sel] == [False, True, False]),
                ]
                # avanzado: avisa del coste; los permisos ya estan
                await js("[...document.querySelectorAll('#sheetBody .mrow.bgmrow')][2].click()")
                d2 = await dialog()
                print("  avanzado:", d2)
                checks.append(("Avanzado avisa: cada evento es un turno",
                               bool(d2) and "bg_watch" in d2[1]
                               and "turno completo" in d2[1]
                               and "reiniciar" in d2[1] and not d2[2]))
                await js("$('#modalOk').click()")
                await asyncio.sleep(1.0)
                st = await js("[state.bgTasks, state.bgWatch]")
                await js("goBack()")
                await asyncio.sleep(0.4)
                row2 = await js(MODE)
                checks.append(("queda en Avanzado, y la fila lo dice",
                               st == [True, True] and "| Avanzado" in (row2 or "")))

                # una vigilancia en marcha: tira, hoja y nota
                await js("closeModal && closeModal(); $('#sheet').classList.remove('open')")
                for jf in os.listdir(jobs):
                    if jf.endswith(".json") and jf[0].isdigit():
                        jj = json.load(open(os.path.join(jobs, jf), encoding="utf-8"))
                        if jj.get("status") == "running":
                            jj["status"] = "done"
                            jj["code"] = 0
                            jj["ended"] = time.time() * 1000
                            json.dump(jj, open(os.path.join(jobs, jf), "w", encoding="utf-8"))
                # el sleeper de arriba ya lo mato Parar: uno nuevo
                watcher = subprocess.Popen([sys.executable, "-c",
                                            "import time; time.sleep(60)"])
                job(jobs, 30, proj.path, "running", pid=watcher.pid,
                    label="errores en train.log", log="epoch 1\nepoch 2\n")
                with open(os.path.join(jobs, "30.json"), encoding="utf-8") as f:
                    jw = json.load(f)
                jw.update(watch=True, events=2, until=time.time() * 1000 + 300e3)
                with open(os.path.join(jobs, "30.json"), "w", encoding="utf-8") as f:
                    json.dump(jw, f)
                strip = None
                for _ in range(30):
                    strip = await js("!$('#bgStrip').hidden && $('#bgStrip .bgline')"
                                     " ? $('#bgStrip .bgline').textContent : null")
                    if strip == "Supervisando 1 comando":
                        break
                    await asyncio.sleep(0.25)
                await js("openBgTask(30)")
                sheet = None
                for _ in range(30):
                    sheet = await js("""$('#sheetBody .bglog') ? {st: $('#sheetBody .bgts').textContent,
                      heads: [...document.querySelectorAll('#sheetBody .shead')].map(e => e.textContent.trim()),
                      log: $('#sheetBody .bglog').textContent} : null""")
                    if sheet:
                        break
                    await asyncio.sleep(0.25)
                nt = await js("noteText({key:'bg_event', args:{id:30, label:'log', line:'epoch 3'}})"
                              " + '|' + noteText({key:'bg_expired', args:{id:30, label:'log', n:4}})")
                await js("closeModal && closeModal(); $('#sheet').classList.remove('open');"
                         " send({type:'prompt', message:'bgwatchrow'})")
                wrow = None
                for _ in range(30):
                    wrow = await js("""(() => { const b = document.querySelector(
                      '#feed .bgtool[data-bg="30"]'); return b ? {t: b.textContent,
                      shine: !!b.querySelector('.shine'),
                      grouped: !!b.closest('.toolgroup')} : null; })()""")
                    if wrow:
                        break
                    await asyncio.sleep(0.25)
                print("  fila bg_watch:", wrow)
                checks.append(("la fila de bg_watch: Supervisando, con brillo y sola",
                               bool(wrow) and wrow["t"].startswith("Supervisando")
                               and wrow["shine"] and not wrow["grouped"]))
                print("  tira=%r hoja=%s notas=%r" % (strip, sheet, nt))
                watcher.kill()
                checks += [
                    ("la tira de una vigilancia dice Supervisando",
                     strip == "Supervisando 1 comando"),
                    ("su hoja: estado con eventos y la salida como Eventos",
                     bool(sheet) and sheet["st"].startswith("supervisando")
                     and sheet["st"].endswith("2 eventos") and "Eventos" in sheet["heads"]
                     and "epoch 2" in sheet["log"]),
                    ("notas de evento y de caducidad en el idioma de la pagina",
                     nt == "tarea #30 log: epoch 3|tarea #30 log: vigilancia agotada (4 eventos)"),
                ]
                problems = [x for x in p.problems if "favicon" not in x[1]]
                checks.append(("sin fallos en consola", not problems))
                if problems:
                    print(problems[:4])
    finally:
        if sleeper.poll() is None:
            sleeper.kill()
    return checks


async def main():
    return unit() + await in_page()


raise SystemExit(report(asyncio.run(main())))
