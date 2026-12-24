#!/usr/bin/env python3
"""
Web bridge for the pi coding agent. Sibling of pi_telegram_bridge.py.

Wraps `pi --mode rpc` and exposes it over WebSocket, so you can drive a
session from a phone browser across Tailscale.

    pip install fastapi "uvicorn[standard]"
    cd C:\\path\\to\\project
    python pi_web_bridge.py

Then open http://<tailscale-name>:8770

Env:
    PI_CMD        path to pi           (default: auto-detected)
    PI_RESUME     new | continue       (default: new)
    PI_SESSION    session name         (default: none; sessions start unnamed)
    PI_WEB_HOST   bind address         (default: 0.0.0.0)
    PI_WEB_PORT   port                 (default: 8770)
    PI_WEB_TOKEN  shared secret        (default: one is generated;
                                       "off" drops to read only)
"""

import asyncio
import base64
import hashlib
import json
import os
import re
import difflib
import hmac
import secrets
import socket
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import html as _html
import ipaddress
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response

import pi_tts                       # voz opcional: no carga nada pesado
import pi_stt                       # dictado opcional, igual
import pi_sched                     # tareas programadas

PI_CMD = os.environ.get("PI_CMD") or shutil.which("pi") or "pi"
RESUME = os.environ.get("PI_RESUME", "new")
# antes se imponia "web" a cada sesion; ahora arrancan sin nombre y el cliente
# pinta "Untitled session" como mascara hasta que llega el titulo (auto o /name)
SESSION_NAME = os.environ.get("PI_SESSION")
# auto-nombre: directorio del agente (para leer models.json) y tope de espera
AGENT_DIR = Path(os.environ.get("PI_AGENT_DIR") or (Path.home() / ".pi" / "agent"))
AUTONAME_TIMEOUT = float(os.environ.get("PI_AUTONAME_TIMEOUT", "8"))
# chats: conversacion normal, sin proyecto. Una carpeta propia (pi siempre
# necesita una) y un pi ligero: sin prompt de programador, sin AGENTS ni
# extensiones, solo las herramientas de busqueda de pi-web-access
CHAT_DIR = Path(os.environ.get("PI_CHAT_DIR") or (AGENT_DIR / "pi-remote-chats"))
# tareas programadas: definiciones y carpeta aislada (como la de los chats)
SCHED_FILE = Path(os.environ.get("PI_SCHED_FILE")
                  or (AGENT_DIR / "pi-remote-schedules.json"))
TASK_DIR = Path(os.environ.get("PI_TASK_DIR") or (AGENT_DIR / "pi-remote-tasks"))
SCHED_TIMEOUT = float(os.environ.get("PI_SCHED_TIMEOUT") or 900)   # 15 min
SCHED_TICK = float(os.environ.get("PI_SCHED_TICK") or 15)    # vuelta del reloj
WEB_EXT = AGENT_DIR / "npm" / "node_modules" / "pi-web-access"
CHAT_TOOLS = "web_search,fetch_content,get_search_content"
HOST = os.environ.get("PI_WEB_HOST", "0.0.0.0")
PORT = int(os.environ.get("PI_WEB_PORT", "8770"))
# Un puente sin secreto deja ejecutar a cualquiera que alcance el puerto,
# asi que no se permite esa combinacion: o hay token, o no se ejecuta nada.
_given = os.environ.get("PI_WEB_TOKEN", "").strip()
READ_ONLY = _given.lower() in ("off", "no", "none")
TOKEN = "" if READ_ONLY else (_given or secrets.token_urlsafe(18))
TOKEN_MADE = bool(not READ_ONLY and not _given)

# /restart: el matador no puede ser hijo de lo que mata. La tarea
# programada corre bajo el servicio de Programador, fuera de nuestro arbol;
# nosotros solo la disparamos. PI_RESTART_CMD (lista JSON) la sustituye
# en el harness: nunca se toca la tarea real desde los tests.
RESTART_TASK = "pi-remote-restart"
# store: la lista sale de npm (paquetes con la palabra clave pi-package,
# lo que lee la galeria de pi.dev); la ficha, de pi.dev con respaldo en npm.
# PI_STORE_BASE / PI_NPM_BASE / PI_NPM_DL los sustituyen en el harness
# (fixtures locales, sin red). PI_PKG_CMD (lista JSON) sustituye a
# `pi install|remove` para no tocar la instalacion real desde los tests.
STORE_BASE = os.environ.get("PI_STORE_BASE", "https://pi.dev").rstrip("/")
NPM_BASE = os.environ.get("PI_NPM_BASE",
                          "https://registry.npmjs.org").rstrip("/")
NPM_DL = os.environ.get("PI_NPM_DL", "https://api.npmjs.org").rstrip("/")
# aviso de version nueva: la ultima release publica, al arrancar y cada hora.
# Solo avisa (modelo Immich): actualizar es cosa del servidor. Es una llamada
# a GitHub, un tercero: PI_UPDATE_CHECK=off la apaga
UPDATE_URL = os.environ.get(
    "PI_UPDATE_URL",
    "https://api.github.com/repos/jotapemj/pi-remote/releases/latest")
UPDATE_CHECK = os.environ.get("PI_UPDATE_CHECK", "on").strip().lower() \
    not in ("off", "no", "0", "false")
UPDATE_EVERY = 3600
# salud del modelo: GET {baseUrl}/models a cada provider de models.json con
# URL, solo con algun cliente conectado. Sin tokens ni clave. 0 = apagado
HEALTH_EVERY = float(os.environ.get("PI_HEALTH_EVERY") or 15)
HEALTH_TIMEOUT = float(os.environ.get("PI_HEALTH_TIMEOUT") or 4)
_raw = os.environ.get("PI_PKG_CMD", "").strip()
try:
    PKG_CMD = json.loads(_raw) if _raw else None
except ValueError:
    PKG_CMD = None
if not isinstance(PKG_CMD, list):
    PKG_CMD = [PI_CMD]
_raw = os.environ.get("PI_RESTART_CMD", "").strip()
try:
    RESTART_CMD = json.loads(_raw) if _raw else None
except ValueError:
    RESTART_CMD = None
if not isinstance(RESTART_CMD, list):
    RESTART_CMD = ["schtasks", "/Run", "/TN", RESTART_TASK]

# Lo unico que se atiende cuando no hay token: mirar, nunca tocar.
READ_CMDS = {"get_state", "get_messages", "get_session_stats",
             "get_available_models", "get_available_thinking_levels",
             "get_commands"}
ALLOW_ORIGINS = [o.strip() for o in
                 os.environ.get("PI_WEB_ORIGINS", "").split(",")
                 if o.strip()]

HERE = Path(__file__).resolve().parent
INDEX = HERE / "static" / "index.html"
FONTS = HERE / "static" / "fonts"
LOG_FILE = os.environ.get("PI_WEB_LOG", "")
# el harness apunta esto a otro sitio: sus pruebas no deben
# tocar los proyectos que el usuario tiene guardados
STATE_FILE = Path(os.environ.get("PI_WEB_STATE") or HERE / "state.json")

def _version():
    """Fuente unica: version.txt en la raiz."""
    try:
        return (HERE / "version.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return "0.0.0"


VERSION = _version()
START_CWD = os.environ.get("PI_WEB_CWD", "")

LOG_MAX = 2 * 1024 * 1024        # corriendo meses, el log llena el disco

# pythonw.exe no da consola: sys.stdout es None y todo print() revienta.
if LOG_FILE or sys.stdout is None:
    _log = Path(LOG_FILE or HERE / "bridge.log")
    try:                         # una vuelta de rotacion basta para depurar
        if _log.is_file() and _log.stat().st_size > LOG_MAX:
            _log.replace(_log.with_name(_log.name + ".1"))
    except OSError:
        pass
    sys.stdout = sys.stderr = open(_log, "a", encoding="utf-8",
                                   errors="replace", buffering=1)

LOG_CAP = 400            # transcript items kept for reconnecting clients
RECENT_CAP = 12          # projects remembered for the sidebar
HISTORY_CAP = 150        # messages replayed when a session opens
DIFF_CAP = 400           # diff lines kept per edit

# Los defaults de compaction de pi (core/compaction: DEFAULT_COMPACTION_SETTINGS).
# El presupuesto del resumen es min(0.8 * reserveTokens, model.maxTokens), asi
# que subir la reserva por encima de maxTokens * 1.25 no da mas resumen: solo
# adelanta el corte. Ese codo es el tope util del slider.
DEFAULT_COMPACTION = {"enabled": True, "reserveTokens": 16384,
                      "keepRecentTokens": 20000}


# Commands a browser may forward straight to pi. Everything else is refused.
PASSTHROUGH = {
    "prompt", "steer", "follow_up", "clear_queue", "new_session",
    "get_state", "get_messages", "set_model", "cycle_model",
    "get_available_models", "set_thinking_level", "get_available_thinking_levels",
    "compact", "set_auto_compaction", "set_auto_retry", "abort_retry",
    "bash", "abort_bash", "get_session_stats", "export_html", "switch_session",
    "fork", "clone", "get_fork_messages", "get_last_assistant_text",
    "set_session_name", "get_commands", "set_steering_mode",
    "set_follow_up_mode",
}


# Sugerencias de respuesta: al asentar el turno se piden DIRECTO al modelo
# (thinking off, como el resumen al parar y el autonombre). No viajan dentro
# del prompt: la respuesta del turno no se parsea, asi que un formato raro
# cuesta una sugerencia menos y no un chat roto, y el .jsonl queda limpio.
# El idioma se ancla en lo que el usuario escribe, no en la UI.
SUGGEST_ASK = (
    "Reply with exactly three short suggestions of a message the user might "
    "send next, {lang}. One per line and nothing else: no numbering, no "
    "bullets, no quotes, no headings, no explanations, no preamble. Keep "
    "each under twelve words, in the way people type, not full sentences."
)
SUGGEST_MAX = 3
SUGGEST_LINE_MAX = 120
SUGGEST_TIMEOUT = float(os.environ.get("PI_SUGGEST_TIMEOUT", "12"))
# hasta tener tres validas se repite la peticion: tope de llamadas y de
# tiempo total, para que un modelo caido no deje el hilo dando vueltas
SUGGEST_TRIES = 5
SUGGEST_DEADLINE = float(os.environ.get("PI_SUGGEST_DEADLINE", "45"))

# El modelo pequeno siempre adorna: numero, vineta, flecha, negrita, comillas
# y a veces imita el <hint: ...> del diseno viejo. Se tolera todo aqui.
SUGGEST_PREFIX_RE = re.compile(r"^\s*(?:[-*+•·–→↳]|[0-9]{1,2}[.)\]]|#+)\s*")
SUGGEST_MARK_RE = re.compile(r"^<\s*hint\s*:?\s*(.*?)\s*(?:</\s*hint\s*>)?>$",
                             re.I | re.S)
# un servidor que no respeta enable_thinking deja <think>...</think> (a veces
# vacio) delante: contaba como dos sugerencias
SUGGEST_THINK_RE = re.compile(r"<think>[\s\S]*?</think>|</?think>", re.I)
# "Sugerencia 2: texto" -> "texto" (antes se tiraba la linea entera)
SUGGEST_LABEL_RE = re.compile(
    r"^(?:suggestion|sugerencia|option|opci[oó]n|reply|respuesta)\s*#?\d*"
    r"\s*[:.)\-–—]\s*", re.I)
# las tres en una linea: "1. a 2. b 3. c"
SUGGEST_INLINE_NUM_RE = re.compile(r"\s+(?=[0-9][.)]\s)")

# SUGGEST_HINT_RE: la instruccion que el puente VIEJO pegaba al prompt. Ya no
# se inyecta, pero pi la guardo en el .jsonl de las sesiones grabadas. Al
# reconstruir el historico hay que quitarla o la burbuja del usuario sale con
# el bloque entero. Regex generica (bloque final que contiene <hint:), no el
# literal: pilla el formato nuevo y los viejos.
SUGGEST_HINT_RE = re.compile(r"\n*\[[^\]]*<hint:[\s\S]*\]\s*$")

# Resumen al parar: cuando el usuario detiene un turno con la funcion activa,
# lo ABORTAMOS (interrumpe de verdad; steer solo encola en pi y contesta al
# acabar). Al asentarse, el resumen se pide DIRECTO al modelo (thinking off,
# como el autonombre): no pasa por pi, asi la sesion no se ensucia y el turno
# no hereda el xhigh que lo pondria a pensar. Realimentamos lo ultimo que
# llevaba (summary_ctx). Respuesta = burbuja de asistente transitoria.


def is_stop_summary(text):
    """El prompt que el flujo VIEJO inyectaba en la sesion para el resumen
    al parar. Ahora el resumen va directo al modelo y no toca el .jsonl;
    esto sigue para ocultarlo del transcripto y del fork en sesiones ya
    grabadas."""
    return (text or "").lstrip().startswith(
        "You were just interrupted by the user.")


# ------------------------------------------------------------------ access

def good_token(given):
    """Constant time, so the token cannot be guessed a byte at a time."""
    if not TOKEN:                     # solo lectura: no hay nada que abrir
        return True
    return hmac.compare_digest(given or "", TOKEN)


def same_origin(request):
    """Websockets ignore the same-origin policy: any page you visit could
    open one against this port and drive the agent. Browsers always send
    Origin, so a missing one is a non-browser client and is let through."""
    origin = request.headers.get("origin")
    if not origin:
        return True
    if origin in ALLOW_ORIGINS:
        return True
    try:
        return urlparse(origin).netloc == request.headers.get("host", "")
    except ValueError:
        return False


CSP = ("default-src 'none'; script-src 'self' 'unsafe-inline'; "
       "style-src 'self' 'unsafe-inline'; font-src 'self'; "
       "img-src 'self' data:; connect-src 'self' blob:; "
       "media-src 'self' data:; "
       "manifest-src 'self'; worker-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")

SAFE_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


# ------------------------------------------------------------ session files

def sessions_root():
    return Path.home() / ".pi" / "agent" / "sessions"


def _norm(s):
    return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-")


def session_dir(cwd):
    """Find pi's folder for a project dir without guessing its slug."""
    root = sessions_root()
    if not root.is_dir():
        return root
    dirs = [d for d in root.iterdir() if d.is_dir()]
    target = _norm(cwd)
    for d in dirs:
        if _norm(d.name) == target:
            return d
    tail = _norm(Path(cwd).name)
    matches = [d for d in dirs if tail and tail in _norm(d.name)]
    if len(matches) == 1:
        return matches[0]
    if matches:
        return max(matches, key=lambda d: d.stat().st_mtime)
    return root


def session_preview(path):
    """Los mensajes de una sesion leidos del disco, para pintarla mientras
    pi arranca (3-5 s con extensiones). Imita a pi: rama activa desde la
    ultima entrada hacia atras por `parentId`, y con compactacion solo desde
    `firstKeptEntryId`. Es una vista previa: `get_messages` la reemplaza.
    Devuelve (mensajes, nombre de session_info o None)."""
    by, last, name = {}, None, None
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict) or not e.get("id"):
                continue                     # cabecera de la sesion
            by[e["id"]] = e
            last = e
            if e.get("type") == "session_info" and "name" in e:
                name = e.get("name") or None
    branch, seen, cur = [], set(), last
    while cur and cur["id"] not in seen:
        seen.add(cur["id"])
        branch.append(cur)
        cur = by.get(cur.get("parentId"))
    branch.reverse()
    comp = max((i for i, e in enumerate(branch)
                if e.get("type") == "compaction"), default=None)
    if comp is not None:
        keep = branch[comp].get("firstKeptEntryId")
        start = next((i for i, e in enumerate(branch[:comp])
                      if e["id"] == keep), comp)
        branch = branch[start:comp] + branch[comp + 1:]
    out = []
    for e in branch:
        t = e.get("type")
        if t == "message" and isinstance(e.get("message"), dict):
            if e["message"].get("role") != "system":
                out.append(e["message"])
        elif t == "custom_message":
            out.append({"role": "custom", "customType": e.get("customType"),
                        "content": e.get("content"),
                        "display": e.get("display"),
                        "details": e.get("details"),
                        "timestamp": e.get("timestamp")})
    return out, name


def same_items(a, b):
    """Dos transcriptos iguales salvo ids y hora de pintado (previa del
    disco vs pi). `t` cae en "ahora" si el mensaje no trae timestamp."""
    strip = lambda items: [{k: v for k, v in i.items() if k not in ("id", "t")}
                           for i in items]
    return len(a) == len(b) and strip(a) == strip(b)


def session_label(path):
    """Nombre para el arbol, con esta prioridad:

    1. la ultima entrada `session_info`: pi anota CADA rebautizado al final
       del fichero y el propio pi lee el nombre escaneando hacia atras.
       Una ventana fija desde el final no basta: en una sesion activa el
       rename puede quedar a megas del borde.
    2. el nombre de creacion (cabecera) o el primer mensaje de usuario.

    Un solo pase; solo se parsea lo que el prefiltro de cadena deja pasar.
    """
    info = None
    head = None
    try:
        with open(path, encoding="utf-8") as fh:
            for i, line in enumerate(fh):
                if i < 40 and head is None:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        e = None
                    if e:
                        t = e.get("type")
                        if t == "session" and e.get("name"):
                            head = e["name"]
                        elif t == "message":
                            msg = e.get("message") or {}
                            if msg.get("role") == "user":
                                c = msg.get("content")
                                if isinstance(c, str):
                                    head = c[:60]
                                else:
                                    for blk in c or []:
                                        if blk.get("type") == "text":
                                            head = blk["text"][:60]
                                            break
                # prefiltro barato antes de parsear ficheros de varios MB;
                # el tipo se confirma despues, ya parseado
                if "session_info" in line:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if e.get("type") == "session_info":
                        n = (e.get("name") or "").strip()
                        if n:
                            info = n        # la ultima gana
    except OSError:
        pass
    return info or head or path.stem[:60]


def trash_session(path, active):
    """pi has no delete over rpc, so the file is moved aside.

    Not deleted: a session is your own work and a stray tap on a phone
    should not destroy it. Returns an error key, or "" when it worked.
    """
    if not path:
        return "bad_path"
    try:
        target = Path(path).resolve()
        root = sessions_root().resolve()
    except OSError:
        return "bad_path"
    if root not in target.parents:
        return "outside"             # only inside pi's own sessions folder
    if target.suffix != ".jsonl" or not target.is_file():
        return "missing"
    if active:
        try:
            if target == Path(active).resolve():
                return "in_use"
        except OSError:
            pass
    bin_dir = target.parent / "_trash"
    try:
        bin_dir.mkdir(exist_ok=True)
        dest = bin_dir / target.name
        i = 1
        while dest.exists():
            dest = bin_dir / f"{target.stem}.{i}{target.suffix}"
            i += 1
        target.rename(dest)
    except OSError:
        return "failed"
    return ""


def list_trashed(cwds, cap=60):
    """Las sesiones en la papelera (_trash) de los proyectos conocidos."""
    out, seen = [], set()
    for cwd in cwds:
        bin_dir = session_dir(cwd) / "_trash"
        if not bin_dir.is_dir():
            continue
        for f in bin_dir.glob("*.jsonl"):
            key = str(f)
            if key in seen:
                continue
            seen.add(key)
            try:
                mt = f.stat().st_mtime
            except OSError:
                continue
            out.append({"path": key, "cwd": cwd,
                        "label": quick_label(f), "mtime": int(mt)})
    out.sort(key=lambda x: x["mtime"], reverse=True)
    return out[:cap]


def restore_session(path):
    """Devuelve un .jsonl de `_trash` a su carpeta de sesiones. Error o ''."""
    if not path:
        return "bad_path"
    try:
        target = Path(path).resolve()
        root = sessions_root().resolve()
    except OSError:
        return "bad_path"
    if root not in target.parents:
        return "outside"                 # solo dentro de las sesiones de pi
    if target.parent.name != "_trash":
        return "not_trashed"             # solo cosas que estan en la papelera
    if target.suffix != ".jsonl" or not target.is_file():
        return "missing"
    dest_dir = target.parent.parent      # la carpeta de sesiones del proyecto
    try:
        dest = dest_dir / target.name
        i = 1
        while dest.exists():
            dest = dest_dir / f"{target.stem}.{i}{target.suffix}"
            i += 1
        target.rename(dest)
    except OSError:
        return "failed"
    return ""


def purge_session(path):
    """Borra de verdad un .jsonl de `_trash` (permanente). Error o ''."""
    if not path:
        return "bad_path"
    try:
        target = Path(path).resolve()
        root = sessions_root().resolve()
    except OSError:
        return "bad_path"
    if root not in target.parents:
        return "outside"
    if target.parent.name != "_trash":
        return "not_trashed"             # solo se purga desde la papelera
    if target.suffix != ".jsonl" or not target.is_file():
        return "missing"
    try:
        target.unlink()
    except OSError:
        return "failed"
    return ""


_ACTIVITY = {}   # path -> ((mtime, size), segundos): una lectura por cambio
ACT_CHUNK = 262_144
ACT_CAP = 8_000_000


def _ts_seconds(ts):
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def last_activity(path):
    """Hora del ultimo MENSAJE de la sesion, no el mtime del fichero.

    Abrir una sesion no es hablar en ella, pero pi anota ahi el
    `model_change` / `thinking_level_change` con que el puente impone el
    modelo y el razonamiento por defecto: el mtime sube y la sesion saltaba
    arriba de la lista solo por abrirla. Se lee la cola hacia atras hasta el
    ultimo `message` (tope de 8 MB: una salida con imagen pesa megas); sin
    mensajes (o fuera del tope) cae al mtime.
    """
    p = Path(path)
    try:
        st = p.stat()
    except OSError:
        return 0
    key = (st.st_mtime, st.st_size)
    hit = _ACTIVITY.get(str(p))
    if hit and hit[0] == key:
        return hit[1]
    found = None
    try:
        with open(p, "rb") as fh:
            end = st.st_size
            buf = b""
            while end > 0 and st.st_size - end < ACT_CAP and found is None:
                start = max(0, end - ACT_CHUNK)
                fh.seek(start)
                buf = fh.read(end - start) + buf
                end = start
                lines = buf.split(b"\n")
                buf = lines[0] if start > 0 else b""   # linea a medias: luego
                for raw in reversed(lines[1:] if start > 0 else lines):
                    if b'"message"' not in raw[:60]:   # el tipo va primero
                        continue
                    try:
                        e = json.loads(raw)
                    except ValueError:
                        continue
                    if e.get("type") == "message":
                        found = _ts_seconds(e.get("timestamp"))
                    if found is not None:
                        break
    except OSError:
        pass
    secs = int(found if found is not None else st.st_mtime)
    _ACTIVITY[str(p)] = (key, secs)
    return secs


def list_sessions(cwd, limit=20):
    d = session_dir(cwd)
    if not d.is_dir():
        return []
    files = sorted(((last_activity(f), f) for f in d.glob("*.jsonl")),
                   key=lambda t: t[0], reverse=True)
    return [{"path": str(f), "label": session_label(f), "mtime": act}
            for act, f in files[:limit]]


TAIL_WIN = 1_000_000   # el rename suele ir al final; una ventana de sobra
HEAD_LINES = 40      # cabecera: nombre de creacion o primer mensaje


def quick_label(path):
    """Etiqueta sin pase completo, para listas y busqueda.

    El arbol sigue usando `session_label` (pase entero): aqui no se puede
    pagar ese coste por decenas de ficheros. Prioridad igual: la ultima
    `session_info` de una ventana del final, si no el nombre de creacion o
    el primer mensaje de usuario, si no el nombre del fichero.
    """
    try:
        with open(path, "rb") as fh:
            size = fh.seek(0, 2)
            if size > TAIL_WIN:
                fh.seek(size - TAIL_WIN)
                fh.readline()        # no quedarse en media linea
            else:
                fh.seek(0)           # fichero pequeno: la cola es todo
            tail = fh.read(TAIL_WIN).decode("utf-8", "replace")
        info = None
        for line in tail.splitlines():
            if "session_info" not in line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("type") == "session_info" and (e.get("name") or "").strip():
                info = e["name"].strip()   # la ultima gana, como session_label
        if info:
            return info
    except OSError:
        pass
    # la cola no vio session_info; si el fichero pasa de la ventana, un rename
    # pudo quedar enterrado a megas del final. El pase completo (como el arbol)
    # es la unica forma de no mostrar el nombre de creacion, ya viejo.
    try:
        if Path(path).stat().st_size > TAIL_WIN:
            return session_label(Path(path))
    except OSError:
        pass
    # linea a linea, sin tope de bytes: pi graba a veces el prompt de sistema
    # entero (decenas de KB) antes del primer mensaje y una ventana de 64 KB
    # lo cortaba, dejando el nombre del fichero
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = [ln for _, ln in zip(range(HEAD_LINES), fh)]
        for line in lines:
            if not line.strip():
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            t = e.get("type")
            if t == "session" and e.get("name"):
                return e["name"]
            if t == "message":
                msg = e.get("message") or {}
                if msg.get("role") != "user":
                    continue
                c = msg.get("content")
                if isinstance(c, str):
                    return c[:60]
                for blk in c or []:
                    if blk.get("type") == "text":
                        return blk["text"][:60]
    except OSError:
        pass
    return Path(path).stem[:60]


_LABELS = {}   # (path -> (mtime, etiqueta)): la busqueda filtra por tecla


def search_sessions(cwds, q, cap=30):
    """Conversaciones de los proyectos conocidos, de mas a menos nueva.

    `q` vacio = todas. Con texto, filtro sobre el NOMBRE de sesion
    (`quick_label`), no sobre el contenido: la busqueda es del arbol,
    no un grep del disco.
    """
    files = []
    for cwd in cwds:
        d = session_dir(cwd)
        if d.is_dir():
            for f in d.glob("*.jsonl"):
                files.append((cwd, f))
    # por ultima actividad (ultimo mensaje), no por mtime: ver last_activity
    files = sorted(((last_activity(f), cwd, f) for cwd, f in files),
                   key=lambda t: t[0], reverse=True)
    needle = q.strip().lower()
    out = []
    for act, cwd, f in files:
        try:
            mt = f.stat().st_mtime
        except OSError:
            continue
        hit = _LABELS.get(str(f))
        label = hit[1] if hit and hit[0] == mt else quick_label(f)
        if hit is None or hit[0] != mt:
            _LABELS[str(f)] = (mt, label)
        if needle and needle not in label.lower():
            continue
        out.append({"path": str(f), "cwd": cwd, "label": label,
                    "mtime": act})
        if len(out) >= cap:
            break
    return out


def args_dict(a):
    """Los argumentos de una llamada a herramienta, siempre en dict.

    En las sesiones grabadas `arguments` sale a veces como string JSON
    (medido en bridge.log: un `edit` con `edits` en string) y ahi reventaba
    `load_history` con `'str' object has no attribute 'get'`, dejando el
    transcripto pintado a medias. Se aceptan las dos formas.
    """
    if isinstance(a, dict):
        return a
    if isinstance(a, str):
        try:
            d = json.loads(a)
        except (ValueError, TypeError):
            return {}
        return d if isinstance(d, dict) else {}
    return {}


def edit_edits(args):
    """La lista de ediciones de un `edit`, en dicts, pase lo que pase.

    Pi graba los cortes en objetos, pero hay sesiones con cada edicion como
    string JSON. Sin `edits` y con `oldText`/`newText` arriba se sintetiza
    una edicion: es la forma corta que traen algunas versiones.
    """
    a = args_dict(args)
    ed = a.get("edits")
    if isinstance(ed, str):
        try:
            ed = json.loads(ed)
        except (ValueError, TypeError):
            ed = None
    if isinstance(ed, dict):        # una sola edicion, sin la lista
        ed = [ed]
    if not isinstance(ed, list):
        ed = [a] if ("oldText" in a or "newText" in a) else []
    out = []
    for e in ed:
        if isinstance(e, str):
            try:
                e = json.loads(e)
            except (ValueError, TypeError):
                continue
        if isinstance(e, dict):
            out.append(e)
    return out


def edit_diff(args):
    """Las lineas que cambia una llamada a `edit`.

    Se calcula de los propios argumentos, que traen `oldText` y `newText`.
    El resultado de pi tambien lleva un diff, pero su forma no esta
    documentada y las extensiones la cambian; esto no depende de eso.
    """
    lines, added, removed = [], 0, 0
    for e in edit_edits(args):
        old = (e.get("oldText") or "").splitlines()
        new = (e.get("newText") or "").splitlines()
        for ln in difflib.unified_diff(old, new, lineterm="", n=2):
            if ln.startswith(("---", "+++")):
                continue
            if ln.startswith("+"):
                added += 1
            elif ln.startswith("-"):
                removed += 1
            if len(lines) < DIFF_CAP:
                lines.append(ln)
    if not (added or removed):
        return None
    return {"lines": lines, "added": added, "removed": removed}


# ---- git: que ha tocado el agente ----
GIT_TIMEOUT = 15
GIT_DIFF_CAP = 3000            # lineas por diff: mas no se lee en un movil
GIT_UNTRACKED_MAX = 1 << 20    # un fichero nuevo mas grande no se pinta entero
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"   # repo sin commits


