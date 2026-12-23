"""Tareas programadas: cuando toca, que se guarda y como corre cada una.

El reloj vive en el puente (pi_web_bridge.py); aqui solo lo que no depende
de el:

- next_run(): la proxima hora de una frecuencia, siempre DESPUES de `after`.
  Lo que se perdio con el PC apagado no se recupera (decision de JP: se
  salta), asi que no hay cola de atrasos.
- Store: las definiciones y sus ultimas ejecuciones en un JSON, escrito
  entero y por reemplazo (un corte a medias no deja el fichero roto).
- run_task(): un pi propio en modo RPC, aparte del de la sesion abierta.
  Sin nadie delante: cada dialogo de permiso se deniega y se anota.
"""
import calendar
import json
import os
import subprocess
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

KINDS = ("once", "hours", "daily", "weekly", "monthly")
RUNS_KEPT = 20
ALLOW_MAX = 50
# lo que encadena o redirige en una shell: un prefijo permitido no lo cubre
SHELL_JOIN = set(";&|`$<>\n\r")


def subject_of(tool, args):
    """Lo que pide la herramienta, en una linea: el comando de una shell, la
    ruta de un fichero, o los argumentos tal cual."""
    args = args if isinstance(args, dict) else {}
    for k in ("command", "cmd", "path", "file_path", "url"):
        if isinstance(args.get(k), str):
            return args[k].strip()
    return json.dumps(args, ensure_ascii=False, sort_keys=True)[:400]


# Solo lectura: comandos que miran y no escriben ni ejecutan otra cosa.
# Fuera a proposito rg (--pre ejecuta), find (-delete, -exec) y git branch
# (-D borra); y en estas reglas, las opciones que si escriben o ejecutan
READ_ONLY = ("git status", "git log", "git diff", "git show", "ls", "dir",
             "pwd", "cat", "type", "head", "tail", "wc", "grep",
             "Get-ChildItem", "Get-Content", "Get-Location")
RO_BANNED = ("--output", "--ext-diff", "--textconv")


def read_only_rules():
    return [{"tool": "bash", "pattern": c + " *", "ro": True} for c in READ_ONLY]


def allow_match(rule, tool, subject):
    """Regla de una tarea: misma herramienta y el mismo texto. Con '*' al
    final, prefijo (o el comando solo); pero lo que sigue no puede
    encadenar ni redirigir."""
    if not isinstance(rule, dict) or rule.get("tool") != tool:
        return False
    pat = str(rule.get("pattern") or "")
    if not pat.endswith("*"):
        return subject == pat
    head = pat[:-1]
    if subject == head.rstrip():
        return True
    if rule.get("ro") and any(b in subject for b in RO_BANNED):
        return False
    return (subject.startswith(head)
            and not (set(subject[len(head):]) & SHELL_JOIN))


def clean_allow(items):
    out = []
    for r in items if isinstance(items, list) else []:
        if not isinstance(r, dict):
            continue
        tool = str(r.get("tool") or "").strip()[:60]
        pat = str(r.get("pattern") or "").strip()[:400]
        rule = {"tool": tool, "pattern": pat}
        if r.get("ro") is True:
            rule["ro"] = True
        if tool and pat and pat != "*" and all(
                (o["tool"], o["pattern"]) != (tool, pat) for o in out):
            out.append(rule)
    return out[:ALLOW_MAX]


def _hm(s):
    """'HH:MM' -> (h, m); lo que no cuadre, 09:00."""
    try:
        h, m = (int(x) for x in str(s).split(":")[:2])
        if 0 <= h < 24 and 0 <= m < 60:
            return h, m
    except (ValueError, TypeError):
        pass
    return 9, 0


def next_run(sched, after):
    """Epoch (s) de la siguiente ejecucion estrictamente despues de `after`,
    en hora local. None si ya no habra mas (una vez y pasada)."""
    kind = (sched or {}).get("kind")
    base = datetime.fromtimestamp(after)
    h, m = _hm(sched.get("at"))
    if kind == "once":
        try:
            t = datetime.fromisoformat(str(sched.get("date"))).timestamp()
        except ValueError:
            return None
        return t if t > after else None
    if kind == "hours":
        n = max(1, min(int(sched.get("every") or 1), 168))
        t = base.replace(hour=h, minute=m, second=0, microsecond=0)
        while t.timestamp() > after:          # ancla de hoy en el pasado
            t -= timedelta(hours=n)
        while t.timestamp() <= after:
            t += timedelta(hours=n)
        return t.timestamp()
    if kind == "daily":
        t = base.replace(hour=h, minute=m, second=0, microsecond=0)
        if t.timestamp() <= after:
            t += timedelta(days=1)
        return t.timestamp()
    if kind == "weekly":
        days = sorted({int(d) for d in sched.get("days") or [] if 0 <= int(d) <= 6})
        if not days:
            return None
        for k in range(8):
            t = (base + timedelta(days=k)).replace(hour=h, minute=m, second=0,
                                                   microsecond=0)
            if t.weekday() in days and t.timestamp() > after:
                return t.timestamp()
        return None
    if kind == "monthly":
        day = max(1, min(int(sched.get("day") or 1), 31))
        y, mo = base.year, base.month
        for _ in range(14):
            last = calendar.monthrange(y, mo)[1]
            t = datetime(y, mo, min(day, last), h, m)   # 31 -> ultimo dia
            if t.timestamp() > after:
                return t.timestamp()
            y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
    return None


