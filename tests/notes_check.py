"""Las notas del puente viajan como clave, y el cliente sabe decirlas todas."""
import io
import re

from harness import ROOT, report

html = io.open(ROOT / "static" / "index.html", encoding="utf-8").read()
py = io.open(ROOT / "pi_web_bridge.py", encoding="utf-8").read()

block = html[html.index("const NOTES = {"):html.index("function noteText")]
en = dict(re.findall(r'(\w+):"([^"]*)"',
                     block[block.index("en:{"):block.index("es:{")]))
es = dict(re.findall(r'(\w+):"([^"]*)"', block[block.index("es:{"):]))

# claves que emite el puente, incluidas las que arma sobre la marcha
keys = set(re.findall(r'self\.note\("(?:error|warn|info)", "(\w+)"', py))
keys.discard("del_")
# del_<why>: el why sale de trash_session; solo sus returns, no los de otras
# funciones (restore_session tiene los suyos y no emite notas del_)
trash_fn = py[py.index("def trash_session"):py.index("def list_trashed")]
keys |= {"del_" + w for w in re.findall(r'return "(\w+)"', trash_fn)}
keys.discard("del_")
# bg_*: el aviso de las tareas en segundo plano lo arma bg_note sin note()
bg_fn = py[py.index("def bg_note"):py.index("def update_loop")]
keys |= set(re.findall(r'"(bg_\w+)"', bg_fn))
# sched_<status>: el aviso de una tarea programada lo arma _sched_run con el
# estado de la ejecucion (los de run_task y los que pone el propio puente)
sched_py = io.open(ROOT / "pi_sched.py", encoding="utf-8").read()
sched_fn = py[py.index("def _sched_run"):py.index("def update_loop")]
keys |= {"sched_" + s for s in re.findall(r'"(ok|error|timeout|model_down)"',
                                          sched_py + sched_fn)}

print("  claves del puente:", len(keys))
print("  plantillas: en=%d es=%d" % (len(en), len(es)))

holes = []
sample = {"err": "algo", "path": "C:/x", "cmd": "compact", "before": 31000,
          "after": 9000, "n": 1, "max": 3}
for name, tpl in list(en.items()) + list(es.items()):
    filled = re.sub(r"\{(\w+)\}", lambda m: str(sample.get(m.group(1), "")),
                    tpl)
    if re.search(r"\{\w+\}", filled):
        holes.append(name)

raise SystemExit(report([
    ("todas las del puente tienen plantilla", not (keys - set(en))),
    ("los dos idiomas cubren lo mismo", set(en) == set(es)),
    ("ninguna plantilla sobra", not (set(en) - keys)),
    ("ningun hueco sin rellenar", not holes),
]))