def git_run(cwd, *args):
    """git sin ventana (el puente corre con pythonw). (codigo, stdout)."""
    try:
        r = subprocess.run(
            ["git", "-C", cwd, "-c", "core.quotepath=false", *args],
            capture_output=True, encoding="utf-8", errors="replace",
            timeout=GIT_TIMEOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, str(e)
    return r.returncode, r.stdout


def git_base(top):
    """Contra que se compara: HEAD, o el arbol vacio si aun no hay commits."""
    rc, _ = git_run(top, "rev-parse", "--verify", "-q", "HEAD")
    return "HEAD" if rc == 0 else EMPTY_TREE


def git_kind(xy):
    if xy == "??":
        return "new"
    if "U" in xy or xy in ("AA", "DD"):
        return "conflict"
    if "R" in xy:
        return "renamed"
    if "A" in xy:
        return "added"
    if "D" in xy:
        return "deleted"
    return "modified"


def git_changes(cwd):
    """Ficheros cambiados del repo que contiene la carpeta del proyecto, con
    sus lineas +/-. Las rutas son relativas a la raiz del repo, como en git.
    {"repo": False} si la carpeta no esta en un repo (o git no esta)."""
    if not cwd or not os.path.isdir(cwd):
        return {"repo": False}
    rc, top = git_run(cwd, "rev-parse", "--show-toplevel")
    if rc != 0 or not top.strip():
        return {"repo": False}
    top = top.strip()
    _, branch = git_run(top, "rev-parse", "--abbrev-ref", "HEAD")
    rc, raw = git_run(top, "status", "--porcelain=v1", "-z",
                      "--untracked-files=all")
    if rc != 0:
        return {"repo": True, "error": "git status failed", "files": []}
    files, parts, i = [], raw.split("\0"), 0
    while i < len(parts):
        e = parts[i]
        i += 1
        if len(e) < 4:
            continue
        xy, path = e[:2], e[3:]
        f = {"path": path, "xy": xy, "kind": git_kind(xy)}
        if "R" in xy or "C" in xy:          # -z: la ruta vieja va detras
            f["from"] = parts[i] if i < len(parts) else ""
            i += 1
        files.append(f)
    # lineas +/- de lo seguido (trabajo + indice contra la base)
    nums = {}
    _, ns = git_run(top, "diff", git_base(top), "--numstat", "-z", "-M")
    p, j = ns.split("\0"), 0
    while j < len(p):
        cols = p[j].split("\t")
        j += 1
        if len(cols) < 3:
            continue
        a, d, path = cols[0], cols[1], cols[2]
        if not path:                        # renombrado: viejo y nuevo detras
            path = p[j + 1] if j + 1 < len(p) else ""
            j += 2
        nums[path] = (None if a == "-" else int(a),
                      None if d == "-" else int(d))
    for f in files:
        if f["path"] in nums:
            f["added"], f["removed"] = nums[f["path"]]
        elif f["kind"] == "new":
            fp = os.path.join(top, f["path"])
            try:
                if os.path.getsize(fp) <= GIT_UNTRACKED_MAX:
                    with open(fp, "rb") as fh:
                        data = fh.read()
                    if b"\0" not in data[:8192]:
                        f["added"], f["removed"] = data.count(b"\n") + (
                            0 if not data or data.endswith(b"\n") else 1), 0
            except OSError:
                pass
    return {"repo": True, "root": top, "branch": branch.strip(),
            "files": files}


def git_file_diff(cwd, path):
    """Diff unificado de un fichero de la lista de cambios. Solo vale una ruta
    que git_changes devuelva: el cliente no elige ficheros arbitrarios."""
    ch = git_changes(cwd)
    if not ch.get("repo"):
        return {"error": "not a git repository"}
    f = next((x for x in ch.get("files", []) if x["path"] == path), None)
    if f is None:
        return {"error": "no changes in that file"}
    top = ch["root"]
    out = {"path": path, "kind": f["kind"]}
    if f["kind"] == "new":
        fp = os.path.realpath(os.path.join(top, path))
        try:
            inside = same_path(
                os.path.commonpath([fp, os.path.realpath(top)]), top)
        except ValueError:                  # otra unidad
            inside = False
        if not inside:
            return {"error": "outside the repository"}
        try:
            if os.path.getsize(fp) > GIT_UNTRACKED_MAX:
                return dict(out, big=True, lines=[])
            with open(fp, "rb") as fh:
                data = fh.read()
        except OSError as e:
            return {"error": str(e)}
        if b"\0" in data[:8192]:
            return dict(out, binary=True, lines=[])
        body = data.decode("utf-8", "replace").splitlines()
        lines = ["@@ -0,0 +1,%d @@" % len(body)] + ["+" + x for x in body]
    else:
        args = ["diff", git_base(top), "-M", "--no-color", "--", path]
        if f.get("from"):
            args.append(f["from"])
        rc, raw = git_run(top, *args)
        if rc != 0:
            return {"error": "git diff failed"}
        lines, started = [], False
        for ln in raw.splitlines():
            if ln.startswith("Binary files"):
                return dict(out, binary=True, lines=[])
            if ln.startswith("@@"):
                started = True
            if started:
                lines.append(ln)
    out["truncated"] = len(lines) > GIT_DIFF_CAP
    out["lines"] = lines[:GIT_DIFF_CAP]
    return out


def git_err(cwd, *args):
    """Como git_run, pero con el mensaje de error de git (stderr): al quitar
    un worktree con cambios, lo que hay que ensenar es lo que dice git."""
    try:
        r = subprocess.run(
            ["git", "-C", cwd, "-c", "core.quotepath=false", *args],
            capture_output=True, encoding="utf-8", errors="replace",
            timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, str(e)
    return r.returncode, (r.stderr or r.stdout).strip()


def wt_list(cwd):
    """Los worktrees del repo que contiene la carpeta. El primero es el
    principal (el que no se puede quitar)."""
    if not cwd or not os.path.isdir(cwd):
        return {"repo": False}
    rc, raw = git_run(cwd, "worktree", "list", "--porcelain")
    if rc != 0:
        return {"repo": False}
    out, cur = [], None
    for ln in raw.splitlines() + [""]:
        if ln.startswith("worktree "):
            cur = {"path": os.path.normpath(ln[9:]), "branch": None,
                   "detached": False, "locked": False, "prunable": False}
        elif cur is None:
            continue
        elif ln.startswith("branch "):
            cur["branch"] = ln[7:].replace("refs/heads/", "", 1)
        elif ln == "detached":
            cur["detached"] = True
        elif ln.startswith("locked"):
            cur["locked"] = True
        elif ln.startswith("prunable"):
            cur["prunable"] = True
        elif ln == "" and cur:
            cur["main"] = not out
            cur["current"] = same_path(cur["path"], cwd)
            out.append(cur)
            cur = None
    return {"repo": True, "worktrees": out}


def wt_add(cwd, branch):
    """Worktree nuevo en <repo>-worktrees/<rama>, fuera del repo. Rama que
    existe: se saca; si no, se crea desde HEAD. (ruta, error)."""
    branch = (branch or "").strip()
    lst = wt_list(cwd)
    if not lst.get("repo") or not lst["worktrees"]:
        return None, "not a git repository"
    rc, _ = git_run(cwd, "check-ref-format", "--branch", branch)
    if not branch or rc != 0:
        return None, "invalid branch name"
    main = lst["worktrees"][0]["path"]
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", branch).strip("-.") or "wt"
    dest = os.path.join(os.path.dirname(main),
                        os.path.basename(main) + "-worktrees", safe)
    if os.path.exists(dest):
        return None, "folder already exists: " + dest
    known, _ = git_run(cwd, "rev-parse", "--verify", "-q",
                       "refs/heads/" + branch)
    args = (["worktree", "add", dest, branch] if known == 0
            else ["worktree", "add", "-b", branch, dest])
    rc, msg = git_err(cwd, *args)
    return (dest, None) if rc == 0 else (None, msg or "git worktree add failed")


def wt_remove(cwd, path):
    """Quita un worktree de la lista, nunca el principal, y SIN --force: con
    cambios sin guardar git se niega, y su mensaje es la respuesta."""
    lst = wt_list(cwd)
    w = next((x for x in lst.get("worktrees", [])
              if same_path(x["path"], path)), None)
    if w is None:
        return "not a worktree of this repository"
    if w["main"]:
        return "the main worktree cannot be removed"
    rc, msg = git_err(cwd, "worktree", "remove", w["path"])
    return None if rc == 0 else (msg or "git worktree remove failed")


# ---- ficheros del proyecto: solo lectura, nunca fuera de la carpeta ----
FS_HIDE = {".git", "node_modules", "__pycache__", ".venv", "venv",
           ".gradle", ".idea", ".mypy_cache", ".pytest_cache"}
FS_LIST_CAP = 1000
FS_TEXT_MAX = 512 * 1024       # texto mas grande no se pinta en un movil
FS_LINES_CAP = 5000
FS_IMG_MAX = 15 * 1024 * 1024
# sin SVG: abierta directamente en el origen del puente ejecutaria scripts
FS_IMAGES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
             ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
             ".ico": "image/x-icon"}
FS_PDF_MAX = 40 * 1024 * 1024   # lo pinta PDF.js en el movil, pagina a pagina


def fs_resolve(cwd, rel):
    """(ruta real, ruta relativa con /) si cae dentro del proyecto; None si
    no. realpath antes de comparar: ni ../ ni un enlace que salga cuelan."""
    if not cwd or not os.path.isdir(cwd):
        return None
    root = os.path.realpath(cwd)
    fp = os.path.realpath(os.path.join(root, (rel or "").lstrip("/\\")))
    try:
        if os.path.normcase(os.path.commonpath([fp, root])) \
                != os.path.normcase(root):
            return None
    except ValueError:                       # otra unidad
        return None
    r = os.path.relpath(fp, root).replace("\\", "/")
    return fp, ("" if r == "." else r)


def fs_list(cwd, rel):
    got = fs_resolve(cwd, rel)
    if not got or not os.path.isdir(got[0]):
        return {"error": "not a folder in the project", "path": rel}
    fp, rel = got
    entries = []
    try:
        with os.scandir(fp) as it:
            for e in it:
                if e.name in FS_HIDE:
                    continue
                try:
                    isdir = e.is_dir()
                    size = 0 if isdir else e.stat().st_size
                except OSError:
                    continue
                entries.append({"name": e.name, "dir": isdir, "size": size})
    except OSError as e:
        return {"error": str(e), "path": rel}
    entries.sort(key=lambda x: (not x["dir"], x["name"].casefold()))
    return {"path": rel, "root": os.path.basename(os.path.realpath(cwd)),
            "entries": entries[:FS_LIST_CAP],
            "more": max(0, len(entries) - FS_LIST_CAP)}


def fs_read(cwd, rel):
    got = fs_resolve(cwd, rel)
    if not got or not os.path.isfile(got[0]):
        return {"error": "not a file in the project", "path": rel}
    fp, rel = got
    try:
        size = os.path.getsize(fp)
    except OSError as e:
        return {"error": str(e), "path": rel}
    out = {"path": rel, "size": size}
    ext = os.path.splitext(fp)[1].lower()
    if ext in FS_IMAGES:
        return dict(out, image=size <= FS_IMG_MAX, big=size > FS_IMG_MAX)
    if ext == ".pdf":
        return dict(out, pdf=size <= FS_PDF_MAX, big=size > FS_PDF_MAX)
    if size > FS_TEXT_MAX:
        return dict(out, big=True)
    try:
        with open(fp, "rb") as fh:
            data = fh.read()
    except OSError as e:
        return {"error": str(e), "path": rel}
    if b"\0" in data[:8192]:
        return dict(out, binary=True)
    lines = data.decode("utf-8", "replace").splitlines()
    return dict(out, lines=lines[:FS_LINES_CAP],
                truncated=len(lines) > FS_LINES_CAP)


def fs_image(cwd, rel):
    """(bytes, tipo) de una imagen o un PDF del proyecto, o None."""
    got = fs_resolve(cwd, rel)
    if not got or not os.path.isfile(got[0]):
        return None
    ext = os.path.splitext(got[0])[1].lower()
    ctype = FS_IMAGES.get(ext) or ("application/pdf" if ext == ".pdf"
                                   else None)
    cap = FS_PDF_MAX if ext == ".pdf" else FS_IMG_MAX
    try:
        if not ctype or os.path.getsize(got[0]) > cap:
            return None
        with open(got[0], "rb") as fh:
            return fh.read(), ctype
    except OSError:
        return None


# ---- arbol de la sesion (get_tree), aplanado para el movil ----
TREE_ROWS_CAP = 3000


def entry_text(m):
    c = m.get("content")
    if isinstance(c, str):
        return c
    return "\n".join(b.get("text") or "" for b in c or []
                     if isinstance(b, dict) and b.get("type") == "text")


def tree_rows(data):
    """El arbol de get_tree como filas: solo los mensajes con texto (usuario
    y asistente), cada uno con su carril. En cada bifurcacion las ramas
    abandonadas salen primero, un carril a la derecha, y la activa sigue en
    el carril de su padre: se leen justo donde nacieron. Iterativo: una
    sesion larga es una cadena de miles de entradas y la recursion revienta.
    Solo los mensajes del usuario en la rama activa admiten fork (RPC)."""
    roots = data.get("tree") or []
    parent, stack = {}, list(roots)
    while stack:
        n = stack.pop()
        e = n.get("entry") or {}
        parent[e.get("id")] = e.get("parentId")
        stack.extend(n.get("children") or [])
    active, cur = set(), data.get("leafId")
    while cur and cur not in active:
        active.add(cur)
        cur = parent.get(cur)

    rows = []
    # (nodo, carril, abre rama): se apila al reves para salir en orden
    stack = [(n, 0, False) for n in reversed(roots)]
    while stack and len(rows) < TREE_ROWS_CAP:
        n, lane, opens = stack.pop()
        e = n.get("entry") or {}
        m = e.get("message") or {}
        role = m.get("role")
        shown = False
        if e.get("type") == "message" and role in ("user", "assistant"):
            txt = SUGGEST_HINT_RE.sub("", entry_text(m)).strip()
            if txt and not (role == "user" and is_stop_summary(txt)):
                on = e.get("id") in active
                rows.append({
                    "id": e.get("id"), "role": role, "lane": lane,
                    "active": on, "branch": opens,
                    "fork": role == "user" and on,
                    "text": txt[:4000] if role == "user" else txt[:600]})
                shown = True
        kids = n.get("children") or []
        main = [k for k in kids if (k.get("entry") or {}).get("id") in active]
        side = [k for k in kids if k not in main]
        if not main and side:               # bifurcacion sin rama activa
            main, side = side[:1], side[1:]
        # el que abre rama la pasa a su primer descendiente visible
        carry = opens and not shown
        order = [(k, lane + 1, True) for k in side] \
            + [(k, lane, carry) for k in main]
        stack.extend(reversed(order))
    return {"rows": rows, "more": len(rows) >= TREE_ROWS_CAP}


def pct(tokens, window):
    """El porcentaje que pi no siempre manda, pero que se deduce."""
    try:
        if tokens is None or not window:
            return None
        return round(100.0 * tokens / window, 2)
    except (TypeError, ZeroDivisionError):
        return None


def same_path(a, b):
    """Dos rutas que apuntan al mismo sitio, con las manias de Windows."""
    if not a or not b:
        return False
    try:
        return os.path.normcase(os.path.realpath(a)) == \
               os.path.normcase(os.path.realpath(b))
    except OSError:
        return False


def grab_usage(ev):
    """El usage puede venir suelto o dentro del mensaje."""
    u = ev.get("usage")
    if not u:
        u = (ev.get("message") or {}).get("usage")
    return u if isinstance(u, dict) and u else None


def tool_gist(args):
    """Lo que de verdad va a ejecutarse, sacado de los argumentos."""
    a = args_dict(args)          # en sesiones viejas esto llega en string
    for key in ("command", "code", "path", "filePath", "file_path",
                "pattern", "url", "query"):
        v = a.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
    if a:
        return json.dumps(a, ensure_ascii=False)
    return ""


def sub_summary(args, details=None):
    """Resumen de la herramienta `subagent` para su barra: plan de agentes,
    el que corre, sus vueltas y su contexto. Los mensajes del hijo no
    viajan (pueden ser megas) ni sus comandos (la barra solo da el nombre)."""
    a = args_dict(args)
    if isinstance(a.get("chain"), list) and a["chain"]:
        mode, plan = "chain", a["chain"]
    elif isinstance(a.get("tasks"), list) and a["tasks"]:
        mode, plan = "parallel", a["tasks"]
    else:
        mode, plan = "single", [a]
    names = [str(p.get("agent") or "?") for p in plan if isinstance(p, dict)]
    res = [r for r in ((details or {}).get("results") or [])
           if isinstance(r, dict)]
    if mode == "parallel":
        live = [r for r in res if r.get("exitCode") == -1]
        done = len(res) - len(live) if res else 0
        cur = max(live or res or [{}],
                  key=lambda r: (r.get("usage") or {}).get("contextTokens") or 0)
    elif mode == "chain":
        cur = res[-1] if res else {}
        done = max(0, len(res) - 1)
    else:
        cur = res[0] if res else {}
        done = 0
    u = cur.get("usage") or {}
    return {"mode": mode, "agents": names, "total": len(names), "done": done,
            "name": cur.get("agent") or (names[min(done, len(names) - 1)]
                                         if names else "?"),
            "turns": u.get("turns") or 0, "ctx": u.get("contextTokens") or 0,
            "model": cur.get("model")}


def text_of(content):
    """A message body is either a string or a list of typed blocks."""
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") for b in content or []
                      if b.get("type") == "text")


IMG_MIME = re.compile(r"^image/(png|jpe?g|webp|gif)$", re.I)
IMG_CAP = 1_500_000              # base64 chars: hasta aqui viaja en linea
# Lo que pasa del tope (una captura PNG de 1280x960 son 6.5 MB en base64)
# no viaja en el item: se queda aqui y el cliente la pide por /api/img/<key>.
# Asi el snapshot sigue ligero y la imagen no se pierde. LRU por bytes.
IMG_BIG_MAX = 40 * 1024 * 1024        # por imagen (decodificada)
IMG_STORE_MAX = 256 * 1024 * 1024     # total en memoria
IMG_STORE = OrderedDict()             # key -> (mime, bytes)
IMG_STORE_LOCK = threading.Lock()


def img_stash(data, mime):
    """Guarda una imagen grande y devuelve su clave (sha1 del contenido)."""
    try:
        raw = base64.b64decode(data, validate=False)
    except (ValueError, TypeError):
        return None
    if not raw or len(raw) > IMG_BIG_MAX:
        return None
    key = hashlib.sha1(raw).hexdigest()[:20]
    with IMG_STORE_LOCK:
        IMG_STORE[key] = (mime, raw)
        IMG_STORE.move_to_end(key)
        total = sum(len(v[1]) for v in IMG_STORE.values())
        while total > IMG_STORE_MAX and len(IMG_STORE) > 1:
            _, (_, old) = IMG_STORE.popitem(last=False)
            total -= len(old)
    return key


def img_get(key):
    with IMG_STORE_LOCK:
        return IMG_STORE.get(key)


# Miniatura del chat: JPEG con el lado corto a THUMB_PX (el hueco es un
# cuadrado de 120 px CSS; 360 cubre pantallas 3x). Pillow es OPCIONAL: sin
# el se sirve la imagen entera, como antes. Se hace al pedirla, una vez.
THUMB_PX = 360
IMG_THUMBS = OrderedDict()            # key -> bytes jpeg (pocas decenas de KB)


def img_thumb(key):
    with IMG_STORE_LOCK:
        if key in IMG_THUMBS:
            return IMG_THUMBS[key]
    hit = img_get(key)
    if not hit:
        return None
    data = thumb_jpeg(hit[1])
    if data is None:
        return None
    with IMG_STORE_LOCK:
        IMG_THUMBS[key] = data
        while len(IMG_THUMBS) > 400:
            IMG_THUMBS.popitem(last=False)
    return data


def thumb_jpeg(raw):
    """JPEG de THUMB_PX el lado corto; None sin Pillow o si no es imagen."""
    try:
        import io
        from PIL import Image
        im = Image.open(io.BytesIO(raw))
        im.seek(0)                    # un GIF animado: el primer cuadro
        w, h = im.size
        k = THUMB_PX / float(min(w, h) or 1)
        if k < 1:
            im = im.resize((max(1, round(w * k)), max(1, round(h * k))),
                           Image.LANCZOS)
        if im.mode != "RGB":          # sin alfa: fondo negro, como la caja
            bg = Image.new("RGB", im.size, (0, 0, 0))
            im = im.convert("RGBA")
            bg.paste(im, mask=im.getchannel("A"))
            im = bg
        out = io.BytesIO()
        im.save(out, "JPEG", quality=82, optimize=True)
        return out.getvalue()
    except Exception:                 # noqa: BLE001 - sin Pillow o raro
        return None
    return data


# Ficheros que el agente pasa al chat (extensions/send_file.ts): la extension
# solo comprueba rutas; el puente los sirve desde donde estan, por clave, con
# Range (el audio salta, el PDF carga por partes). Solo token. En linea solo
# lo que el navegador no ejecuta; lo demas, descarga. Como ask_user: solo
# con el interruptor (pi viene limpio; nada se inyecta sin pedirlo).
SEND_EXT = HERE / "extensions" / "send_file.ts"


def read_send_file():
    return read_state().get("sendFile") is True


def save_send_file(on):
    d = read_state()
    d["sendFile"] = bool(on)
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=1)
    except OSError as exc:
        print("state:", exc, file=sys.stderr)

# Visuales (extensions/visuals.ts): una linea en el prompt, sin herramienta;
# el cliente pinta cada bloque ```svg. Solo con el interruptor, tambien en chats
VIS_EXT = HERE / "extensions" / "visuals.ts"


def read_sched_on():
    return read_state().get("schedules") is True


def save_sched_on(on):
    d = read_state()
    d["schedules"] = bool(on)
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=1)
    except OSError as exc:
        print("state:", exc, file=sys.stderr)


def read_visuals():
    return read_state().get("visuals") is True


def save_visuals(on):
    d = read_state()
    d["visuals"] = bool(on)
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=1)
    except OSError as exc:
        print("state:", exc, file=sys.stderr)


FILE_REG = {}                           # clave -> ruta real
FILE_REG_LOCK = threading.Lock()
FILE_THUMBS = OrderedDict()             # (clave, mtime) -> jpeg
FILE_MIME = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac",
             ".ogg": "audio/ogg", ".oga": "audio/ogg", ".opus": "audio/ogg",
             ".wav": "audio/wav", ".flac": "audio/flac", ".weba": "audio/webm",
             ".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm",
             ".mov": "video/quicktime", ".pdf": "application/pdf",
             ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
             ".webp": "image/webp", ".gif": "image/gif"}


def file_mime(fp):
    return FILE_MIME.get(os.path.splitext(fp)[1].lower(),
                         "application/octet-stream")


def file_kind(mime):
    if mime.startswith("audio/"):
        return "audio"
    if mime.startswith("video/"):
        return "video"
    if mime == "application/pdf":
        return "pdf"
    if IMG_MIME.match(mime):
        return "image"
    return "other"


def file_card(d):
    """Una entrada de details.files -> lo que pinta el chat. Registra la
    ruta (la clave es su hash: estable entre recargas y reinicios)."""
    if not isinstance(d, dict) or not isinstance(d.get("path"), str):
        return None
    fp = os.path.realpath(d["path"])
    name = str(d.get("name") or os.path.basename(fp))[:200]
    mime = file_mime(fp)
    key = hashlib.sha1(os.path.normcase(fp).encode("utf-8")).hexdigest()[:20]
    card = {"key": key, "name": name, "mime": mime, "kind": file_kind(mime)}
    if os.path.isfile(fp):
        card["size"] = os.path.getsize(fp)
        with FILE_REG_LOCK:
            FILE_REG[key] = fp
    else:
        card["size"] = d.get("size") if isinstance(d.get("size"), int) else 0
        card["missing"] = True             # borrado o movido desde entonces
    return card


def files_of(name, result):
    """Las tarjetas de una llamada a send_file (en vivo o del historial)."""
    if name != "send_file" or not isinstance(result, dict):
        return []
    det = result.get("details")
    fl = det.get("files") if isinstance(det, dict) else None
    if not isinstance(fl, list):
        return []
    return [c for c in map(file_card, fl[:10]) if c]


# Archivos que el usuario sube desde el movil (menu + > Archivos). Fuera del
# proyecto (decision de JP): el repo queda limpio y el agente recibe la ruta
# absoluta al final del prompt, en un bloque que el historial reconoce.
UPLOAD_ROOT = Path(os.environ.get("PI_UPLOAD_DIR")
                   or (AGENT_DIR / "pi-remote-uploads"))
UPLOAD_MAX = int(os.environ.get("PI_UPLOAD_MAX") or 100 * 1024 * 1024)
UPLOAD_HEAD = "[Attached files]"
UPLOAD_RE = re.compile(r"(?:\A|\n\n)\[Attached files\]\n((?:[^\n]+\n?)+)\Z")
WIN_RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)(\..*)?$", re.I)


def upload_dir(cwd):
    """Una carpeta por proyecto: nombre legible + hash de la ruta entera."""
    base = re.sub(r"[^\w.-]+", "-", Path(cwd).name).strip("-.") or "project"
    h = hashlib.sha1(os.path.normcase(os.path.abspath(cwd))
                     .encode("utf-8")).hexdigest()[:8]
    return UPLOAD_ROOT / ("%s-%s" % (base[:40], h))


def safe_name(name):
    """Nombre del movil -> nombre valido en Windows, sin rutas."""
    n = re.split(r"[\\/]", str(name or ""))[-1]
    n = re.sub(r'[<>:"|?*\x00-\x1f]', "_", n).strip().rstrip(". ")
    if not n or n in (".", ".."):
        n = "file"
    if WIN_RESERVED.match(n):
        n = "_" + n
    stem, ext = os.path.splitext(n)
    if len(n) > 120:
        n = stem[:120 - len(ext[:12])] + ext[:12]
    return n


def unique_path(d, name):
    stem, ext = os.path.splitext(name)
    p, i = d / name, 2
    while p.exists():
        p, i = d / ("%s (%d)%s" % (stem, i, ext)), i + 1
    return p


def is_upload(fp):
    """La ruta cae dentro de la carpeta de subidas (resuelta)."""
    try:
        root = os.path.normcase(os.path.realpath(UPLOAD_ROOT))
        return os.path.normcase(os.path.realpath(fp)).startswith(root + os.sep)
    except (OSError, ValueError):
        return False


def upload_cards(keys):
    """Claves que manda el cliente -> tarjetas, solo de ficheros subidos."""
    out = []
    for k in (keys if isinstance(keys, list) else [])[:20]:
        fp = file_get(k) if isinstance(k, str) and re.fullmatch(
            r"[0-9a-f]{20}", k) else None
        if fp and is_upload(fp):
            c = file_card({"path": fp})
            if c:
                c["path"] = fp
                out.append(c)
    return out


def with_uploads(text, cards):
    """El prompt que ve pi: el texto y, al final, las rutas."""
    if not cards:
        return text
    block = UPLOAD_HEAD + "\n" + "\n".join(c["path"] for c in cards)
    return (text + "\n\n" + block) if text else block


def drop_image_cards(cards, n):
    """Las ultimas n fichas de imagen son las fotos del mensaje (van ya
    como imagen): fuera, para no pintarlas dos veces."""
    out = list(cards)
    for i in range(len(out) - 1, -1, -1):
        if n <= 0:
            break
        if out[i].get("kind") == "image":
            out.pop(i)
            n -= 1
    return out


def split_uploads(text):
    """Al reves, para el historial: (texto, tarjetas)."""
    m = UPLOAD_RE.search(text or "")
    if not m:
        return text, []
    cards = [c for c in (file_card({"path": p.strip()})
                         for p in m.group(1).splitlines() if p.strip()) if c]
    return text[:m.start()], cards


# Metadatos de audio para el reproductor, con stdlib (sin mutagen): WAV por
# `wave`, MP3 por ID3v2 + cabecera del primer frame, FLAC por STREAMINFO y
# comentarios Vorbis. Lo demas: solo el formato; el cliente pone el bitrate
# medio (tamano / duracion).
MP3_BR = {1: [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],
          2: [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160]}
MP3_SR = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000),
          0: (11025, 12000, 8000)}
ID3_KEYS = {"TIT2": "title", "TPE1": "artist", "TALB": "album",
            "TT2": "title", "TP1": "artist", "TAL": "album"}


def id3_text(b):
    if not b:
        return ""
    enc, t = b[0], b[1:]
    codec = {0: "latin-1", 1: "utf-16", 2: "utf-16-be"}.get(enc, "utf-8")
    try:
        txt = t.decode(codec)
    except (UnicodeDecodeError, ValueError):
        return ""
    # varios valores van separados por NUL: el primero
    return next((x.strip() for x in txt.split("\x00") if x.strip()), "")[:200]


def mp3_meta(head):
    out = {}
    pos = 0
    if head[:3] == b"ID3" and len(head) >= 10:
        ver = head[3]
        size = ((head[6] & 127) << 21 | (head[7] & 127) << 14
                | (head[8] & 127) << 7 | (head[9] & 127))
        end = min(len(head), 10 + size)
        i = 10
        idl = 3 if ver == 2 else 4
        while i + idl * 2 + (0 if ver == 2 else 2) <= end:
            fid = head[i:i + idl].decode("latin-1", "replace")
            if not fid.strip("\x00") or not fid.isalnum():
                break
            if ver == 2:
                n = int.from_bytes(head[i + 3:i + 6], "big")
                body = i + 6
            else:
                raw = head[i + 4:i + 8]
                n = (((raw[0] & 127) << 21 | (raw[1] & 127) << 14
                      | (raw[2] & 127) << 7 | (raw[3] & 127)) if ver >= 4
                     else int.from_bytes(raw, "big"))
                body = i + 10
            if n <= 0 or body + n > len(head):
                break
            k = ID3_KEYS.get(fid)
            if k and k not in out:
                v = id3_text(head[body:body + n])
                if v:
                    out[k] = v
            i = body + n
        pos = 10 + size + (10 if head[5] & 0x10 else 0)
    # primer frame MPEG: bitrate (si no es VBR), frecuencia y canales
    j = pos
    lim = min(len(head) - 4, pos + 65536)
    while j < lim:
        if head[j] == 0xFF and head[j + 1] & 0xE0 == 0xE0:
            b1, b2, b3 = head[j + 1], head[j + 2], head[j + 3]
            ver, layer = (b1 >> 3) & 3, (b1 >> 1) & 3
            bri, sri = b2 >> 4, (b2 >> 2) & 3
            if ver != 1 and layer == 1 and 0 < bri < 15 and sri != 3:
                mono = (b3 >> 6) == 3
                out["sampleRate"] = MP3_SR[ver][sri]
                out["channels"] = 1 if mono else 2
                side = (17 if mono else 32) if ver == 3 else (9 if mono else 17)
                tag = head[j + 4 + side:j + 8 + side]
                if tag != b"Xing" and head[j + 36:j + 40] != b"VBRI":
                    out["bitrate"] = MP3_BR[1 if ver == 3 else 2][bri]
                break
        j += 1
    return out


def flac_meta(head):
    out = {}
    if head[:4] != b"fLaC":
        return out
    i = 4
    while i + 4 <= len(head):
        last, kind = head[i] & 0x80, head[i] & 0x7F
        n = int.from_bytes(head[i + 1:i + 4], "big")
        d = head[i + 4:i + 4 + n]
        if kind == 0 and len(d) >= 18:
            out["sampleRate"] = (d[10] << 12) | (d[11] << 4) | (d[12] >> 4)
            out["channels"] = ((d[12] >> 1) & 7) + 1
        elif kind == 4 and len(d) >= 8:
            try:
                vl = int.from_bytes(d[:4], "little")
                k = 4 + vl
                cnt = int.from_bytes(d[k:k + 4], "little")
                k += 4
                for _ in range(min(cnt, 200)):
                    ln = int.from_bytes(d[k:k + 4], "little")
                    kv = d[k + 4:k + 4 + ln].decode("utf-8", "replace")
                    k += 4 + ln
                    key, _, val = kv.partition("=")
                    key = {"TITLE": "title", "ARTIST": "artist",
                           "ALBUM": "album"}.get(key.upper())
                    if key and val.strip() and key not in out:
                        out[key] = val.strip()[:200]
            except (IndexError, ValueError):
                pass
        if last:
            break
        i += 4 + n
    return out


def audio_meta(fp):
    ext = os.path.splitext(fp)[1].lower()
    out = {"format": ext.lstrip(".").upper() or None}
    try:
        if ext == ".wav":
            import wave
            with wave.open(fp, "rb") as w:
                sr, ch, sw = w.getframerate(), w.getnchannels(), w.getsampwidth()
            out.update(sampleRate=sr, channels=ch,
                       bitrate=round(sr * ch * sw * 8 / 1000))
        elif ext in (".mp3", ".flac"):
            with open(fp, "rb") as fh:
                head = fh.read(1024 * 1024)     # etiquetas + primer frame
            out.update(mp3_meta(head) if ext == ".mp3" else flac_meta(head))
    except (OSError, EOFError, ValueError, KeyError, IndexError) as exc:
        print("audio meta:", exc, file=sys.stderr)
    return out


def file_get(key):
    with FILE_REG_LOCK:
        fp = FILE_REG.get(key)
    return fp if fp and os.path.isfile(fp) else None


def file_thumb(key):
    """Miniatura JPEG de una imagen enviada (Pillow); None si no se puede."""
    fp = file_get(key)
    if not fp:
        return None
    try:
        ck = (key, os.path.getmtime(fp))
        with FILE_REG_LOCK:
            if ck in FILE_THUMBS:
                return FILE_THUMBS[ck]
        if os.path.getsize(fp) > IMG_BIG_MAX:
            return None
        with open(fp, "rb") as fh:
            data = thumb_jpeg(fh.read())
    except OSError:
        return None
    if data:
        with FILE_REG_LOCK:
            FILE_THUMBS[ck] = data
            while len(FILE_THUMBS) > 200:
                FILE_THUMBS.popitem(last=False)
    return data


def images_of(content):
    """Bloques de imagen (base64) de un content de mensaje o tool result.

    Una herramienta como `read` sobre una imagen devuelve el fichero como
    ImageContent junto al texto "Read image file". pi ya la redimensiona;
    aun asi se descarta lo que pase del tope, para no engordar el snapshot.
    """
    out = []
    for b in content or []:
        if not isinstance(b, dict):
            continue
        data = b.get("data")
        # el mime a veces llega con ";base64" (pegado en Android): se
        # normaliza antes de comparar, o la foto se pierde del historial
        mime = (b.get("mimeType") or "").split(";")[0]
        if b.get("type") != "image" or not data or not IMG_MIME.match(mime):
            continue
        if len(data) <= IMG_CAP:
            out.append({"type": "image", "data": data, "mimeType": mime})
        else:                            # grande: por URL, no en el item
            key = img_stash(data, mime)
            if key:
                out.append({"type": "image", "url": "/api/img/" + key,
                            "mimeType": mime})
    return out


# ---------------------------------------------------------------- browsing

def browse_root():
    """Where the folder picker starts: the Users folder on Windows."""
    return Path.home().parent if os.name == "nt" else Path.home()


BLOCKED_PARTS = {"windows", "program files", "program files (x86)",
                 "programdata"}


def is_blocked(d):
    """Zonas sensibles fuera del picker: el sistema, los datos de apps y la
    raiz de la unidad. El agente no necesita mirar alli."""
    try:
        p = Path(d).resolve()
    except OSError:
        return True
    # whitelist primero: dentro de una ruta permitida pasa, aunque caiga
    # en zona bloqueada (el temp del sistema va fijo: los tests viven alli)
    if is_allowed(p):
        return False
    # raiz de unidad (C:\): sin nada debajo que valga la pena
    if getattr(p, "drive", "") and len(p.parts) == 1:
        return True
    parts = [x.lower() for x in p.parts]
    if any(x in BLOCKED_PARTS for x in parts):
        return True
    # C:\Users\<usuario>\AppData (y sus subcarpetas): appdata solo vive
    # bajo un perfil de usuario, la combinacion no da falsos positivos
    if "users" in parts and "appdata" in parts:
        return True
    return False


def allowed_file():
    return AGENT_DIR / "allowed_dirs.json"


def system_allowed():
    """Entradas fijas, no borrables desde la UI. El temp del sistema es zona
    de trabajo legitima: no hay credenciales ni sistema alli."""
    return [str(Path(tempfile.gettempdir()).resolve())]


def _user_allowed():
    try:
        with open(allowed_file(), encoding="utf-8") as fh:
            d = json.load(fh)
        return [str(x) for x in d] if isinstance(d, list) else []
    except (OSError, ValueError):
        return []


def read_allowed():
    """Lista para la UI: fijas primero, luego las del usuario."""
    out = [{"path": p, "fixed": True} for p in system_allowed()]
    seen = {p.lower() for p in system_allowed()}
    for p in _user_allowed():
        k = p.lower()
        if k not in seen:
            seen.add(k)
            out.append({"path": p, "fixed": False})
    return out


def is_allowed(p):
    """El path es igual a una ruta permitida o vive debajo de ella. Prefijo
    estricto con separador: no abre el resto de la zona bloqueada."""
    try:
        q = Path(str(p)).resolve()
    except (OSError, TypeError):
        return False
    for entry in system_allowed() + _user_allowed():
        e = str(Path(entry).resolve()).rstrip("/\\")
        s = str(q).rstrip("/\\")
        if s.lower() == e.lower() or s.lower().startswith(e.lower() + os.sep):
            return True
    return False


def add_allowed(d):
    """Añade una ruta a la whitelist. Round-trip: el resto se conserva."""
    try:
        p = Path(d).resolve()
    except (OSError, TypeError):
        return "bad path"
    if not p.is_dir():
        return "not a directory"
    key = str(p)
    if any(x.lower() == key.lower() for x in _user_allowed()):
        return None
    lst = _user_allowed() + [key]
    try:
        with open(allowed_file(), "w", encoding="utf-8") as fh:
            json.dump(lst, fh, indent=2)
    except OSError as exc:
        return "cannot write allowed_dirs.json: %s" % exc
    return None


def remove_allowed(d):
    """Quita una ruta de la whitelist. Las fijas no se tocan."""
    key = str(Path(d).resolve()) if d else ""
    lst = [x for x in _user_allowed() if x.lower() != key.lower()]
    try:
        with open(allowed_file(), "w", encoding="utf-8") as fh:
            json.dump(lst, fh, indent=2)
    except OSError as exc:
        return "cannot write allowed_dirs.json: %s" % exc
    return None


def looks_like_project(d):
    """A hint on the card, so you recognise the folder you want."""
    for mark in (".git", "build.gradle", "build.gradle.kts", "settings.gradle",
                 "settings.gradle.kts", "package.json", "pyproject.toml",
                 "CMakeLists.txt", "platformio.ini", "Cargo.toml"):
        if (d / mark).exists():
            return mark
    return ""


def list_dirs(path):
    """Subfolders of path, skipping what we may not read."""
    out = []
    try:
        entries = sorted(path.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return out
    for d in entries:
        try:
            if not d.is_dir() or d.name.startswith((".", "$")):
                continue
            d.iterdir()                      # unreadable folders stay hidden
        except OSError:
            continue
        blocked = is_blocked(d)
        out.append({"name": d.name, "path": str(d),
                    "mark": None if blocked else looks_like_project(d),
                    "blocked": blocked})
    return out


def read_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def read_last():
    return read_state().get("cwd") or ""


def read_recent():
    """Folders that are still there, newest first."""
    out = []
    for c in read_state().get("recent") or []:
        if isinstance(c, str) and Path(c).is_dir():
            out.append({"path": c, "name": Path(c).name})
    return out


def write_state(cwd, paths):
    # fundir, no reemplazar: la ultima sesion sobrevive al cambio de recientes
    d = read_state()
    d["cwd"] = cwd
    d["recent"] = paths
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=1)
    except OSError as exc:
        print("state:", exc, file=sys.stderr)
    return [{"path": p, "name": Path(p).name} for p in paths]


def persist(cwd, session):
    """Carpeta y sesion activas: al arrancar, volver a exactamente aqui."""
    d = read_state()
    if d.get("cwd") == cwd and d.get("session") == (session or ""):
        return
    d["cwd"] = cwd
    d["session"] = session or ""
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=1)
    except OSError as exc:
        print("state:", exc, file=sys.stderr)


def read_default_model():
    """El modelo por defecto que eligio el usuario, si lo hay.

    pi resuelve su propio default al arrancar cada sesion; esto guarda el del
    usuario para imponerlo en cada pi nuevo (sobrevive a reinicios y cambios
    de proyecto). Guardado como {provider, id}."""
    m = read_state().get("model")
    if isinstance(m, dict) and m.get("provider") and m.get("id"):
        return {"provider": m["provider"], "id": m["id"]}
    return None


def save_default_model(provider, mid):
    d = read_state()
    d["model"] = {"provider": provider, "id": mid}
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=1)
    except OSError as exc:
        print("state:", exc, file=sys.stderr)


# Herramienta ask_user: extension propia que pi carga con -e solo si el
# interruptor esta activo. En RPC manda el cuestionario entero como UN dialogo
# `editor` con este titulo; el puente lo pinta como tarjeta de preguntas
ASK_EXT = HERE / "extensions" / "ask_user.ts"
ASK_MARK = "pi-remote:ask_user"


# mensajes enviados tal cual del dictado: la burbuja lleva el micro. pi no
# guarda metadatos del prompt, asi que se anota aparte el hash del texto por
# sesion; al cargar, las N primeras apariciones del hash son de voz
VOICE_MSGS = Path(os.environ.get("PI_VOICE_MSGS")
                  or (AGENT_DIR / "pi-remote-voice-msgs.json"))
VOICE_KEEP = 300                     # sesiones recordadas


def voice_hash(text):
    return hashlib.sha1(text.strip().encode("utf-8")).hexdigest()[:16]


def read_voice_msgs():
    try:
        with open(VOICE_MSGS, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_voice_msg(session, text):
    if not session or not text.strip():
        return
    key = Path(session).name
    d = read_voice_msgs()
    lst = d.pop(key, [])[-500:]
    lst.append(voice_hash(text))
    d[key] = lst                     # al final: lo mas reciente
    for k in list(d)[:-VOICE_KEEP]:
        d.pop(k, None)
    try:
        tmp = VOICE_MSGS.with_name(VOICE_MSGS.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(d, fh)
        os.replace(tmp, VOICE_MSGS)
    except OSError as exc:
        print("voice msgs:", exc, file=sys.stderr)


def voice_counts(session):
    if not session:
        return {}
    out = {}
    for h in read_voice_msgs().get(Path(session).name, []):
        out[h] = out.get(h, 0) + 1
    return out


def read_ask_user():
    return read_state().get("askUser") is True


def save_ask_user(on):
    d = read_state()
    d["askUser"] = bool(on)
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=1)
    except OSError as exc:
        print("state:", exc, file=sys.stderr)


# Tareas en segundo plano: extensions/background.ts, cargada con -e cuando el
# interruptor esta activo. La extension deja cada tarea en la carpeta de
# abajo (<id>.json estado, <id>.log salida, <id>.code codigo al terminar); el
# puente la lee para el panel, la para desde el panel y avisa con una nota
# cuando llega el mensaje que la extension manda al agente al terminar.
BG_EXT = HERE / "extensions" / "background.ts"
# cada tarea corre bajo este supervisor (Job Object / subreaper): lo que se
# suelte del padre muere con la tarea, no queda huerfano
BG_LAUNCH = HERE / "extensions" / "bg_launch.py"
BG_KIND = "pi-remote:bg"
BG_RECENT = 15 * 60              # una terminada sigue en el panel 15 min
PERM_PKG = (Path.home() / ".pi" / "agent" / "npm" / "node_modules"
            / "@gotgenes" / "pi-permission-system")


def read_bg_tasks():
    return read_state().get("bgTasks") is True


def save_bg_tasks(on):
    d = read_state()
    d["bgTasks"] = bool(on)
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=1)
    except OSError as exc:
        print("state:", exc, file=sys.stderr)


