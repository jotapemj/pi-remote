"""Tareas programadas, fase 1 (v0.145.0).

El puente guarda las tareas (pi_sched.Store) y las lanza en un pi propio por
RPC, de una en una. Se mide:

- lo que vencio con el puente apagado se salta y se anota (no se recupera);
- con el interruptor apagado, ni se ven; encendido, la seccion del rail;
- el configurador: frecuencia elegida de una lista, dias de la semana, la
  proxima ejecucion a la vista y guardar;
- ejecutar ahora: en marcha en la fila, resultado, y aviso en el chat;
- el reloj la lanza solo al llegar su hora y calcula la siguiente;
- modelo caido: no se lanza pi y el aviso lo dice;
- un dialogo de permiso sin nadie delante: denegado y anotado;
- pausar y borrar.
"""
import asyncio
import json
import socket
import sys
import tempfile
import time
from pathlib import Path

from harness import Bridge, FakeProject, Page, report, SCHED_PATH

sys.stdout.reconfigure(errors="replace")   # el reloj de los avisos, en cp1252


async def until(js, expr, secs=10):
    t0 = time.time()
    while time.time() - t0 < secs:
        if await js(expr):
            return True
        await asyncio.sleep(0.2)
    return False


def dead_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


async def main():
    checks = []
    td = Path(tempfile.mkdtemp(prefix="pi_sched_"))
    models = td / "models.json"
    models.write_text(json.dumps({"providers": {}}), encoding="utf-8")
    now = time.time()
    # dos tareas ya guardadas: una vencio con el puente apagado, otra vence
    # a los pocos segundos de arrancar (la lanza el reloj)
    SCHED_PATH.write_text(json.dumps({"tasks": [
        {"id": "old1", "name": "Vieja", "prompt": "hola", "place": "isolated",
         "schedule": {"kind": "daily", "at": "03:00"}, "notify": "always",
         "enabled": True, "created": now - 86400, "next": now - 7200, "runs": []},
        {"id": "soon1", "name": "Pronto", "prompt": "hola", "place": "isolated",
         "schedule": {"kind": "hours", "every": 6, "at": "00:00"},
         "notify": "fail", "enabled": True, "created": now, "next": now + 4,
         "runs": []},
    ]}), encoding="utf-8")
    argv = td / "argv.jsonl"
    env = {"PI_MODELS_JSON": str(models), "PI_SCHED_TICK": "1", "PI_FAKE_ARGV": str(argv)}

    def last_task_argv():
        rows = [json.loads(x) for x in argv.read_text(encoding="utf-8").splitlines() if x]
        return [r for r in rows if "--model" in r][-1:] or [[]]
    with Bridge(extra=env), FakeProject() as proj:
        async with Page(collect_errors=True) as p:
            js = p.js
            await p.go()
            await asyncio.sleep(0.8)
            await js("setLang('es')")
            await js("send({type:'open_project', path:%s})" % json.dumps(proj.path))
            await until(js, "!!state.cwd")

            old = await js("(state.schedules || []).find(t => t.id === 'old1')")
            print("  vieja:", old and old["runs"][:1], old and old["next"])
            checks.append(("vencida con el puente apagado: saltada y anotada",
                           bool(old) and old["runs"][0]["status"] == "missed"
                           and old["next"] > time.time()))

            hidden = await js("[$('#schedHead').hidden, $('#scheds').hidden]")
            checks.append(("interruptor apagado: la seccion no se ve", hidden == [True, True]))
            # con el interruptor apagado el reloj no lanza nada
            await asyncio.sleep(5)
            soon = await js("(state.schedules || []).find(t => t.id === 'soon1').runs.length")
            checks.append(("apagado, el reloj no lanza nada", soon == 0))

            await js("send({type:'sched_set', on:true})")
            await until(js, "state.schedOn === true")
            await asyncio.sleep(0.3)
            rail = await js("""[$('#schedHead').hidden, $('#schedHead').textContent,
              [...document.querySelectorAll('#scheds .sched')].map(b => b.textContent)]""")
            print("  rail:", rail)
            checks.append(("encendido: seccion Programadas con sus tareas",
                           rail[0] is False and "Programadas" in rail[1] and len(rail[2]) == 2))
            # rail en movil: nada se sale a lo ancho
            ov = await js(r"""(async () => {
              const over = [...document.querySelectorAll('#rail, #rail *')]
                .filter(e => ['auto', 'scroll'].includes(getComputedStyle(e).overflowX)
                        && e.scrollWidth > e.clientWidth + 1).map(e => e.id || e.className);
              const h = $('#schedHead').getBoundingClientRect(), r = $('#rail').getBoundingClientRect();
              return {over, inside: h.left >= r.left && h.right <= r.right}; })()""")
            print("  rail ancho:", ov)
            checks.append(("rail sin scroll horizontal, Programadas entera",
                           ov["over"] == [] and ov["inside"]))

            # el reloj lanza la que ya vencio (next se movio al encender? no:
            # 'Pronto' sigue debida) y calcula la siguiente
            ran = await until(js, "(state.schedules || []).find(t => t.id === 'soon1')"
                                  ".runs.length > 0", 15)
            s1 = await js("(state.schedules || []).find(t => t.id === 'soon1')")
            print("  pronto:", s1["runs"][:1], s1["next"])
            checks.append(("el reloj la lanza a su hora y calcula la siguiente",
                           ran and s1["runs"][0]["status"] == "ok"
                           and s1["next"] and s1["next"] > time.time()))
            n_ok = await js("[...document.querySelectorAll('#feed .note')]"
                            ".filter(n => /Pronto/.test(n.textContent)).length")
            checks.append(("avisar solo si falla: si sale bien, sin aviso", n_ok == 0))

            # configurador
            cfg = await js(r"""(async () => {
              const w = ms => new Promise(r => setTimeout(r, ms));
              openSchedEdit(null); await w(400);
              const title = $('#sheetTitle').textContent;
              const okHidden0 = $('#sheetOk').hidden;
              const [name, prompt] = document.querySelectorAll('#sheetBody .mfield input, #sheetBody .mfield textarea');
              name.value = 'Noticias'; name.dispatchEvent(new Event('input'));
              prompt.value = 'resume las noticias'; prompt.dispatchEvent(new Event('input'));
              const okHidden1 = $('#sheetOk').hidden;
              // frecuencia: se elige de la lista
              document.querySelector('#sheetBody .mfield.sel button').click(); await w(500);
              const kinds = [...document.querySelectorAll('#sheetBody .mrow')].map(b => b.textContent);
              [...document.querySelectorAll('#sheetBody .mrow')][3].click(); await w(500);
              const days = document.querySelectorAll('#sheetBody .sdays button');
              const pressed = [...days].map(b => b.getAttribute('aria-pressed'));
              const next = $('#sheetBody .snext').textContent;
              // sin dias no se puede guardar
              [...days].forEach(b => { if(b.getAttribute('aria-pressed') === 'true') b.click(); });
              const okNoDays = $('#sheetOk').hidden;
              days[2].click();
              const label = getComputedStyle(document.querySelector('#sheetBody .mfield textarea + label')).top;
              $('#sheetOk').click(); await w(600);
              return {title, okHidden0, okHidden1, kinds, pressed, next, okNoDays, label,
                      open: $('#sheet').classList.contains('open')}; })()""")
            print("  configurador:", cfg)
            saved = await js("(state.schedules || []).find(t => t.name === 'Noticias')")
            print("  guardada:", saved and saved["schedule"])
            checks += [
                ("configurador: Nueva tarea, guardar solo con nombre y prompt",
                 cfg["title"] == "Nueva tarea" and cfg["okHidden0"] and not cfg["okHidden1"]),
                ("frecuencia elegida de una lista de cinco",
                 cfg["kinds"] == ["Una vez", "Cada N horas", "A diario", "Semanal", "Mensual"]),
                ("semanal: siete dias, de lunes a viernes de partida",
                 cfg["pressed"] == ["true"] * 5 + ["false"] * 2),
                ("la proxima ejecucion a la vista", cfg["next"].startswith("Próxima") and ":" in cfg["next"][7:]),
                ("sin dias no se guarda", cfg["okNoDays"] is True),
                ("guardar cierra la hoja y la tarea queda con su frecuencia",
                 not cfg["open"] and bool(saved) and saved["schedule"]["kind"] == "weekly"
                 and saved["schedule"]["days"] == [2] and saved["notify"] == "always"),
                ("modelo: el que este en uso, por defecto", saved.get("model") is None),
            ]

            # ejecutar ahora: en marcha, resultado y aviso
            tid = saved["id"]
            run = await js(r"""(async () => {
              const w = ms => new Promise(r => setTimeout(r, ms));
              send({type: 'sched_run', id: %s});
              let running = '';
              for(let i = 0; i < 30 && !running; i++){ await w(50);
                const b = document.querySelector('#scheds .sched[data-sid=%s]');
                if(state.schedRun && b) running = b.textContent; }
              for(let i = 0; i < 60 && state.schedRun; i++) await w(100);
              const t = state.schedules.find(x => x.id === %s);
              const note = [...document.querySelectorAll('#feed .note')]
                .map(n => n.textContent).find(s => /Noticias/.test(s)) || '';
              return {running, last: t.runs[0], note, next: t.next}; })()""" % (
                json.dumps(tid), json.dumps(tid), json.dumps(tid)))
            print("  ejecutar ahora:", run)
            checks += [
                ("ejecutar ahora: la fila dice En marcha", "En marcha" in run["running"]),
                ("y queda el resultado", run["last"]["status"] == "ok"
                 and "Looking at" in run["last"]["summary"]),
                ("aviso en el chat", "Noticias hecha" in run["note"]),
                ("a mano no mueve la proxima", run["next"] == saved["next"]),
            ]
            a = last_task_argv()[0]
            print("  argv en uso:", a)
            checks.append(("en uso: su pi arranca con el modelo de la sesion abierta",
                           a[-4:] == ["--provider", "local", "--model", "qwen3-8b"]))

            # selector de modelo: En uso arriba y marcado, luego la lista
            pk = await js(r"""(async () => {
              const w = ms => new Promise(r => setTimeout(r, ms));
              openSchedEdit(%s); await w(400);
              const row = [...document.querySelectorAll('#sheetBody .mfield.sel button')]
                .find(b => /Modelo/.test(b.textContent));
              const val = row.textContent; row.click(); await w(900);
              const rows = [...document.querySelectorAll('#sheetBody .mrow')];
              const out = {val, first: rows[0] && rows[0].textContent,
                firstSel: rows[0] && rows[0].classList.contains('sel'), n: rows.length};
              rows.find(b => b.dataset.hprov === 'swift').click(); await w(500);
              out.after = [...document.querySelectorAll('#sheetBody .mfield.sel button')]
                .find(b => /Modelo/.test(b.textContent)).textContent;
              $('#sheetOk').click(); await w(600);
              return out; })()""" % json.dumps(tid))
            print("  selector modelo:", pk)
            fx = await js("state.schedules.find(x => x.id === %s).model" % json.dumps(tid))
            checks += [
                ("selector: En uso arriba y marcado, luego los modelos",
                 "El que esté en uso" in pk["val"] and pk["first"].startswith("El que esté en uso")
                 and pk["firstSel"] and pk["n"] == 4),
                ("elegir uno fijo lo guarda", "swift-27b" in pk["after"]
                 and fx == {"provider": "swift", "id": "swift-27b"}),
            ]
            await js(r"""(async () => { send({type: 'sched_run', id: %s});
              await new Promise(r => setTimeout(r, 300));
              for(let i = 0; i < 60 && state.schedRun; i++) await new Promise(r => setTimeout(r, 100)); })()"""
                     % json.dumps(tid))
            a = last_task_argv()[0]
            print("  argv fijo:", a)
            checks.append(("fijo: su pi arranca con ese modelo, no el de la sesion",
                           a[-4:] == ["--provider", "swift", "--model", "swift-27b"]))

            # dialogo de permiso: denegado y anotado
            await js("send({type:'sched_save', task:Object.assign({}, state.schedules.find("
                     "x => x.id === %s), {prompt: 'danger zone'})})" % json.dumps(tid))
            await asyncio.sleep(0.5)
            dn = await js(r"""(async () => {
              const w = ms => new Promise(r => setTimeout(r, ms));
              send({type: 'sched_run', id: %s}); await w(300);
              for(let i = 0; i < 60 && state.schedRun; i++) await w(100);
              return state.schedules.find(x => x.id === %s).runs[0]; })()""" % (
                json.dumps(tid), json.dumps(tid)))
            print("  permiso:", dn)
            checks.append(("dialogo de permiso: denegado y anotado",
                           dn["status"] == "ok" and dn["denied"] == [{"title": "Allow dangerous command?",
                           "tool": "bash", "subject": "rm -rf ./build 2>/dev/null"}]))

            # modelo caido: no se lanza y el aviso lo dice
            models.write_text(json.dumps({"providers": {"swift": {
                "baseUrl": "http://127.0.0.1:%d/v1" % dead_port(), "models": []}}}),
                encoding="utf-8")
            md = await js(r"""(async () => {
              const w = ms => new Promise(r => setTimeout(r, ms));
              send({type: 'sched_run', id: %s}); await w(300);
              for(let i = 0; i < 80 && state.schedRun; i++) await w(100);
              const t = state.schedules.find(x => x.id === %s);
              const note = [...document.querySelectorAll('#feed .note')]
                .map(n => n.textContent).filter(s => /Noticias/.test(s)).pop() || '';
              const row = document.querySelector('#scheds .sched[data-sid=%s]').textContent;
              return {last: t.runs[0], note, row}; })()""" % (
                json.dumps(tid), json.dumps(tid), json.dumps(tid)))
            print("  modelo caido:", md)
            checks += [
                ("modelo caido: no se hace", md["last"]["status"] == "model_down"),
                ("el aviso lo dice", "el modelo no responde" in md["note"]),
                ("y la fila tambien", "Modelo caído" in md["row"]),
            ]

            # pausar y borrar
            await js("send({type:'sched_enable', id:%s, on:false})" % json.dumps(tid))
            await until(js, "state.schedules.find(x => x.id === %s).enabled === false" % json.dumps(tid))
            await asyncio.sleep(0.3)
            pz = await js("[state.schedules.find(x => x.id === %s).next,"
                          " document.querySelector('#scheds .sched[data-sid=%s]').textContent]"
                          % (json.dumps(tid), json.dumps(tid)))
            checks.append(("pausada: sin proxima y la fila lo dice",
                           pz[0] is None and "Pausada" in pz[1]))
            await js("send({type:'sched_delete', id:%s})" % json.dumps(tid))
            gone = await until(js, "!state.schedules.some(x => x.id === %s)" % json.dumps(tid))
            disk = json.loads(SCHED_PATH.read_text(encoding="utf-8"))
            checks.append(("borrada, tambien en disco",
                           gone and not any(t["id"] == tid for t in disk["tasks"])))
            checks.append(("sin errores en la pagina", not p.problems))
            if p.problems:
                print("  problemas:", p.problems)
    return checks


if __name__ == "__main__":
    raise SystemExit(report(asyncio.run(main())))