def clean_task(d, old=None):
    """Lo que llega del navegador, validado. Devuelve (tarea, error)."""
    name = str(d.get("name") or "").strip()[:80]
    prompt = str(d.get("prompt") or "").strip()
    if not name or not prompt:
        return None, "name and prompt are required"
    s = d.get("schedule") or {}
    kind = s.get("kind")
    if kind not in KINDS:
        return None, "unknown frequency"
    sched = {"kind": kind, "at": "%02d:%02d" % _hm(s.get("at"))}
    if kind == "once":
        try:
            datetime.fromisoformat(str(s.get("date")))
        except ValueError:
            return None, "bad date"
        sched["date"] = str(s.get("date"))[:16]
    elif kind == "hours":
        sched["every"] = max(1, min(int(s.get("every") or 1), 168))
    elif kind == "weekly":
        days = sorted({int(x) for x in s.get("days") or [] if str(x).isdigit()
                       and 0 <= int(x) <= 6})
        if not days:
            return None, "pick at least one day"
        sched["days"] = days
    elif kind == "monthly":
        sched["day"] = max(1, min(int(s.get("day") or 1), 31))
    place = d.get("place") or "isolated"
    if place != "isolated":
        if not Path(str(place)).is_dir():
            return None, "project folder not found"
        place = str(Path(str(place)).resolve())
    m = d.get("model")                        # None = el que este en uso
    model = ({"provider": str(m["provider"])[:120], "id": str(m["id"])[:200]}
             if isinstance(m, dict) and m.get("provider") and m.get("id") else None)
    t = dict(old or {})
    t.update(name=name, prompt=prompt, schedule=sched, place=place, model=model,
             allow=clean_allow(d.get("allow")),
             notify="fail" if d.get("notify") == "fail" else "always",
             enabled=d.get("enabled", t.get("enabled", True)) is not False)
    t.setdefault("id", uuid.uuid4().hex[:10])
    t.setdefault("created", time.time())
    t.setdefault("runs", [])
    t["next"] = next_run(sched, time.time()) if t["enabled"] else None
    return t, None


class Store:
    """Las tareas en disco. Todo pasa por aqui con el candado."""

    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()

    def load(self):
        with self.lock:
            try:
                d = json.loads(self.path.read_text(encoding="utf-8"))
                return [t for t in d.get("tasks") or [] if isinstance(t, dict)]
            except (OSError, ValueError):
                return []

    def save(self, tasks):
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"tasks": tasks}, indent=1,
                                      ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)

    def update(self, fn):
        """fn(tasks) cambia la lista en sitio; se guarda y se devuelve."""
        with self.lock:
            tasks = self.load()
            fn(tasks)
            self.save(tasks)
            return tasks

    def add_run(self, tid, run, nxt=None, keep_next=False):
        def fn(tasks):
            for t in tasks:
                if t.get("id") == tid:
                    t["runs"] = ([run] + (t.get("runs") or []))[:RUNS_KEPT]
                    if not keep_next:
                        t["next"] = nxt
                        if t["schedule"].get("kind") == "once" and nxt is None:
                            t["enabled"] = False      # una vez: hecha
        return self.update(fn)


def text_of(content):
    if isinstance(content, str):
        return content
    return "".join(c.get("text", "") for c in content or []
                   if isinstance(c, dict) and c.get("type") == "text")


def pick_allow(options):
    """La opcion de permitir UNA vez; nunca la de toda la sesion."""
    opts = [o for o in options or [] if isinstance(o, str)]
    for o in opts:
        if o.strip().lower() in ("yes", "allow once", "allow", "permitir una vez"):
            return o
    return None