# Modo avanzado: ademas de bg_run, bg_watch (cada linea nueva de un comando
# despierta al agente). background.ts solo la registra con PI_BG_WATCH=1.
BG_MODES = ("off", "basic", "advanced")
BG_SHELL = ("bg_run", "bg_watch")      # lanzan comandos: reglas de bash


def read_bg_watch():
    return read_state().get("bgWatch") is True


def save_bg_mode(mode):
    d = read_state()
    d["bgTasks"] = mode != "off"
    d["bgWatch"] = mode == "advanced"
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=1)
    except OSError as exc:
        print("state:", exc, file=sys.stderr)


STT_ENGINES = ("local", "remote")


def read_stt():
    """Ajustes del dictado, del PC (no del aparato): motor, modelo local y
    servidor propio. La clave no sale nunca al cliente."""
    d = read_state().get("stt")
    d = d if isinstance(d, dict) else {}
    return {"engine": d.get("engine") if d.get("engine") in STT_ENGINES
            else "local",
            "model": d.get("model") if d.get("model") in pi_stt.MODELS
            else "auto",
            "url": str(d.get("url") or "")[:500],
            "rmodel": str(d.get("rmodel") or "")[:200],
            "key": str(d.get("key") or "")[:500]}


def save_stt(cfg):
    d = read_state()
    d["stt"] = cfg
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=1)
    except OSError as exc:
        print("state:", exc, file=sys.stderr)


def stt_public(cfg, prog=None):
    hw = pi_stt.hardware()
    out = {k: cfg[k] for k in ("engine", "model", "url", "rmodel")}
    out.update(hasKey=bool(cfg["key"]), resolved=pi_stt.resolve(cfg["model"]),
               ready=pi_stt.ready(cfg["model"]), downloaded=pi_stt.downloaded(),
               models=pi_stt.MODELS, gpu=(hw["gpu"] or {}).get("name"),
               device=pi_stt.last_device, phase=None, done=0, total=0,
               error=None)
    if prog:
        out.update(prog)
    return out


def bg_dir():
    return Path(os.environ.get("PI_REMOTE_JOBS")
                or Path.home() / ".pi" / "agent" / "pi-remote-jobs")


BG_WAKES = (5, 10, 20, 0)               # despertares seguidos; 0 = sin limite
BG_WAKE_LIMIT = "pi-remote:bg-wake-limit"   # el notify de background.ts


def read_bg_wake():
    v = read_state().get("bgWakeMax")
    return v if v in BG_WAKES else 5


def save_bg_wake(n):
    """En state.json (Funciones) y en wake.json, que background.ts relee en
    cada aviso: vale al momento, sin reiniciar pi."""
    d = read_state()
    d["bgWakeMax"] = n
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=1)
        bg_dir().mkdir(parents=True, exist_ok=True)
        (bg_dir() / "wake.json").write_text(json.dumps({"wakeMax": n}),
                                            encoding="utf-8")
    except OSError as exc:
        print("bg wake:", exc, file=sys.stderr)


