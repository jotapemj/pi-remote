"""Tareas programadas, fase 2: la ficha de una tarea.

Tocar la tarea en el rail abre su ficha, no el editor. Se mide:

- la ficha: proxima, acciones e historial, una fila por ejecucion con el
  icono del estado (hecha menta, fallo coral, saltada gris; el chevron no
  se tine);
- el detalle de una ejecucion: fecha, estado, resultado en la prosa del
  chat, lo denegado y Abrir sesion solo si su fichero existe;
- editar desde la ficha: el editor sin ejecutar/borrar, y guardar vuelve a
  la ficha;
- ejecutar desde la ficha: la hoja sigue abierta, En marcha y la nueva
  ejecucion arriba;
- permitidos por tarea: un denegado dice que pedia y se permite desde ahi;
  la siguiente vez pi recibe permitir UNA vez; el editor los lista, anade a
  mano (prefijo con *) y quita; un prefijo nunca cubre ; | & > ni saltos;
  el preset Solo lectura se pone y se quita entero, y no deja escribir;
- abrir la sesion de una tarea aislada: pi ligero en la carpeta de las
  tareas, fuera de recientes, rotulo Tareas programadas.
"""
import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path

from harness import Bridge, FakeProject, Page, report, ROOT, SCHED_PATH, TASKS_PATH

sys.path.insert(0, str(ROOT))
import pi_sched  # noqa: E402

sys.stdout.reconfigure(errors="replace")


async def until(js, expr, secs=10):
    t0 = time.time()
    while time.time() - t0 < secs:
        if await js(expr):
            return True
        await asyncio.sleep(0.2)
    return False


