"""quick_label no muestra el nombre viejo cuando el rename quedo enterrado.

pi anota cada rebautizado al final del .jsonl; en una sesion activa el rename
puede quedar a megas del borde. La ventana de cola de quick_label no basta
sola: si no ve session_info y el fichero pasa de la ventana, cae al pase
completo (como el arbol, session_label) en vez del nombre de creacion.

Sin rename, el primer mensaje de usuario aunque detras de un registro de
sistema enorme (pi graba el prompt entero, ~76 KB): una ventana de 64 KB
lo cortaba y salia el nombre del fichero (v0.137.1).
"""
import json
import shutil
import sys

from harness import ROOT, report

sys.path.insert(0, str(ROOT))
import pi_web_bridge as B          # noqa: E402

TMP = ROOT / "tests" / "_label_tmp"


def make(name, pad_after):
    TMP.mkdir(exist_ok=True)
    p = TMP / (name + ".jsonl")
    with open(p, "w", encoding="utf-8") as f:
        f.write(json.dumps({"type": "message", "message": {
            "role": "user", "content": "Mensaje inicial viejo"}}) + "\n")
        f.write(json.dumps({"type": "session_info",
                            "name": "Nombre Nuevo"}) + "\n")
        pad = json.dumps({"type": "message", "message": {
            "role": "assistant", "content": "x" * 200}}) + "\n"
        w = 0
        while w < pad_after:
            f.write(pad)
            w += len(pad)
    return p


def make_sys(name, sys_kb):
    TMP.mkdir(exist_ok=True)
    p = TMP / (name + ".jsonl")
    with open(p, "w", encoding="utf-8") as f:
        f.write(json.dumps({"type": "session", "id": "x"}) + "\n")
        f.write(json.dumps({"type": "message", "message": {
            "role": "system", "content": "",
            "sections": "s" * sys_kb * 1024}}) + "\n")
        f.write(json.dumps({"type": "message", "message": {
            "role": "user", "content": [{"type": "text",
                                         "text": "Echa un ojo"}]}}) + "\n")
    return p


try:
    big = make_sys("2026-12-04T16-00-25-363Z_big", 76)
    near = make("near", 1000)                 # rename a ~1 KB del final
    buried = make("buried", 2_000_000)         # rename a ~2 MB del final
    checks = [
        ("rename cerca del final: el nombre nuevo",
         B.quick_label(near) == "Nombre Nuevo"),
        ("rename enterrado a 2 MB: tambien el nuevo, no el viejo",
         B.quick_label(buried) == "Nombre Nuevo"),
        ("coincide con el arbol (session_label)",
         B.session_label(buried) == "Nombre Nuevo"),
        ("sistema de 76 KB delante: el primer mensaje, no el fichero",
         B.quick_label(big) == "Echa un ojo"),
    ]
finally:
    shutil.rmtree(TMP, ignore_errors=True)

raise SystemExit(report(checks))