def pid_alive(pid):
    """Sin matar nada: en Windows, os.kill(pid, 0) de Python NO comprueba,
    llama a TerminateProcess. Ahi se pregunta el codigo de salida."""
    if not pid:
        return False
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(ok) and code.value == 259       # STILL_ACTIVE
    try:
        os.kill(int(pid), 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def bg_tail(jid, n):
    """Las ultimas n lineas con texto del log, sin colores y con las barras
    de progreso (\r) resueltas a lo que la linea acaba mostrando."""
    try:
        with open(bg_dir() / ("%d.log" % int(jid)), "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 256 * 1024))
            raw = fh.read().decode("utf-8", "replace")
    except (OSError, ValueError):
        return []
    lines = [ln.split("\r")[-1] for ln in ANSI_RE.sub("", raw).split("\n")]
    return [ln for ln in lines if ln.strip()][-n:]


def bg_read(jid):
    try:
        return json.loads((bg_dir() / ("%d.json" % int(jid)))
                          .read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None


def bg_write(j):
    f = bg_dir() / ("%d.json" % int(j["id"]))
    tmp = f.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(j), encoding="utf-8")
    os.replace(tmp, f)


def bg_view(j):
    """Estado efectivo sin escribir nada: la extension lo apunta en su
    sondeo, pero con pi apagado (interruptor fuera) nadie lo haria."""
    st, code, ended = j.get("status"), j.get("code"), j.get("ended")
    if st == "running":
        try:
            c = (bg_dir() / ("%d.code" % int(j["id"]))).read_text().strip()
        except (OSError, ValueError):
            c = ""
        if c.lstrip("-").isdigit():
            code = int(c)
            st = "done" if code == 0 else "failed"
            ended = ended or time.time() * 1000
        elif not pid_alive(j.get("pid")):
            st, code, ended = "killed", None, ended or time.time() * 1000
    v = {"id": j.get("id"), "label": j.get("label") or j.get("command"),
         "command": j.get("command"), "status": st, "code": code,
         "started": j.get("started"), "ended": ended, "pid": j.get("pid")}
    if j.get("watch"):                   # bg_watch: eventos y plazo
        v.update(watch=True, events=j.get("events") or 0,
                 until=j.get("until"), reason=j.get("reason"))
    return v


def bg_list(cwd, recent=BG_RECENT):
    """Las tareas de esta carpeta con su ultima linea: las vivas y las que
    terminaron hace menos de `recent` s (None: todas, para la hoja)."""
    d = bg_dir()
    if not cwd or not d.is_dir():
        return []
    now, out = time.time() * 1000, []
    for f in d.glob("*.json"):
        try:
            j = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not same_path(j.get("cwd") or "", cwd):
            continue
        v = bg_view(j)
        if (recent is not None and v["status"] != "running"
                and now - (v["ended"] or 0) > recent * 1000):
            continue
        v["last"] = ((bg_tail(v["id"], 1) or [""])[0][-160:]
                     if v["status"] == "running" else "")
        out.append(v)
    return sorted(out, key=lambda v: v["id"] or 0)


def bg_task_id(tool, result):
    """El id de la tarea que lanzo un bg_run: va en el `details` de su
    resultado (en vivo y en el .jsonl). None si no lanzo nada (denegado)."""
    if tool not in BG_SHELL or not isinstance(result, dict):
        return None
    tid = (result.get("details") or {}).get("id")
    return tid if isinstance(tid, int) else None


def bg_running_pids():
    d = bg_dir()
    out = set()
    if d.is_dir():
        for f in d.glob("*.json"):
            try:
                j = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if j.get("status") == "running" and j.get("pid"):
                out.add(int(j["pid"]))
    return out


def bg_protected(rows, pids=None):
    """Los pids de las tareas en marcha y todo lo que cuelga de ellas: el
    aborto agresivo no los toca (parar el turno no para las tareas)."""
    pids = bg_running_pids() if pids is None else set(pids)
    kids = {}
    for pid, ppid, _t, _n in rows:
        kids.setdefault(ppid, []).append(pid)
    out, stack = set(), list(pids)
    while stack:
        pid = stack.pop()
        if pid in out:
            continue
        out.add(pid)
        stack.extend(kids.get(pid, []))
    return out


def bg_stop(cwd, jid):
    """Parar desde el panel: solo una tarea de esta carpeta. Sin despertar
    al agente (la paras tu); su resultado sigue en bg_list y bg_log."""
    j = bg_read(jid)
    if not j or not same_path(j.get("cwd") or "", cwd):
        return "no such task in this project"
    if bg_view(j)["status"] != "running":
        return None
    pid = int(j["pid"])
    if os.name != "nt":                 # SIGTERM al grupo: el supervisor barre
        import signal                   # lo escapado antes del SIGKILL
        try:
            os.killpg(pid, signal.SIGTERM)
            for _ in range(30):
                os.kill(pid, 0)
                time.sleep(0.1)
        except OSError:
            pass
    kill_tree(pid)
    j.update(status="killed", code=None, ended=time.time() * 1000,
             notified=True)
    try:
        bg_write(j)
    except OSError as e:
        return str(e)
    return None


def perm_cfg_path():
    return Path(os.environ.get("PI_REMOTE_PERMCFG")
                or Path.home() / ".pi" / "agent" / "extensions"
                / "pi-permission-system" / "config.json")


def bg_perm_status():
    """pi-permission-system instalado, y si ya trata bg_run como una shell
    (shellTools). editable: su config es JSON estricto y se puede tocar sin
    perder comentarios."""
    cfg = perm_cfg_path()
    installed = PERM_PKG.is_dir() or bool(os.environ.get("PI_REMOTE_PERMCFG"))
    covered = editable = False
    try:
        d = json.loads(cfg.read_text(encoding="utf-8"))
        editable = isinstance(d, dict)
        st = (d.get("shellTools") or {}) if editable else {}
        covered = all(st.get(k) for k in BG_SHELL)
    except FileNotFoundError:
        editable = installed
    except (OSError, ValueError):
        pass
    return {"installed": installed, "covered": covered, "editable": editable,
            "path": str(cfg)}


def bg_perm_add():
    """Anade shellTools.bg_run a la config de pi-permission-system (lo pide
    el usuario en un dialogo): bg_run pasa por las mismas reglas que bash."""
    st = bg_perm_status()
    if not st["installed"]:
        return "pi-permission-system is not installed"
    if st["covered"]:
        return None
    if not st["editable"]:
        return "its config has comments; add shellTools.bg_run by hand"
    cfg = perm_cfg_path()
    try:
        d = json.loads(cfg.read_text(encoding="utf-8")) if cfg.is_file() else {}
        for k in BG_SHELL:
            d.setdefault("shellTools", {})[k] = {"commandArgument": "command"}
        cfg.parent.mkdir(parents=True, exist_ok=True)
        tmp = cfg.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(d, indent=2), encoding="utf-8")
        os.replace(tmp, cfg)
    except (OSError, ValueError) as e:
        return str(e)
    return None


def quiz_questions(prefill):
    """Las preguntas del dialogo de ask_user, saneadas (vienen del modelo)."""
    try:
        qs = json.loads(prefill or "").get("questions")
    except (ValueError, AttributeError):
        return None
    out = []
    for q in (qs if isinstance(qs, list) else []):
        if not isinstance(q, dict) or not isinstance(q.get("question"), str):
            continue
        opts = [{"label": str(o.get("label") or ""),
                 "description": str(o.get("description") or "")}
                for o in (q.get("options") or []) if isinstance(o, dict)]
        rec = q.get("recommended")
        out.append({"question": q["question"],
                    "header": str(q.get("header") or ""),
                    "options": [o for o in opts if o["label"]][:6],
                    "recommended": rec if isinstance(rec, int) else None,
                    "multiSelect": q.get("multiSelect") is True})
    return out[:4] or None


def quiz_answers(raw, n):
    """Las respuestas del cuestionario, una por pregunta, saneadas (las
    manda el navegador o las guarda la extension en `details`)."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    a = raw.get("answers") if isinstance(raw, dict) else None
    if not isinstance(a, list):
        return None
    out = []
    for x in a[:n]:
        x = x if isinstance(x, dict) else {}
        if x.get("skipped") is True:
            out.append({"skipped": True})
            continue
        sel = [str(v) for v in (x.get("selected") or []) if isinstance(v, str)]
        o = {"selected": sel}
        if isinstance(x.get("other"), str) and x["other"].strip():
            o["other"] = x["other"].strip()
        out.append(o)
    return out


QUIZ_LINE_RE = re.compile(r"^Q(\d+) \(.*?\): (.*)$")


def quiz_answers_text(text, n):
    """Respaldo para sesiones sin `details`: el texto que leyo el modelo
    ("Q1 (Storage): user selected: X; user wrote: Y")."""
    out = [None] * n
    for line in (text or "").splitlines():
        m = QUIZ_LINE_RE.match(line.strip())
        if not m or not 0 < int(m.group(1)) <= n:
            continue
        body, o = m.group(2), {"selected": []}
        if body == "user skipped this question":
            o = {"skipped": True}
        for part in body.split("; "):
            if part.startswith("user selected: "):
                o["selected"] = part[15:].split(", ")
            elif part.startswith("user wrote: "):
                o["other"] = part[12:]
        out[int(m.group(1)) - 1] = o
    return out if any(out) else None


def quiz_label(answers):
    """Resumen de la fila compacta (el cliente lo rehace traducido)."""
    return " · ".join(
        "skipped" if a and a.get("skipped") else ", ".join(
            (a or {}).get("selected", []) + ([a["other"]] if a and a.get("other")
                                             else []))
        for a in answers)


_MODELS_CACHE = None


def read_models_json():
    """El catalogo de modelos de pi, para sacar el endpoint del provider.

    Memoizado por (ruta, mtime, tamano): push_state lo mira en CADA estado
    para saber si el proveedor tiene URL propia (sugerencias y resumen al
    parar), y leer el disco a cada estado sale caro."""
    global _MODELS_CACHE
    p = _models_json_path()
    try:
        st = p.stat()
        stamp = (str(p), st.st_mtime_ns, st.st_size)
    except OSError:
        stamp = (str(p), 0, 0)
    if _MODELS_CACHE and _MODELS_CACHE[0] == stamp:
        return _MODELS_CACHE[1]
    try:
        with open(p, encoding="utf-8") as fh:
            d = json.load(fh)
        d = d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        d = {}
    _MODELS_CACHE = (stamp, d)
    return d


def _models_json_path():
    return Path(os.environ.get("PI_MODELS_JSON") or (AGENT_DIR / "models.json"))


def save_model_params(provider, model_id, context_window, max_tokens,
                      modalities=None):
    """Editar los parametros de un modelo en models.json.

    Round-trip: se lee el fichero entero y se reescribe con lo demas intacto.
    Devuelve None si ha ido bien, o el error en texto plano.

    Las modalidades son editables: si cambia el servidor donde corre el
    modelo (gana o pierde vision), el dato declarado deja de ser verdad y hay
    que poder corregirlo. Lo que rompe el pipeline es declarar algo FALSO, no
    editarlo; obligar a borrar y recrear el modelo seria peor."""
    p = _models_json_path()
    try:
        with open(p, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError) as exc:
        return "cannot read models.json: %s" % exc
    ms = ((d.get("providers") or {}).get(provider) or {}).get("models")
    for m in ms or []:
        if m.get("id") == model_id:
            m["contextWindow"] = context_window
            m["maxTokens"] = max_tokens
            if modalities is not None:
                mods = [x for x in modalities if x in MODALITIES]
                if mods:
                    m["input"] = mods
            try:
                with open(p, "w", encoding="utf-8") as fh:
                    json.dump(d, fh, indent=2)
            except OSError as exc:
                return "cannot write models.json: %s" % exc
            return None
    return "model not found: %s/%s" % (provider, model_id)


def model_limits(provider, model_id):
    """(contextWindow, maxTokens) de un modelo de models.json.

    Los dos mandan en la compactacion: la ventana fija donde corta pi y
    maxTokens topa el presupuesto del resumen. Sin el modelo, (None, None)."""
    try:
        with open(_models_json_path(), encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return (None, None)
    pv = (d.get("providers") or {}).get(provider)
    for m in (pv or {}).get("models") or []:
        if isinstance(m, dict) and m.get("id") == model_id:
            cw, mt = m.get("contextWindow"), m.get("maxTokens")
            return (cw if isinstance(cw, int) else None,
                    mt if isinstance(mt, int) else None)
    return (None, None)


def providers_get():
    """Lista de providers de models.json. La clave viaja como flag, nunca
    el valor: no sale a la web mas de lo necesario."""
    try:
        with open(_models_json_path(), encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return []
    out = []
    for pid, pv in (d.get("providers") or {}).items():
        if not isinstance(pv, dict):
            continue
        out.append({
            "id": pid,
            "baseUrl": pv.get("baseUrl") or "",
            "api": pv.get("api") or "",
            "hasKey": bool(pv.get("apiKey")),
            "models": [m.get("name") or m.get("id")
                       for m in pv.get("models") or []
                       if isinstance(m, dict)],
        })
    return out


def _write_models(d):
    try:
        with open(_models_json_path(), "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=2)
    except OSError as exc:
        return "cannot write models.json: %s" % exc
    return None


def provider_save(provider_id, base_url, api):
    """Editar baseUrl/api de un provider existente (round-trip). Pi relee
    models.json al arrancar: el cambio aplica tras /restart."""
    try:
        with open(_models_json_path(), encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError) as exc:
        return "cannot read models.json: %s" % exc
    pv = (d.get("providers") or {}).get(provider_id)
    if not isinstance(pv, dict):
        return "provider not found: %s" % provider_id
    if base_url is not None:
        pv["baseUrl"] = base_url
    if api is not None:
        pv["api"] = api
    return _write_models(d)


def model_add(provider_id, model_id, name, context_window, max_tokens,
              reasoning, modalities=None):
    """Añadir un modelo a un provider existente (round-trip). Pi lo relee
    al arrancar: el cambio aplica tras /restart."""
    if not model_id or "/" in model_id:
        return "invalid model id"
    try:
        with open(_models_json_path(), encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError) as exc:
        return "cannot read models.json: %s" % exc
    pv = (d.get("providers") or {}).get(provider_id)
    if not isinstance(pv, dict):
        return "provider not found: %s" % provider_id
    ms = pv.setdefault("models", [])
    if any(m.get("id") == model_id for m in ms if isinstance(m, dict)):
        return "model exists: %s/%s" % (provider_id, model_id)
    m = {"id": model_id, "name": name or model_id,
         "contextWindow": context_window, "maxTokens": max_tokens,
         "reasoning": bool(reasoning)}
    mods = [x for x in (modalities or []) if x in MODALITIES]
    if mods:
        # declarar la vision al CREAR no es mentirle a pi, es describir el
        # modelo; lo que rompe el pipeline es cambiarsela a uno que ya existe
        m["input"] = mods
    ms.append(m)
    return _write_models(d)


THINK_LEVELS = ("off", "minimal", "low", "medium", "high", "xhigh", "max")
MODALITIES = ("text", "image")
# valores que pi acepta (settings-manager.d.ts y pi-ai/types.d.ts)
QUEUE_MODES = ("all", "one-at-a-time")
TRANSPORTS = ("sse", "websocket", "websocket-cached", "auto")


def save_thinking_map(provider, model_id, level_map):
    """Escribe `thinkingLevelMap` del modelo en models.json (round-trip).

    Traduce el nivel que maneja pi al valor que entiende el servidor: una
    cadena por nivel, o null para el que el modelo no acepta. Un nivel que no
    aparece en el mapa se manda tal cual. Vive en el modelo, no en el
    provider (ModelDefinitionSchema de pi)."""
    if not isinstance(level_map, dict):
        return "thinkingLevelMap must be an object"
    bad = [k for k in level_map if k not in THINK_LEVELS]
    if bad:
        return "unknown level: %s" % ", ".join(sorted(bad))
    # tres estados, no dos: null APAGA el nivel (pi lo excluye de los
    # disponibles), ausente lo manda tal cual, y una cadena lo traduce.
    # Tratar null como ausente activaba niveles que el servidor no acepta
    clean = {}
    for k, v in level_map.items():
        if v is None:
            clean[k] = None               # nivel no soportado por el modelo
            continue
        if not isinstance(v, str):
            return "level %s must be a string" % k
        if not v.strip():
            continue                      # vacio: fuera del mapa
        clean[k] = v.strip()
    p = _models_json_path()
    try:
        with open(p, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError) as exc:
        return "cannot read models.json: %s" % exc
    pv = (d.get("providers") or {}).get(provider)
    for m in (pv or {}).get("models") or []:
        if isinstance(m, dict) and m.get("id") == model_id:
            if clean:
                m["thinkingLevelMap"] = clean
            else:
                m.pop("thinkingLevelMap", None)
            return _write_models(d)
    return "model not found: %s/%s" % (provider, model_id)


def model_delete(provider_id, model_id):
    """Quitar un modelo de models.json (round-trip). Pi es el dueño del
    fichero y lo relee al arrancar: se aplica al reiniciar."""
    try:
        with open(_models_json_path(), encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError) as exc:
        return "cannot read models.json: %s" % exc
    pv = (d.get("providers") or {}).get(provider_id)
    ms = (pv or {}).get("models")
    if not isinstance(ms, list):
        return "provider not found: %s" % provider_id
    keep = [m for m in ms if not (isinstance(m, dict)
                                  and m.get("id") == model_id)]
    if len(keep) == len(ms):
        return "model not found: %s/%s" % (provider_id, model_id)
    pv["models"] = keep
    return _write_models(d)


def provider_add(provider_id, base_url, api, api_key):
    """Crear un provider nuevo sin modelos (round-trip)."""
    if not provider_id or "/" in provider_id or " " in provider_id:
        return "invalid provider id"
    try:
        with open(_models_json_path(), encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        d = {}
    provs = d.setdefault("providers", {})
    if provider_id in provs:
        return "provider exists: %s" % provider_id
    pv = {"baseUrl": base_url, "api": api, "models": []}
    if api_key:
        pv["apiKey"] = api_key
    provs[provider_id] = pv
    return _write_models(d)


# ------------------------------------------------------------------ trust y
# settings por proyecto. Pi carga los recursos locales de un proyecto
# (.pi/settings.json, skills, extensions) solo si la carpeta o una de sus
# padres tiene decision guardada en trust.json; en modo RPC no hay prompt,
# asi que el puente pregunta antes y escribe la decision.

def _read_json(p):
    try:
        with open(p, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def trust_file():
    return AGENT_DIR / "trust.json"


# entradas de .pi que pi pone tras la puerta de confianza (trust-manager.js)
TRUST_REQUIRING = ("settings.json", "extensions", "skills", "prompts",
                   "themes", "SYSTEM.md", "APPEND_SYSTEM.md")


def needs_trust(path):
    """El proyecto tiene recursos que pi pone tras la confianza.

    Espejo del check de pi: una .pi con alguna de esas entradas, o un
    .agents/skills subiendo hasta la raiz. Sin ellos pi confia por defecto
    y no hace falta ningun dialogo."""
    try:
        p = Path(path).resolve()
    except (OSError, ValueError):
        return False
    if read_global_settings().get("defaultProjectTrust") == "always":
        return False              # pi ya confia solo: el dialogo no pinta nada
    cfg = p / ".pi"
    if any((cfg / e).exists() for e in TRUST_REQUIRING):
        return True
    home_skills = (Path.home() / ".agents" / "skills").resolve()
    while True:
        s = p / ".agents" / "skills"
        try:
            if s.resolve() != home_skills and s.exists():
                return True
        except OSError:
            pass
        if p == p.parent:
            return False
        p = p.parent


def trust_decision(path):
    """Primera decision subiendo del proyecto a la raiz de la unidad.
    Devuelve (bool o None, carpeta donde vive la decision o None)."""
    table = {str(k).replace("\\", "/").lower(): v
             for k, v in _read_json(trust_file()).items()}
    try:
        p = Path(path).resolve()
    except OSError:
        return None, None
    while True:
        key = str(p).replace("\\", "/").lower()
        if key in table:
            return bool(table[key]), str(p)
        if p == p.parent:
            return None, None
        p = p.parent


def set_trust(path, decision):
    """Decision explicita sobre una carpeta. Round-trip: el resto de
    trust.json se conserva."""
    if is_blocked(path):
        return "blocked path"
    try:
        p = Path(path).resolve()
    except OSError:
        return "bad path"
    if not p.is_dir():
        return "not a directory"
    t = _read_json(trust_file())
    t[str(p)] = bool(decision)
    try:
        with open(trust_file(), "w", encoding="utf-8") as fh:
            json.dump(t, fh, indent=2)
    except OSError as exc:
        return "cannot write trust.json: %s" % exc
    return None


def project_settings_path(cwd):
    return Path(cwd) / ".pi" / "settings.json"


def read_project_settings(cwd):
    return _read_json(project_settings_path(cwd))


def read_global_settings():
    return _read_json(AGENT_DIR / "settings.json")


def save_global_settings(patch):
    """Fusiona claves en el settings.json global (round-trip: el resto del
    fichero se conserva). None borra la clave. Pi lo relee al arrancar.

    Solo global a proposito: pi LEE compaction del merge global+proyecto pero
    su unico setter escribe en el global. Escribir en el proyecto seria
    inventar un camino que pi no usa."""
    p = AGENT_DIR / "settings.json"
    d = _read_json(p)
    for k, v in (patch or {}).items():
        if v is None:
            d.pop(k, None)
        else:
            d[k] = v
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=2)
    except OSError as exc:
        return "cannot write settings.json: %s" % exc
    return None


def save_model_thinking_level(key, level):
    """Merge anidado en modelThinkingLevels del settings global (pi escribe
    ahi con setModelThinkingLevel; su getter lee el merge global+proyecto).
    level None borra la entrada; mapa vacio se limpia por completo."""
    p = AGENT_DIR / "settings.json"
    d = _read_json(p)
    m = dict(d.get("modelThinkingLevels") or {})
    if level is None:
        m.pop(key, None)
    else:
        m[key] = level
    if m:
        d["modelThinkingLevels"] = m
    else:
        d.pop("modelThinkingLevels", None)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=2)
    except OSError as exc:
        return "cannot write settings.json: %s" % exc
    return None


def save_project_settings(cwd, patch):
    """Fusiona claves en el .pi/settings.json del proyecto (round-trip: el
    resto del fichero se conserva). None borra la clave: asi se limpia un
    override. Pi lo lee al arrancar cada sesion."""
    if is_blocked(cwd):
        return "blocked path"
    root = Path(cwd)
    if not root.is_dir():
        return "not a directory"
    p = project_settings_path(cwd)
    d = _read_json(p)
    for k, v in (patch or {}).items():
        if v is None:
            d.pop(k, None)
        else:
            d[k] = v
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=2)
    except OSError as exc:
        return "cannot write .pi/settings.json: %s" % exc
    return None


def delete_project_settings(cwd):
    """Toggle off: el fichero de ajustes del proyecto desaparece."""
    if is_blocked(cwd):
        return "blocked path"
    root = Path(cwd)
    if not root.is_dir():
        return "not a directory"
    p = project_settings_path(cwd)
    try:
        if p.exists():
            p.unlink()
    except OSError as exc:
        return "cannot remove .pi/settings.json: %s" % exc
    return None


# ---- recursos: skills y extensiones. Pi es el dueño de los ficheros; el
# puente solo los lista y, en skills, alterna .ignore / escribe SKILL.md.
# El loader de pi respeta .gitignore/.ignore/.fdignore al recorrer la
# carpeta de skills, asi que el toggle es nativo y reversible.

def _res_root(scope, cwd, kind):
    # pi mira las skills globales en AGENT_DIR/skills y las de proyecto en
    # <cwd>/.pi/skills (igual para extensions): ver skills.js / loader.js
    base = Path(cwd) / ".pi" if scope == "project" else AGENT_DIR
    return base / ("skills" if kind == "skills" else "extensions")


# los marcadores de argumento de una plantilla: posicionales, todos juntos,
# o el alias largo. Lo que no case (p.ej. $HOME) es texto, no un hueco
PROMPT_VAR = re.compile(r"\$(\d+|@|ARGUMENTS\b)")


def _prompts_root(scope, cwd):
    # pi carga las plantillas de AGENT_DIR/prompts y <cwd>/.pi/prompts
    # (core/prompt-templates.js: loadPromptTemplates)
    base = Path(cwd) / ".pi" if scope == "project" else AGENT_DIR
    return base / "prompts"


def prompt_slots(body):
    """Los huecos de una plantilla: {"nums": [1, 2], "all": False}.

    `nums` son los posicionales que aparecen de verdad, ordenados y sin
    repetir (una plantilla puede usar $2 sin usar $1). `all` dice si toma
    todos los argumentos de una pieza ($@ o $ARGUMENTS)."""
    nums, takes_all = set(), False
    for m in PROMPT_VAR.finditer(body or ""):
        tok = m.group(1)
        if tok.isdigit():
            nums.add(int(tok))
        else:
            takes_all = True
    return {"nums": sorted(nums), "all": takes_all}


def parse_prompt_args(text):
    """Trocea los argumentos respetando comillas, como hace pi (bash-like)."""
    out, cur, quote, quoted = [], "", None, False
    for ch in text or "":
        if quote:
            if ch == quote:
                quote = None
            else:
                cur += ch
        elif ch in ("'", '"'):
            quote = ch
            quoted = True        # "" es un argumento vacio, no una ausencia
        elif ch.isspace():
            if cur or quoted:
                out.append(cur)
                cur, quoted = "", False
        else:
            cur += ch
    if cur or quoted:
        out.append(cur)
    return out


def expand_prompt(content, args):
    """Sustituye los marcadores de argumento de una plantilla.

    Cubre el subconjunto que usan los macros de verdad: $1..$9, $@ y
    $ARGUMENTS. Las formas con valor por defecto y el troceado (${N:-x},
    ${@:N:L}) quedan fuera a proposito: son las que se rompen en silencio si
    la copia no es exacta.

    Esta expansion la hace el PUENTE porque pi no expande nada en modo RPC:
    su handler de `prompt` no pasa expandPromptTemplates, que por defecto es
    false. Si algun dia el RPC lo hiciera, esta funcion sobra; no dejar las
    dos, que divergirian."""
    joined = " ".join(args)
    out = content.replace("$ARGUMENTS", joined).replace("$@", joined)

    # el numero se lee entero, no digito a digito: sustituyendo $1 primero,
    # "$12" se convertiria en "<arg1>2"
    def one(m):
        i = int(m.group(1))
        return args[i - 1] if 1 <= i <= len(args) else ""

    return re.sub(r"\$(\d+)", one, out)


def prompts_list(scope, cwd):
    """Las plantillas de un ambito: el nombre es el del fichero y el resto
    sale del frontmatter. El cuerpo viaja para poder expandirlo al lanzar."""
    root = _prompts_root(scope, cwd)
    out = []
    if not root.is_dir():
        return out
    for f in sorted(root.glob("*.md"), key=lambda x: x.name.lower()):
        try:
            raw = f.read_text(encoding="utf-8")
        except OSError:
            continue
        desc, hint, body = "", "", raw
        if raw.startswith("---"):
            end = raw.find("\n---", 3)
            if end != -1:
                fm, body = raw[4:end], raw[end + 4:].lstrip("\n")
                for line in fm.splitlines():
                    if line.startswith("description:"):
                        desc = line[12:].strip().strip('"').strip("'")
                    elif line.startswith("argument-hint:"):
                        hint = line[14:].strip().strip('"').strip("'")
        out.append({"name": f.stem, "description": desc,
                    "argumentHint": hint, "body": body, "scope": scope,
                    # solo los marcadores de verdad: con un "$" a secas, un
                    # cuerpo que mencione $HOME o un precio pediria
                    # argumentos que luego no se sustituyen en ninguna parte
                    "needsArgs": bool(PROMPT_VAR.search(body)),
                    # que huecos usa: los numeros que aparecen y si toma
                    # todos de una pieza. El cliente pinta un campo por hueco
                    "slots": prompt_slots(body)})
    return out


def prompt_save(scope, cwd, name, description, hint, body, old_name=None):
    """Escribe (o renombra) una plantilla. Pi es el dueño del formato: el
    nombre es el del fichero y el frontmatter lleva description y
    argument-hint. Devuelve None si fue bien, o el error en texto."""
    if not _safe_dirname(name):
        return "bad name"
    if len(description or "") > 1024:
        return "description too long"
    root = _prompts_root(scope, cwd)
    dest = root / (name + ".md")
    if (not old_name or old_name != name) and dest.exists():
        return "name already in use: %s" % name
    fm = ["---", "description: %s" % (description or "").replace("\n", " ")]
    if (hint or "").strip():
        fm.append("argument-hint: %s" % hint.strip().replace("\n", " "))
    fm.append("---")
    try:
        root.mkdir(parents=True, exist_ok=True)
        dest.write_text("\n".join(fm) + "\n\n" + (body or ""),
                        encoding="utf-8")
        if old_name and old_name != name:
            old = root / (old_name + ".md")
            if old.is_file():
                old.unlink()
    except OSError as exc:
        return "cannot write the macro: %s" % exc
    return None


def prompt_delete(scope, cwd, name):
    if not _safe_dirname(name):
        return "bad name"
    f = _prompts_root(scope, cwd) / (name + ".md")
    if not f.is_file():
        return "macro not found: %s" % name
    try:
        f.unlink()
    except OSError as exc:
        return "cannot delete the macro: %s" % exc
    return None


def _safe_dirname(n):
    """Nombre de carpeta de skill: sin separadores, sin .., sin punto inicial."""
    return bool(n) and len(n) <= 64 and "/" not in n and "\\" not in n \
        and ".." not in n and not n.startswith(".")


def _skill_md(path):
    """Parsea SKILL.md a (name, description, body). Frontmatter minimo,
    mismo formato que escribe pi (name + description en una linea)."""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    if not raw.startswith("---"):
        return (None, None, raw)
    end = raw.find("\n---", 3)
    if end < 0:
        return (None, None, raw)
    fm, body = raw[4:end], raw[end + 4:].lstrip("\n")
    name = desc = None
    lines = fm.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("name:"):
            name = line[5:].strip().strip('"').strip("'")
        elif line.startswith("description:"):
            val = line[12:].strip()
            # block scalar YAML (| o >): el valor son las siguientes
            # lineas indentadas (context-mode lo usa)
            if val[:1] in ("|", ">") and len(val) <= 2:
                blk = []
                for ln in lines[i + 1:]:
                    if ln[:1] in (" ", "\t"):
                        blk.append(ln.strip())
                    else:
                        break
                val = " ".join(x for x in blk if x)
            desc = val.strip('"').strip("'")
    return (name, desc, body)


def _ignore_file(root):
    return root / ".ignore"


def _ignored_names(root):
    try:
        lines = _ignore_file(root).read_text(encoding="utf-8").splitlines()
    except OSError:
        return set()
    return {ln.strip().rstrip("/") for ln in lines
            if ln.strip() and not ln.startswith(("#", "!"))}


def npm_name(spec):
    """'@a/b@1.2' -> '@a/b', 'x@2' -> 'x'. En un scoped la version va tras
    el SEGUNDO @: un rsplit a secas dejaba '' con '@a/b' sin version."""
    spec = (spec or "").strip()
    scope = "@" if spec.startswith("@") else ""
    name = spec[len(scope):].split("@", 1)[0]
    return scope + name if name else ""


def _package_roots(scope, cwd, missing=False):
    """(nombre, raiz) de cada paquete configurado e instalado.

    Espejo del package-manager de pi: los npm viven en node_modules
    (usuario en AGENT_DIR/npm, proyecto en <cwd>/.pi/npm) y las rutas
    locales se resuelven contra el directorio base. Los git no tienen
    ruta determinista: se saltan. Con `missing`, devuelve en cambio los
    configurados cuya carpeta no existe (pi no carga nada de ellos)."""
    if scope == "project":
        settings_p = Path(cwd) / ".pi" / "settings.json"
        base = Path(cwd) / ".pi"
    else:
        settings_p = AGENT_DIR / "settings.json"
        base = AGENT_DIR
    try:
        d = json.loads(settings_p.read_text(encoding="utf-8")) \
            if settings_p.is_file() else {}
    except (OSError, ValueError):
        return []
    out = []
    for pkg in d.get("packages") or []:
        src = pkg if isinstance(pkg, str) else (pkg.get("source") or "")
        if src.startswith("npm:"):
            name = npm_name(src[4:])
            if not name:
                continue
            root = base / "npm" / "node_modules" / name
        elif src and not src.startswith(("git:", "http:", "https:")):
            p = Path(src)
            root = p if p.is_absolute() else base / p
            name = root.name
        else:
            continue
        if root.is_dir() != missing:
            out.append((name, root))
    return out


def _pkg_manifest_entries(root, rtype):
    """La lista oficial del manifest 'pi' de package.json, si existe."""
    try:
        d = json.loads((root / "package.json").read_text(encoding="utf-8"))
        entries = (d.get("pi") or {}).get(rtype)
        if isinstance(entries, list):
            return [root / e for e in entries if isinstance(e, str)]
    except (OSError, ValueError):
        pass
    return None


def _pkg_skills(root):
    """SKILL.md del paquete: manifest primero, luego skills/<nombre>/. El
    manifest puede apuntar a ficheros o a directorios (context-mode usa
    "./skills"): los directorios se barren buscando <nombre>/SKILL.md."""
    entries = _pkg_manifest_entries(root, "skills")
    if entries is not None:
        out = []
        for p in entries:
            if p.is_file() and p.name == "SKILL.md":
                out.append(p)
            elif p.is_dir():
                out.extend(_skill_md_files(p))
        return out
    d = root / "skills"
    if d.is_dir():
        return _skill_md_files(d)
    return []


def _skill_md_files(d):
    """<nombre>/SKILL.md dentro de d, ordenado."""
    try:
        subs = sorted(d.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    return [s / "SKILL.md" for s in subs
            if s.is_dir() and (s / "SKILL.md").is_file()]


def _ext_entries(d):
    """Entradas de una carpeta-extension (resolveExtensionEntries de pi):
    las del manifiesto `pi.extensions` de su package.json, si no index.ts,
    si no index.js. None si no es una extension."""
    entries = _pkg_manifest_entries(d, "extensions")
    if entries:
        found = [p for p in entries if p.exists()]
        if found:
            return found
    for idx in ("index.ts", "index.js"):
        if (d / idx).is_file():
            return [d / idx]
    return None


def _auto_extensions(d):
    """Extensiones de una carpeta como las descubre pi
    (collectAutoExtensionEntries): si la carpeta misma es una extension,
    esa; si no, sus .ts/.js sueltos y las subcarpetas que lo sean. Sin
    ocultos ni node_modules, un solo nivel."""
    if not d.is_dir():
        return []
    own = _ext_entries(d)
    if own:
        return own
    out = []
    try:
        items = sorted(d.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    for e in items:
        if e.name.startswith(".") or e.name == "node_modules":
            continue
        if e.is_file() and e.suffix in (".ts", ".js"):
            out.append(e)
        elif e.is_dir():
            out.extend(_ext_entries(e) or [])
    return out


def _pkg_extensions(root):
    """Ficheros de extension del paquete: manifiesto primero (fichero, o
    carpeta que se recorre como pi: pi-loop-police declara "./extensions"),
    luego la carpeta convencional extensions/."""
    entries = _pkg_manifest_entries(root, "extensions")
    if entries is not None:
        out = []
        for p in entries:
            if p.is_file():
                out.append(p)
            elif p.is_dir():
                out.extend(_auto_extensions(p))
        return out
    return _auto_extensions(root / "extensions")


GENERIC_EXT = {"index", "extension", "main"}


def _ext_label(f, pkg=None):
    """Nombre legible: 'index.ts' no dice nada; se usa la carpeta o, en un
    paquete, el nombre del paquete sin el scope."""
    if f.stem.lower() not in GENERIC_EXT:
        return f.stem
    if pkg:
        return pkg.rsplit("/", 1)[-1]
    return f.parent.name


def skills_list(scope, cwd):
    root = _res_root(scope, cwd, "skills")
    out = []
    if root.is_dir():
        ignored = _ignored_names(root)
        for d in sorted(root.iterdir(), key=lambda p: p.name.lower()):
            if d.name.startswith(".") or not d.is_dir():
                continue
            f = d / "SKILL.md"
            if not f.is_file():
                continue
            parsed = _skill_md(f)
            if parsed is None:
                continue
            name, desc, body_txt = parsed
            extra = 0
            for e in d.rglob("*"):
                rel = e.relative_to(d)
                if e.is_file() and e.name != "SKILL.md" \
                        and not any(p.startswith(".")
                                    for p in rel.parts):
                    extra += 1
            out.append({"name": name or d.name, "dir": d.name,
                        "description": desc or "", "body": body_txt,
                        "extra": extra,
                        "enabled": d.name not in ignored})
    # skills de paquetes (npm/locale): solo ver, sin toggle ni edicion
    for pkg, proot in _package_roots(scope, cwd):
        for f in _pkg_skills(proot):
            parsed = _skill_md(f)
            if parsed is None:
                continue
            name, desc, body_txt = parsed
            out.append({"name": name or f.parent.name, "dir": None,
                        "description": desc or "", "body": body_txt,
                        "extra": 0, "enabled": True,
                        "source": "package", "pkg": pkg})
    return out


def skill_toggle(scope, cwd, dirname, enabled):
    if not _safe_dirname(dirname):
        return "bad name"
    root = _res_root(scope, cwd, "skills")
    if not (root / dirname / "SKILL.md").is_file():
        return "skill not found"
    p = _ignore_file(root)
    try:
        lines = p.read_text(encoding="utf-8").splitlines() \
            if p.exists() else []
        kept = [ln for ln in lines if ln.strip().rstrip("/") != dirname]
        if not enabled:
            kept.append(dirname)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write("\n".join(kept) + ("\n" if kept else ""))
    except OSError as exc:
        return "cannot write .ignore: %s" % exc
    return None


def _yaml_str(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def skill_save(scope, cwd, name, description, body, old_dir=None):
    if not _safe_dirname(name):
        return "bad name"
    if len(description or "") > 1024:
        return "description too long"
    root = _res_root(scope, cwd, "skills")
    try:
        if old_dir and old_dir != name:
            src, dst = root / old_dir, root / name
            if not (src / "SKILL.md").is_file():
                return "skill not found"
            if dst.exists():
                return "name already in use"
            src.rename(dst)
        d = root / name
        d.mkdir(parents=True, exist_ok=True)
        fm = ("---\nname: %s\ndescription: %s\n---\n\n%s" % (
            _yaml_str(name), _yaml_str(description or ""), body or ""))
        (d / "SKILL.md").write_text(fm, encoding="utf-8")
    except OSError as exc:
        return "cannot write skill: %s" % exc
    return None


def skill_delete(scope, cwd, dirname):
    if not _safe_dirname(dirname):
        return "bad name"
    root = _res_root(scope, cwd, "skills")
    d = root / dirname
    if not (d / "SKILL.md").is_file():
        return "skill not found"
    try:
        shutil.rmtree(d)
    except OSError as exc:
        return "cannot delete skill: %s" % exc
    return None


def extensions_list(scope, cwd):
    root = _res_root(scope, cwd, "extensions")
    # como pi: ficheros sueltos y subcarpetas con index o manifiesto
    out = [{"name": _ext_label(f), "path": str(f)}
           for f in _auto_extensions(root)]
    # extensiones de paquetes (npm/locale): solo ver
    for pkg, proot in _package_roots(scope, cwd):
        for f in _pkg_extensions(proot):
            try:
                rel = f.relative_to(proot).as_posix()
            except ValueError:
                rel = f.name
            out.append({"name": _ext_label(f, pkg), "path": str(f),
                        "rel": rel, "source": "package", "pkg": pkg})
    # configurado pero sin carpeta: pi no carga nada de el. Se ensena roto
    # en vez de desaparecer sin mas
    for pkg, proot in _package_roots(scope, cwd, missing=True):
        out.append({"name": pkg.rsplit("/", 1)[-1], "path": str(proot),
                    "source": "package", "pkg": pkg, "missing": True})
    return out


# ---- instrucciones: los ficheros que pi mete en su system prompt
# (resource-loader.js). En cada carpeta, el PRIMERO que exista de estos; se
# suman el global (AGENT_DIR) y el de cada carpeta desde la raiz hasta el
# cwd. APPEND_SYSTEM.md va aparte (uno solo). Crear un AGENTS.md donde ya
# hay un CLAUDE.md haria que pi dejara de leer el CLAUDE.md: por eso se
# edita siempre el que pi usa, y solo se crea si no hay ninguno.
CONTEXT_NAMES = ("AGENTS.override.md", "AGENTS.md", "AGENTS.MD",
                 "CLAUDE.md", "CLAUDE.MD")
INSTR_CAP = 512_000


def context_file(d):
    """El fichero de contexto que pi carga en la carpeta d, o None."""
    for n in CONTEXT_NAMES:
        p = Path(d) / n
        if p.is_file():
            return p
    return None


def _instr_target(scope, cwd, kind):
    """(ruta, error). Proyecto: siempre el cwd abierto en el puente."""
    if scope == "project":
        if not cwd:
            return None, "no project open"
        if kind != "context":
            return None, "bad kind"
        d = Path(cwd)
        return context_file(d) or d / "AGENTS.md", None
    if kind == "agents":
        return context_file(AGENT_DIR) or AGENT_DIR / "AGENTS.md", None
    if kind == "append":
        return AGENT_DIR / "APPEND_SYSTEM.md", None
    return None, "bad kind"


def instructions_get(scope, cwd):
    kinds = ("context",) if scope == "project" else ("agents", "append")
    files = []
    for k in kinds:
        p, err = _instr_target(scope, cwd, k)
        if err:
            return {"error": err}
        item = {"kind": k, "name": p.name, "path": str(p),
                "exists": p.is_file()}
        if item["exists"]:
            try:
                item["body"] = p.read_text(encoding="utf-8-sig",
                                           errors="replace")
            except OSError as exc:
                return {"error": "cannot read %s: %s" % (p.name, exc)}
        files.append(item)
    also = []
    if scope == "project":
        # lo demas que pi carga ademas del de la raiz: global y carpetas
        # superiores, de la raiz del disco hacia abajo, como las ordena pi
        g = context_file(AGENT_DIR)
        if g:
            also.append({"name": g.name, "path": str(g), "global": True})
        here = Path(cwd).resolve()
        ups = []
        for d in here.parents:
            f = context_file(d)
            if f:
                ups.append({"name": f.name, "path": str(f)})
        also += list(reversed(ups))
    return {"files": files, "also": also}


def instructions_save(scope, cwd, kind, body):
    if not isinstance(body, str):
        return "bad body"
    if len(body) > INSTR_CAP:
        return "too long"
    p, err = _instr_target(scope, cwd, kind)
    if err:
        return err
    text = body.replace("\r\n", "\n")
    bom = False
    try:
        if p.is_file():
            raw = p.read_bytes()
            bom = raw.startswith(b"\xef\xbb\xbf")
            if b"\r\n" in raw:           # respetar CRLF: el diff en git limpio
                text = text.replace("\n", "\r\n")
        with open(p, "w", encoding="utf-8-sig" if bom else "utf-8",
                  newline="") as fh:
            fh.write(text)
    except OSError as exc:
        return "cannot write %s: %s" % (p.name, exc)
    return None


def instructions_delete(scope, cwd, kind):
    p, err = _instr_target(scope, cwd, kind)
    if err:
        return err
    if not p.is_file():
        return "not found"
    try:
        p.unlink()
    except OSError as exc:
        return "cannot delete %s: %s" % (p.name, exc)
    return None


# ---- abort agresivo: matar lo que una herramienta colgada dejo corriendo.
# Algunas herramientas de extension ignoran la senal de abortar
# (context-mode: `execute(_toolCallId, params)` no la recoge y su callTool
# no tiene tope) y pi espera a que terminen: el stop no para nada. Con el
# modo agresivo, si el turno sigue vivo AGGR_GRACE segundos despues del
# stop, se matan los procesos del arbol de pi creados despues de que
# empezara la herramienta. Lo anterior (pi, los servidores MCP de las
# extensiones) no se toca. Un stop normal (el turno asienta a tiempo, o no
# habia herramienta en marcha) no mata nada.
# Los HUERFANOS: medido en Fision, `gradlew` arranca un daemon de Gradle (y
# este uno de Kotlin) que hereda la tuberia de salida de la shell de
# ctx_execute y la mantiene abierta; context-mode espera a que se cierre y
# no vuelve nunca (ni con su propio timeout). El cliente gradlew termina y
# el daemon queda sin padre: recorriendo el arbol desde pi no se llega a el.
# Por eso, mientras una herramienta corre, cada TRACK_EVERY s se apunta lo
# que va naciendo en su arbol (pid + hora de creacion), y el stop mata
# tambien lo apuntado que siga vivo aunque ya sea huerfano. La hora evita
# matar un proceso ajeno que haya heredado el pid.
AGGR_GRACE = float(os.environ.get("PI_AGGR_GRACE", "5"))
TRACK_EVERY = 1.0


def _proc_table_win():
    """Windows por la API nativa (Toolhelp + GetProcessTimes): milisegundos,
    sin lanzar nada. Lo que no se puede abrir (sistema, elevado) sale sin
    hora y no cuenta: no es nuestro."""
    import ctypes
    from ctypes import wintypes

    class PE(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_void_p),
                    ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PE)]
    k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PE)]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + \
        [ctypes.POINTER(wintypes.FILETIME)] * 4
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)       # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        raise OSError("no process snapshot")
    rows = []
    try:
        e = PE()
        e.dwSize = ctypes.sizeof(PE)
        ok = k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            pid, ppid = e.th32ProcessID, e.th32ParentProcessID
            h = k32.OpenProcess(0x1000, False, pid)    # QUERY_LIMITED_INFO
            if h:
                c, x, kt, ut = (wintypes.FILETIME() for _ in range(4))
                if k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(x),
                                       ctypes.byref(kt), ctypes.byref(ut)):
                    ft = (c.dwHighDateTime << 32) | c.dwLowDateTime
                    rows.append((pid, ppid,
                                 (ft - 116444736000000000) / 1e7,
                                 e.szExeFile))
                k32.CloseHandle(h)
            ok = k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        k32.CloseHandle(snap)
    return rows


def _proc_table_linux(proc="/proc", hz=None):
    """Linux por /proc: padre y arranque (ticks desde el boot) en stat.
    `proc` y `hz` solo para el probe (un /proc falso en Windows)."""
    hz = hz or os.sysconf("SC_CLK_TCK")
    with open(proc + "/stat", encoding="ascii") as fh:
        btime = next(int(l.split()[1]) for l in fh if l.startswith("btime"))
    rows = []
    for d in os.listdir(proc):
        if not d.isdigit():
            continue
        try:
            with open("%s/%s/stat" % (proc, d), encoding="utf-8",
                      errors="replace") as fh:
                st = fh.read()
        except OSError:
            continue                     # murio entre el listado y la lectura
        # el nombre va entre parentesis y puede llevar espacios y ')'
        name = st[st.index("(") + 1:st.rindex(")")]
        rest = st[st.rindex(")") + 2:].split()
        rows.append((int(d), int(rest[1]), btime + int(rest[19]) / hz, name))
    return rows


def _proc_table_ps():
    """macOS y demas unix sin /proc: ps."""
    now = time.time()
    out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,etime=,comm="],
                         capture_output=True, text=True, timeout=30).stdout
    rows = []
    for line in out.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 3:
            continue
        # etime: [[dd-]hh:]mm:ss (macOS no tiene etimes)
        try:
            days, _, hms = parts[2].rpartition("-")
            secs = 0
            for f in hms.split(":"):
                secs = secs * 60 + int(f)
            secs += int(days or 0) * 86400
            rows.append((int(parts[0]), int(parts[1]), now - secs,
                         parts[3] if len(parts) > 3 else ""))
        except ValueError:
            continue
    return rows


def _proc_table_powershell():
    """Respaldo en Windows si la API nativa fallara: lento (~1 s)."""
    ps = ("Get-CimInstance Win32_Process | ForEach-Object { "
          "if($_.CreationDate){ '{0} {1} {2} {3}' -f $_.ProcessId, "
          "$_.ParentProcessId, [int64](($_.CreationDate"
          ".ToUniversalTime() - [datetime]'1970-01-01')"
          ".TotalMilliseconds), $_.Name } }")
    out = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
        capture_output=True, text=True, timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    rows = []
    for line in out.splitlines():
        parts = line.strip().split(" ", 3)
        if len(parts) >= 3:
            try:
                rows.append((int(parts[0]), int(parts[1]),
                             int(parts[2]) / 1000,
                             parts[3] if len(parts) > 3 else ""))
            except ValueError:
                continue
    return rows


def _process_table():
    """[(pid, ppid, creado_epoch, nombre)] de todos los procesos; [] si no
    se puede leer. Windows y Linux medidos en milisegundos; macOS lanza
    `ps`. Solo se usa mientras corre una herramienta y al pulsar stop.
    Windows medido en la suite; Linux y macOS escritos, sin medir aqui."""
    try:
        if os.name == "nt":
            try:
                return _proc_table_win()
            except (OSError, AttributeError, ValueError):
                return _proc_table_powershell()
        if os.path.isdir("/proc/self"):
            return _proc_table_linux()
        return _proc_table_ps()
    except (OSError, ValueError, subprocess.SubprocessError, StopIteration):
        return []


def spawned_since(root_pid, since, rows=None):
    """Descendientes de root_pid creados desde `since`, solo las cabezas
    (cuyo padre no es tambien nuevo): matar su arbol ya se lleva el resto.
    [(pid, nombre)]."""
    rows = _process_table() if rows is None else rows
    kids = {}
    for pid, ppid, t, name in rows:
        kids.setdefault(ppid, []).append((pid, t, name))
    new, seen, stack = [], {root_pid}, [root_pid]
    while stack:
        parent = stack.pop()
        for pid, t, name in kids.get(parent, []):
            if pid in seen:
                continue
            seen.add(pid)
            stack.append(pid)
            if t >= since:
                new.append((pid, name, parent))
    fresh = {pid for pid, _, _ in new}
    return [(pid, name) for pid, name, parent in new if parent not in fresh]


def kill_tree(pid):
    try:
        if os.name == "nt":
            r = subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True, timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return r.returncode == 0
        import signal
        rows = _process_table()
        doomed = [pid] + [p for p, _ in spawned_since(pid, 0, rows)]
        for p in doomed:
            try:
                os.kill(p, signal.SIGKILL)
            except OSError:
                pass
        return True
    except (OSError, subprocess.SubprocessError):
        return False


# ---- store: catalogo de paquetes de pi.dev. No hay API JSON (verificado:
# /api/* devuelve 404/501), asi que se parsea el HTML con regex tolerante:
# si pi.dev cambia la maquetacion, la pagina degrada a una nota de error,
# no a un crash. Instalar/quitar lo hace `pi` (el dueño de los ficheros);
# el puente solo lanza y comprueba.
STORE_TTL = 600                       # 10 min por consulta
_store_cache = {}                     # clave -> (ts, payload)
_store_proc = None                    # una sola instalacion a la vez


def ver_tuple(v):
    """'v0.95.0' -> (0, 95, 0). Lo que no sea numero cuenta como 0."""
    out = []
    for part in str(v or "").strip().lstrip("vV").split(".")[:3]:
        m = re.match(r"\d+", part)
        out.append(int(m.group(0)) if m else 0)
    return tuple(out + [0] * (3 - len(out)))


def check_update():
    """La ultima release, si es mas nueva que la que corre. None si no lo es;
    lanza si no se pudo consultar (el llamador conserva lo que sabia)."""
    req = urllib.request.Request(UPDATE_URL, headers={
        "User-Agent": "pi-remote/" + VERSION,
        "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        d = json.loads(r.read().decode("utf-8", "replace"))
    tag = d.get("tag_name") or ""
    if not tag or ver_tuple(tag) <= ver_tuple(VERSION):
        return None
    return {"version": tag.lstrip("vV"), "name": d.get("name") or tag,
            "url": d.get("html_url") or "",
            "notes": (d.get("body") or "").replace("\r\n", "\n"),
            "date": d.get("published_at") or ""}

# ---- imagenes del README: proxy en memoria, sin residuos ----
# La CSP deja img-src en 'self': el movil no habla con terceros. El puente
# las baja a RAM (nunca a disco), las sirve con no-store y las borra al
# cerrar el README (store_img_clear) o, si el cliente muere, por TTL.
# Solo sirve URLs del README abierto: no es un proxy abierto.
README_IMG_MAX = 8 * 1024 * 1024       # por imagen (GIFs de demo)
README_IMG_TOTAL = 40 * 1024 * 1024    # tope de la cache entera
README_IMG_TTL = 600                   # sin cierre del cliente: 10 min
_readme_imgs = set()                   # URLs permitidas (README abierto)
_img_cache = {}                        # url -> (ts, ctype, bytes)
_img_lock = threading.Lock()


def readme_img_urls(readme):
    return {_html.unescape(u) for u in
            re.findall(r'<img[^>]*?\ssrc\s*=\s*"(https?://[^"]+)"', readme)}


def readme_img_clear():
    with _img_lock:
        _img_cache.clear()
        _readme_imgs.clear()


def _public_host(host):
    """El host resuelve solo a IPs publicas: un README no puede apuntar
    el puente contra la red local (192.168..., localhost, el router)."""
    import socket as _s
    try:
        infos = _s.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_multicast or ip.is_reserved or ip.is_unspecified):
            return False
    return bool(infos)


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    # cada salto de redireccion pasa la misma aduana que la URL inicial
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urlparse(newurl)
        if u.scheme not in ("http", "https") or not _public_host(u.hostname):
            raise urllib.error.URLError("redirect to a non-public host")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_img_opener = urllib.request.build_opener(_SafeRedirect)


def readme_img(url):
    """(ctype, bytes) o None. Solo URLs del README abierto."""
    now = time.time()
    with _img_lock:
        for k in [k for k, v in _img_cache.items()
                  if now - v[0] > README_IMG_TTL]:
            del _img_cache[k]
        if url not in _readme_imgs:
            return None
        hit = _img_cache.get(url)
        if hit:
            return hit[1], hit[2]
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not _public_host(u.hostname):
        return None
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0 (pi-remote)"})
        with _img_opener.open(req, timeout=15) as r:
            ctype = (r.headers.get("Content-Type") or "").split(";")[0]
            if not ctype.startswith("image/"):
                return None
            data = r.read(README_IMG_MAX + 1)
    except Exception:                                # noqa: BLE001
        return None
    if len(data) > README_IMG_MAX:
        return None
    with _img_lock:
        if url not in _readme_imgs:              # se cerro mientras bajaba
            return None
        while _img_cache and (sum(len(v[2]) for v in _img_cache.values())
                              + len(data) > README_IMG_TOTAL):
            del _img_cache[min(_img_cache, key=lambda k: _img_cache[k][0])]
        _img_cache[url] = (now, ctype, data)
    return ctype, data

def _store_get(url):
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0 (pi-remote)"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.read().decode("utf-8", "replace")

def installed_names():
    """Nombres npm de los paquetes globales (settings.json)."""
    f = AGENT_DIR / "settings.json"
    try:
        d = json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {}
    except (OSError, ValueError):
        return set()
    names = set()
    for pkg in d.get("packages") or []:
        src = pkg if isinstance(pkg, str) else (pkg.get("source") or "")
        if not src.startswith("npm:"):
            continue
        spec = src[4:].strip()
        # scoped (@a/b o @a/b@1.0.0): la version va tras el SEGUNDO @.
        # rsplit a secas dejaba '' con @a/b sin version
        name = npm_name(spec)
        if name:
            names.add(name)
    return names

# ---- lista desde npm. Desde 2026-12 pi.dev responde 403 a los clientes
# que no son navegador en /packages?name=... y ?page=... (anti-scraping de
# Cloudflare). La galeria sale de npm (keyword pi-package), que tiene API
# JSON publica. La busqueda de npm no ordena por fecha ni por nombre ni
# trae el tipo: se baja un pool (hasta STORE_POOL, por relevancia y
# popularidad), se ordena aqui y el tipo sale del manifiesto `pi`.
STORE_PAGE = 50
NPM_PAGE = 250
STORE_POOL = 1000
TYPES_TTL = 24 * 3600
_types_cache = {}                     # "nombre@version" -> (ts, [tipos], pi)
_types_lock = threading.Lock()
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep",
           "Oct", "Nov", "Dec")
PI_TYPES = (("extensions", "extension"), ("skills", "skill"),
            ("prompts", "prompt"), ("themes", "theme"))


def _npm_json(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": "pi-remote/" + VERSION, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _npm_q(name):
    return urllib.parse.quote(name, safe="@/").replace("/", "%2F", 1) \
        if name.startswith("@") else urllib.parse.quote(name, safe="")


def _fmt_count(n):
    """2288746 -> '2.3M', 453632 -> '453.6K' (como pi.dev)."""
    n = int(n or 0)
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if n >= div:
            return ("%.1f" % (n / div)).removesuffix(".0") + suf
    return str(n)


def _fmt_dl(month, week):
    return "%s/mo \u00b7 %s/wk" % (_fmt_count(month), _fmt_count(week))


def _fmt_date(iso):
    """'2026-11-04T10:00:00Z' -> 'Nov 4, 2026' (como pi.dev)."""
    m = re.match(r"(\d{4})-(\d\d)-(\d\d)", iso or "")
    if not m:
        return ""
    return "%s %d, %s" % (_MONTHS[int(m.group(2)) - 1], int(m.group(3)),
                          m.group(1))


def _fmt_size(n):
    n = float(n or 0)
    for div, suf in ((1024 ** 3, "GB"), (1024 ** 2, "MB"), (1024, "kB")):
        if n >= div:
            return ("%.1f" % (n / div)).removesuffix(".0") + " " + suf
    return "%d B" % n


def _pi_types(pi):
    pi = pi if isinstance(pi, dict) else {}
    return [t for k, t in PI_TYPES if pi.get(k)]


def _npm_card(o):
    pk = o.get("package") or {}
    dl = o.get("downloads") or {}
    au = pk.get("author")
    who = (pk.get("publisher") or {}).get("username") or ""
    if not who or " " in who:              # "GitHub Actions": publica un CI
        who = ((pk.get("maintainers") or [{}])[0] or {}).get("username") \
            or who
    return {
        "name": pk.get("name") or "",
        "desc": pk.get("description") or "",
        "author": who
        or (au.get("name") if isinstance(au, dict) else au) or "",
        "downloads": _fmt_dl(dl.get("monthly"), dl.get("weekly")),
        "date": _fmt_date(pk.get("date")),
        "types": [],
        "_dl": int(dl.get("monthly") or 0),
        "_iso": pk.get("date") or "",
        "_ver": pk.get("version") or "",
        "_kw": pk.get("keywords") or [],
    }


def _npm_search(text, frm, size):
    return _npm_json(NPM_BASE + "/-/v1/search?" + urllib.parse.urlencode(
        {"text": text, "size": size, "from": frm}))


def _matches(c, q):
    hay = " ".join([c["name"], c["desc"]] + [str(k) for k in c["_kw"]]).lower()
    return all(w in hay for w in q.lower().split())


def _npm_pool(q):
    """Los paquetes pi de una busqueda, hasta STORE_POOL, cacheados."""
    key = ("pool", q)
    now = time.time()
    hit = _store_cache.get(key)
    if hit and now - hit[0] < STORE_TTL:
        return hit[1]
    text = "keywords:pi-package" + ((" " + q) if q else "")
    first = _npm_search(text, 0, NPM_PAGE)
    pages = [first.get("objects") or []]
    if len(pages[0]) == NPM_PAGE:          # el resto, en paralelo
        froms = range(NPM_PAGE, STORE_POOL, NPM_PAGE)
        with ThreadPoolExecutor(max_workers=4) as ex:
            pages += [d.get("objects") or [] for d in
                      ex.map(lambda f: _npm_search(text, f, NPM_PAGE), froms)]
    pool, seen = [], set()
    for objs in pages:
        for o in objs:
            c = _npm_card(o)
            # la galeria es la keyword exacta: el texto libre la relaja
            if not c["name"] or c["name"] in seen or "pi-package" not in c["_kw"]:
                continue
            if q and not _matches(c, q):
                continue
            seen.add(c["name"])
            pool.append(c)
    _store_cache[key] = (now, pool)
    return pool


def _npm_latest(name):
    """Manifiesto de la ultima version (package.json publicado)."""
    return _npm_json(NPM_BASE + "/" + _npm_q(name) + "/latest")


def _types_file():
    return AGENT_DIR / "pi-remote-store-types.json"


def _types_load():
    if _types_cache:
        return
    try:
        d = json.loads(_types_file().read_text(encoding="utf-8"))
        now = time.time()
        with _types_lock:
            for k, (ts, ty) in d.items():
                if now - ts < TYPES_TTL:
                    _types_cache.setdefault(k, (ts, ty, None))
    except (OSError, ValueError, TypeError):
        pass


def _types_save():
    with _types_lock:
        d = {k: [v[0], v[1]] for k, v in _types_cache.items()}
    try:
        f = _types_file()
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(d), encoding="utf-8")
        os.replace(tmp, f)
    except OSError:
        pass


def _fill_types(cards):
    """Rellena 'types' desde el manifiesto `pi` (cache 24 h por version)."""
    _types_load()
    now = time.time()
    todo = []
    for c in cards:
        hit = _types_cache.get(c["name"] + "@" + c["_ver"])
        if hit and now - hit[0] < TYPES_TTL:
            c["types"] = hit[1]
        else:
            todo.append(c)

    def one(c):
        try:
            pi = _npm_latest(c["name"]).get("pi")
        except Exception:                            # noqa: BLE001
            return                                   # sin tipo, no rompe
        c["types"] = _pi_types(pi)
        with _types_lock:
            _types_cache[c["name"] + "@" + c["_ver"]] = (now, c["types"], pi)

    if todo:
        # pocas a la vez: npm limita /latest (429 al pedir cientos)
        with ThreadPoolExecutor(max_workers=4) as ex:
            list(ex.map(one, todo))
        _types_save()


def _public_card(c, inst):
    out = {k: v for k, v in c.items() if not k.startswith("_")}
    out["types"] = list(c["types"])
    out["installed"] = c["name"] in inst
    return out


def _store_parse_cards(html):
    out = []
    for m in re.finditer(r'<article[^>]*data-package-card="true"[^>]*>',
                         html):
        head = m.group(0)
        nm = re.search(r'data-package-name="([^"]+)"', head)
        ty = re.search(r'data-package-types="([^"]*)"', head)
        if not nm:
            continue
        nxt = html.find("<article", m.end())
        body = html[m.end(): nxt if nxt > 0 else m.end() + 4000]
        desc = re.search(r'packages-desc">([^<]*)', body)
        meta = re.search(
            r'packages-meta"><span>([^<]*)</span>'
            r'<span>([^<]*)</span><span>([^<]*)</span>', body)
        out.append({
            "name": _html.unescape(nm.group(1)),
            "desc": _html.unescape(desc.group(1)) if desc else "",
            "author": _html.unescape(meta.group(1)) if meta else "",
            "downloads": _html.unescape(meta.group(2)) if meta else "",
            "date": _html.unescape(meta.group(3)) if meta else "",
            "types": [t for t in (ty.group(1) if ty else "").split() if t],
        })
    return out

def _pidev_type_page(typ, sort, page):
    """Filtro por tipo sin texto: pi.dev aun sirve /packages?type=&sort= a
    clientes que no son navegador (bloquea name= y page=). Es su primera
    pagina, la misma de antes; no hay mas paginas. None si falla: npm."""
    if page > 1:
        return {"packages": [], "total": 0, "page": page, "hasMore": False}
    key = ("type", typ, sort)
    now = time.time()
    hit = _store_cache.get(key)
    if hit and now - hit[0] < STORE_TTL:
        pkgs = hit[1]
    else:
        url = STORE_BASE + "/packages?" + urllib.parse.urlencode(
            {"type": typ, "sort": sort or "downloads"})
        try:
            pkgs = _store_parse_cards(_store_get(url))
        except Exception:                            # noqa: BLE001
            return None
        if not pkgs:
            return None
        _store_cache[key] = (now, pkgs)
    inst = installed_names()
    return {"packages": [dict(p, installed=p["name"] in inst) for p in pkgs],
            "total": len(pkgs), "page": 1, "hasMore": False}


def store_search(q, typ, sort, page):
    q = (q or "").strip()
    try:
        pool = _npm_pool(q)
    except Exception as e:                          # noqa: BLE001
        return {"error": "could not reach npm: %s" % e}
    items = list(pool)
    if sort == "recent":
        items.sort(key=lambda c: c["_iso"], reverse=True)
    elif sort == "name":
        items.sort(key=lambda c: c["name"].lower())
    else:                                           # downloads
        items.sort(key=lambda c: -c["_dl"])
    lo, hi = (page - 1) * STORE_PAGE, page * STORE_PAGE
    if typ and not q:
        r = _pidev_type_page(typ, sort, page)
        if r is not None:
            return r
    if typ:
        # el tipo no viene en la busqueda: se resuelve por tandas, en orden,
        # hasta tener la pagina pedida (y uno mas, para saber si hay mas)
        hits, i = [], 0
        while len(hits) <= hi and i < len(items):
            batch = items[i:i + STORE_PAGE]
            _fill_types(batch)
            hits += [c for c in batch if typ in c["types"]]
            i += STORE_PAGE
        pkgs, total = hits[lo:hi], len(hits)
        more = len(hits) > hi or i < len(items)
    else:
        pkgs = items[lo:hi]
        _fill_types(pkgs)
        total, more = len(items), hi < len(items)
    inst = installed_names()                        # fresco: no se cachea
    return {"packages": [_public_card(c, inst) for c in pkgs],
            "total": total, "page": page, "hasMore": more}

def _store_num(s):
    """'69.1K/mo · 13.1K/wk' -> 69100 (para ordenar)."""
    m = re.match(r'\s*([\d.,]+)\s*([KMB]?)', s or "")
    if not m:
        return 0
    try:
        v = float(m.group(1).replace(",", ""))
    except ValueError:
        return 0
    return v * {"K": 1e3, "M": 1e6, "B": 1e9}.get(m.group(2), 1)

def _store_date(s):
    try:
        return time.mktime(time.strptime((s or "").strip(), "%b %d, %Y"))
    except ValueError:
        return 0

def _installed_card(name):
    """Tarjeta del catalogo de un paquete instalado: la misma forma que la
    lista (con descripcion). Si npm no lo encuentra, sale del detalle;
    si tampoco, la fila minima: instalado es instalado, no se esconde."""
    try:
        objs = _npm_search(name, 0, 20).get("objects") or []
    except Exception:                                # noqa: BLE001
        objs = []
    for o in objs:
        c = _npm_card(o)
        if c["name"] == name:
            _fill_types([c])
            return _public_card(c, {name})
    d = store_detail(name)
    if d.get("error"):
        return {"name": name, "desc": "", "author": "", "downloads": "",
                "date": "", "types": [], "installed": True}
    return {"name": name, "desc": d.get("desc") or "",
            "author": d.get("author") or "",
            "downloads": d.get("downloads") or "",
            "date": d.get("published") or "",
            "types": [t for t in re.split(r'[\s,]+', d.get("types") or "")
                      if t],
            "installed": True}

def store_installed(q="", sort="downloads"):
    """Paquetes instalados, con el filtro de texto y el orden de la lista."""
    names = sorted(installed_names())
    ql = q.strip().lower()
    if ql:
        names = [n for n in names if ql in n.lower()]
    # en paralelo: cada uno es una busqueda en npm
    with ThreadPoolExecutor(max_workers=4) as ex:
        out = list(ex.map(_installed_card, names))
    if sort == "downloads":
        out.sort(key=lambda p: -_store_num(p["downloads"]))
    elif sort == "created":
        out.sort(key=lambda p: -_store_date(p["date"]))
    else:
        out.sort(key=lambda p: p["name"].lower())
    return {"packages": out, "total": len(out), "page": 1,
            "hasMore": False}

def _repo_url(r):
    """'git+https://github.com/x/y.git' -> 'https://github.com/x/y'."""
    u = r.get("url") if isinstance(r, dict) else r
    u = (u or "").strip()
    if not u:
        return ""
    u = re.sub(r"^git\+", "", u)
    u = re.sub(r"^git://", "https://", u)
    u = re.sub(r"^(ssh://)?git@([^:/]+)[:/]", r"https://\2/", u)
    if re.match(r"^[\w.-]+/[\w.-]+$", u):          # 'github:x/y' corto
        u = "https://github.com/" + u
    u = re.sub(r"^github:", "https://github.com/", u)
    return u.removesuffix(".git") if u.startswith("http") else ""


def _who(v, au):
    who = (v.get("_npmUser") or {}).get("name") or ""
    if not who or " " in who or who.startswith("GitHub"):
        who = ((v.get("maintainers") or [{}])[0] or {}).get("name") or who
    return who or (au.get("name") if isinstance(au, dict) else au) or ""


def _npm_detail(name):
    """La ficha desde npm, con los campos de la de pi.dev. El README viene
    en markdown: lo pinta el cliente (readmeMd)."""
    doc = _npm_json(NPM_BASE + "/" + _npm_q(name))
    ver = (doc.get("dist-tags") or {}).get("latest") or ""
    v = (doc.get("versions") or {}).get(ver) or {}
    if not v:
        raise ValueError("no latest version")
    au = v.get("author")
    deps = len(v.get("dependencies") or {})
    peers = len(v.get("peerDependencies") or {})
    dl = {}
    for span, k in (("last-month", "m"), ("last-week", "w")):
        try:
            dl[k] = _npm_json("%s/downloads/point/%s/%s"
                              % (NPM_DL, span, name)).get("downloads")
        except Exception:                            # noqa: BLE001
            dl[k] = 0
    pi = v.get("pi")
    d = {"name": name, "version": ver,
         "published": _fmt_date((doc.get("time") or {}).get(ver)),
         "downloads": _fmt_dl(dl["m"], dl["w"]),
         "author": _who(v, au),
         "license": v.get("license") if isinstance(v.get("license"), str)
         else "",
         "types": " ".join(_pi_types(pi)),
         "size": _fmt_size((v.get("dist") or {}).get("unpackedSize"))
         if (v.get("dist") or {}).get("unpackedSize") else "",
         "dependencies": ("%d dependencies \u00b7 %d peers" % (deps, peers))
         if peers else ("%d dependencies" % deps if deps else "none"),
         "desc": v.get("description") or ""}
    if isinstance(pi, dict):
        d["manifest"] = json.dumps(pi, indent=2)
    if doc.get("readme"):
        d["readme"] = doc["readme"]
        d["readmeMd"] = True
    links = {"npm": "https://www.npmjs.com/package/" + name}
    repo = _repo_url(v.get("repository"))
    if repo:
        links["repo"] = repo
    if v.get("homepage"):
        links["home"] = v["homepage"]
    d["links"] = links
    return d


def store_detail(name):
    key = ("detail", name)
    now = time.time()
    hit = _store_cache.get(key)
    if hit and now - hit[0] < STORE_TTL:
        d = dict(hit[1])
    else:
        url = STORE_BASE + "/packages/" + urllib.parse.quote(name, safe="@/")
        try:
            html = _store_get(url)
        except Exception:                           # noqa: BLE001
            html = ""                               # 403, caida: npm
        d = {"name": name}
        dl = re.search(r'<dl class="definition-grid[^"]*">(.*?)</dl>',
                       html, re.S)
        if not dl:
            try:
                d = _npm_detail(name)
            except Exception as e:                  # noqa: BLE001
                return {"error": "could not reach pi.dev nor npm: %s" % e}
            _store_cache[key] = (now, d)
            d = dict(d)
            d["installed"] = name in installed_names()
            return d
        for dt, dd in re.findall(r'<dt>([^<]+)</dt><dd>(.*?)</dd>',
                                 dl.group(1), re.S):
            d[dt.strip().lower()] = _html.unescape(
                re.sub(r'<[^>]+>', '', dd)).strip()
        mf = re.search(r'Pi manifest JSON</summary>\s*'
                       r'<pre class="raw-data-panel">(.*?)</pre>',
                       html, re.S)
        if mf:
            d["manifest"] = _html.unescape(mf.group(1)).strip()
        rm = re.search(r'<div class="rich-text packages-readme">', html)
        if rm:                                       # hasta el </section>
            end = html.find("</section>", rm.end())
            if end > 0:
                d["readme"] = html[rm.end():end].removesuffix(
                    "</div>").strip()
        lk = re.search(r'packages-detail-links[^>]*>(.*?)</div>',
                       html, re.S)
        if lk:
            hrefs = re.findall(r'<a href="([^"]+)"', lk.group(1))
            d["links"] = {k: v for k, v in
                          zip(("npm", "repo", "home"), hrefs[:3])}
        _store_cache[key] = (now, d)
    d["installed"] = name in installed_names()
    return d

def _store_kill(p):
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)],
                           capture_output=True, timeout=10)
            return
        except Exception:                            # noqa: BLE001
            pass
    p.kill()

def _store_run(action, name, timeout=120):
    """`pi install|remove npm:<name>`. Devuelve (err, tail)."""
    global _store_proc
    try:
        p = subprocess.Popen(
            PKG_CMD + [action, "npm:" + name], stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as e:
        return "could not start %s: %s" % (action, e), ""
    _store_proc = p
    try:
        out, _ = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _store_kill(p)
        try:
            out = p.stdout.read() if p.stdout else ""
        except Exception:                            # noqa: BLE001
            out = ""
        return "timed out after %ds" % timeout, (out or "").strip()[-400:]
    finally:
        _store_proc = None
    tail = (out or "").strip()[-400:]
    if p.returncode == 0:
        return None, tail
    return "pi %s failed (%d)%s" % (action, p.returncode,
                                    (": " + tail) if tail else ""), tail

def store_remove(name):
    err, tail = _store_run("remove", name)
    residue = []
    if not err:                                      # comprobar que se fue
        if name in installed_names():
            residue.append("still listed in settings.json")
        left = AGENT_DIR / "npm" / "node_modules" / name
        if left.exists():
            residue.append("left in node_modules")
    return {"error": err, "tail": tail, "residue": residue}


def project_default_model(cwd):
    """El modelo propio del proyecto, si lo hay (confiado + configurado).

    Pi lo aplica al arrancar cada sesion (settings fusionados: proyecto >
    global). Si existe, el puente no debe pisarlo con el default global:
    la cadena de prioridad es proyecto > puente > pi."""
    trusted, _ = trust_decision(cwd)
    if trusted is not True:
        return None
    d = read_project_settings(cwd)
    provider, mid = d.get("defaultProvider"), d.get("defaultModel")
    if isinstance(provider, str) and provider and isinstance(mid, str) and mid:
        return {"provider": provider, "id": mid}
    return None


def endpoint_alive(base):
    """Alguien contesta en el endpoint: cualquier HTTP < 500 (un 401 o un 404
    tambien es un servidor vivo). Sin conexion, timeout o 5xx (llama.cpp
    cargando el modelo da 503) = caido."""
    try:
        with urllib.request.urlopen(base.rstrip("/") + "/models",
                                    timeout=HEALTH_TIMEOUT) as r:
            return r.status < 500
    except urllib.error.HTTPError as e:
        return e.code < 500
    except (OSError, ValueError):
        return False


def model_endpoint(provider):
    """baseUrl y apiKey del provider actual, para la peticion del titulo."""
    p = (read_models_json().get("providers") or {}).get(provider) or {}
    return p.get("baseUrl"), p.get("apiKey")


# el modelo pensando en voz alta en vez de dar el titulo (caso real:
# 'The first user message is "Hola..." which appears t'). Solo al PRINCIPIO:
# en medio son titulos validos ('Fix the user login bug')
_TITLE_META = re.compile(
    r"^(?:(?:so|okay|ok|well|hmm)[,\s]+)?"
    r"(?:the (?:first )?(?:user(?:'s)?|message)|first (?:user )?message"
    r"|user (?:wants|is|asks|said)|this (?:is|conversation)"
    r"|(?:a|the) (?:short )?title|i (?:need|should|will|think|'ll)|let me|we need)\b",
    re.I)
# comillas que envuelven el titulo entero, rectas o tipograficas (pareja)
_TITLE_QUOTES = {'"': '"', "'": "'", "“": "”", "‘": "’",
                 "«": "»", "”": "”", "「": "」"}


def clean_title(raw):
    """Un modelo pequeno mete comillas, un 'Title:', un '#', negrita,
    <think> o varias lineas. Nos quedamos con la primera linea limpia, con
    tope de largo; si es razonamiento sobre la tarea, None."""
    t = re.sub(r"<think>.*?(?:</think>|$)", "", raw or "", flags=re.S | re.I).strip()
    if not t:
        return None
    t = t.splitlines()[0]
    t = re.sub(r"^[#*>\-\s]*", "", t)
    t = re.sub(r"^(?:title\s*[:\-]\s*)?", "", t, flags=re.I)
    t = t.strip().strip("*").strip()
    # comillas solo si envuelven todo: 'Saludo con "x"' conserva las suyas
    while len(t) > 1 and _TITLE_QUOTES.get(t[0]) == t[-1]:
        t = t[1:-1].strip()
    t = t.rstrip(".").strip()
    if not t or _TITLE_META.search(t):
        return None
    return t[:60] or None


def title_from_choice(c):
    """El titulo de una respuesta del endpoint. Cortada por tokens
    (finish_reason length) es razonamiento a medias, nunca un titulo."""
    if (c or {}).get("finish_reason") == "length":
        return None
    return clean_title(((c or {}).get("message") or {}).get("content"))


LANG_NAMES = {"en": "English", "es": "Spanish", "de": "German",
              "fr": "French", "pt": "Portuguese", "zh": "Chinese"}


def autoname_title(text, lang, provider, model_id):
    """Pide al modelo local un titulo corto. None si no responde a tiempo.

    La instruccion va en ingles (los modelos pequenos la entienden mejor);
    el titulo se pide en el idioma elegido. Un solo intento: si falla, la
    sesion queda sin nombre y la mascara del cliente lo pinta."""
    base, key = model_endpoint(provider)
    if not base or not model_id:
        return None
    payload = json.dumps({
        "model": model_id,
        "max_tokens": 64,
        # un Qwen3 con thinking se come el presupuesto en reasoning y devuelve
        # content vacio (fin length): sin pensar, el titulo sale en pocos tokens
        "chat_template_kwargs": {"enable_thinking": False},
        "messages": [{"role": "user", "content":
                      "Reply with a short title (at most six words) in %s for "
                      "this conversation. Output only the title: no quotes, "
                      "no explanation. First user message:\n%s"
                      % (LANG_NAMES.get(lang, "English"), text[:300])}]},
    ).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    try:
        with urllib.request.urlopen(
                urllib.request.Request(base.rstrip("/") + "/chat/completions",
                                       data=payload, headers=headers),
                timeout=AUTONAME_TIMEOUT) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
        c = d["choices"][0]
    except (OSError, ValueError, KeyError, IndexError) as e:
        print("autoname: no answer (%s)" % e, file=sys.stderr)
        return None
    t = title_from_choice(c)
    if t is None:
        # descartado: queda en el log tal cual llego, para ver por que
        msg = (c or {}).get("message") or {}
        print("autoname: discarded (finish=%s, reasoning=%d chars): %r"
              % ((c or {}).get("finish_reason"),
                 len(msg.get("reasoning_content") or ""),
                 (msg.get("content") or "")[:400]), file=sys.stderr)
    return t


def stop_summary_text(ctx, user_text, lang, provider, model_id):
    """Resumen de parada directo al modelo con thinking off (como el
    autonombre): NO pasa por pi, asi la sesion no se ensucia y el turno no
    hereda el xhigh que lo pondria a pensar. None si no responde a tiempo:
    sin fallback, la parada simplemente no deja resumen."""
    base, key = model_endpoint(provider)
    if not base or not model_id:
        return None
    if user_text:
        # anclar el idioma en como escribe el usuario, no en la UI ni en el
        # ctx (que incluye razonamiento, a menudo en ingles)
        instr = ("You were just interrupted by the user. Reply in the same "
                 "language as the user's message below, in a single short "
                 "line of plain text: a brief confirmation that you stopped, "
                 "then what you were doing right before. No preamble, no "
                 "markdown.\n\nThe user's message:\n" + user_text[:300])
    else:
        instr = ("You were just interrupted by the user. Reply in %s with a "
                 "single short line of plain text: a brief confirmation that "
                 "you stopped, then what you were doing right before. No "
                 "preamble, no markdown." % LANG_NAMES.get(lang, "English"))
    if ctx:
        instr += "\n\nYou were working on:\n" + ctx[:400]
    payload = json.dumps({
        "model": model_id,
        "max_tokens": 80,
        # sin pensar: un Qwen3 con thinking se come el presupuesto y tarda
        "chat_template_kwargs": {"enable_thinking": False},
        "messages": [{"role": "user", "content": instr}]},
    ).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    try:
        with urllib.request.urlopen(
                urllib.request.Request(base.rstrip("/") + "/chat/completions",
                                       data=payload, headers=headers),
                timeout=AUTONAME_TIMEOUT) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
        raw = d["choices"][0]["message"]["content"]
    except (OSError, ValueError, KeyError, IndexError):
        return None
    return (raw or "").strip() or None


def clean_suggestions(raw):
    """Hasta tres lineas limpias de lo que devuelva el modelo.

    Adorna (numera, vineta, comillas, negrita) y a veces imita el marcador
    <hint: ...> del diseno viejo. Se tolera todo: la respuesta del turno no
    se parsea, asi que un formato raro cuesta una sugerencia menos."""
    text = SUGGEST_THINK_RE.sub("\n", raw or "").strip()
    lines = None
    if text.startswith("["):                    # lista JSON
        try:
            arr = json.loads(text)
            if isinstance(arr, list):
                lines = [x for x in arr if isinstance(x, str)]
        except ValueError:
            pass
    if lines is None:
        lines = [l for l in text.splitlines() if l.strip()]
        if len(lines) == 1:                     # las tres en una linea
            one = lines[0].strip()
            if " | " in one:
                lines = one.strip("|").split("|")
            elif SUGGEST_INLINE_NUM_RE.search(one):
                lines = SUGGEST_INLINE_NUM_RE.split(one)
    out, seen = [], set()
    for line in lines:
        s = line.strip()
        m = SUGGEST_MARK_RE.match(s)
        if m:
            s = m.group(1)
        s = SUGGEST_PREFIX_RE.sub("", s).strip()
        s = SUGGEST_LABEL_RE.sub("", s).strip()
        if len(s) > 4 and s.startswith("**") and s.endswith("**"):
            s = s[2:-2].strip()
        s = s.strip("`").strip()
        if len(s) > 1 and s[0] in "\"'“" and s[-1] in "\"'”":
            s = s[1:-1].strip()
        if s.endswith(":"):                     # "Aqui tienes tres:" anuncia
            continue
        s = s.strip(" -–—•").strip()
        low = s.casefold()
        if not s or len(set(s)) < 2:            # linea de adorno ("---", "**")
            continue
        if low.startswith(("here are", "aquí tienes", "aqui tienes")):
            continue                            # el modelo anuncia la lista
        if len(s) > SUGGEST_LINE_MAX:           # un parrafo no es sugerencia
            continue
        if low in seen:                         # "repites, no cuentas"
            continue
        seen.add(low)
        out.append(s[0].upper() + s[1:])        # mayuscula inicial, siempre
        if len(out) >= SUGGEST_MAX:
            break
    return out


def suggest_lines(answer, user_text, ctx, lang, provider, model_id):
    """Tres sugerencias de respuesta, directo al modelo con thinking off
    (mismo canal que el resumen al parar): NO pasa por pi, la sesion no se
    ensucia y el turno no hereda el xhigh que lo pondria a pensar 20 s por
    tres lineas. None si el proveedor no tiene URL propia o no responde.

    Solo ve lo que el usuario escribio, la respuesta que acaba de leer y la
    cola de la actividad del turno. El razonamiento no viaja: hace falta
    poco para proponer tres mensajes, y es lo que abarata el turno."""
    base, key = model_endpoint(provider)
    if not base or not model_id:
        return None
    target = ("in the same language as the user's message below" if user_text
              else "in " + LANG_NAMES.get(lang, "English"))
    instr = SUGGEST_ASK.replace("{lang}", target)
    if user_text:
        instr += "\n\nThe user's message:\n" + user_text[:600]
    if answer:
        instr += ("\n\nYour reply, which the user has just read:\n"
                  + answer[-1200:])
    if ctx:
        instr += "\n\nWhat you were doing:\n" + ctx[-400:]
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key

    def ask(have):
        msg = instr
        if have:
            # el reintento sabe lo que ya hay: pide otras, no las mismas
            msg += ("\n\nAlready suggested, do not repeat these:\n"
                    + "\n".join(have))
        body = {
            "model": model_id,
            "max_tokens": 160,
            # sin pensar: un Qwen3 con thinking se come el presupuesto en
            # reasoning y devuelve content vacio (fin length)
            "chat_template_kwargs": {"enable_thinking": False},
            "messages": [{"role": "user", "content": msg}]}
        try:
            with urllib.request.urlopen(
                    urllib.request.Request(
                        base.rstrip("/") + "/chat/completions",
                        data=json.dumps(body).encode("utf-8"),
                        headers=headers),
                    timeout=SUGGEST_TIMEOUT) as r:
                d = json.loads(r.read().decode("utf-8", "replace"))
            return d["choices"][0]["message"]["content"] or ""
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            return None

    # se pide hasta juntar tres validas (sin repetir): el modelo a veces da
    # una linea, adorna o mete el <think>. Tope de llamadas y de tiempo
    out, seen, raws = [], set(), []
    t_end = time.monotonic() + SUGGEST_DEADLINE
    for _ in range(SUGGEST_TRIES):
        if time.monotonic() >= t_end:
            break
        raw = ask(out)
        raws.append(raw)
        for x in clean_suggestions(raw or ""):
            if len(out) >= SUGGEST_MAX:
                break
            if x.casefold() not in seen:
                seen.add(x.casefold())
                out.append(x)
        if len(out) >= SUGGEST_MAX:
            break
    if len(out) < SUGGEST_MAX:
        # medir antes de afirmar: lo que dio el modelo, al log
        print("suggest: %d de %d tras %d llamadas: %r"
              % (len(out), SUGGEST_MAX, len(raws),
                 [(r or "")[:300] if r is not None else None for r in raws]))
    return out or None


def last_session(cwd):
    """La sesion guardada de esta carpeta, si sigue viva en su sitio."""
    p = read_state().get("session") or ""
    if not p:
        return None
    f = Path(p)
    if not f.is_file():
        return None                     # borrada o a la basura
    if not same_path(f.parent, session_dir(cwd)):
        return None                     # es de otra carpeta: no mezclar
    return str(f)


def remember(cwd):
    """Keep the recents in the order they were added: a folder already in the
    list keeps its place; a new one goes to the end. Abrir un proyecto ya no lo
    sube arriba."""
    paths = [c["path"] for c in read_recent()]
    if not any(p.lower() == cwd.lower() for p in paths):
        paths.append(cwd)
    return write_state(cwd, paths[-RECENT_CAP:])


def is_chat(cwd):
    return bool(cwd) and same_path(cwd, CHAT_DIR)


def is_task(cwd):
    """La carpeta de las tareas aisladas: se abre con el mismo pi ligero."""
    return bool(cwd) and same_path(cwd, TASK_DIR)


CHAT_SYSTEM = """You are a helpful, knowledgeable assistant in an ordinary chat.
This is not a coding session: there is no project, and you have no access to
the user's files or shell.

Current date: {date}.

- Reply in the user's language.
- Be clear and direct. Use markdown only when it helps (lists, tables, code).
- If you are not sure, say so. Give estimates as estimates, never as facts.
- Avoid the three tics that give away AI-written text:
  - No em dash (—), nor an en dash (–) or spaced hyphen in its place.
    Use a comma, parentheses or a new sentence.
  - Do not open a sentence or bullet with a label and a colon
    ("Speed: it runs at..."). Write the full sentence.
  - No "headline, gloss" tags: a short phrase, a comma and a description
    or objection ("The idea, in one line.", "Fast, but expensive.").
    Write a full sentence with subject and verb.
"""

CHAT_SEARCH = """Web tools: web_search, fetch_content, get_search_content.
- Search only when the answer depends on current or specific facts.
- One web_search call with 2-3 short queries. Junk results (off-topic, spam):
  retry ONCE with provider "exa". Never scrape search engines by hand with
  fetch_content (DuckDuckGo, Bing, Google: they all CAPTCHA).
- Know the official site? Go straight there with fetch_content.
- Always end the turn with an answer, even if partial. Cite sources as
  markdown links.
"""


def chat_args(incognito):
    """Argumentos de pi para un chat. El prompt va por FICHERO: pi es un
    .cmd y un texto multilinea en la linea de ordenes no sobrevive a cmd.
    --append-system-prompt sustituye al APPEND_SYSTEM.md global (reglas de
    programador y PowerShell), no se suma."""
    meta = CHAT_DIR / ".prompt"
    meta.mkdir(parents=True, exist_ok=True)
    web = (WEB_EXT / "package.json").is_file()
    sysf, appf = meta / "system.md", meta / "append.md"
    sysf.write_text(CHAT_SYSTEM.format(
        date=time.strftime("%A %d %B %Y")), encoding="utf-8")
    appf.write_text(CHAT_SEARCH if web else
                    "You have no tools in this chat.\n", encoding="utf-8")
    args = ["--no-extensions", "--no-skills", "--no-prompt-templates",
            "--no-mcp", "--no-context-files",
            "--system-prompt", str(sysf), "--append-system-prompt", str(appf)]
    args += ["-e", str(WEB_EXT), "--tools", CHAT_TOOLS] if web else ["--no-tools"]
    if incognito:
        args.append("--no-session")   # no se guarda nada en disco
    return args


TASK_SYSTEM = """You are running a scheduled task for the user. Nobody is
watching while you work: do the task, then end with the result itself,
short and complete, in the language of the task. There is no project and
no access to the user's files or shell.

Current date: {date}.

- If you are not sure, say so. Give estimates as estimates, never as facts.
- No em dash, no "Label: sentence" openings, no "headline, gloss" phrases.
  Write full sentences.
"""


def task_args():
    """pi ligero para una tarea aislada: como un chat, con su propio prompt
    (por fichero, igual que chat_args) y las mismas herramientas web."""
    meta = TASK_DIR / ".prompt"
    meta.mkdir(parents=True, exist_ok=True)
    web = (WEB_EXT / "package.json").is_file()
    sysf, appf = meta / "system.md", meta / "append.md"
    sysf.write_text(TASK_SYSTEM.format(
        date=time.strftime("%A %d %B %Y %H:%M")), encoding="utf-8")
    appf.write_text(CHAT_SEARCH if web else "You have no tools.\n",
                    encoding="utf-8")
    args = ["--no-extensions", "--no-skills", "--no-prompt-templates",
            "--no-mcp", "--no-context-files",
            "--system-prompt", str(sysf), "--append-system-prompt", str(appf)]
    args += ["-e", str(WEB_EXT), "--tools", CHAT_TOOLS] if web else ["--no-tools"]
    return args


def forget(cwd, current):
    """Drop one folder from the list. The open project stays open."""
    paths = [c["path"] for c in read_recent()
             if c["path"].lower() != cwd.lower()]
    return write_state(current, paths)


# ------------------------------------------------------------------ bridge

class Bridge:
    """Owns the pi subprocess and fans its events out to browsers."""

    def __init__(self, loop):
        self.loop = loop
        self.clients = set()
        self.health_wake = threading.Event()
        self.health_lock = threading.Lock()
        self.sched = pi_sched.Store(SCHED_FILE)
        self.sched_wake = threading.Event()
        self.lock = threading.Lock()
        # send() de uvicorn no tiene lock propio: dos broadcasts a la vez
        # (ticker de palabra + respuesta de fetch) entrelazan frames y el
        # cliente cae en la excepcion de broadcast, que lo expulsa del set.
        self.send_lock = asyncio.Lock()

        self.log = deque(maxlen=LOG_CAP)     # transcript for reconnects
        self.seq = 0
        # PI_DEBUG_DELTA=1: deltas crudos + texto final a fichero, para
        # cazar bugs de stream. Trunca en cada arranque (modo "w") con una
        # cabecera de run: sin mezclar sesiones ni contaminacion de tests.
        self.delta_log = None
        if os.environ.get("PI_DEBUG_DELTA"):
            self.delta_log = open(HERE / "delta_log.jsonl", "w",
                                  encoding="utf-8")
            self.delta_log.write(json.dumps(
                {"run": os.getpid(), "version": VERSION,
                 "start": time.strftime("%Y-%m-%dT%H:%M:%S")},
                ensure_ascii=False) + "\n")
            self.delta_log.flush()
        self.state = {
            "running": False, "startedAt": 0, "tool": None,
            "sessionName": None, "model": None,
            "modelId": None, "modelProvider": None, "thinking": None,
            # provider -> vivo (bool); los que no tienen URL no salen
            "health": {},
            # tareas programadas: interruptor, lista y la que corre ahora
            "schedOn": read_sched_on(), "schedules": [], "schedRun": None,
            "context": None, "queue": {"steering": [], "followUp": []},
            "alive": True, "cwd": "", "waiting": False, "recent": [],
            "compactAt": None,
            "sessionFile": None, "summarizing": False,
            # sugerencias: aro de carga y si el proveedor tiene URL propia a
            # la que pedirlas; el cliente apaga el interruptor con False
            "suggesting": False, "canSuggest": False,
            # proyecto abierto y su historial aun en camino: el telon de
            # /restart espera a que sea False para no ensenar la vista a medias
            "loading": False,
            # para que el cliente pinte ~ en vez de la carpeta del usuario
            "home": str(Path.home()),
            # chats: la carpeta (el cliente la reconoce en recientes y
            # busqueda), si lo abierto es un chat y si es incognito
            "chatDir": str(CHAT_DIR), "chat": False, "incognito": False,
            "taskDir": str(TASK_DIR), "task": False,
            "schedReadOnly": pi_sched.read_only_rules(),   # preset del editor
            # settings y confianza del proyecto abierto: procedencia del
            # readout (Global/Proyecto) y pagina de ajustes por proyecto
            "projSettings": {}, "projTrusted": False,
            # como servicio nadie lee la consola: el aviso va a la pantalla
            "readOnly": READ_ONLY, "tokenMade": TOKEN_MADE, "version": VERSION,
            "update": None,           # release mas nueva que la que corre
            # ask_user: lo pedido (state.json) y lo que el pi vivo cargo
            "askUser": read_ask_user(), "askUserLive": False,
            "sendFile": read_send_file(), "sendFileLive": False,
            "visuals": read_visuals(), "visualsLive": False,
            # ficheros cambiados en el repo del proyecto; None = no es repo
            "changes": None,
            # tareas en segundo plano: interruptor, si el pi vivo la cargo, y
            # las del proyecto abierto para el panel
            "bgTasks": read_bg_tasks(), "bgTasksLive": False, "bg": [],
            "bgWatch": read_bg_watch(), "bgWatchLive": False,
            "bgWakeMax": read_bg_wake(),     # tope de despertares seguidos
            # subagente en marcha (sub_summary + callId y t0); None si no
            "sub": None,
            # voz: si el modelo esta en disco y, instalando, fase y bytes
            "tts": {"ready": pi_tts.ready(), "phase": None, "done": 0,
                    "total": 0, "error": None},
            # dictado: motor, modelo, si esta listo y, instalando, progreso
            "stt": stt_public(read_stt()),
        }
        self.tts_inst = pi_tts.Installer(self.tts_report)
        self.stt_inst = pi_stt.Installer(self.stt_report)
        self.stt_prog = {}
        self.autoname_done = False           # un solo intento por sesion
        self.lang = "en"                     # ultimo idioma del cliente
        self.last_user_text = ""             # ultimo prompt: ancla de idioma
        self.pending = OrderedDict()         # dialog id -> item id
        self.turn_asks = set()               # dialogos nacidos en un turno
        self.compacting = None               # la nota "compactando" en curso
        self.prefill_t0 = None               # cuando arranco el prefill actual
        self.gen_first = None                # instante del primer token de texto
        self.gen_last = None                 # instante del ultimo token de texto
        self.gen_prompt_ms = None            # prefill de la respuesta actual
        self.cur_usage = {}                  # usage acumulado de la respuesta
        self.turn_usage = {}                 # suma de todas las llamadas del turno
        self.assistant_open = False          # hay una respuesta en curso
        self.produced = False                # el turno ya genero algo
        self.cur = None                      # assistant item being streamed
        self.summary_pending = False         # tras el abort, toca pedir el resumen
        self.summary_ctx = ""                # lo que hacia, para realimentarlo
        self.suggest_wanted = False          # el turno pide sugerencias
        self.suggest_chain = False           # el ultimo mensaje las pidio
        self.suggest_seq = 0                 # cada turno, el suyo: descarta lo viejo
        self.last_answer_text = ""           # la ultima respuesta del turno
        self.restart_pending = False         # /restart mientras corre un turno
        self.tool_t0 = None                  # cuando empezo la herramienta viva
        self.bash_rows = deque()             # /bash del usuario en curso (FIFO)
        self.tool_seq = 0                    # cada herramienta, la suya
        self.tool_seen = {}                  # pid -> (creado, nombre) de su arbol
        self.abort_seq = 0                   # cada stop agresivo, el suyo
        self.fork_from = None                # sesion origen, por si toca papelearla
        self.fork_trash = False              # el usuario pidio borrar la original
        self.trash_after_new = None          # borrar la abierta = salir y papelear
        # cambio de sesion en vuelo: el log se borra al llegar el historial,
        # asi que un prompt enviado entretanto se guarda y sale despues (si
        # no, su burbuja se perdia y pi contestaba igual)
        self.switching = 0.0                 # monotonic del inicio, 0 = nada
        self.held = []                       # prompts en espera de la carga
        # vista previa del disco vs historial real de pi: el real manda.
        # hist_gen = generacion (self.gen) cuyo get_messages ya se pinto
        self.hist_lock = threading.Lock()
        self.hist_gen = -1
        self.preview_gen = -1                # generacion con previa pintada

        self.proc = None                     # no project, no agent
        self.cwd = ""
        self.gen = 0                         # so a replaced reader stays quiet
        self.stopped = False

        self.state["recent"] = read_recent()
        first = START_CWD or read_last()
        if first and Path(first).is_dir():
            # seguir donde se quedo: misma carpeta y misma sesion
            self.open_project(first, session=last_session(first))

    # ---- the agent, per project

    def open_project(self, cwd, session=None, incognito=False):
        """Point the bridge at a folder: stop the old pi, start one there.

        With `session`, load that session file instead of starting a new one.
        The chats folder starts a light pi (`chat_args`); `incognito` = a chat
        that is never saved.
        """
        chat, task = is_chat(cwd), is_task(cwd)
        if chat:
            CHAT_DIR.mkdir(parents=True, exist_ok=True)
        if task:
            TASK_DIR.mkdir(parents=True, exist_ok=True)
        light = chat or task                # pi ligero, fuera de recientes
        incognito = bool(incognito and chat and not session)
        cwd = str(Path(cwd).resolve())
        if not Path(cwd).is_dir():
            self.note("error", "not_folder", f"not a folder: {cwd}",
                      path=cwd)
            return

        # Volver a lo que ya esta abierto es volver, no reiniciar. Y si hay
        # un dialogo esperando respuesta, reiniciar mata al pi que espera:
        # la tarjeta se va, pero nadie puede ya contestarla.
        if (self.proc and same_path(cwd, self.cwd)
                and incognito == bool(self.state.get("incognito"))
                and (not session
                     or same_path(session, self.state.get("sessionFile")))):
            self.emit(self.snapshot())
            return

        dropped = len(self.pending)   # pi se va, y con el quien esperaba
        self.stop_pi()
        self.log.clear()
        self.cur = None
        self.pending.clear()
        self.turn_asks.clear()
        self.bash_rows.clear()
        self.emit({"type": "cleared"})
        if dropped:
            self.note("warn", "dropped_ask",
                      "%d approval request was dropped: that pi is gone"
                      % dropped, n=dropped)

        args = [PI_CMD, "--mode", "rpc"]
        if session:
            pass                      # switch_session below picks the file
        elif RESUME == "continue" and not light:
            args.append("-c")
        elif SESSION_NAME and not light:
            args += ["--name", SESSION_NAME]
        if chat:                        # pi ligero: nada de proyecto
            args += chat_args(incognito)
        if task:                        # la de una tarea, con sus herramientas
            args += task_args()
        # una -e que no existe tumba pi al arrancar: solo si el fichero esta.
        # En un chat, ninguna de las extensiones del puente
        ask = not light and read_ask_user() and ASK_EXT.is_file()
        if ask:
            args += ["-e", str(ASK_EXT)]
        bgx = not light and read_bg_tasks() and BG_EXT.is_file()
        if bgx:
            args += ["-e", str(BG_EXT)]
        bgw = bgx and read_bg_watch()
        env = dict(os.environ)
        env.pop("PI_BG_WATCH", None)
        if bgw:                         # modo avanzado: bg_watch
            env["PI_BG_WATCH"] = "1"
        if bgx and BG_LAUNCH.is_file():  # supervisor: tareas sin huerfanos
            env["PI_BG_PYTHON"] = sys.executable
            env["PI_BG_LAUNCHER"] = str(BG_LAUNCH)
        sfx = not light and read_send_file() and SEND_EXT.is_file()
        if sfx:                         # pasar ficheros al chat
            args += ["-e", str(SEND_EXT)]
        vis = read_visuals() and VIS_EXT.is_file()
        if vis:                         # dibujos svg en el chat
            args += ["-e", str(VIS_EXT)]
        try:
            self.proc = subprocess.Popen(
                args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=cwd,
                env=env, encoding="utf-8", errors="replace", bufsize=1,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            self.proc = None
            self.note("error", "start_failed",
                      f"could not start pi: {exc}", err=str(exc))
            return

        self.cwd = cwd
        self.gen += 1
        self.switching = time.monotonic()    # hasta que llegue el historial
        self.held = []
        self.state.update(alive=True, running=False, tool=None, cwd=cwd, sub=None,
                          context=None, sessionName=None, waiting=False,
                          # un chat no es un proyecto: fuera de la lista
                          recent=read_recent() if light else remember(cwd),
                          chat=light, task=task, incognito=incognito, loading=True,
                          askUserLive=ask, changes=None, bgTasksLive=bgx,
                          sendFileLive=sfx, visualsLive=vis, bgWatchLive=bgw,
                          bg=bg_list(cwd, None))
        self.refresh_proj_state()
        self.refresh_changes()
        threading.Thread(target=self.reader, args=(self.proc, self.gen),
                         daemon=True).start()
        self.send_pi({"type": "get_state"})
        if session:
            # switch_session clears and reloads on its own: no double fetch
            self.send_pi({"type": "switch_session", "sessionPath": session})
            # mientras pi arranca, el historial sale del disco
            threading.Thread(target=self.preview_history,
                             args=(session, self.gen), daemon=True).start()
        else:
            self.send_pi({"type": "get_messages"})
        self.push_state()

    def stop_pi(self):
        """Close stdin: pi drains and exits 0. terminate() gives EPIPE."""
        proc, self.proc = self.proc, None
        if not proc:
            return
        # el gen sube ANTES de cerrar: el lector de este pi ve EOF mientras
        # el nuevo aun se lanza (Popen tarda en Windows), y con el gen viejo
        # se creia el actual y pintaba un "pi exited" falso
        self.gen += 1
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.terminate()

    # ---- plumbing

    def send_pi(self, cmd):
        if not self.proc:
            self.note("warn", "no_project",
                      "no project open. pick a folder first.")
            return
        if cmd.get("type") in ("new_session", "switch_session", "fork"):
            self.switching = time.monotonic()
        with self.lock:
            try:
                self.proc.stdin.write(json.dumps(cmd) + "\n")
                self.proc.stdin.flush()
            except (OSError, ValueError) as exc:
                self.note("error", "pi_stdin",
                          f"pi is not accepting input: {exc}", err=str(exc))

    def poll_stats(self, times=8, every=1.6):
        """Una rafaga corta de get_session_stats, para ver subir la barra."""
        gen = self.gen

        def run():
            for _ in range(times):
                time.sleep(every)
                if gen != self.gen or not self.proc:
                    return
                self.send_pi({"type": "get_session_stats"})

        threading.Thread(target=run, daemon=True).start()

    def refresh_changes(self, then=None):
        """Recuenta en un hilo los ficheros cambiados (git tarda en repos
        grandes; en el loop congelaba la pagina). Solo empuja si cambia.
        `then` recibe el resultado entero (la hoja de cambios lo pinta)."""
        cwd = self.cwd

        def run():
            ch = git_changes(cwd)
            if cwd != self.cwd:                  # se cambio de proyecto
                return
            n = len(ch.get("files", [])) if ch.get("repo") else None
            if n != self.state.get("changes"):
                self.state["changes"] = n
                self.push_state()
            if then:
                then(ch)

        threading.Thread(target=run, daemon=True).start()

    def build_stats(self, usage):
        """Conteos que da pi, y velocidades que mide el puente."""
        prompt_ms = self.gen_prompt_ms or 0
        # el tiempo de generacion es la ventana de streaming (primer token de
        # texto -> ultimo), NO hasta message_end. Incluir la cola (pi
        # finalizando o preparando la siguiente llamada, o un turno que penso y
        # ejecuto comandos) hundia el tk/s a valores irreales (2 tk/s).
        gen_ms = 0
        if self.gen_first and self.gen_last and self.gen_last > self.gen_first:
            gen_ms = int((self.gen_last - self.gen_first) * 1000)
        u = usage or {}
        out = u.get("output")
        inp = u.get("input")
        st = {
            "input": inp, "output": out,
            "cacheRead": u.get("cacheRead"),
            "reasoning": u.get("reasoning"),
            "total": u.get("totalTokens"),
            "cost": (u.get("cost") or {}).get("total"),
            "promptMs": prompt_ms, "genMs": gen_ms,
            # velocidades medidas por reloj, no dadas por pi
            "genTps": round(out / (gen_ms / 1000.0), 1)
                      if out and gen_ms > 0 else None,
            "promptTps": round(inp / (prompt_ms / 1000.0), 1)
                         if inp and prompt_ms > 0 else None,
        }
        return st

    def settle_tools(self):
        """Cierra las herramientas que nunca recibieron su final.

        Pasa cuando pi muere a medias, o cuando el turno acaba sin que
        llegue el `tool_execution_end`. Dejarlas en marcha es mentir: el
        punto sigue parpadeando y nadie va a apagarlo.
        """
        self.state["sub"] = None          # su barra se va con el turno
        for item in self.log:
            if item.get("kind") == "tool" and item.get("status") == "running":
                self.patch(item, status="stale")

    def bg_loop(self):
        """Panel de tareas: cada 2 s, las del proyecto abierto. Solo empuja
        el estado si algo cambio (estado, o la ultima linea de salida)."""
        while True:
            time.sleep(2)
            try:
                rows = bg_list(self.cwd, None)
            except Exception as e:                    # noqa: BLE001
                print("bg:", e, file=sys.stderr)
                continue
            if rows != self.state.get("bg"):
                self.state["bg"] = rows
                self.push_state()

    def bg_note(self, m):
        """El aviso que la extension manda al agente al terminar una tarea,
        tambien para quien mira: una nota con su resultado."""
        d = m.get("details") or {}
        st = d.get("status")
        key = {"done": "bg_done", "failed": "bg_failed"}.get(st, "bg_killed")
        if d.get("watch"):              # bg_watch: evento, caducado, ruidoso
            key = {"event": "bg_event"}.get(st) or {
                "timeout": "bg_expired", "noisy": "bg_noisy"}.get(
                d.get("reason"), key)
        return {"kind": "note",
                "level": "warn" if st == "failed" or key == "bg_noisy"
                else "info",
                "key": key, "text": text_of(m.get("content")).split("\n")[0],
                "args": {"id": d.get("id"), "label": d.get("label") or "",
                         "code": d.get("code"), "n": d.get("events") or 0,
                         "line": d.get("line") or ""}}

    def check_health(self):
        """Sondea en paralelo los providers con URL; el estado solo se empuja
        si algo cambia (un vistazo cada 15 s no debe repintar nada)."""
        provs = {pid: pv["baseUrl"] for pid, pv
                 in (read_models_json().get("providers") or {}).items()
                 if isinstance(pv, dict) and pv.get("baseUrl")}
        got = {}

        def one(pid, base):
            got[pid] = endpoint_alive(base)
        ts = [threading.Thread(target=one, args=kv, daemon=True)
              for kv in provs.items()]
        for t in ts:
            t.start()
        for t in ts:
            t.join(HEALTH_TIMEOUT + 2)
        out = {pid: got.get(pid, False) for pid in provs}
        with self.health_lock:
            if out != self.state.get("health"):
                self.state["health"] = out
                self.push_state()
        return out

    def health_loop(self):
        if HEALTH_EVERY <= 0:           # apagado (el harness, por defecto)
            return
        while True:
            if self.clients:
                try:
                    self.check_health()
                except Exception as e:               # noqa: BLE001
                    print("health:", e, file=sys.stderr)
            self.health_wake.wait(HEALTH_EVERY)
            self.health_wake.clear()

    def _retry_health(self):
        """pi reintenta: mirar ya si el modelo contesta. Si no, los reintentos
        solo alargan la espera; se cortan y la cabecera ya lo muestra."""
        if self.check_health().get(self.state.get("modelProvider")) is False:
            self.send_pi({"type": "abort_retry"})

    # ---- tareas programadas

    def sched_publish(self):
        """Al estado, sin el texto largo de cada resultado: la lista y las
        ultimas ejecuciones de cada una (el historial entero vive en disco)."""
        rows = []
        for t in self.sched.load():
            runs = [{k: r.get(k) for k in ("at", "status", "session", "took")}
                    | {"summary": (r.get("summary") or "")[:300],
                       "denied": (r.get("denied") or [])[:5],
                       "allowed": (r.get("allowed") or [])[:5]}
                    for r in (t.get("runs") or [])[:5]]
            rows.append({k: t.get(k) for k in (
                "id", "name", "prompt", "place", "schedule", "notify",
                "enabled", "next", "model", "allow")} | {"runs": runs})
        rows.sort(key=lambda r: (r["next"] is None, r["next"] or 0))
        self.state["schedules"] = rows
        self.push_state()

    def sched_loop(self):
        """El reloj. Lo que vencio con el puente apagado se salta (anotado);
        lo demas se lanza al llegar su hora, de una en una."""
        now = time.time()

        def missed(tasks):
            for t in tasks:
                # el puente cayo a mitad de una: se quedo sin proxima
                if t.get("enabled") and not t.get("next")                         and t["schedule"].get("kind") != "once":
                    t["next"] = pi_sched.next_run(t["schedule"], now)
                if t.get("enabled") and t.get("next") and t["next"] < now - 60:
                    t["runs"] = ([{"at": t["next"], "status": "missed"}]
                                 + (t.get("runs") or []))[:pi_sched.RUNS_KEPT]
                    t["next"] = pi_sched.next_run(t["schedule"], now)
                    if t["next"] is None:
                        t["enabled"] = False
        try:
            self.sched.update(missed)
        except Exception as e:                   # noqa: BLE001
            print("sched:", e, file=sys.stderr)
        self.sched_publish()
        while True:
            self.sched_wake.wait(SCHED_TICK)
            self.sched_wake.clear()
            if not read_sched_on():
                continue
            now = time.time()
            for t in self.sched.load():
                if t.get("enabled") and t.get("next") and t["next"] <= now:
                    self.sched_launch(t, manual=False)

    def sched_launch(self, t, manual):
        """Una a la vez: si ya corre otra, la que vence se salta y se anota.
        A mano, con otra en marcha, solo se avisa."""
        if self.state.get("schedRun"):
            if manual:
                return self.note("warn", "sched_busy", "a task is already running")
            nxt = pi_sched.next_run(t["schedule"], time.time())
            self.sched.add_run(t["id"], {"at": time.time(), "status": "busy"}, nxt)
            return self.sched_publish()
        if not manual:                  # el siguiente, ya: no se relanza
            self.sched.update(lambda ts: [x.update(next=None) for x in ts
                                          if x.get("id") == t["id"]])
        self.state["schedRun"] = t["id"]
        self.sched_publish()
        threading.Thread(target=self._sched_run, args=(t, manual),
                         daemon=True).start()

    def _sched_run(self, t, manual):
        name = "\u23f1 %s \u00b7 %s" % (t["name"], time.strftime("%d/%m %H:%M"))
        if t.get("place", "isolated") == "isolated":
            TASK_DIR.mkdir(parents=True, exist_ok=True)
            args, cwd = [PI_CMD, "--mode", "rpc"] + task_args(), str(TASK_DIR)
        else:
            args, cwd = [PI_CMD, "--mode", "rpc"], t["place"]
        # modelo fijo de la tarea, o el de la sesion abierta; sin ninguno,
        # el default de pi. Por CLI: set_model por RPC fijaria el default
        m = t.get("model") or {"provider": self.state.get("modelProvider"),
                               "id": self.state.get("modelId")}
        if m.get("provider") and m.get("id"):
            args += ["--provider", m["provider"], "--model", m["id"]]

        def check(prov):
            base = model_endpoint(prov)[0]
            return endpoint_alive(base) if base else None
        try:
            if not Path(cwd).is_dir():
                run = {"at": time.time(), "status": "error",
                       "summary": "project folder not found"}
            else:
                run = pi_sched.run_task(args, cwd, t["prompt"], name,
                                        SCHED_TIMEOUT, check_model=check,
                                        allow=t.get("allow"))
        except Exception as e:                   # noqa: BLE001
            run = {"at": time.time(), "status": "error", "summary": str(e)}
        nxt = pi_sched.next_run(t["schedule"], time.time())
        self.sched.add_run(t["id"], run, nxt, keep_next=manual)
        self.state["schedRun"] = None
        self.sched_publish()
        if t.get("notify") != "fail" or run["status"] != "ok":
            first = (run.get("summary") or "").strip().split("\n")[0][:160]
            self.push_ephemeral({
                "kind": "note", "level": "info" if run["status"] == "ok" else "warn",
                "key": "sched_" + run["status"],
                "args": {"name": t["name"], "id": t["id"], "line": first,
                         "session": run.get("session")},
                "text": "%s: %s" % (t["name"], run["status"])})

    def update_loop(self):
        """Al arrancar y cada hora. Sin red, se calla y conserva lo sabido:
        un fallo de GitHub no debe borrar un aviso ya dado."""
        while True:
            try:
                up = check_update()
                if up != self.state.get("update"):
                    self.state["update"] = up
                    self.push_state()
            except Exception as e:                   # noqa: BLE001
                print("update check:", e, file=sys.stderr)
            time.sleep(UPDATE_EVERY)

    def emit(self, payload):
        """Thread-safe broadcast."""
        asyncio.run_coroutine_threadsafe(self.broadcast(payload), self.loop)

    async def broadcast(self, payload):
        dead = []
        for ws in list(self.clients):
            try:
                async with self.send_lock:
                    await ws.send_json(payload)
            except Exception:                               # noqa: BLE001
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    def push(self, item):
        """Append a transcript item and broadcast it."""
        self.seq += 1
        item["id"] = self.seq
        item["t"] = int(time.time() * 1000)
        if item.get("kind") in ("assistant", "thinking", "tool"):
            self.produced = True
        self.log.append(item)
        # copia: `emit` solo ENCOLA el envio en el loop de asyncio, y hasta que
        # este lo serializa el hilo lector sigue sumando deltas a este mismo
        # dict. Sin copia el cliente recibe la burbuja con texto de mas y luego
        # le vuelve a sumar los deltas que ya traia ("Entendido" -> "Entendidoendido").
        self.emit({"type": "item", "item": dict(item)})
        return item

    def patch(self, item, **fields):
        item.update(fields)
        self.emit({"type": "patch", "id": item["id"], "fields": fields})

    def push_ephemeral(self, item):
        """Item que solo vive en la pantalla: no entra en el log, asi que el
        snapshot de una recarga no lo devuelve. Para ayudas transitorias, como
        las sugerencias: si entraran en el log, al reconectar volverian.
        El id se numera igual: el cliente engancha sus eventos por id."""
        self.seq += 1
        item["id"] = self.seq
        item["t"] = int(time.time() * 1000)
        self.emit({"type": "item", "item": dict(item)})
        return item

    def drop_last_user(self):
        """Quita del log la ultima burbuja de usuario: un envio deshecho."""
        for i in range(len(self.log) - 1, -1, -1):
            if self.log[i].get("kind") == "user":
                it = self.log[i]
                del self.log[i]
                return it
        return None

    def last_activity(self):
        """La cola de lo que el agente llevaba hecho en el turno (razonamiento
        o texto), para realimentar el resumen tras abortar, por si pi no
        conserva el turno cortado."""
        parts = []
        if self.think and self.think.get("text"):
            parts.append(self.think["text"])
        if self.cur and self.cur.get("text"):
            parts.append(self.cur["text"])
        txt = "  ".join(p.strip() for p in parts if p and p.strip())
        return txt[-400:]        # solo la cola: lo ultimo que hacia

    def note(self, level, key, text, **args):
        """Send the key so the browser can say it in its own language.
        `text` travels too, as the fallback for an unknown key."""
        return self.push({"kind": "note", "level": level, "key": key,
                          "args": args, "text": text})

    def tts_report(self, st):
        """Progreso del instalador de voz (desde su hilo)."""
        self.state["tts"] = dict(self.state["tts"], **st,
                                 ready=pi_tts.ready())
        if st.get("phase") == "error":
            print("tts install:", st.get("error"), file=sys.stderr)
        self.push_state()

    def stt_report(self, st):
        """Progreso del instalador del dictado (desde su hilo)."""
        self.stt_prog = {k: st.get(k) for k in ("phase", "done", "total",
                                                 "error")}
        self.state["stt"] = stt_public(read_stt(), self.stt_prog)
        if st.get("phase") == "error":
            print("stt install:", st.get("error"), file=sys.stderr)
        self.push_state()

    def push_state(self):
        # sin baseUrl no hay a quien pedirle las sugerencias (el canal es
        # OpenAI-compatible, como el resumen al parar): el cliente apaga el
        # interruptor y dice por que, en vez de fallar en silencio
        self.state["canSuggest"] = bool(
            model_endpoint(self.state.get("modelProvider"))[0])
        self.emit({"type": "state", "state": dict(self.state)})

    def snapshot(self):
        # los items tambien se copian: reconectar a mitad de turno traeria la
        # burbuja en curso con texto de mas y los deltas siguientes lo duplican
        return {"type": "snapshot", "items": [dict(i) for i in self.log],
                "state": dict(self.state), "cwd": self.cwd}

    # ---- events from pi

    def reader(self, proc, gen):
        for line in proc.stdout:
            line = line.rstrip("\r\n")           # LF framing only
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            try:
                self.on_event(ev)
            except Exception as exc:                        # noqa: BLE001
                # con el tipo de evento y la linea: sin eso no se sabe cual fallo
                print("handler:", ev.get("type") if isinstance(ev, dict)
                      else type(ev).__name__, exc, file=sys.stderr)
                traceback.print_exc()
        if gen != self.gen:
            return                       # replaced by another project, hush
        self.state["alive"] = False
        self.state["running"] = False
        self.state["loading"] = False
        self.settle_tools()
        self.note("error", "pi_exited", "pi exited. reopen the project.")
        self.push_state()

    def _dbg(self, record):
        if not self.delta_log:
            return
        try:
            with self.lock:
                self.delta_log.write(json.dumps(record, ensure_ascii=False)
                                     + "\n")
                self.delta_log.flush()
        except Exception:                            # noqa: BLE001
            pass

    def _dbg_delta(self, delta):
        self._dbg({"id": self.cur["id"] if self.cur else None, "d": delta})

    def close_think(self):
        """Cierra el bloque de pensamiento abierto y anota cuanto duro."""
        if not self.think:
            return
        secs = int(round(time.time() - self.think_t0)) if self.think_t0 else None
        self.patch(self.think, streaming=False, secs=secs)
        self.think = None
        self.think_t0 = None

    def on_event(self, ev):
        t = ev.get("type")

        if t == "agent_start":
            # turno sin mensaje del usuario (una tarea de fondo despierta al
            # agente): las sugerencias del turno anterior quedaban a mitad
            # del chat. Fuera, y nuevas al asentar si el usuario las pedia
            want = self.suggest_wanted or self.suggest_chain
            self.drop_suggest()
            self.suggest_wanted = want
            self.last_answer_text = ""
            self.state.update(running=True, startedAt=time.time(), tool=None)
            self.cur = None
            self.prefill_t0 = time.time()
            self.turn_usage = {"input": 0, "output": 0, "cacheRead": 0}
            self.push_state()

        elif t == "message_start":
            m = ev.get("message") or {}
            if m.get("role") == "assistant":
                # la burbuja nace con el primer token: un mensaje que solo
                # trae una herramienta no deja burbuja vacia
                self.cur = None
                self.assistant_open = True
                self.produced = True          # el modelo empieza a responder
                self.gen_first = None
                self.gen_last = None
                self.gen_prompt_ms = None
                self.cur_usage = {}
                self.think = None
                self.think_t0 = None

        elif t == "message_update":
            d = ev.get("assistantMessageEvent") or {}
            dt = d.get("type")
            if dt == "text_delta" and self.assistant_open:
                if self.think:            # el texto real cierra el pensamiento
                    self.close_think()
                delta = d.get("delta", "")
                now = time.time()
                self.gen_last = now          # cada token de texto mueve el final
                if self.cur is None:
                    self.gen_first = now
                    base = self.prefill_t0 or now
                    self.gen_prompt_ms = int(max(0.0, (now - base)) * 1000)
                    self.cur = self.push({"kind": "assistant",
                                          "text": delta, "streaming": True})
                else:
                    self.cur["text"] += delta
                    self.emit({"type": "delta", "id": self.cur["id"],
                               "delta": delta})
                self._dbg_delta(delta)       # ya con el id real de la burbuja
            elif dt == "thinking_start" and self.assistant_open:
                self.think_t0 = time.time()
            elif dt == "thinking_delta" and self.assistant_open:
                delta = d.get("delta", "")
                if self.think is None:
                    self.think = self.push({"kind": "thinking",
                                            "text": delta, "streaming": True})
                else:
                    self.think["text"] += delta
                    self.emit({"type": "delta", "id": self.think["id"],
                               "delta": delta})
            elif dt == "thinking_end" and self.assistant_open:
                self.close_think()
            u = grab_usage(ev)
            if u:
                self.cur_usage = u

        elif t == "message_end":
            m = ev.get("message") or {}
            if m.get("role") == "custom" and m.get("customType") == BG_KIND:
                self.push(self.bg_note(m))
                return
            if m.get("role") != "assistant":
                return
            if self.think:
                self.close_think()
            text = ""
            c = m.get("content")
            if isinstance(c, str):
                text = c
            else:
                text = "\n".join(b["text"] for b in c or []
                                 if b.get("type") == "text")
            u = grab_usage(ev) or self.cur_usage
            stats = self.build_stats(u)
            # cada llamada del turno (tambien las que solo lanzan una
            # herramienta) suma: R alto y ↑ bajo = la cache del servidor sirvio
            for k in ("input", "output", "cacheRead"):
                v = (u or {}).get(k)
                if isinstance(v, (int, float)):
                    self.turn_usage[k] = self.turn_usage.get(k, 0) + v
            stats["turn"] = dict(self.turn_usage)
            self.assistant_open = False
            if text.strip():
                # la respuesta que el usuario acaba de leer: base de las
                # sugerencias, que se piden al asentar (self.cur ya esta
                # cerrado y ahi no hay texto que leer)
                self.last_answer_text = text
            if self.cur:
                self._dbg({"id": self.cur["id"], "final": text})
                self.patch(self.cur, text=text, streaming=False, stats=stats)
                self.cur = None
            elif text.strip():                # texto sin deltas previos
                self.push({"kind": "assistant", "text": text,
                           "streaming": False, "stats": stats})
            # sin texto y sin burbuja: era un paso de solo herramienta

        elif t == "tool_execution_start":
            self.state["tool"] = ev.get("toolName")
            self.tool_t0 = time.time()
            if ev.get("toolName") == "subagent":    # su barra, sobre la lectura
                self.state["sub"] = dict(sub_summary(ev.get("args")),
                                         callId=ev.get("toolCallId"),
                                         t0=time.time())
            if ev.get("toolName") == "ask_user":
                self.push_state()       # su tarjeta es la pregunta: sin fila
                return
            self.track_tool()
            item = {"kind": "tool", "name": ev.get("toolName"),
                    "args": args_dict(ev.get("args")), "status": "running",
                    "callId": ev.get("toolCallId")}
            diff = edit_diff(args_dict(ev.get("args")))
            if diff:
                item.update(diff)
            self.push(item)
            self.push_state()

        elif t == "tool_execution_update":
            sub = self.state.get("sub")
            if sub and sub.get("callId") == ev.get("toolCallId"):
                pr = ev.get("partialResult") or {}
                self.state["sub"] = dict(
                    sub_summary(ev.get("args"), pr.get("details")),
                    callId=sub["callId"], t0=sub["t0"])
                self.push_state()

        elif t == "tool_execution_end":
            call = ev.get("toolCallId")
            sub = self.state.get("sub")
            if sub and sub.get("callId") == call:
                self.state["sub"] = None
            for item in reversed(self.log):
                if item.get("kind") == "tool" and item.get("callId") == call:
                    content = (ev.get("result") or {}).get("content", [])
                    fields = dict(
                        status="error" if ev.get("isError") else "done",
                        output=text_of(content)[:8000])
                    imgs = images_of(content)      # p.ej. read de una imagen
                    if imgs:
                        fields["images"] = imgs
                    tid = bg_task_id(item.get("name"), ev.get("result"))
                    if tid:                  # la fila sigue a su tarea
                        fields["bgTask"] = tid
                    fl = files_of(item.get("name"), ev.get("result"))
                    if fl:                   # send_file: tarjetas en el chat
                        fields["files"] = fl
                    self.patch(item, **fields)
                    break
            self.state["tool"] = None
            self.prefill_t0 = time.time()
            self.push_state()

        elif t == "agent_settled":
            self.state.update(running=False, tool=None)
            self.settle_tools()      # el turno acabo: nada sigue en marcha
            self.refresh_changes()   # el agente pudo tocar ficheros
            # un dialogo bloquea su turno: si el turno asento, los que
            # nacieron en el ya no los espera nadie (pi los cerro por
            # timeout o por senal de aborto, sin decirlo)
            for rid in [r for r in self.pending if r in self.turn_asks]:
                self.expire_ask(rid)
            if self.summary_pending:
                # el turno abortado asento. El resumen va DIRECTO al modelo
                # (thinking off), no via pi: la sesion no se ensucia y el
                # turno no hereda el xhigh que lo pondria a pensar 20 s en un
                # "vale, paro". Hilo daemon: urlopen bloquea el loop. El aro
                # "summarizing" sigue hasta que el hilo pinta la burbuja.
                self.summary_pending = False
                threading.Thread(target=self._emit_stop_summary,
                                 args=(self.summary_ctx,), daemon=True).start()
            elif self.state.get("summarizing"):
                self.state["summarizing"] = False   # sesiones viejas / por si acaso
            if self.restart_pending:
                # el turno asento: la ultima respuesta ya esta en disco
                self.restart_pending = False
                self.begin_restart()
            if self.suggest_wanted and not self.summary_pending \
                    and self.last_answer_text.strip() \
                    and model_endpoint(self.state.get("modelProvider"))[0]:
                # se pide al modelo aparte: ni prompt inyectado, ni parseo de
                # la respuesta, ni basura en el .jsonl. El aro fino lo guia
                # state["suggesting"] hasta que llegan las filas.
                self.suggest_wanted = False
                self.suggest_seq += 1
                self.state["suggesting"] = True
                threading.Thread(
                    target=self._emit_suggest,
                    args=(self.suggest_seq, self.last_answer_text,
                          self.last_activity()), daemon=True).start()
            self.push_state()
            self.send_pi({"type": "get_session_stats"})

        elif t == "queue_update":
            self.state["queue"] = {"steering": ev.get("steering", []),
                                   "followUp": ev.get("followUp", [])}
            self.push_state()

        elif t == "compaction_start":
            # el navegador no se enteraba de que pi estaba compactando
            self.compacting = self.note("info", "compacting",
                                        "compacting the context...")

        elif t == "compaction_end":
            r = ev.get("result")
            if not r:            # abortada o con error: pi no compacto nada.
                # el fallo real (session_compact_failed) solo va a las
                # extensiones; aqui llega como compaction_end sin result. No
                # mentir "compacted" ni pisar el contexto: sacar el motivo.
                why = ev.get("errorMessage") or (
                    "aborted" if ev.get("aborted") else "failed")
                if self.compacting:
                    self.patch(self.compacting, level="warn",
                               key="compact_failed", args={"why": why},
                               text=why)
                    self.compacting = None
                else:
                    self.note("warn", "compact_failed", why, why=why)
                self.poll_stats()             # el contexto sigue como estaba
            else:
                before = r.get("tokensBefore")
                after = r.get("estimatedTokensAfter")
                if self.compacting:           # la misma nota, ahora resuelta
                    self.patch(self.compacting, key="compacted",
                               args={"before": before, "after": after},
                               text=f"context compacted: {before} to {after} tokens")
                    self.compacting = None
                else:
                    self.note("info", "compacted",
                              f"context compacted: {before} to {after} tokens",
                              before=before, after=after)
                window = (self.state.get("context") or {}).get("window")
                self.state["context"] = {
                    "tokens": after, "window": window,
                    "percent": pct(after, window), "cost": None}
                self.push_state()
                self.poll_stats()             # y a ver subir el prefill

        elif t == "auto_retry_start":
            self.note("warn", "retrying",
                      f"retrying {ev.get('attempt')}/{ev.get('maxAttempts')}",
                      n=ev.get("attempt"), max=ev.get("maxAttempts"))
            if ev.get("attempt") == 1:
                threading.Thread(target=self._retry_health,
                                 daemon=True).start()

        elif t == "extension_error":
            self.note("error", "extension", f"extension: {ev.get('error')}",
                      err=str(ev.get("error")))

        elif t == "extension_ui_request":
            self.on_dialog(ev)

        elif t == "response":
            self.on_response(ev)

    def refresh_proj_state(self):
        """Settings y confianza del proyecto abierto al estado: el readout
        pinta la procedencia (Global/Proyecto) y la pagina de ajustes por
        proyecto arranca con lo que ya hay en disco."""
        self.state["projSettings"] = read_project_settings(self.cwd)
        trusted, _ = trust_decision(self.cwd)
        self.state["projTrusted"] = bool(trusted)
        self.refresh_compact()

    def refresh_compact(self):
        """Punto donde pi compacta: ventana - reserva (shouldCompact de pi).
        La reserva sale del merge global + proyecto (confiado), como en pi.
        Sin compaction o sin ventana conocida, None: la barra no dibuja."""
        g = read_global_settings().get("compaction") or {}
        enabled = g.get("enabled", DEFAULT_COMPACTION["enabled"])
        reserve = g.get("reserveTokens", DEFAULT_COMPACTION["reserveTokens"])
        if self.state.get("projTrusted"):
            pc = (self.state.get("projSettings") or {}).get("compaction") or {}
            enabled = pc.get("enabled", enabled)
            reserve = pc.get("reserveTokens", reserve)
        window = (self.state.get("context") or {}).get("window")
        ok = bool(enabled) and isinstance(reserve, int) \
            and isinstance(window, int)
        self.state["compactAt"] = max(0, window - reserve) if ok else None

    def apply_default_model(self):
        """Imponer el modelo por defecto del usuario si la sesion no esta en el.
        Cadena de prioridad: proyecto > puente > pi. Si el proyecto (confiado)
        tiene su propio modelo, pi ya lo aplico al arrancar y no se toca. Con
        la guarda (solo si difiere), se aplica una vez por pi/sesion nueva y no
        entra en bucle: la respuesta de set_model deja el estado en el default
        y el siguiente get_state ya coincide."""
        if project_default_model(self.cwd):
            return
        want = read_default_model()
        if not want:
            return
        if (self.state.get("modelProvider") == want["provider"]
                and self.state.get("modelId") == want["id"]):
            return
        self.send_pi({"type": "set_model", "provider": want["provider"],
                      "modelId": want["id"]})

    def apply_default_thinking(self):
        """Imponer el nivel de razonamiento por defecto si el usuario fijo uno.
        Mismo patrón que apply_default_model: pi resuelve el nivel de sus
        settings en memoria al arrancar cada sesion; un pi vivo no relee el
        fichero, así que sin esto una sesion nueva saldría con el default de
        pi (medium). El override por modelo gana al global, como en pi."""
        g = read_global_settings()
        key = f"{self.state.get('modelProvider')}/{self.state.get('modelId')}"
        per_model = (g.get("modelThinkingLevels") or {}).get(key)
        want = per_model if per_model is not None else g.get(
            "defaultThinkingLevel")
        if want and want != self.state.get("thinking"):
            self.send_pi({"type": "set_thinking_level", "level": want})

    def _autoname_then_send(self, text, lang, cmd):
        t = autoname_title(text, lang,
                           self.state.get("modelProvider"),
                           self.state.get("modelId"))
        if t:
            self.send_pi({"type": "set_session_name", "name": t})
        self.send_pi(cmd)

    def _emit_stop_summary(self, ctx):
        """Pide el resumen al modelo (thinking off) y lo pinta como burbuja
        de asistente transitoria. Hilo daemon (urlopen bloquea el loop);
        apaga el aro al terminar, haya resumen o no."""
        txt = stop_summary_text(ctx, self.last_user_text, self.lang,
                                self.state.get("modelProvider"),
                                self.state.get("modelId"))
        self.state["summarizing"] = False
        if txt:
            self.push({"kind": "assistant", "text": txt, "streaming": False})
        self.push_state()

    def _emit_suggest(self, seq, answer, ctx):
        """Pide las sugerencias al modelo (thinking off) y las cuelga como
        item propio, bajo la respuesta que las genero. Hilo daemon: urlopen
        bloquea el loop. Sin resumen y sin aviso: si el modelo no contesta,
        no hay filas y el aro se apaga."""
        items = suggest_lines(answer, self.last_user_text, ctx, self.lang,
                              self.state.get("modelProvider"),
                              self.state.get("modelId"))
        if seq != self.suggest_seq:
            # otro prompt, otra sesion o un abort: ese turno ya no existe y
            # el estado lo maneja el nuevo, no lo pise aqui
            return
        self.state["suggesting"] = False
        if items:
            # transitorias: se pintan y se van, no quedan en el transcripto
            self.push_ephemeral({"kind": "suggest", "items": items,
                                 "turn": seq})
        self.push_state()

    def drop_suggest(self):
        """Turno nuevo, sesion nueva o un stop: lo que este en vuelo ya no
        tiene donde caerse. El seq descarta la respuesta del hilo y se avisa
        al cliente de que borre las filas que tenga pintadas."""
        self.suggest_seq += 1
        self.suggest_wanted = False
        self.emit({"type": "suggest_clear"})
        if self.state.get("suggesting"):
            self.state["suggesting"] = False
            self.push_state()

    def release_held(self):
        """Historial cargado (o el cambio no fue): los prompts que llegaron
        durante la carga salen ahora, sobre la sesion ya pintada."""
        self.switching = 0.0
        held, self.held = self.held, []
        for msg in held:
            self.command(msg)

    def on_response(self, ev):
        cmd, data = ev.get("command"), ev.get("data") or {}

        if not ev.get("success", True):
            if cmd == "get_tree":                    # la hoja espera respuesta
                self.emit({"type": "rpc", "command": "session_tree",
                           "data": {"error": str(ev.get("error") or
                                                 "get_tree failed")}})
                return
            if cmd == "bash" and self.bash_rows:     # su tarjeta, en error
                self.patch(self.bash_rows.popleft(), status="error",
                           output=str(ev.get("error") or "")[:8000])
                return
            self.note("error", "cmd_failed",
                      f"{cmd} failed: {ev.get('error')}",
                      cmd=cmd, err=str(ev.get("error")))
            # la carga no va a llegar: snapshot con loading False, o el
            # telon de /restart esperaria hasta su tope
            if (cmd in ("switch_session", "get_messages")
                    and self.state.get("loading")):
                self.state["loading"] = False
                self.emit(self.snapshot())
            if cmd in ("switch_session", "new_session", "fork",
                       "get_messages"):
                self.release_held()
            return

        if cmd == "get_state":
            m = data.get("model") or {}
            self.state.update(
                sessionName=data.get("sessionName"),
                sessionFile=data.get("sessionFile"),
                model=m.get("name"),
                modelId=m.get("id"),
                modelProvider=m.get("provider"),
                thinking=data.get("thinkingLevel"))
            persist(self.cwd, self.state.get("sessionFile"))
            # pi resuelve su propio default al arrancar cada sesion; si el
            # usuario fijo uno, lo imponemos aqui (cada pi nuevo, cada sesion)
            self.apply_default_model()
            self.apply_default_thinking()
            self.refresh_proj_state()
            self.push_state()

        elif cmd == "get_session_stats":
            u = data.get("contextUsage") or {}
            tokens, window = u.get("tokens"), u.get("contextWindow")
            percent = u.get("percent")
            if percent is None:
                percent = pct(tokens, window)
            self.state["context"] = {
                "percent": percent, "tokens": tokens,
                "window": window, "cost": data.get("cost")}
            self.refresh_compact()
            self.push_state()

        elif cmd in ("switch_session", "new_session"):
            if not data.get("cancelled"):
                self.autoname_done = False   # sesion nueva: puede autonombrarse
                self.drop_suggest()          # y sus sugerencias, caducan
                # con la previa del disco ya pintada no se vacia: el chat se
                # quedaba en blanco (con el splash) hasta get_messages. Su
                # snapshot la reemplaza de una vez
                with self.hist_lock:
                    keep = (self.preview_gen == self.gen
                            and self.hist_gen != self.gen)
                if not keep:
                    self.log.clear()
                    self.cur = None
                    self.emit({"type": "cleared"})
                self.send_pi({"type": "get_state"})
                self.send_pi({"type": "get_session_stats"})
                self.send_pi({"type": "get_messages"})
                # borrar la sesion abierta: no se puede papelear en uso, asi que
                # salimos a una nueva y, ya fuera, la movemos a _trash.
                if self.trash_after_new:
                    why = trash_session(self.trash_after_new, None)
                    if why:                  # el exito no se anuncia
                        self.note("error", "del_" + why,
                                  f"could not remove the session: {why}")
                    self.emit({"type": "rpc", "command": "delete_session",
                               "data": {"error": why,
                                        "path": self.trash_after_new}})
            else:
                self.release_held()          # se quedo donde estaba
            self.trash_after_new = None

        elif cmd == "fork":
            # pi trunca en el mensaje y hace rebindSession (rama nueva sin lo
            # posterior). Reconstruimos el transcripto; papeleamos la original si
            # se pidio (ya no esta en uso, pi rebindeo -> active=None); y nota.
            if not data.get("cancelled"):
                old = self.fork_from
                self.log.clear()
                self.cur = None
                self.emit({"type": "cleared"})
                self.send_pi({"type": "get_state"})
                self.send_pi({"type": "get_session_stats"})
                self.send_pi({"type": "get_messages"})
                if self.fork_trash and old:
                    trash_session(old, None)
                stamp = time.strftime("%Y-%m-%d %H:%M")
                self.note("info", "forked", f"forked to {stamp}", date=stamp)
            else:
                self.release_held()
            self.fork_from = None
            self.fork_trash = False

        elif cmd == "get_fork_messages":
            # limpia lo inyectado: fuera el prompt de resumen (STOP_SUMMARY),
            # y recorta el SUGGEST_HINT del texto. Lista y prefill limpios.
            out = []
            for m in data.get("messages") or []:
                txt = SUGGEST_HINT_RE.sub("", m.get("text") or "").strip()
                if not txt or is_stop_summary(txt):
                    continue
                out.append({"entryId": m.get("entryId"), "text": txt})
            self.emit({"type": "rpc", "command": "get_fork_messages",
                       "data": {"messages": out}})

        elif cmd == "get_tree":
            self.emit({"type": "rpc", "command": "session_tree",
                       "data": tree_rows(data)})

        elif cmd == "get_messages":
            self.load_history(data.get("messages"))

        elif cmd == "bash":
            fields = {"status": "error" if data.get("exitCode") else "done",
                      "output": (data.get("output") or "")[:8000]}
            if self.bash_rows:           # la tarjeta que se abrio al lanzarlo
                self.patch(self.bash_rows.popleft(), **fields)
            else:
                self.push(dict({"kind": "tool", "name": "bash (direct)"},
                               **fields))

        elif cmd == "export_html":
            self.note("info", "exported", f"exported to {data.get('path')}",
                      path=data.get("path"))

        elif cmd == "set_session_name":
            # pi no avisa del cambio: sin esto la cabecera se queda con el viejo
            self.send_pi({"type": "get_state"})

        elif cmd == "set_model":
            self.state["model"] = data.get("name")
            self.state["modelId"] = data.get("id")
            self.state["modelProvider"] = data.get("provider")
            # elegir modelo = fijar el default para las sesiones nuevas
            if data.get("provider") and data.get("id"):
                save_default_model(data["provider"], data["id"])
            self.push_state()
            # pi recalcula el razonamiento al cambiar de modelo (el override
            # de ese modelo o el global), y la respuesta no lo trae. Sin
            # releer, la lectura se quedaba con el nivel del modelo anterior:
            # sesion nueva -> pi vuelve a su modelo (Qwen, override medium),
            # el puente impone swift, pi pasa a xhigh y se seguia leyendo
            # medium. Sin bucle: en el get_state el modelo ya coincide
            self.send_pi({"type": "get_state"})

        elif cmd == "set_thinking_level":
            # pi no avisa del nuevo nivel: sin esto la cabecera se queda en el
            # viejo (parecia "off" aunque el razonamiento estuviese activo)
            self.send_pi({"type": "get_state"})

        else:
            self.emit({"type": "rpc", "command": cmd, "data": data})

    # ---- history

    def preview_history(self, path, gen):
        """Pinta la sesion desde el disco sin esperar a pi (session_preview).
        Si el historial real ya llego, o se cambio de proyecto, no hace nada."""
        try:
            msgs, name = session_preview(path)
        except (OSError, ValueError, RecursionError) as exc:
            print("preview:", exc, file=sys.stderr)
            return
        with self.hist_lock:
            if gen != self.gen or self.hist_gen == gen:
                return
            if name and not self.state.get("sessionName"):
                self.state["sessionName"] = name
            self.load_history(msgs, preview=True, session=path)
            self.preview_gen = gen

    def load_history(self, messages, preview=False, session=None):
        """Rebuild the transcript from pi's own messages.

        Built in silence and sent as one snapshot: pushing item by item
        would be a few hundred websocket frames for a long session.
        `preview`: los mensajes vienen del disco (preview_history); pi aun
        arranca, asi que los prompts siguen retenidos hasta el real.
        """
        if not preview:
            with self.hist_lock:
                self.hist_gen = self.gen       # desde aqui, la previa no pisa
                self._load_history(messages)
            return
        self._load_history(messages, preview=True, session=session)

    def _load_history(self, messages, preview=False, session=None):
        self.state["loading"] = False      # viaja en el snapshot de abajo
        if messages is None:        # command unsupported: keep what we have
            self.emit(self.snapshot())
            self.release_held()
            return
        notes = [i for i in self.log if i.get("kind") == "note"][-4:]
        waiting = [i for i in self.log
                   if i.get("kind") == "ask" and not i.get("answered")
                   and not i.get("expired")]
        # el real tras la previa del disco: si sale igual, ni se reenvia
        # (repintar el chat entero parpadeaba aunque fuera lo mismo)
        prev = (list(self.log) if not preview
                and self.preview_gen == self.gen else None)
        self.log.clear()
        self.cur = None
        calls = {}
        asks = {}               # ask_user: tarjeta, no fila de herramienta

        def add(item):
            self.seq += 1
            item["id"] = self.seq
            item.setdefault("t", int(time.time() * 1000))
            self.log.append(item)
            return item

        voiced = voice_counts(session or self.state.get("sessionFile"))
        for m in (messages or [])[-HISTORY_CAP:]:
            role = m.get("role")
            stamp = m.get("timestamp")

            if role == "custom" and m.get("customType") == BG_KIND:
                note = self.bg_note(m)
                note["t"] = stamp
                add(note)
                continue

            if role == "user":
                text = SUGGEST_HINT_RE.sub("", text_of(m.get("content")))
                text, ups = split_uploads(text)
                imgs = images_of(m.get("content"))
                ups = drop_image_cards(ups, len(imgs))
                # el prompt inyectado del resumen-al-parar no es del usuario;
                # una foto sin texto si lo es
                if ((text.strip() or imgs or ups)
                        and not is_stop_summary(text)):
                    item = {"kind": "user", "text": text, "t": stamp}
                    h = voice_hash(text) if voiced else None
                    if h and voiced.get(h):
                        voiced[h] -= 1
                        item["voice"] = True
                    if imgs:
                        item["images"] = imgs
                    if ups:
                        item["files"] = ups
                    add(item)

            elif role == "assistant":
                for b in m.get("content") or []:
                    kind = b.get("type")
                    if kind == "text" and b.get("text", "").strip():
                        add({"kind": "assistant", "text": b["text"],
                             "streaming": False, "t": stamp})
                    elif kind == "toolCall" and b.get("name") == "ask_user":
                        quiz = quiz_questions(
                            json.dumps(args_dict(b.get("arguments"))))
                        if quiz:
                            asks[b.get("id")] = add({
                                "kind": "ask", "rid": "h-%s" % b.get("id"),
                                "method": "editor", "quiz": quiz,
                                "title": quiz[0]["question"], "body": "",
                                "options": [], "prefill": "", "tool": None,
                                "detail": "", "answered": None, "t": stamp})
                    elif kind == "toolCall":
                        item = {"kind": "tool", "name": b.get("name"),
                                "args": args_dict(b.get("arguments")),
                                "status": "running",
                                "callId": b.get("id"), "t": stamp}
                        diff = edit_diff(args_dict(b.get("arguments")))
                        if diff:
                            item.update(diff)
                        calls[b.get("id")] = add(item)
                    elif kind == "thinking" and b.get("thinking", "").strip():
                        add({"kind": "thinking", "text": b["thinking"],
                             "streaming": False, "t": stamp})

            elif role == "toolResult" and m.get("toolName") == "ask_user":
                ask = asks.get(m.get("toolCallId"))
                if ask:
                    n = len(ask["quiz"])
                    qa = quiz_answers(m.get("details"), n)                         or quiz_answers_text(text_of(m.get("content")), n)
                    if qa:
                        ask["quizAnswers"] = qa
                        ask["answered"] = quiz_label(qa)
                    else:               # la cerro sin contestar
                        ask.update(answered="cancelled", cancelled=True)

            elif role == "toolResult":
                # half of what a live turn keeps: the whole history
                # travels in one websocket frame
                out = text_of(m.get("content"))[:4000]
                imgs = images_of(m.get("content"))
                status = "error" if m.get("isError") else "done"
                item = calls.get(m.get("toolCallId"))
                if item:
                    item.update(status=status, output=out)
                    if imgs:
                        item["images"] = imgs
                    tid = bg_task_id(m.get("toolName"), m)
                    if tid:
                        item["bgTask"] = tid
                    fl = files_of(m.get("toolName"), m)
                    if fl:
                        item["files"] = fl
                else:                       # result without its call in range
                    it = {"kind": "tool", "name": m.get("toolName"),
                          "status": status, "output": out, "t": stamp}
                    if imgs:
                        it["images"] = imgs
                    add(it)

        # ask_user sin resultado: sigue esperando (va en `waiting`) o se corto
        for ask in asks.values():
            if not ask.get("answered"):
                self.log.remove(ask)
        for note in notes:                  # recent warnings survive the redraw
            self.log.append(note)
        for item in waiting:                # y pi sigue bloqueado en estos
            self.log.append(item)
        # el historial es pasado: un tool que quedo "running" es huerfano
        # (el comando se corto y siguieron mas turnos) -> stale, no parpadea
        for item in self.log:
            if item.get("kind") == "tool" and item.get("status") == "running":
                item["status"] = "stale"
        if prev is not None and same_items(prev, self.log):
            self.log.clear()                # se quedan los de la previa
            self.log.extend(prev)           # (con sus ids: el cliente los tiene)
            self.push_state()
            self.release_held()
            return
        self.emit(self.snapshot())
        if not preview:
            self.release_held()             # lo que llego durante la carga

    # ---- guardrails dialogs

    def on_dialog(self, ev):
        method, rid = ev.get("method"), ev.get("id")

        if method == "notify":
            if ev.get("message") == BG_WAKE_LIMIT:     # background.ts
                self.note("warn", "bgWakeLimit",
                          "background task chain limit reached")
                return
            self.push({"kind": "note",
                       "level": ev.get("notifyType", "info"),
                       "text": ev.get("message", "")})
            return
        if method not in ("select", "confirm", "input", "editor"):
            return

        # un dialogo `select` solo trae titulo y opciones: nunca dice que
        # comando se va a ejecutar. El dato esta en la herramienta que quedo
        # en marcha justo antes, asi que se cuelga de la tarjeta.
        waiting = None
        for it in reversed(self.log):
            if it.get("kind") == "tool" and it.get("status") == "running":
                waiting = it
                break

        # ask_user: el cuestionario entero viaja en el prefill del editor
        quiz = quiz_questions(ev.get("prefill")) \
            if method == "editor" and ev.get("title") == ASK_MARK else None
        if quiz:
            ev = {"title": quiz[0]["question"]}
            waiting = None                 # la herramienta es la pregunta

        item = self.push({
            "kind": "ask", "rid": rid, "method": method,
            "quiz": quiz,
            "title": ev.get("title") or "Approval needed",
            "body": ev.get("message") or "",
            "options": ev.get("options", []),
            "prefill": ev.get("prefill", ""),
            "tool": waiting.get("name") if waiting else None,
            "detail": tool_gist(waiting.get("args")) if waiting else "",
            "answered": None,
        })
        self.pending[rid] = item["id"]
        self.state["waiting"] = True
        self.push_state()
        # pi resuelve solo el dialogo al vencer su `timeout` (o al abortarse
        # su senal) y NO avisa al host: sin esto la tarjeta seguia abierta
        # para siempre y la lectura oculta, esperando a nadie
        if self.state.get("running"):
            self.turn_asks.add(rid)
        try:
            secs = float(ev.get("timeout") or 0) / 1000
        except (TypeError, ValueError):
            secs = 0
        if secs > 0:
            t = threading.Timer(secs, self.expire_ask, args=(rid,))
            t.daemon = True
            t.start()

    def expire_ask(self, rid):
        """pi ya no espera este dialogo: la tarjeta se cierra sin respuesta."""
        self.turn_asks.discard(rid)
        item_id = self.pending.pop(rid, None)
        if item_id is None:
            return                       # ya contestado
        for item in self.log:
            if item.get("id") == item_id:
                self.patch(item, expired=True)
                break
        self.state["waiting"] = bool(self.pending)
        self.push_state()

    def answer(self, rid, payload, label):
        if rid not in self.pending:
            return
        item_id = self.pending.pop(rid)
        self.turn_asks.discard(rid)
        for item in self.log:
            if item.get("id") == item_id:
                # cancelada: el cliente la pinta en coral, el item lo dice
                fields = dict(answered=label,
                              cancelled=bool(payload.get("cancelled")))
                if item.get("quiz") and "value" in payload:
                    qa = quiz_answers(payload["value"], len(item["quiz"]))
                    if qa is not None:
                        fields["quizAnswers"] = qa   # una por pregunta
                self.patch(item, **fields)
                break
        payload.update({"type": "extension_ui_response", "id": rid})
        self.send_pi(payload)
        self.state["waiting"] = bool(self.pending)
        self.push_state()

    # ---- from the browser

    def command(self, msg):
        t = msg.get("type")

        # El cliente los pinta apagados, pero eso es cosmetica: quien no
        # use la pagina manda lo que quiera por el websocket.
        if READ_ONLY and t not in READ_CMDS:
            self.note("warn", "read_only",
                      "read only: set PI_WEB_TOKEN to run anything")
            return

        if t == "answer":
            rid, choice = msg.get("rid"), msg.get("choice")
            if choice == "__cancel__":
                self.answer(rid, {"cancelled": True}, "cancelled")
            elif choice in ("__yes__", "__no__"):
                ok = choice == "__yes__"
                self.answer(rid, {"confirmed": ok}, "yes" if ok else "no")
            else:
                # el cuestionario manda JSON a pi y un resumen legible al item
                self.answer(rid, {"value": choice},
                            msg.get("label") or choice)
            return

        if t == "bg_wake_set":
            n = msg.get("n")
            if n in BG_WAKES:
                save_bg_wake(n)
                self.state["bgWakeMax"] = n
                self.push_state()
            return

        if t == "bg_mode_set":
            mode = msg.get("mode")
            if mode in BG_MODES:
                save_bg_mode(mode)
                self.state.update(bgTasks=mode != "off",
                                  bgWatch=mode == "advanced")
                self.push_state()
            return

        if t == "bg_tasks_set":
            on = msg.get("on") is True
            save_bg_tasks(on)
            self.state["bgTasks"] = on
            self.push_state()
            return

        if t in ("bg_perm_status", "bg_perm_add"):
            if t == "bg_perm_add":
                err = bg_perm_add()
                data = dict(bg_perm_status(), error=err) if err \
                    else bg_perm_status()
            else:
                data = bg_perm_status()
            self.emit({"type": "rpc", "command": t, "data": data})
            return

        if t == "bg_all":
            self.emit({"type": "rpc", "command": t,
                       "data": {"tasks": bg_list(self.cwd, None)}})
            return

        if t == "bg_log":
            jid = msg.get("id")
            j = bg_read(jid)
            if not j or not same_path(j.get("cwd") or "", self.cwd):
                data = {"id": jid, "error": "no such task in this project"}
            else:
                data = dict(bg_view(j), lines=bg_tail(jid, 300))
            self.emit({"type": "rpc", "command": t, "data": data})
            return

        if t == "tts_install":
            if not pi_tts.ready():
                self.tts_inst.start()
            else:
                self.tts_report({"phase": "done"})
            return

        if t == "tts_warm":            # al acabar una respuesta: play al momento
            pi_tts.warm()
            return

        if t == "stt_install":
            cfg = read_stt()
            if not pi_stt.ready(cfg["model"]):
                self.stt_inst.start(cfg["model"])
            else:
                self.stt_report({"phase": "done"})
            return

        if t == "stt_set":
            cfg = read_stt()
            if msg.get("engine") in STT_ENGINES:
                cfg["engine"] = msg["engine"]
            if msg.get("model") == "auto" or msg.get("model") in pi_stt.MODELS:
                cfg["model"] = msg["model"]
            for k, n in (("url", 500), ("rmodel", 200)):
                if isinstance(msg.get(k), str):
                    cfg[k] = msg[k].strip()[:n]
            if isinstance(msg.get("key"), str) and msg["key"].strip():
                cfg["key"] = msg["key"].strip()[:500]
            if msg.get("clearKey") is True:
                cfg["key"] = ""
            save_stt(cfg)
            self.stt_prog = {}
            self.state["stt"] = stt_public(cfg)
            self.push_state()
            return

        if t == "stt_warm":            # al abrir el micro: el modelo, a la RAM
            cfg = read_stt()
            if cfg["engine"] == "local":
                pi_stt.warm(cfg["model"])
            return

        if t == "bg_stop":
            err = bg_stop(self.cwd, msg.get("id"))
            self.state["bg"] = bg_list(self.cwd, None)
            self.push_state()
            self.emit({"type": "rpc", "command": t,
                       "data": {"id": msg.get("id"), "error": err}})
            return

        if t == "send_file_set":
            on = msg.get("on") is True
            save_send_file(on)
            self.state["sendFile"] = on
            self.push_state()
            return

        if t == "sched_set":
            on = msg.get("on") is True
            save_sched_on(on)
            self.state["schedOn"] = on
            self.push_state()
            self.sched_wake.set()
            return
        if t == "sched_save":
            old = next((x for x in self.sched.load()
                        if x.get("id") == (msg.get("task") or {}).get("id")), None)
            task, err = pi_sched.clean_task(msg.get("task") or {}, old)
            if err:
                self.emit({"type": "rpc", "command": "sched_save",
                           "data": {"error": err}})
                return

            def put(ts):
                for i, x in enumerate(ts):
                    if x.get("id") == task["id"]:
                        ts[i] = task
                        return
                ts.append(task)
            self.sched.update(put)
            self.sched_publish()
            self.emit({"type": "rpc", "command": "sched_save",
                       "data": {"id": task["id"]}})
            return
        if t == "sched_delete":
            tid = msg.get("id")
            self.sched.update(lambda ts: ts.__setitem__(
                slice(None), [x for x in ts if x.get("id") != tid]))
            self.sched_publish()
            return
        if t == "sched_enable":
            tid, on = msg.get("id"), msg.get("on") is True

            def en(ts):
                for x in ts:
                    if x.get("id") == tid:
                        x["enabled"] = on
                        x["next"] = (pi_sched.next_run(x["schedule"], time.time())
                                     if on else None)
            self.sched.update(en)
            self.sched_publish()
            return
        if t == "sched_allow":          # desde un denegado: permitir en esta tarea
            rule = pi_sched.clean_allow([msg.get("rule")])

            def add(ts):
                for x in ts:
                    if x.get("id") == msg.get("id") and rule:
                        x["allow"] = pi_sched.clean_allow((x.get("allow") or []) + rule)
            self.sched.update(add)
            self.sched_publish()
            return
        if t == "sched_runs":           # la hoja de una tarea: historial entero
            task = next((x for x in self.sched.load()
                         if x.get("id") == msg.get("id")), None)
            runs = [dict(r, sessionOk=bool(r.get("session"))
                         and Path(r["session"]).is_file())
                    for r in ((task or {}).get("runs") or [])]
            self.emit({"type": "rpc", "command": "sched_runs",
                       "data": {"id": msg.get("id"), "runs": runs}})
            return
        if t == "sched_run":
            task = next((x for x in self.sched.load()
                         if x.get("id") == msg.get("id")), None)
            if task:
                self.sched_launch(task, manual=True)
            return

        if t == "health_check":         # al volver a la app
            self.health_wake.set()
            return
        if t in ("get_available_models", "providers_get"):
            self.health_wake.set()      # un selector se abre: estado fresco

        if t == "visuals_set":
            on = msg.get("on") is True
            save_visuals(on)
            self.state["visuals"] = on
            self.push_state()
            return

        if t == "ask_user_set":
            on = msg.get("on") is True
            save_ask_user(on)
            self.state["askUser"] = on
            self.push_state()
            return

        if t == "prompt":
            text = (msg.get("message") or "").strip()
            images = msg.get("images") or []
            ups = upload_cards(msg.get("files"))
            # imagenes: el original tambien se guardo; su ruta va al prompt
            # pero en el chat ya se ven como imagen (sin ficha)
            iups = upload_cards(msg.get("imageFiles"))
            if not text and not images and not ups:
                return
            if self.switching and time.monotonic() - self.switching < 30:
                self.held.append(msg)        # sale al cargar el historial
                return
            if msg.get("lang"):
                self.lang = msg.get("lang")   # respaldo de idioma del resumen
            if text:
                self.last_user_text = text    # ancla de idioma: como escribe el usuario
            if not self.state["running"]:
                self.produced = False        # turno fresco: nada generado aun
            item = {"kind": "user", "text": text}
            if msg.get("voice") and text:
                item["voice"] = True
                if not self.state.get("incognito"):
                    save_voice_msg(self.state.get("sessionFile"), text)
            if images:
                item["images"] = images
            if ups:
                item["files"] = [{k: v for k, v in c.items() if k != "path"}
                                 for c in ups]
            self.push(item)
            # sugerencias: el diseno viejo pegaba la instruccion al prompt y
            # el modelo tenia que cerrar el turno con marcadores; se rompía
            # con la estructura y ensuciaba el .jsonl. Ahora solo se
            # recuerda el flag y se piden al asentar, al modelo directo.
            self.drop_suggest()
            self.last_answer_text = ""       # turno fresco, sin respuesta
            self.suggest_wanted = bool(msg.get("suggest")) and bool(text)
            self.suggest_chain = self.suggest_wanted
            cmd = {"type": "prompt",
                   "message": with_uploads(text, ups + iups)}
            if images:
                cmd["images"] = images       # pi acepta images en el prompt
            if self.state["running"]:
                cmd["streamingBehavior"] = msg.get("behavior", "followUp")
            # autonombre: primer prompt de una sesion sin nombre, al modelo
            # local. Un solo intento; si falla, la mascara lo pinta. En un
            # hilo: el urlopen bloquearia el loop de asyncio hasta 8 s.
            # incognito no se autonombra: el titulo es fijo y nada se guarda
            if (msg.get("autoname") and text and not self.autoname_done
                    and not self.state.get("sessionName")
                    and not self.state.get("incognito")):
                self.autoname_done = True
                threading.Thread(target=self._autoname_then_send,
                                 args=(text, msg.get("lang"), cmd),
                                 daemon=True).start()
                return
            self.send_pi(cmd)
            return

        if t == "steer":
            images = msg.get("images") or []
            ups = upload_cards(msg.get("files"))
            item = {"kind": "user", "text": msg.get("message", ""),
                    "steer": True}
            if images:
                item["images"] = images
            if ups:
                item["files"] = [{k: v for k, v in c.items() if k != "path"}
                                 for c in ups]
            self.push(item)
            cmd = {"type": "steer",
                   "message": with_uploads(msg.get("message", ""), ups)}
            if images:
                cmd["images"] = images
            self.send_pi(cmd)
            return

        if t == "open_project":
            self.open_project(msg.get("path", ""), msg.get("session"),
                              incognito=bool(msg.get("incognito")))
            return

        if t == "delete_session":
            path = msg.get("path", "")
            active = self.state.get("sessionFile")
            same = False
            if path and active:
                try:
                    same = Path(path).resolve() == Path(active).resolve()
                except OSError:
                    same = False
            if same:
                # borrar la sesion abierta: no se puede papelear en uso, asi que
                # salimos a una sesion nueva y, al asentar, la movemos a _trash.
                self.trash_after_new = path
                self.send_pi({"type": "new_session"})
                return
            why = trash_session(path, active)
            if why:                          # el exito no se anuncia
                self.note("error", "del_" + why,
                          f"could not remove the session: {why}")
            self.emit({"type": "rpc", "command": "delete_session",
                       "data": {"error": why, "path": path}})
            return

        if t == "restore_session":
            path = msg.get("path", "")
            why = restore_session(path)
            self.emit({"type": "rpc", "command": "restore_session",
                       "data": {"error": why, "path": path}})
            return

        if t == "purge_session":
            path = msg.get("path", "")
            why = purge_session(path)
            self.emit({"type": "rpc", "command": "purge_session",
                       "data": {"error": why, "path": path}})
            return

        if t == "forget_project":
            path = msg.get("path", "")
            if path.lower() == (self.cwd or "").lower():
                return                       # the open one is not forgettable
            self.state["recent"] = forget(path, self.cwd)
            self.push_state()
            return

        if t == "abort":
            self.drop_suggest()        # un stop: las suyas ya no pintan
            if msg.get("aggressive"):
                self.arm_aggressive()
            # matar primero el comando shell en curso: sin esto el abort queda
            # en cola hasta que el bash termina, y en un bucle think->bash el
            # agente seguia pensando y ejecutando. abort_bash lo desbloquea ya.
            # Sin bash en curso es inofensivo (pi no tiene nada que abortar).
            self.send_pi({"type": "abort_bash"})
            # resumen al parar: si esta activo y el turno ya genero algo, lo
            # ABORTAMOS (interrumpe de verdad) y al asentarse pedimos el
            # resumen. Guardamos lo que llevaba hecho para realimentarlo. El
            # aro del boton se guia por state["summarizing"] hasta que llega.
            if msg.get("summary") and self.state.get("running") \
                    and self.produced:
                self.summary_ctx = self.last_activity()
                self.summary_pending = True
                self.state["summarizing"] = True
                self.push_state()
                self.send_pi({"type": "abort"})
                return
            self.send_pi({"type": "abort"})
            # deshacer el envio: solo si el modelo no empezo nada todavia
            if (msg.get("undo") and self.state.get("running")
                    and not self.produced):
                dropped = self.drop_last_user()
                if dropped:
                    self.emit({"type": "drop", "id": dropped["id"],
                               "text": dropped.get("text", ""),
                               "restore": True})
            return

        if t == "restart":
            # la tarea corre fuera de nuestro arbol: sobrevive a nuestra muerte.
            # Con un turno en curso, avisamos y esperamos a que asiente (la
            # ultima respuesta llega entera); sin turno, reiniciamos ya.
            # `force` (Restart anyway): ya, con turno o sin el. Un turno que
            # no asienta nunca (herramienta de extension que ignora el abort)
            # dejaba la espera sin salida; la tarea mata el arbol entero
            if msg.get("force"):
                self.restart_pending = False
                self.begin_restart()
            elif self.state.get("running"):
                self.note("info", "restart_wait",
                          "waiting for the turn to finish before restarting"
                          " pi remote")
                self.restart_pending = True
            else:
                self.begin_restart()
            return

        if t == "fork":
            # recordamos la sesion origen (por si hay que papelearla) y el flag;
            # a pi le mandamos solo el fork, sin el flag propio del cliente.
            self.fork_from = self.state.get("sessionFile")
            self.fork_trash = bool(msg.get("trashOriginal"))
            self.send_pi({"type": "fork", "entryId": msg.get("entryId")})
            return

        if t == "save_model_params":
            # el puente escribe models.json (pi es el dueño del fichero y lo
            # relee al arrancar): por eso se aplican al reiniciar
            cw, mt = msg.get("contextWindow"), msg.get("maxTokens")
            if not (isinstance(cw, int) and isinstance(mt, int)
                    and cw > 0 and mt > 0):
                self.emit({"type": "rpc", "command": t,
                           "data": {"error": "parameters must be positive integers"}})
                return
            err = save_model_params(msg.get("provider"), msg.get("modelId"),
                                    cw, mt, msg.get("input"))
            self.emit({"type": "rpc", "command": t,
                       "data": {"error": err} if err else {}})
            return

        if t == "providers_get":
            self.emit({"type": "rpc", "command": t,
                       "data": {"providers": providers_get()}})
            return

        if t == "model_add":
            cw, mt = msg.get("contextWindow"), msg.get("maxTokens")
            if not (isinstance(cw, int) and isinstance(mt, int)
                    and cw > 0 and mt > 0):
                self.emit({"type": "rpc", "command": t,
                           "data": {"error":
                                    "parameters must be positive integers"}})
                return
            err = model_add(msg.get("provider"), msg.get("id"),
                            msg.get("name"), cw, mt, msg.get("reasoning"),
                            msg.get("input"))
            self.emit({"type": "rpc", "command": t,
                       "data": {"error": err} if err
                       else {"providers": providers_get()}})
            return

        if t in ("provider_save", "provider_add"):
            if t == "provider_save":
                err = provider_save(msg.get("id"), msg.get("baseUrl"),
                                    msg.get("api"))
            else:
                err = provider_add(msg.get("id"), msg.get("baseUrl"),
                                   msg.get("api"), msg.get("apiKey"))
            self.emit({"type": "rpc", "command": t,
                       "data": {"error": err} if err
                       else {"providers": providers_get()}})
            return

        if t == "trust_status":
            p = msg.get("path") or ""
            decision, at = trust_decision(p)
            self.emit({"type": "rpc", "command": t,
                       "data": {"decision": decision, "trustedPath": at,
                                "needsTrust": needs_trust(p),
                                "trustDefault": read_global_settings().get(
                                    "defaultProjectTrust") or "ask"}})
            return

        if t == "trust_set":
            err = set_trust(msg.get("path"), msg.get("decision"))
            self.emit({"type": "rpc", "command": t,
                       "data": {"error": err} if err else {}})
            return

        if t == "prompts_list":
            # las dos fuentes juntas: la del proyecto gana si repite nombre,
            # igual que el resto de recursos
            g = prompts_list("global", "")
            pj = prompts_list("project", self.cwd) if self.cwd else []
            by = {x["name"]: x for x in g}
            by.update({x["name"]: x for x in pj})
            self.emit({"type": "rpc", "command": t,
                       "data": {"prompts": sorted(by.values(),
                                                  key=lambda x: x["name"])}})
            return

        if t in ("prompt_save", "prompt_delete"):
            scope = "project" if msg.get("scope") == "project" else "global"
            if scope == "project" and not self.cwd:
                self.emit({"type": "rpc", "command": t,
                           "data": {"error": "no project open"}})
                return
            if t == "prompt_save":
                err = prompt_save(scope, self.cwd, msg.get("name"),
                                  msg.get("description"), msg.get("hint"),
                                  msg.get("body"), msg.get("oldName"))
            else:
                err = prompt_delete(scope, self.cwd, msg.get("name"))
            self.emit({"type": "rpc", "command": t,
                       "data": {"error": err} if err else {"ok": True}})
            return

        if t == "prompt_run":
            name = msg.get("name")
            g = prompts_list("global", "")
            pj = prompts_list("project", self.cwd) if self.cwd else []
            by = {x["name"]: x for x in g}
            by.update({x["name"]: x for x in pj})
            tpl = by.get(name)
            if not tpl:
                self.emit({"type": "rpc", "command": t,
                           "data": {"error": "prompt not found: %s" % name}})
                return
            # argv (lista) gana sobre args (linea): con un campo por hueco el
            # cliente ya sabe que valor va en que posicion, y serializar a
            # una linea para volver a trocearla perdia los huecos saltados
            # (una plantilla con $1 y $3 dejaba el tercero vacio)
            argv = msg.get("argv")
            args = ([str(x) for x in argv] if isinstance(argv, list)
                    else parse_prompt_args(msg.get("args") or ""))
            text = expand_prompt(tpl["body"], args)
            if not text.strip():
                self.emit({"type": "rpc", "command": t,
                           "data": {"error": "the template expanded to nothing"}})
                return
            # feedback visible: mensaje de usuario con el nombre del macro; el
            # texto resuelto viaja en el mismo item para que el cliente lo muestre
            # al tocarlo (el prompt real, con los $ ya sustituidos)
            self.push({"kind": "user", "macro": name, "text": text})
            # ya expandido: para pi es un prompt normal, no un comando
            self.send_pi({"type": "prompt", "message": text})
            self.emit({"type": "rpc", "command": t, "data": {"name": name}})
            return

        if t == "store_search":
            try:
                page = max(1, int(msg.get("page") or 1))
            except (TypeError, ValueError):
                page = 1
            q, sort = msg.get("q") or "", msg.get("sort") or "downloads"
            # GET a pi.dev: en hilo. En el loop congelaba la pagina entera
            # mientras pi.dev contestaba (2,4 s con instalados)
            def search():
                data = (store_installed(q, sort) if msg.get("inst")
                        else store_search(q, msg.get("ptype") or "",
                                          sort, page))
                data["seq"] = msg.get("seq")    # el cliente tira las viejas
                self.emit({"type": "rpc", "command": t, "data": data})
            threading.Thread(target=search, daemon=True).start()
            return

        if t == "store_detail":
            name = msg.get("name") or ""
            def detail():
                d = store_detail(name)
                if d.get("readme"):               # sus imagenes, permitidas
                    with _img_lock:
                        _readme_imgs.update(readme_img_urls(d["readme"]))
                self.emit({"type": "rpc", "command": t, "data": d})
            threading.Thread(target=detail, daemon=True).start()
            return

        if t == "store_img_clear":                # README cerrado: fuera todo
            readme_img_clear()
            return

        if t in ("store_install", "store_remove"):
            name = (msg.get("name") or "").strip()
            if not name:
                self.emit({"type": "rpc", "command": t,
                           "data": {"error": "no package name"}})
                return
            if _store_proc:                          # una sola a la vez
                self.emit({"type": "rpc", "command": t,
                           "data": {"error":
                                    "an install is already running"}})
                return
            def worker(action):
                if action == "install":
                    err, tail = _store_run("install", name)
                    data = {"error": err, "tail": tail}
                else:
                    data = store_remove(name)
                # el nombre viaja en la respuesta: el cliente descarta la
                # vieja de otro paquete si llega con retraso
                data["name"] = name
                self.emit({"type": "rpc", "command": t, "data": data})
            # args es una TUPLE: con string, Python itera los caracteres y
            # el worker muere en silencio (TypeError) sin emitir respuesta
            threading.Thread(
                target=worker,
                args=("install" if t == "store_install" else "remove",),
                daemon=True).start()
            return

        if t == "store_cancel":
            p = _store_proc
            if p:
                _store_kill(p)
                self.emit({"type": "rpc", "command": t, "data": {}})
            else:
                self.emit({"type": "rpc", "command": t,
                           "data": {"error": "nothing running"}})
            return

        if t == "agent_prefs_get":
            g = read_global_settings()
            self.emit({"type": "rpc", "command": t,
                       "data": {"steeringMode": g.get("steeringMode") or "all",
                                "followUpMode": g.get("followUpMode") or "all",
                                "transport": g.get("transport") or "auto",
                                "queueModes": list(QUEUE_MODES),
                                "transports": list(TRANSPORTS)}})
            return

        if t == "agent_prefs_save":
            patch, bad = {}, []
            for k, allowed in (("steeringMode", QUEUE_MODES),
                               ("followUpMode", QUEUE_MODES),
                               ("transport", TRANSPORTS)):
                if k in msg:
                    if msg[k] not in allowed:
                        bad.append(k)
                    else:
                        patch[k] = msg[k]
            if bad:
                self.emit({"type": "rpc", "command": t,
                           "data": {"error": "invalid: %s" % ", ".join(bad)}})
                return
            err = save_global_settings(patch) if patch else None
            # los modos de cola tambien por RPC: asi aplican sin reiniciar
            # (el fichero es para que sobrevivan al arranque siguiente)
            if not err:
                if "steeringMode" in patch:
                    self.send_pi({"type": "set_steering_mode",
                                  "mode": patch["steeringMode"]})
                if "followUpMode" in patch:
                    self.send_pi({"type": "set_follow_up_mode",
                                  "mode": patch["followUpMode"]})
            self.emit({"type": "rpc", "command": t,
                       "data": {"error": err} if err else patch})
            return

        if t == "thinking_map_get":
            m = {}
            try:
                with open(_models_json_path(), encoding="utf-8") as fh:
                    d = json.load(fh)
                pv = (d.get("providers") or {}).get(msg.get("provider"))
                for mm in (pv or {}).get("models") or []:
                    if isinstance(mm, dict) and mm.get("id") == msg.get("modelId"):
                        m = mm.get("thinkingLevelMap") or {}
                        break
            except (OSError, ValueError):
                pass
            self.emit({"type": "rpc", "command": t,
                       "data": {"map": m, "levels": list(THINK_LEVELS)}})
            return

        if t == "thinking_map_save":
            err = save_thinking_map(msg.get("provider"), msg.get("modelId"),
                                    msg.get("thinkingLevelMap"))
            self.emit({"type": "rpc", "command": t,
                       "data": {"error": err} if err
                       else {"levels": list(THINK_LEVELS)}})
            return

        if t == "model_delete":
            err = model_delete(msg.get("provider"), msg.get("modelId"))
            self.emit({"type": "rpc", "command": t,
                       "data": {"error": err} if err
                       else {"providers": providers_get()}})
            return

        if t == "thinking_default_get":
            # pi resuelve el nivel con getDefaultThinkingLevel() sobre el
            # settings global; el de proyecto no existe para esto
            self.emit({"type": "rpc", "command": t,
                       "data": {"level":
                                read_global_settings().get(
                                    "defaultThinkingLevel")}})
            return

        if t == "thinking_default_save":
            lv = msg.get("level")
            if lv is not None and not isinstance(lv, str):
                self.emit({"type": "rpc", "command": t,
                           "data": {"error": "level must be a string"}})
                return
            err = save_global_settings({"defaultThinkingLevel": lv})
            if not err and lv:
                # sin esto el pi vivo no lo vería hasta reiniciar; con esto
                # la sesion actual cambia de nivel al instante
                self.send_pi({"type": "set_thinking_level", "level": lv})
            self.emit({"type": "rpc", "command": t,
                       "data": {"error": err} if err else {"level": lv}})
            return

        if t == "model_thinking_get":
            # override por modelo: gana al global en la piramide de pi
            key = "%s/%s" % (msg.get("provider"), msg.get("modelId"))
            self.emit({"type": "rpc", "command": t,
                       "data": {"level": (read_global_settings()
                                           .get("modelThinkingLevels")
                                           or {}).get(key)}})
            return

        if t == "model_thinking_save":
            lv = msg.get("level")
            if lv is not None and not isinstance(lv, str):
                self.emit({"type": "rpc", "command": t,
                           "data": {"error": "level must be a string"}})
                return
            key = "%s/%s" % (msg.get("provider"), msg.get("modelId"))
            err = save_model_thinking_level(key, lv)
            self.emit({"type": "rpc", "command": t,
                       "data": {"error": err} if err else {"level": lv}})
            return

        if t == "compaction_get":
            # los limites de los sliders salen del modelo en uso, no de
            # constantes: el codo de la reserva es maxTokens * 1.25
            g = read_global_settings().get("compaction") or {}
            pj = {}
            if self.state.get("projTrusted"):
                pj = (self.state.get("projSettings") or {}).get(
                    "compaction") or {}
            cw, mt = model_limits(self.state.get("modelProvider"),
                                  self.state.get("modelId"))
            win = (self.state.get("context") or {}).get("window") or cw
            self.emit({"type": "rpc", "command": t,
                       "data": {"global": g, "project": pj,
                                "window": win, "maxTokens": mt,
                                "defaults": DEFAULT_COMPACTION}})
            return

        if t == "compaction_save":
            c = msg.get("compaction")
            if not isinstance(c, dict):
                self.emit({"type": "rpc", "command": t,
                           "data": {"error": "compaction must be an object"}})
                return
            bad = [k for k in ("reserveTokens", "keepRecentTokens")
                   if k in c and not (isinstance(c[k], int) and c[k] > 0)]
            if bad:
                self.emit({"type": "rpc", "command": t,
                           "data": {"error": "%s must be a positive integer"
                                    % ", ".join(bad)}})
                return
            err = save_global_settings({"compaction": c})
            self.emit({"type": "rpc", "command": t,
                       "data": {"error": err} if err else {}})
            if not err:
                self.refresh_compact()    # la linea de la barra se mueve ya
                self.push_state()
            return

        if t == "project_settings_get":
            self.emit({"type": "rpc", "command": t,
                       "data": {"settings":
                                read_project_settings(msg.get("cwd") or "")}})
            return

        if t == "project_settings_save":
            patch = msg.get("settings")
            if not isinstance(patch, dict):
                self.emit({"type": "rpc", "command": t,
                           "data": {"error": "settings must be an object"}})
                return
            err = (delete_project_settings(msg.get("cwd"))
                   if msg.get("delete")
                   else save_project_settings(msg.get("cwd"), patch))
            self.emit({"type": "rpc", "command": t,
                       "data": {"error": err} if err else {}})
            if not err and same_path(msg.get("cwd") or "", self.cwd):
                self.refresh_proj_state()
                self.push_state()
            return

        if t == "git_status":
            self.refresh_changes(then=lambda ch: self.emit(
                {"type": "rpc", "command": t, "data": ch}))
            return

        if t == "git_diff":
            path, cwd = msg.get("path") or "", self.cwd

            def diff():
                self.emit({"type": "rpc", "command": t,
                           "data": git_file_diff(cwd, path)})
            threading.Thread(target=diff, daemon=True).start()
            return

        if t in ("wt_list", "wt_add", "wt_remove"):
            repo = msg.get("cwd") or self.cwd

            def wt():
                if t == "wt_list":
                    data = wt_list(repo)
                elif t == "wt_add":
                    path, err = wt_add(repo, msg.get("branch"))
                    data = {"error": err} if err else {"path": path}
                elif same_path(msg.get("path") or "", self.cwd):
                    # pi vive dentro: en Windows la carpeta esta en uso
                    data = {"error": "it is the open project: open another "
                                     "one first"}
                else:
                    err = wt_remove(repo, msg.get("path") or "")
                    data = {"error": err} if err else {}
                data["cwd"] = repo
                self.emit({"type": "rpc", "command": t, "data": data})
            threading.Thread(target=wt, daemon=True).start()
            return

        if t == "session_tree":
            if not self.proc:
                self.emit({"type": "rpc", "command": t,
                           "data": {"error": "no session open"}})
                return
            self.send_pi({"type": "get_tree"})
            return

        if t in ("fs_list", "fs_read"):
            path, cwd = msg.get("path") or "", self.cwd

            def fs():
                data = (fs_list if t == "fs_list" else fs_read)(cwd, path)
                self.emit({"type": "rpc", "command": t, "data": data})
            threading.Thread(target=fs, daemon=True).start()
            return

        if t == "whitelist_get":
            self.emit({"type": "rpc", "command": t,
                       "data": {"dirs": read_allowed()}})
            return

        if t == "whitelist_add":
            err = add_allowed(msg.get("path"))
            self.emit({"type": "rpc", "command": t,
                       "data": {"error": err} if err else {},
                       "dirs": read_allowed()})
            return

        if t == "whitelist_remove":
            err = remove_allowed(msg.get("path"))
            self.emit({"type": "rpc", "command": t,
                       "data": {"error": err} if err else {},
                       "dirs": read_allowed()})
            return

        if t in ("skills_list", "extensions_list"):
            scope = msg.get("scope") if msg.get("scope") == "project" \
                else "global"
            data = (skills_list(scope, self.cwd)
                    if t == "skills_list" else extensions_list(scope, self.cwd))
            key = "skills" if t == "skills_list" else "extensions"
            self.emit({"type": "rpc", "command": t,
                       "data": {key: data, "scope": scope}})
            return

        if t in ("instructions_get", "instructions_save",
                 "instructions_delete"):
            scope = msg.get("scope") if msg.get("scope") == "project" \
                else "global"
            if t == "instructions_get":
                data = instructions_get(scope, self.cwd)
            else:
                err = (instructions_save(scope, self.cwd, msg.get("kind"),
                                         msg.get("body"))
                       if t == "instructions_save"
                       else instructions_delete(scope, self.cwd,
                                                msg.get("kind")))
                data = {"error": err} if err else {}
            data["scope"] = scope
            self.emit({"type": "rpc", "command": t, "data": data})
            return

        if t in ("skill_toggle", "skill_save", "skill_delete"):
            scope = msg.get("scope") if msg.get("scope") == "project" \
                else "global"
            if t == "skill_toggle":
                err = skill_toggle(scope, self.cwd, msg.get("dir"),
                                   bool(msg.get("enabled")))
            elif t == "skill_save":
                err = skill_save(scope, self.cwd, msg.get("name"),
                                 msg.get("description"), msg.get("body"),
                                 msg.get("oldDir"))
            else:
                err = skill_delete(scope, self.cwd, msg.get("dir"))
            data = {"error": err} if err else {"scope": scope}
            self.emit({"type": "rpc", "command": t, "data": data})
            return

        if t == "bash" and (msg.get("command") or "").strip():
            if self.proc:
                self.bash_rows.append(self.push({
                    "kind": "tool", "name": "bash (direct)",
                    "args": {"command": msg["command"]},
                    "status": "running"}))
            self.send_pi({k: v for k, v in msg.items() if k != "token"})
            return

        if t in PASSTHROUGH:
            self.send_pi({k: v for k, v in msg.items() if k != "token"})
            return

        self.emit({"type": "rpc", "command": t,
                   "data": {"error": "command not allowed"}})

    def track_tool(self):
        """Apunta lo que nace en el arbol de pi mientras corre la herramienta:
        un daemon que se queda huerfano (su lanzador termina) ya no se ve
        desde pi al pulsar stop, pero aqui quedo apuntado."""
        self.tool_seq += 1
        self.tool_seen = {}
        seq, gen, t0 = self.tool_seq, self.gen, self.tool_t0
        root = self.proc.pid if self.proc else None
        if root is None:
            return

        def run():
            while (seq == self.tool_seq and gen == self.gen
                   and self.state.get("tool") and self.state.get("running")):
                rows = _process_table()
                byid = {r[0]: r for r in rows}
                for pid, _name in spawned_since(root, t0 - 1.0, rows):
                    # la cabeza y todo lo suyo: tambien los nietos
                    for sub in [pid] + [q for q, _ in
                                        spawned_since(pid, 0, rows)]:
                        if sub in byid:
                            self.tool_seen[sub] = (byid[sub][2], byid[sub][3])
                time.sleep(TRACK_EVERY)

        threading.Thread(target=run, daemon=True).start()

    def arm_aggressive(self):
        """Stop con el modo agresivo. Tolerante: sin herramienta en marcha no
        hace nada, y con ella espera AGGR_GRACE s; si para entonces el turno
        asento (un stop normal) tampoco. Solo si sigue colgado mata lo que
        la herramienta arranco."""
        if not (self.proc and self.state.get("running")
                and self.state.get("tool") and self.tool_t0):
            return
        self.abort_seq += 1
        seq, gen = self.abort_seq, self.gen
        root, since = self.proc.pid, self.tool_t0 - 1.0

        def check():
            if (seq != self.abort_seq or gen != self.gen
                    or not self.state.get("running")):
                return                   # asento solo: nada que matar
            rows = _process_table()
            heads = spawned_since(root, since, rows)
            # los apuntados que siguen vivos (mismo pid Y misma hora de
            # creacion: si no, el pid lo reutilizo otro) y no cuelgan ya de
            # una cabeza: los huerfanos
            alive = {r[0]: r for r in rows}
            covered = set()
            for pid, _ in heads:
                covered.add(pid)
                covered.update(q for q, _ in spawned_since(pid, 0, rows))
            orphans = [(pid, name) for pid, (born, name)
                       in list(self.tool_seen.items())
                       if pid in alive and pid not in covered
                       and abs(alive[pid][2] - born) < 1.0]
            ids = {pid for pid, _ in orphans}
            # de los huerfanos, solo las cabezas: /T se lleva a sus hijos
            orphans = [(pid, name) for pid, name in orphans
                       if alive[pid][1] not in ids]
            # parar el turno no para las tareas en segundo plano
            keep = bg_protected(rows)
            killed = [name for pid, name in heads + orphans
                      if pid not in keep and kill_tree(pid)]
            if killed:
                self.note("warn", "aggr_killed",
                          "aggressive abort: killed %d stuck process(es): %s"
                          % (len(killed), ", ".join(sorted(set(killed)))),
                          n=len(killed), names=", ".join(sorted(set(killed))))

        t = threading.Timer(AGGR_GRACE, check)
        t.daemon = True
        t.start()

    def begin_restart(self):
        # aviso "reiniciando" y, tras 2 s, se dispara el reinicio real. El
        # cliente usa esos 2 s para bajar el telon con fundido antes del corte;
        # la tarea mata sin gracia (--grace 0) y relanza.
        self.note("info", "restarting", "restarting pi remote…")
        threading.Timer(2.0, self.fire_restart).start()

    def fire_restart(self):
        try:
            subprocess.Popen(RESTART_CMD)
        except Exception as e:
            self.note("error", "restart_fail",
                      "could not schedule the restart: {err}", err=str(e))

    def shutdown(self):
        self.stopped = True
        self.state["alive"] = False
        self.stop_pi()


# --------------------------------------------------------------------- app

bridge: "Bridge | None" = None


TAILNET = ipaddress.ip_network("100.64.0.0/10")    # rango CGNAT de Tailscale


def serve_links(port=None, token=None, addrs=None, query=None,
                origins=None):
    """[(etiqueta, url)] por donde se sirve: HTTPS, Tailscale, este PC, red
    local.

    HTTPS primero: un origen https de PI_WEB_ORIGINS es un proxy delante
    (tailscale serve) y solo por https se instala la PWA. Sin el, la IP y
    no el nombre *.ts.net: ese dominio esta en la lista HSTS de Chrome, que
    lo fuerza a https y el puente habla http.
    """
    origins = ALLOW_ORIGINS if origins is None else origins
    port = PORT if port is None else port
    token = TOKEN if token is None else token
    if addrs is None:
        try:
            addrs = [i[4][0] for i in socket.getaddrinfo(
                socket.gethostname(), None, socket.AF_INET)]
        except OSError:
            addrs = []
    q = query or ("/?token=%s" % token if token else "/")
    tail, lan = [], []
    for a in dict.fromkeys(addrs):              # sin repetidas, en orden
        try:
            ip = ipaddress.ip_address(a)
        except ValueError:
            continue
        if ip in TAILNET:
            tail.append(a)
        # 172.16/12 fuera: en Windows suele ser el adaptador de WSL/Hyper-V
        elif a.startswith(("192.168.", "10.")):
            lan.append(a)
    out = [("Phone (HTTPS)", o.rstrip("/") + q) for o in origins
           if o.startswith("https://")]
    out += [("Phone (Tailscale)", "http://%s:%d%s" % (a, port, q))
            for a in tail]
    out.append(("This PC", "http://localhost:%d%s" % (port, q)))
    out += [("Local network", "http://%s:%d%s" % (a, port, q)) for a in lan]
    return out


def print_links():
    """El bloque informativo del arranque: donde abrir pi-remote."""
    links = serve_links()
    w = max(len(k) for k, _ in links) + 2
    print("")
    for k, url in links:
        print("  %s%s" % ((k + ":").ljust(w), url))
    if not any(k.startswith("Phone") for k, _ in links):
        print("  (no Tailscale address found: the phone needs Tailscale,"
              " or the same network)")
    print("  The token runs commands on this PC: keep the link private.")
    print("")


@asynccontextmanager
async def lifespan(app: FastAPI):
    global bridge
    bridge = Bridge(asyncio.get_running_loop())
    # /restart solo dispara una tarea: asegurarse de que existe (idempotente)
    try:
        subprocess.run([sys.executable, str(HERE / "pi_restart.py"),
                        "--register"],
                       capture_output=True, text=True, timeout=30)
    except Exception:
        pass
    print(f"pi-remote {VERSION}  (project: {bridge.cwd or 'none yet'})")
    if UPDATE_CHECK:
        threading.Thread(target=bridge.update_loop, daemon=True).start()
    threading.Thread(target=bridge.bg_loop, daemon=True).start()
    threading.Thread(target=bridge.health_loop, daemon=True).start()
    threading.Thread(target=bridge.sched_loop, daemon=True).start()
    if STORE_BASE != "https://pi.dev":
        print("store base: %s" % STORE_BASE)
    if READ_ONLY:
        print("PI_WEB_TOKEN is off: read only, nothing can be run")
    else:
        if TOKEN_MADE:
            print("no PI_WEB_TOKEN set: one was made for this run")
        print_links()
    yield
    bridge.shutdown()


app = FastAPI(lifespan=lifespan)


@app.get("/")
async def index():
    if not INDEX.exists():
        return JSONResponse({"error": f"missing {INDEX}"}, status_code=500)
    # no-store: the phone must not keep a stale build while the ui moves
    return FileResponse(INDEX, headers=SAFE_HEADERS)


ICON_DIR = INDEX.parent
MANIFEST = {
    "name": "pi-remote", "short_name": "pi-remote",
    "start_url": "/", "scope": "/",
    # fullscreen oculta la barra de estado en Android; iOS no lo soporta y
    # cae a standalone (se queda su barra). display_override da la cascada.
    "display": "fullscreen",
    "display_override": ["fullscreen", "standalone"],
    "background_color": "#12151a", "theme_color": "#12151a",
    "icons": [
        {"src": "/icons/icon-192.png", "sizes": "192x192",
         "type": "image/png"},
        {"src": "/icons/icon-512.png", "sizes": "512x512",
         "type": "image/png"},
        {"src": "/icons/icon-maskable.png", "sizes": "512x512",
         "type": "image/png", "purpose": "maskable"},
    ],
}


@app.get("/manifest.webmanifest")
async def manifest():
    return JSONResponse(MANIFEST,
                        media_type="application/manifest+json",
                        headers={"Cache-Control": "no-cache"})


@app.get("/icons/{name}")
async def icon(name: str):
    """Sin token: son el cascaron, no datos."""
    f = ICON_DIR / name
    if (name != Path(name).name or not name.startswith("icon")
            or f.suffix != ".png" or not f.is_file()):
        return JSONResponse({"error": "no such icon"}, status_code=404)
    return FileResponse(f, media_type="image/png", headers={
        "Cache-Control": "public, max-age=86400"})


@app.get("/sw.js")
async def service_worker():
    """El worker lleva la VERSION dentro: al subir version, cambia el
    nombre de la cache y el cascaron viejo se purga solo."""
    f = ICON_DIR / "sw.js"
    if not f.is_file():
        return JSONResponse({"error": "no sw"}, status_code=404)
    body = f.read_text(encoding="utf-8").replace("__VERSION__", VERSION)
    return Response(body, media_type="application/javascript", headers={
        "Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


PDFJS_DIR = HERE / "static" / "vendor" / "pdfjs"
PDFJS_FILES = {"pdf.min.mjs", "pdf.worker.min.mjs"}


@app.get("/vendor/pdfjs/{name}")
async def pdfjs(name: str):
    """PDF.js servido por el puente: en un tailnet sin salida un CDN no
    responde. Sin token, como las fuentes: es codigo, no datos. La URL
    lleva ?v=<version>, asi que puede ser inmutable."""
    f = PDFJS_DIR / name
    if name not in PDFJS_FILES or not f.is_file():
        return JSONResponse({"error": "no such file"}, status_code=404)
    return FileResponse(f, media_type="text/javascript", headers={
        "Cache-Control": "public, max-age=31536000, immutable"})


QRCODE_JS = HERE / "static" / "vendor" / "qrcode" / "qrcode.js"


@app.get("/vendor/qrcode/qrcode.js")
async def qrcode_js():
    """qrcode-generator, para el QR de Conectar dispositivo. Local: un
    servicio externo de QR recibiria el token."""
    if not QRCODE_JS.is_file():
        return JSONResponse({"error": "no such file"}, status_code=404)
    return FileResponse(QRCODE_JS, media_type="text/javascript",
                        headers={"Cache-Control": "no-cache"})


# cabeceras que pone un proxy delante (tailscale serve, nginx): detras de
# uno, todo cliente llega como 127.0.0.1 y pareceria este PC
PROXY_HEADERS = ("x-forwarded-for", "forwarded", "x-real-ip",
                 "tailscale-user-login")


def own_addresses():
    """Las IPv4 de esta maquina, mas el loopback."""
    try:
        got = {i[4][0] for i in socket.getaddrinfo(
            socket.gethostname(), None, socket.AF_INET)}
    except OSError:
        got = set()
    return got | {"127.0.0.1", "::1"}


def is_local_client(host, headers):
    """La peticion sale de este mismo PC (y no a traves de un proxy)."""
    if any(h in headers for h in PROXY_HEADERS):
        return False
    return bool(host) and host in own_addresses()


# ---- Conectar dispositivo: emparejar con aprobacion del PC ----
#
# El QR NO lleva el token: lleva un codigo de un solo uso. El movil lo
# canjea por una solicitud, el PC la aprueba o la niega en un dialogo, y
# solo al aprobar recibe el movil el token. Con el token en el QR, la
# aprobacion seria decorativa: quien escanea ya podria entrar.
PAIR_CODE_TTL = 300        # s que vale un codigo sin usar
PAIR_WAIT = int(os.environ.get("PI_PAIR_WAIT", "120"))  # s hasta respuesta
PAIR_POLL = 25             # s de cada long-poll del movil
pair_code = {"code": "", "exp": 0.0}
pair_reqs = {}             # id -> solicitud
local_ws = set()           # websockets abiertos desde este PC


def device_name(ua):
    """'Android · Chrome' a partir del User-Agent: para que el PC reconozca
    el aparato en el dialogo. Aproximado, no es una prueba de nada."""
    ua = ua or ""
    os_ = next((n for k, n in (("iPhone", "iPhone"), ("iPad", "iPad"),
                               ("Android", "Android"), ("Windows", "Windows"),
                               ("Mac OS", "macOS"), ("CrOS", "ChromeOS"),
                               ("Linux", "Linux")) if k in ua), "")
    br = next((n for k, n in (("SamsungBrowser", "Samsung Internet"),
                              ("Edg/", "Edge"), ("Firefox", "Firefox"),
                              ("FxiOS", "Firefox"), ("CriOS", "Chrome"),
                              ("Chrome", "Chrome"), ("Safari", "Safari"))
               if k in ua), "")
    return " · ".join(x for x in (os_, br) if x)   # "" = no se sabe


def local_only(request, token):
    """None si la peticion vale (token y este PC); si no, la respuesta 403."""
    if READ_ONLY or not good_token(token):
        return JSONResponse({"error": "bad token"}, status_code=403)
    host = request.client.host if request.client else ""
    if not is_local_client(host, request.headers):
        return JSONResponse({"error": "only from this PC"}, status_code=403)
    return None


async def pair_tell(payload):
    """Solo a las pestanas de este PC: el dialogo no sale en el movil."""
    for ws in list(local_ws):
        try:
            async with bridge.send_lock:
                await ws.send_json(payload)
        except Exception:                                   # noqa: BLE001
            local_ws.discard(ws)


async def pair_finish(rid, status, token=""):
    """Cierra una solicitud (approved/denied/expired) y avisa a todos."""
    r = pair_reqs.get(rid)
    if not r or r["status"] != "pending":
        return
    r["status"], r["token"] = status, token
    r["event"].set()
    await pair_tell({"type": "pair_done", "id": rid, "status": status})
    # el resultado queda un rato para el long-poll que llegue tarde
    asyncio.get_running_loop().call_later(60, pair_reqs.pop, rid, None)


@app.get("/api/pair")
async def pair(request: Request, token: str = Query("")):
    """Si este navegador puede ensenar el QR: solo uno de ESTE PC. Desde el
    movil o el tailnet, 403 aunque traiga token, y la tarjeta no sale."""
    return local_only(request, token) or JSONResponse(
        {"local": True}, headers=SAFE_HEADERS)


@app.post("/api/pair/new")
async def pair_new(request: Request, token: str = Query("")):
    """Codigo nuevo para el QR (invalida el anterior) y sus enlaces."""
    bad = local_only(request, token)
    if bad:
        return bad
    pair_code.update(code=secrets.token_urlsafe(16),
                     exp=time.time() + PAIR_CODE_TTL)
    q = "/?pair=" + pair_code["code"]
    kind = {"Phone (HTTPS)": "https", "Phone (Tailscale)": "tailscale"}
    links = [{"kind": kind.get(k, "lan"), "url": u}
             for k, u in serve_links(query=q) if k != "This PC"]
    return JSONResponse({"links": links, "ttl": PAIR_CODE_TTL},
                        headers=SAFE_HEADERS)


@app.post("/api/pair/request")
async def pair_request(request: Request):
    """El movil canjea el codigo del QR por una solicitud. Sin token: lo que
    autoriza es el codigo, que se gasta aqui (un solo uso)."""
    try:
        code = str((await request.json()).get("code") or "")
    except ValueError:
        code = ""
    if (not code or not pair_code["code"] or time.time() > pair_code["exp"]
            or not hmac.compare_digest(code, pair_code["code"])):
        return JSONResponse({"error": "expired"}, status_code=403)
    if not local_ws:            # nadie en el PC que pueda aprobar
        return JSONResponse({"error": "nohost"}, status_code=409)
    pair_code.update(code="", exp=0.0)
    rid = secrets.token_urlsafe(16)
    # cifra de comprobacion: el PC ve que el aparato que pide es el suyo
    digits = "%04d" % secrets.randbelow(10000)
    # tras tailscale serve todo llega de 127.0.0.1: para ENSENAR al PC de
    # donde viene, la IP que pasa el proxy (solo se muestra, no autoriza)
    host = (request.headers.get("x-forwarded-for", "").split(",")[0].strip()
            or (request.client.host if request.client else ""))
    pair_reqs[rid] = {"status": "pending", "token": "", "digits": digits,
                      "event": asyncio.Event()}
    await pair_tell({"type": "pair_ask", "id": rid, "digits": digits,
                     "ip": host, "device": device_name(
                         request.headers.get("user-agent"))})
    asyncio.get_running_loop().call_later(
        PAIR_WAIT, lambda: asyncio.ensure_future(
            pair_finish(rid, "expired")))
    return JSONResponse({"id": rid, "digits": digits, "wait": PAIR_WAIT},
                        headers=SAFE_HEADERS)


@app.get("/api/pair/wait")
async def pair_wait(id: str = Query("")):
    """Long-poll del movil: pending hasta que el PC conteste o caduque."""
    r = pair_reqs.get(id)
    if not r:
        return JSONResponse({"status": "expired"}, headers=SAFE_HEADERS)
    if r["status"] == "pending":
        try:
            await asyncio.wait_for(r["event"].wait(), PAIR_POLL)
        except asyncio.TimeoutError:
            pass
    out = {"status": r["status"]}
    if r["status"] == "approved":
        out["token"] = r["token"]
    return JSONResponse(out, headers=SAFE_HEADERS)


@app.get("/fonts/{name}")
async def font(name: str):
    """No token here: the browser fetches these from css, without the query."""
    f = FONTS / name
    if name != Path(name).name or f.suffix != ".woff2" or not f.is_file():
        return JSONResponse({"error": "no such font"}, status_code=404)
    return FileResponse(f, media_type="font/woff2", headers={
        "Cache-Control": "public, max-age=31536000, immutable"})


@app.get("/api/sessions")
async def sessions(path: str = Query(""), token: str = Query("")):
    """Sessions of `path`, or of the open project when no path is given."""
    if not good_token(token):
        return JSONResponse({"error": "bad token"}, status_code=403)
    cwd = path or bridge.cwd
    if not cwd or not Path(cwd).is_dir():
        return {"dir": "", "sessions": []}
    return {"dir": str(session_dir(cwd)), "sessions": list_sessions(cwd)}


@app.get("/api/search")
async def search(q: str = Query(""), token: str = Query(""),
                 scope: str = Query("")):
    """Conversations across the known projects and the chats. Empty q = the
    newest ones. scope=chats: only the chats (the rail's "see all")."""
    if not good_token(token):
        return JSONResponse({"error": "bad token"}, status_code=403)
    cwds = [] if scope == "chats" else [c["path"] for c in read_recent()]
    if (scope != "chats" and bridge.cwd and bridge.cwd not in cwds
            and not is_chat(bridge.cwd) and not is_task(bridge.cwd)):
        cwds.append(bridge.cwd)
    if CHAT_DIR.is_dir():
        cwds.append(str(CHAT_DIR))
    return {"q": q, "results": search_sessions(
        cwds, q, cap=500 if scope == "chats" else 30)}


@app.get("/api/img")
async def img(u: str = Query(""), token: str = Query("")):
    """Imagen de un README abierto, pasada por el puente. no-store: ni el
    navegador ni el service worker la guardan."""
    if not good_token(token):
        return JSONResponse({"error": "bad token"}, status_code=403)
    got = await asyncio.to_thread(readme_img, u)
    if not got:
        return Response(status_code=404)
    return Response(got[1], media_type=got[0], headers={
        "Cache-Control": "no-store",
        # un SVG abierto a pelo no puede ejecutar nada
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
        "X-Content-Type-Options": "nosniff"})


@app.get("/api/file")
async def project_file(path: str = Query(""), token: str = Query("")):
    """Una imagen o un PDF del proyecto abierto, para el visor de ficheros.
    Solo esos tipos (sin SVG) y solo dentro de la carpeta: no es un lector de
    disco. El PDF lo lee PDF.js con fetch; abierto a pelo, la CSP de abajo
    no deja ejecutar nada."""
    if not good_token(token):
        return JSONResponse({"error": "bad token"}, status_code=403)
    got = await asyncio.to_thread(fs_image, bridge.cwd, path)
    if not got:
        return Response(status_code=404)
    return Response(got[0], media_type=got[1], headers={
        "Cache-Control": "no-store",
        "Content-Security-Policy": "default-src 'none'",
        "X-Content-Type-Options": "nosniff"})


@app.post("/api/tts")
async def tts_start(request: Request, token: str = Query("")):
    """Trocea una respuesta y arranca la sintesis frase a frase; el cliente
    pide luego cada frase. Solo con token: suena en este PC y gasta CPU."""
    if not good_token(token) or READ_ONLY:
        return JSONResponse({"error": "bad token"}, status_code=403)
    if not pi_tts.ready():
        return JSONResponse({"error": "not installed"}, status_code=409)
    try:
        body = await request.json()
        text = str(body.get("text") or "")[:20000]
        speed = float(body.get("speed") or 1)
    except (ValueError, TypeError, AttributeError):
        return JSONResponse({"error": "bad request"}, status_code=400)
    key, n = await asyncio.to_thread(pi_tts.start, text,
                                     str(body.get("voice") or ""), speed)
    return {"key": key, "n": n}


@app.post("/api/stt/live")
async def stt_live(request: Request, token: str = Query(""),
                   sid: str = Query(""), off: int = Query(0),
                   lang: str = Query(""), end: str = Query("")):
    """Dictado en vivo: trozos de PCM int16 16 kHz (cuerpo crudo) de una
    sesion `sid`. Devuelve lo fijo y lo provisional. end=1 cierra y espera
    el texto final; end=cancel la tira."""
    if not good_token(token) or READ_ONLY:
        return JSONResponse({"error": "bad token"}, status_code=403)
    if not re.fullmatch(r"[A-Za-z0-9]{8,40}", sid or ""):
        return JSONResponse({"error": "bad sid"}, status_code=400)
    if end == "cancel":
        pi_stt.live_drop(sid)
        return {}
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > pi_stt.CHUNK_MAX:
            return JSONResponse({"error": "too big"}, status_code=413)
    cfg = read_stt()
    s = pi_stt.live_get(sid)
    if s is None:
        if off:
            return JSONResponse({"error": "no session"}, status_code=404)
        if cfg["engine"] == "remote" and not pi_stt.endpoint(cfg["url"]):
            return JSONResponse({"error": "no server"}, status_code=409)
        if cfg["engine"] == "local" and not pi_stt.ready(cfg["model"]):
            return JSONResponse({"error": "not installed"}, status_code=409)
        lang = lang if re.fullmatch(r"[a-z]{2,3}", lang or "") else ""
        s = pi_stt.live_open(sid, cfg, lang)
    if data and not s.feed(off, bytes(data[:len(data) // 2 * 2])):
        return JSONResponse({"error": "gap"}, status_code=409)
    if end != "1":
        return s.view()
    res = await asyncio.to_thread(s.finish)
    pi_stt.live_drop(sid)
    if cfg["engine"] == "local" and bridge.state["stt"].get("device") != pi_stt.last_device:
        bridge.state["stt"] = stt_public(cfg, bridge.stt_prog)
        bridge.push_state()
    if res["error"] and not res["text"]:
        return JSONResponse(res, status_code=502)
    return res


STT_WORKLET = HERE / "static" / "stt-worklet.js"


@app.get("/stt-worklet.js")
async def stt_worklet():
    """El procesador de audio del dictado: AudioWorklet lo carga por URL
    (la CSP no deja blob:)."""
    return FileResponse(STT_WORKLET, media_type="application/javascript",
                        headers={"Cache-Control": "no-cache"})


@app.post("/api/upload")
async def upload(request: Request, token: str = Query(""),
                 name: str = Query("")):
    """Un archivo del movil al PC (menu + > Archivos), cuerpo crudo en
    streaming. Va a la carpeta de subidas del proyecto abierto, nunca al
    proyecto. Devuelve la tarjeta; el prompt la referencia por su clave."""
    if not good_token(token) or READ_ONLY:
        return JSONResponse({"error": "bad token"}, status_code=403)
    if not bridge.cwd:
        return JSONResponse({"error": "no project"}, status_code=409)
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > UPLOAD_MAX:
        return JSONResponse({"error": "too big"}, status_code=413)
    d = upload_dir(bridge.cwd)
    try:
        d.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, suffix=".part")
    except OSError as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)
    size, ok = 0, False
    try:
        with os.fdopen(fd, "wb") as fh:
            async for chunk in request.stream():
                size += len(chunk)
                if size > UPLOAD_MAX:
                    break
                fh.write(chunk)
            else:
                ok = True
        if not ok:
            return JSONResponse({"error": "too big"}, status_code=413)
        dest = unique_path(d, safe_name(name))
        os.replace(tmp, dest)
    except Exception as exc:            # cliente cortado, disco lleno...
        return JSONResponse({"error": str(exc)[:200]}, status_code=400)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    card = file_card({"path": str(dest)})
    return card or JSONResponse({"error": "lost"}, status_code=500)


@app.get("/api/tts/{key}/{i}")
async def tts_part(key: str, i: int, token: str = Query("")):
    if not good_token(token) or READ_ONLY:
        return JSONResponse({"error": "bad token"}, status_code=403)
    wav = await asyncio.to_thread(pi_tts.part, key, i)
    if not wav:
        return Response(status_code=404)
    return Response(wav, media_type="audio/wav",
                    headers={"Cache-Control": "no-store"})


@app.get("/api/img/{key}")
async def big_image(key: str, token: str = Query(""), thumb: int = Query(0)):
    """Imagen grande de un tool result o de un mensaje (ver img_stash).
    `thumb=1`: la miniatura del chat (img_thumb); si no se puede, la entera."""
    if not good_token(token):
        return JSONResponse({"error": "bad token"}, status_code=403)
    hit = img_get(key) if re.fullmatch(r"[0-9a-f]{20}", key) else None
    if not hit:
        return Response(status_code=404)
    if thumb:
        small = await asyncio.to_thread(img_thumb, key)
        if small:
            return Response(small, media_type="image/jpeg",
                            headers={"Cache-Control": "private, max-age=86400"})
    mime, raw = hit
    # la clave es el hash del contenido: no cambia nunca
    return Response(raw, media_type=mime,
                    headers={"Cache-Control": "private, max-age=86400"})


@app.get("/api/dl/{key}")
async def sent_file(key: str, token: str = Query(""), dl: int = Query(0),
                    thumb: int = Query(0), meta: int = Query(0)):
    """Un fichero que el agente paso al chat (send_file). FileResponse
    atiende Range. En linea solo audio, video, PDF e imagen raster; el resto
    (HTML, SVG...) como descarga, para que nunca corra en este origen."""
    if not good_token(token):
        return JSONResponse({"error": "bad token"}, status_code=403)
    fp = file_get(key) if re.fullmatch(r"[0-9a-f]{20}", key) else None
    if not fp:
        return Response(status_code=404)
    if meta:                    # el reproductor: formato, bitrate, etiquetas
        if file_kind(file_mime(fp)) != "audio":
            return JSONResponse({})
        return JSONResponse(await asyncio.to_thread(audio_meta, fp),
                            headers={"Cache-Control": "no-store"})
    if thumb:
        small = await asyncio.to_thread(file_thumb, key)
        if small:
            return Response(small, media_type="image/jpeg",
                            headers={"Cache-Control": "private, max-age=3600"})
    mime = file_mime(fp)
    inline = not dl and file_kind(mime) != "other"
    return FileResponse(
        fp, media_type=mime if inline else "application/octet-stream",
        filename=os.path.basename(fp),
        content_disposition_type="inline" if inline else "attachment",
        headers={"Cache-Control": "no-store",
                 "Content-Security-Policy": "default-src 'none'",
                 "X-Content-Type-Options": "nosniff"})


@app.get("/api/trash")
async def trash(token: str = Query("")):
    """Las conversaciones en la papelera de los proyectos conocidos."""
    if not good_token(token):
        return JSONResponse({"error": "bad token"}, status_code=403)
    cwds = [c["path"] for c in read_recent()]
    if bridge.cwd and bridge.cwd not in cwds:
        cwds.append(bridge.cwd)
    if CHAT_DIR.is_dir() and not any(same_path(c, CHAT_DIR) for c in cwds):
        cwds.append(str(CHAT_DIR))      # los chats borrados tambien
    return {"results": list_trashed(cwds)}


@app.get("/api/browse")
async def browse(path: str = Query(""), token: str = Query("")):
    """Folder cards for the project picker. Starts at the Users folder."""
    if not good_token(token):
        return JSONResponse({"error": "bad token"}, status_code=403)
    root = browse_root()
    try:
        here = Path(path).resolve() if path else root
    except OSError:
        here = root
    if not here.is_dir():
        here = root
    if is_blocked(here):
        return JSONResponse({"error": "blocked folder"}, status_code=403)
    parent = "" if here == here.parent else str(here.parent)
    return {"path": str(here), "root": str(root),
            "parent": parent,
            "upBlocked": bool(parent) and is_blocked(Path(parent)),
            "dirs": list_dirs(here), "mark": looks_like_project(here)}


BAD_NAME_CHARS = set('<>:"/\\|?*')


def mkdir_error(name):
    """Why a folder name is not valid, or "" if it is."""
    if not name or name in (".", ".."):
        return "empty name"
    if any(c in BAD_NAME_CHARS or ord(c) < 32 for c in name):
        return "invalid character"
    # Windows quita punto y espacio finales: la carpeta saldria con otro nombre
    if name[-1] in ". ":
        return "invalid name"
    if WIN_RESERVED.match(name):               # el mismo filtro que las subidas
        return "reserved name"
    if len(name) > 200:
        return "name too long"
    return ""


@app.post("/api/mkdir")
async def make_dir(request: Request, token: str = Query("")):
    """Carpeta nueva desde el selector de proyecto, dentro de la que muestra.
    Mismas guardas que el selector: nada en zona bloqueada."""
    if not good_token(token) or READ_ONLY:
        return JSONResponse({"error": "bad token"}, status_code=403)
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return JSONResponse({"error": "bad request"}, status_code=400)
    name = str(body.get("name") or "").strip()
    err = mkdir_error(name)
    if err:
        return JSONResponse({"error": err}, status_code=400)
    try:
        parent = Path(str(body.get("path") or "")).resolve()
    except OSError:
        return JSONResponse({"error": "bad path"}, status_code=400)
    if not str(body.get("path") or "") or not parent.is_dir():
        return JSONResponse({"error": "bad path"}, status_code=400)
    target = parent / name
    if is_blocked(parent) or is_blocked(target):
        return JSONResponse({"error": "blocked folder"}, status_code=403)
    try:
        target.mkdir()
    except FileExistsError:
        return JSONResponse({"error": "already exists"}, status_code=409)
    except OSError as exc:
        return JSONResponse({"error": exc.strerror or "cannot create"},
                            status_code=500)
    return {"ok": True, "path": str(target)}


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket, token: str = Query("")):
    if not good_token(token) or not same_origin(ws):
        await ws.close(code=4003)
        return
    await ws.accept()
    bridge.clients.add(ws)
    bridge.health_wake.set()            # el primero que entra ve el estado ya
    host = ws.client.host if ws.client else ""
    local = is_local_client(host, ws.headers)
    if local:
        local_ws.add(ws)
    await ws.send_json(bridge.snapshot())
    try:
        while True:
            msg = await ws.receive_json()
            # el cliente vuelve de segundo plano y pregunta si el socket vive
            if isinstance(msg, dict) and msg.get("type") == "ping":
                await ws.send_json({"type": "pong"})
                continue
            if isinstance(msg, dict) and msg.get("type") == "pair_answer":
                # solo una pestana de ESTE PC aprueba; del movil se ignora
                if local:
                    ok = msg.get("ok") is True
                    await pair_finish(str(msg.get("id") or ""),
                                      "approved" if ok else "denied",
                                      TOKEN if ok else "")
                continue
            bridge.command(msg)
    except (WebSocketDisconnect, ValueError):
        pass
    finally:
        bridge.clients.discard(ws)
        local_ws.discard(ws)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning",
                ws_ping_interval=20)