async def main():
    checks = []
    td = Path(tempfile.mkdtemp(prefix="pi_stask_"))
    models = td / "models.json"
    models.write_text(json.dumps({"providers": {}}), encoding="utf-8")
    sess = td / "run1.jsonl"
    sess.write_text('{"type":"session","id":"x"}\n', encoding="utf-8")
    argv = td / "argv.jsonl"
    uilog = td / "ui.jsonl"
    now = time.time()
    runs = [
        {"at": now - 3600, "status": "ok", "took": 70.3, "session": str(sess),
         "summary": "Resumen.\n\n1. **Primera** noticia.\n2. Segunda.",
         "denied": ["Allow dangerous command?"]},
        {"at": now - 90000, "status": "model_down", "took": 4.0,
         "session": str(td / "nada.jsonl"), "summary": "", "denied": []},
        {"at": now - 180000, "status": "missed"},
    ]
    SCHED_PATH.write_text(json.dumps({"tasks": [{
        "id": "t1", "name": "Resumen diario", "prompt": "hola", "place": "isolated",
        "schedule": {"kind": "daily", "at": "09:00"}, "notify": "always",
        "enabled": True, "created": now, "next": now + 7200, "runs": runs,
        "model": None}]}), encoding="utf-8")
    env = {"PI_MODELS_JSON": str(models), "PI_SCHED_TICK": "3600",
           "PI_FAKE_ARGV": str(argv), "PI_FAKE_UI_LOG": str(uilog)}
    with Bridge(extra=env), FakeProject() as proj:
        async with Page(collect_errors=True) as p:
            js = p.js
            await p.go()
            await asyncio.sleep(0.8)
            await js("setLang('es')")
            await js("send({type:'open_project', path:%s})" % json.dumps(proj.path))
            await until(js, "!!state.cwd")
            await js("send({type:'sched_set', on:true})")
            await until(js, "state.schedOn === true && (state.schedules || []).length")
            await asyncio.sleep(0.3)

            # ficha desde el rail
            f = await js(r"""(async () => {
              const w = ms => new Promise(r => setTimeout(r, ms));
              openRail(); await w(400);
              document.querySelector('#scheds .sched[data-sid=t1]').click(); await w(900);
              const rows = [...document.querySelectorAll('#sheetBody .srun')];
              const col = e => getComputedStyle(e).color;
              const probe = v => { const s = document.createElement('span');
                s.style.color = v; document.body.appendChild(s);
                const c = getComputedStyle(s).color; s.remove(); return c; };
              const nb = document.querySelector('#scheds > .sess');
              return {page: sheetPage, title: $('#sheetTitle').textContent,
                newBtn: [nb.textContent, nb.classList.contains('new'), col(nb), probe('var(--amber)')],
                next: $('#sheetBody .snext').textContent,
                acts: [...document.querySelectorAll('#sheetBody > .pick:not(.srun) .txt')]
                  .map(e => e.textContent),
                rows: rows.map(b => b.textContent),
                icons: rows.map(b => col(b.querySelector('.i'))),
                chev: rows.map(b => col(b.querySelector('.ch'))),
                mint: probe('var(--mint)'), coral: probe('var(--coral)'),
                faint: probe('var(--faint)')}; })()""")
            print("  ficha:", f)
            checks += [
                ("tocar la tarea abre su ficha, no el editor",
                 f["page"] == "schedTask" and f["title"] == "Resumen diario"),
                ("Nueva tarea primero y en ambar, con tareas ya creadas",
                 f["newBtn"][0] == "Nueva tarea" and f["newBtn"][1]
                 and f["newBtn"][2] == f["newBtn"][3]),
                ("ficha: proxima y las cuatro acciones",
                 f["next"].startswith("Próxima")
                 and f["acts"] == ["Ejecutar ahora", "Editar", "Pausar", "Eliminar"]),
                ("historial: una fila por ejecucion, con su estado",
                 len(f["rows"]) == 3 and "Hecha" in f["rows"][0]
                 and "Modelo caído" in f["rows"][1] and "Saltada" in f["rows"][2]),
                ("icono por estado: menta, coral, gris",
                 f["icons"] == [f["mint"], f["coral"], f["faint"]]),
                ("el chevron no se tine", f["coral"] not in f["chev"]
                 and f["mint"] not in f["chev"]),
            ]

            # detalle de la que salio bien y de la caida
            d = await js(r"""(async () => {
              const w = ms => new Promise(r => setTimeout(r, ms));
              document.querySelectorAll('#sheetBody .srun')[0].click(); await w(700);
              const heads = [...document.querySelectorAll('#sheetBody .shead')].map(e => e.textContent);
              const out = {page: sheetPage, top: $('#sheetBody .bgtop').textContent, heads,
                ol: !!document.querySelector('#sheetBody .srsum ol'),
                said: getComputedStyle(document.querySelector('#sheetBody .srsum')).fontFamily
                  === getComputedStyle(document.querySelector('.said') || document.querySelector('#sheetBody .srsum')).fontFamily,
                denied: ($('#sheetBody .sask') || {}).textContent,
                legacyBtn: !!document.querySelector('#sheetBody .sask .saskb'),
                open: !!document.querySelector('#sheetBody .sropen')};
              goBack(); await w(600);
              document.querySelectorAll('#sheetBody .srun')[1].click(); await w(700);
              out.open2 = !!document.querySelector('#sheetBody .sropen');
              out.failed = $('#sheetBody .bgts').classList.contains('failed');
              goBack(); await w(600);
              out.back = sheetPage;
              return out; })()""")
            print("  detalle:", d)
            checks += [
                ("detalle: fecha, estado y duracion",
                 d["page"] == "schedRunView" and "Hecha" in d["top"] and "70 s" in d["top"]),
                ("resultado en markdown, y lo denegado",
                 d["heads"] == ["Resultado", "Denegados"] and d["ol"]
                 and d["denied"] == "Allow dangerous command?" and not d["legacyBtn"]),
                ("Abrir sesion solo si el fichero existe", d["open"] and not d["open2"]),
                ("un fallo sale en coral y atras vuelve a la ficha",
                 d["failed"] and d["back"] == "schedTask"),
            ]

            # editar desde la ficha y volver
            e = await js(r"""(async () => {
              const w = ms => new Promise(r => setTimeout(r, ms));
              [...document.querySelectorAll('#sheetBody > .pick')]
                .find(b => /Editar/.test(b.textContent)).click(); await w(700);
              const acts = [...document.querySelectorAll('#sheetBody > .pick .txt')].map(x => x.textContent);
              const name = document.querySelector('#sheetBody .mfield input');
              name.value = 'Resumen nuevo'; name.dispatchEvent(new Event('input'));
              $('#sheetOk').click(); await w(900);
              return {acts, page: sheetPage, open: $('#sheet').classList.contains('open'),
                      title: $('#sheetTitle').textContent}; })()""")
            print("  editar:", e)
            checks.append(("editar desde la ficha: sin ejecutar/borrar, y guardar vuelve",
                           e["acts"] == [] and e["page"] == "schedTask" and e["open"]
                           and e["title"] == "Resumen nuevo"))

            # ejecutar desde la ficha
            r = await js(r"""(async () => {
              const w = ms => new Promise(r => setTimeout(r, ms));
              [...document.querySelectorAll('#sheetBody > .pick')]
                .find(b => /Ejecutar/.test(b.textContent)).click();
              let running = '';
              for(let i = 0; i < 40 && !running; i++){ await w(50);
                if(state.schedRun) running = $('#sheetBody .snext').textContent; }
              for(let i = 0; i < 80 && state.schedRun; i++) await w(100);
              await w(800);
              const rows = [...document.querySelectorAll('#sheetBody .srun')];
              return {running, open: $('#sheet').classList.contains('open'), page: sheetPage,
                      n: rows.length, first: rows[0] && rows[0].textContent}; })()""")
            print("  ejecutar:", r)
            checks.append(("ejecutar desde la ficha: En marcha y la nueva arriba",
                           r["running"] == "En marcha" and r["open"] and r["page"] == "schedTask"
                           and r["n"] == 4 and "Hecha" in r["first"]))

            # permitidos: una tarea que pide un comando peligroso
            await js("$('#sheet').classList.remove('open');"
                     "send({type:'sched_save', task:{name:'Peligro', prompt:'danger zone',"
                     " place:'isolated', schedule:{kind:'daily', at:'09:00'}, notify:'always'}})")
            await until(js, "(state.schedules || []).some(x => x.name === 'Peligro')")
            pid = await js("state.schedules.find(x => x.name === 'Peligro').id")
            run_js = r"""(async () => {
              const w = ms => new Promise(r => setTimeout(r, ms));
              send({type: 'sched_run', id: %s}); await w(300);
              for(let i = 0; i < 80 && state.schedRun; i++) await w(100);
              await w(300); })()""" % json.dumps(pid)
            await js(run_js)
            dn = await js(r"""(async () => {
              const w = ms => new Promise(r => setTimeout(r, ms));
              openSchedTask(%s); await w(900);
              document.querySelector('#sheetBody .srun').click(); await w(700);
              const box = document.querySelector('#sheetBody .sask');
              const b = box && box.querySelector('.saskb');
              const out = {text: box && box.textContent, btn: b && b.textContent};
              b.click(); await w(700);
              const b2 = document.querySelector('#sheetBody .sask .saskb');
              out.after = [b2.textContent, b2.disabled];
              out.allow = state.schedules.find(x => x.id === %s).allow;
              return out; })()""" % (json.dumps(pid), json.dumps(pid)))
            print("  denegado:", dn)
            checks += [
                ("denegado: dice la herramienta y el comando, con Permitir",
                 dn["text"].startswith("bash") and "rm -rf ./build 2>/dev/null" in dn["text"]
                 and dn["btn"] == "Permitir en esta tarea"),
                ("permitir lo guarda en la tarea, exacto",
                 dn["allow"] == [{"tool": "bash", "pattern": "rm -rf ./build 2>/dev/null"}]
                 and dn["after"] == ["Permitido en esta tarea", True]),
            ]
            await js(run_js)
            al = await js("state.schedules.find(x => x.id === %s).runs[0]" % json.dumps(pid))
            ui = [json.loads(x) for x in uilog.read_text(encoding="utf-8").splitlines() if x]
            print("  permitido:", al, ui[-2:])
            checks.append(("la siguiente: pi recibe permitir UNA vez y queda anotado",
                           al["status"] == "ok" and al["denied"] == []
                           and al["allowed"][0]["subject"] == "rm -rf ./build 2>/dev/null"
                           and ui[-1].get("value") == "Allow once"
                           and ui[-2].get("cancelled") is True))
            ed = await js(r"""(async () => {
              const w = ms => new Promise(r => setTimeout(r, ms));
              openSchedTask(%s); await w(900);
              [...document.querySelectorAll('#sheetBody > .pick')]
                .find(b => /Editar/.test(b.textContent)).click(); await w(700);
              const row = [...document.querySelectorAll('#sheetBody .mfield.sel button')]
                .find(b => /Permitidos/.test(b.textContent));
              const val = row.textContent; row.click(); await w(600);
              const list0 = [...document.querySelectorAll('#sheetBody .sallow')].map(b => b.textContent);
              const inp = $('#sheetBody .sallowin');
              inp.value = 'python tg.py *';
              document.querySelector('#sheetBody .sallowadd').click(); await w(300);
              const list1 = [...document.querySelectorAll('#sheetBody .sallow')].map(b => b.textContent);
              document.querySelector('#sheetBody .sallow').click(); await w(400);
              $('#modalOk').click(); await w(400);
              const list2 = [...document.querySelectorAll('#sheetBody .sallow')].map(b => b.textContent);
              goBack(); await w(600);
              const val2 = [...document.querySelectorAll('#sheetBody .mfield.sel button')]
                .find(b => /Permitidos/.test(b.textContent)).textContent;
              $('#sheetOk').click(); await w(900);
              return {val, list0, list1, list2, val2, page: sheetPage,
                      allow: state.schedules.find(x => x.id === %s).allow}; })()""" % (
                json.dumps(pid), json.dumps(pid)))
            print("  editor permitidos:", ed)
            checks += [
                ("editor: Permitidos con su cuenta y su lista",
                 "Permitidos" in ed["val"] and "1" in ed["val"] and len(ed["list0"]) == 1),
                ("anadir a mano y quitar", len(ed["list1"]) == 2 and len(ed["list2"]) == 1
                 and "python tg.py *" in ed["list2"][0] and "1" in ed["val2"]),
                ("guardar deja solo lo que quedo", ed["page"] == "schedTask"
                 and ed["allow"] == [{"tool": "bash", "pattern": "python tg.py *"}]),
            ]
            # preset Solo lectura: un bloque, se anade y se quita entero
            ro = await js(r"""(async () => {
              const w = ms => new Promise(r => setTimeout(r, ms));
              const toAllow = async () => {
                [...document.querySelectorAll('#sheetBody > .pick')]
                  .find(b => /Editar/.test(b.textContent)).click(); await w(700);
                [...document.querySelectorAll('#sheetBody .mfield.sel button')]
                  .find(b => /Permitidos/.test(b.textContent)).click(); await w(600); };
              await toAllow();
              const hint = $('#sheetBody .pairhint').textContent;
              const addRo = document.querySelector('#sheetBody .sallowro');
              const addTxt = addRo.textContent;
              addRo.click(); await w(300);
              const rows = [...document.querySelectorAll('#sheetBody .sallow')].map(b => b.textContent);
              const gone = !document.querySelector('#sheetBody .sallowro');
              goBack(); await w(500); $('#sheetOk').click(); await w(900);
              const saved = state.schedules.find(x => x.id === %s).allow;
              await toAllow();
              document.querySelector('#sheetBody .sallow.ro').click(); await w(400);
              $('#modalOk').click(); await w(400);
              const back = !!document.querySelector('#sheetBody .sallowro');
              goBack(); await w(500); $('#sheetOk').click(); await w(900);
              return {hint, addTxt, rows, gone, back, saved,
                      after: state.schedules.find(x => x.id === %s).allow}; })()""" % (
                json.dumps(pid), json.dumps(pid)))
            print("  solo lectura:", {k: v for k, v in ro.items() if k != "saved"},
                  len(ro["saved"]))
            nro = len(pi_sched.READ_ONLY)
            checks += [
                ("la pista explica con un ejemplo",
                 "Añade * para aceptar" in ro["hint"] and "npm test *" in ro["hint"]),
                ("Solo lectura: un boton que lista los comandos",
                 ro["addTxt"].startswith("Añadir solo lectura") and "git status" in ro["addTxt"]),
                ("al anadirlo: una fila y el boton se va", ro["gone"] and len(ro["rows"]) == 2
                 and any(r.startswith("Solo lectura") for r in ro["rows"])),
                ("se guarda marcado como solo lectura",
                 sum(1 for a in ro["saved"] if a.get("ro")) == nro),
                ("y se quita entero", ro["back"]
                 and ro["after"] == [{"tool": "bash", "pattern": "python tg.py *"}]),
            ]
            R = pi_sched.read_only_rules()
            ok_cmds = ["git status", "git log --oneline -5", "git diff HEAD~1", "ls -la",
                       "cat notas.txt", "Get-Content a.txt"]
            bad_cmds = ["git diff --output=x", "git diff --ext-diff", "cat a > b",
                        "cat a; rm b", "ls && rm x", "rg foo", "find . -delete",
                        "git branch -D x", "git clean -fdx", "lsblk", "rm -rf x"]
            checks.append(("solo lectura deja mirar y nada mas",
                           all(any(pi_sched.allow_match(r, "bash", c) for r in R) for c in ok_cmds)
                           and not any(pi_sched.allow_match(r, "bash", c)
                                       for r in R for c in bad_cmds)))

            await js(run_js)
            again = await js("state.schedules.find(x => x.id === %s).runs[0].denied.length"
                             % json.dumps(pid))
            checks.append(("quitado el permiso, se vuelve a denegar", again == 1))
            r = {"tool": "bash", "pattern": "python tg.py *"}
            checks.append(("un prefijo nunca cubre ; | & > ni saltos de linea",
                           pi_sched.allow_match(r, "bash", "python tg.py hola")
                           and not any(pi_sched.allow_match(r, "bash", "python tg.py " + x)
                                       for x in ("a; rm x", "a | sh", "a && b", "a > f",
                                                 "a\nrm x", "$(rm x)", "`rm x`"))
                           and not pi_sched.allow_match(r, "read", "python tg.py a")
                           and not pi_sched.allow_match({"tool": "bash", "pattern": "ls"},
                                                        "bash", "ls -la")))
            await js("openSchedTask('t1')")
            await asyncio.sleep(1)

            # abrir la sesion de una ejecucion aislada
            await js(r"""(async () => {
              const w = ms => new Promise(r => setTimeout(r, ms));
              const rows = [...document.querySelectorAll('#sheetBody .srun')];
              rows.find(b => +b.dataset.at < Date.now() / 1000 - 3000).click(); await w(700);
              document.querySelector('#sheetBody .sropen').click(); })()""")
            ok = await until(js, "state.task === true && !state.loading", 12)
            await asyncio.sleep(0.5)
            o = await js("""({cwd: state.cwd, taskDir: state.taskDir, chat: state.chat,
              sheet: $('#sheet').classList.contains('open'),
              sub: $('#sub').firstElementChild.textContent,
              recent: (state.recent || []).map(r => r.path)})""")
            rows = [json.loads(x) for x in argv.read_text(encoding="utf-8").splitlines() if x]
            last = rows[-1] if rows else []
            print("  sesion:", o, last[:8])
            checks += [
                ("abrir sesion: pi en la carpeta de las tareas, como tarea",
                 ok and Path(o["cwd"]).resolve() == TASKS_PATH.resolve() and o["chat"]
                 and not o["sheet"]),
                ("con el pi ligero de las tareas",
                 "--no-extensions" in last and any(".prompt" in a and "system.md" in a
                                                   and "pi_tasks_" in a for a in last)),
                ("fuera de recientes y rotulo Tareas programadas",
                 not any(Path(x).resolve() == TASKS_PATH.resolve() for x in o["recent"])
                 and o["sub"] == "Tareas programadas"),
            ]

            # y al volver a un proyecto deja de ser tarea
            await js("send({type:'open_project', path:%s})" % json.dumps(proj.path))
            back = await until(js, "state.task === false && !state.chat", 12)
            checks.append(("volver a un proyecto: deja de ser tarea", back))
            checks.append(("sin errores en la pagina", not p.problems))
            if p.problems:
                print("  problemas:", p.problems)
    return checks


if __name__ == "__main__":
    raise SystemExit(report(asyncio.run(main())))