def run_task(args, cwd, prompt, name, timeout, check_model=None, env=None,
             allow=None):
    """Un turno completo en un pi propio. Devuelve un dict de ejecucion:
    status ok | error | timeout | model_down, summary (texto final),
    session (fichero), denied y allowed (dialogos: titulo, herramienta y lo
    que pedia), took (s). `allow`: reglas de la tarea (allow_match).

    check_model(provider) -> False si el endpoint del modelo no contesta:
    se mira con el pi ya arrancado (es pi quien resuelve el modelo)."""
    t0 = time.time()
    run = {"at": t0, "status": "error", "summary": "", "session": None,
           "denied": [], "allowed": [], "took": 0}
    tool_now = {}                             # la herramienta que espera
    try:
        proc = subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, cwd=cwd, env=env, encoding="utf-8",
            errors="replace", bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as exc:
        run["summary"] = "could not start pi: %s" % exc
        return run
    lock = threading.Lock()
    events = []
    ev_ready = threading.Condition(lock)

    def send(o):
        try:
            proc.stdin.write(json.dumps(o) + "\n")
            proc.stdin.flush()
        except (OSError, ValueError):
            pass

    def reader():
        for line in proc.stdout:
            line = line.rstrip("\r\n")
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("type") == "tool_execution_start":
                # el dialogo de permiso llega con la herramienta ya en marcha:
                # de aqui sale que pide
                tool_now.update(tool=ev.get("toolName") or "",
                                subject=subject_of(ev.get("toolName"), ev.get("args")))
            elif ev.get("type") == "tool_execution_end":
                tool_now.clear()
            if ev.get("type") == "extension_ui_request" and ev.get("method") in (
                    "select", "confirm", "input", "editor"):
                entry = {"title": (ev.get("title") or ev.get("message") or "")[:200],
                         "tool": tool_now.get("tool", ""),
                         "subject": tool_now.get("subject", "")}
                ok = entry["tool"] and any(allow_match(r, entry["tool"], entry["subject"])
                                           for r in allow or [])
                yes = pick_allow(ev.get("options")) if ev.get("method") == "select" else None
                if ok and ev.get("method") == "confirm":
                    run["allowed"].append(entry)
                    send({"type": "extension_ui_response", "id": ev.get("id"),
                          "confirmed": True})
                elif ok and yes:
                    run["allowed"].append(entry)
                    send({"type": "extension_ui_response", "id": ev.get("id"),
                          "value": yes})
                else:
                    # nadie delante: denegado, y queda anotado
                    run["denied"].append(entry)
                    send({"type": "extension_ui_response", "id": ev.get("id"),
                          "cancelled": True})
                continue
            with ev_ready:
                events.append(ev)
                ev_ready.notify_all()
        with ev_ready:
            events.append({"type": "_eof"})
            ev_ready.notify_all()

    threading.Thread(target=reader, daemon=True).start()

    def wait_for(pred, until):
        with ev_ready:
            while True:
                for i, ev in enumerate(events):
                    if pred(ev):
                        del events[:i + 1]
                        return ev
                    if ev.get("type") == "_eof":
                        return ev
                left = until - time.time()
                if left <= 0:
                    return None
                ev_ready.wait(min(left, 1))

    def close():
        try:
            proc.stdin.close()               # salida limpia de pi
        except OSError:
            pass
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()

    deadline = t0 + timeout
    send({"type": "get_state", "id": "s1"})
    st = wait_for(lambda e: e.get("type") == "response"
                  and e.get("command") == "get_state", t0 + 60)
    data = (st or {}).get("data") or {}
    run["session"] = data.get("sessionFile")
    prov = (data.get("model") or {}).get("provider")
    if check_model and prov and check_model(prov) is False:
        run["status"] = "model_down"
        close()
        run["took"] = round(time.time() - t0, 1)
        return run
    send({"type": "set_session_name", "name": name})
    send({"type": "prompt", "message": prompt})
    last, err = "", None
    while True:
        ev = wait_for(lambda e: e.get("type") in (
            "message_end", "agent_settled", "_eof"), deadline)
        if ev is None:                       # tope: parar y salir
            run["status"] = "timeout"
            send({"type": "abort"})
            wait_for(lambda e: e.get("type") == "agent_settled", time.time() + 8)
            break
        if ev.get("type") == "_eof":
            err = err or "pi exited"
            run["status"] = "error"
            break
        if ev.get("type") == "message_end":
            msg = ev.get("message") or {}
            if msg.get("role") == "assistant":
                txt = text_of(msg.get("content")).strip()
                if txt:
                    last = txt
                # manda el ultimo: un reintento que sale bien borra el error
                err = ((msg.get("errorMessage") or "model error")[:300]
                       if msg.get("stopReason") == "error" else None)
            continue
        run["status"] = "error" if err else "ok"   # agent_settled
        break
    run["summary"] = err if run["status"] == "error" and err else last[:4000]
    close()
    run["took"] = round(time.time() - t0, 1)
    return run
