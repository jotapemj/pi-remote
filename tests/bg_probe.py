"""Tareas en segundo plano (extensions/background.ts), probadas con Node de
verdad: los comandos corren en el bash de pi y el `pi` es falso (bg_ext.mjs).
Permiso, codigo de salida, salida limpia, aviso y despertar, tope de
despertares y de tareas, parar, aislamiento por proyecto, retomar tras un
reinicio de pi y sin huerfanos (bg_launch.py). Sin modelo."""
import json
import os
import shutil
import subprocess
import sys

from harness import ROOT, report

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def pi_pkg():
    npm = os.path.join(os.environ.get("APPDATA", ""), "npm", "node_modules")
    p = os.path.join(npm, "@earendil-works", "pi-coding-agent")
    return p if os.path.isdir(p) else None


MARK = "424291"                       # los sleep que bg_ext.mjs suelta del padre


def marked():
    """Procesos vivos con la marca en la linea de comandos."""
    if os.name == "nt":
        # sin powershell: su propia linea lleva el patron
        q = ("Get-CimInstance Win32_Process | Where-Object { $_.Name -ne 'powershell.exe' "
             "-and $_.CommandLine -like '*sleep*%s*' } | ForEach-Object { $_.ProcessId }" % MARK)
        out = subprocess.run(["powershell", "-NoProfile", "-Command", q],
                             capture_output=True, text=True).stdout
    else:
        out = "\n".join(l.split(None, 1)[0] for l in subprocess.run(
            ["ps", "-A", "-o", "pid=,args="], capture_output=True,
            text=True).stdout.splitlines() if "sleep" in l and MARK in l)
    return [int(x) for x in out.split() if x.isdigit()]


def main():
    pkg, node = pi_pkg(), shutil.which("node")
    if not (pkg and node):
        return [("hay node y pi instalados", False)]
    r = subprocess.run([node, "tests/bg_ext.mjs"], cwd=str(ROOT),
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=170,
                       env=dict(os.environ, PI_PKG=pkg, PI_BG_PYTHON=sys.executable,
                                PI_BG_LAUNCHER=str(ROOT / "extensions" / "bg_launch.py")))
    if r.stderr.strip():
        print(r.stderr.strip()[-2000:])
    try:
        checks = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        print(r.stdout[-1500:])
        return [("la prueba de la extension termina y responde", False)]
    left = marked()
    for pid in left:                   # no dejar basura de la prueba
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
        else:
            try:
                os.kill(pid, 9)
            except OSError:
                pass
    return [(n, ok) for n, ok in checks] + [
        ("huerfanos: nada de lo soltado sigue vivo (parada y fin)", not left)]


raise SystemExit(report(main()))
