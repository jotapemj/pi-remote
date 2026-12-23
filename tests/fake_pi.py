#!/usr/bin/env python3
"""Fake pi --mode rpc. Emits a realistic event stream so the bridges can be
tested without a model. Not part of the project, just a harness."""
import json
import os
import queue
import subprocess
import sys
import threading
import time

# chat_probe: con que argumentos arranco el puente a pi
if os.environ.get("PI_FAKE_ARGV"):
    with open(os.environ["PI_FAKE_ARGV"], "a", encoding="utf-8") as fh:
        fh.write(json.dumps(sys.argv[1:]) + "\n")

def out(o):
    sys.stdout.write(json.dumps(o) + "\n")
    sys.stdout.flush()

# /bash en cola serial: dos comandos seguidos responden en el orden pedido.
# Un hilo por comando se pisa y el FIFO de la tarjeta los empareja al reves
BASH_Q = queue.Queue()

def bash_worker():
    while True:
        c, dt = BASH_Q.get()
        time.sleep(dt)
        out({"type": "response", "command": "bash", "success": True,
             "data": {"output": "$ %s\nhecho" % c,
                      "exitCode": 1 if "fail" in c else 0}})

threading.Thread(target=bash_worker, daemon=True).start()

USAGE = {"input": 12000, "output": 240, "cacheRead": 0, "cacheWrite": 0,
         "reasoning": 30, "totalTokens": 12270, "cost": {"total": 0}}

PNG_B64 = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR42mP8"
           "z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")

def say(chunks, final):
    out({"type": "message_start",
         "message": {"role": "assistant", "content": []}})
    time.sleep(0.3)
    for c in chunks:
        time.sleep(0.1)
        out({"type": "message_update", "usage": {},
             "assistantMessageEvent": {"type": "text_delta",
                                       "contentIndex": 0, "delta": c}})
    out({"type": "message_end", "message": {
        "role": "assistant",
        "content": [{"type": "text", "text": final}], "usage": USAGE}})

def tool_only(call, name, args):
    """Un paso que solo lanza una herramienta: mensaje de asistente sin
    texto, envolviendo la llamada. Es el que dejaba burbuja vacia."""
    out({"type": "message_start",
         "message": {"role": "assistant", "content": []}})
    out({"type": "tool_execution_start", "toolCallId": call,
         "toolName": name, "args": args})
    time.sleep(0.15)
    out({"type": "tool_execution_end", "toolCallId": call, "toolName": name,
         "result": {"content": [{"type": "text", "text": "ok"}]},
         "isError": False})
    out({"type": "message_end", "message": {
        "role": "assistant",
        "content": [{"type": "toolCall", "id": call, "name": name}],
        "usage": USAGE}})

def multi_turn():
    out({"type": "agent_start"})
    say(["Verifico ", "cuando cambio."], "Verifico cuando cambio.")
    for i in range(3):
        tool_only("m%d" % i, "ctx_execute",
                  {"code": "import subprocess, os  # paso %d" % i})
    say(["Listo, ", "era static."], "Listo, era static.")
    out({"type": "agent_end", "messages": [], "willRetry": False})
    out({"type": "agent_settled"})

def think_turn():
    """Un turno que razona antes de hablar: thinking_start/delta/end y luego
    el texto. El puente debe volverlo un item plegable con su duracion."""
    out({"type": "agent_start"})
    out({"type": "message_start",
         "message": {"role": "assistant", "content": []}})
    out({"type": "message_update", "usage": {},
         "assistantMessageEvent": {"type": "thinking_start", "contentIndex": 0}})
    reason = ["El usuario ", "pregunta algo. ", "Reviso y decido."]
    for c in reason:
        time.sleep(0.1)
        out({"type": "message_update", "usage": {},
             "assistantMessageEvent": {"type": "thinking_delta",
                                       "contentIndex": 0, "delta": c}})
    full = "".join(reason)
    out({"type": "message_update", "usage": {},
         "assistantMessageEvent": {"type": "thinking_end",
                                   "contentIndex": 0, "content": full}})
    for c in ["La ", "respuesta clara."]:
        time.sleep(0.1)
        out({"type": "message_update", "usage": {},
             "assistantMessageEvent": {"type": "text_delta",
                                       "contentIndex": 1, "delta": c}})
    out({"type": "message_end", "message": {
        "role": "assistant",
        "content": [{"type": "thinking", "thinking": full},
                    {"type": "text", "text": "La respuesta clara."}],
        "usage": USAGE}})
    out({"type": "agent_end", "messages": [], "willRetry": False})
    out({"type": "agent_settled"})


ABORT = threading.Event()


def stoppable_turn():
    """Piensa despacio (~3 s). Si llega abort, para EN SECO sin generar texto
    (agent_settled y fuera): asi el puente puede pedir el resumen aparte. Si
    termina el pensamiento, cierra con 'Listo.'."""
    out({"type": "agent_start"})
    out({"type": "message_start",
         "message": {"role": "assistant", "content": []}})
    out({"type": "message_update", "usage": {},
         "assistantMessageEvent": {"type": "thinking_start", "contentIndex": 0}})
    full = ""
    for _ in range(60):
        if ABORT.is_set():
            out({"type": "agent_settled"})       # interrumpido: sin texto
            return
        c = "reviso. "
        full += c
        out({"type": "message_update", "usage": {},
             "assistantMessageEvent": {"type": "thinking_delta",
                                       "contentIndex": 0, "delta": c}})
        time.sleep(0.05)
    out({"type": "message_update", "usage": {},
         "assistantMessageEvent": {"type": "thinking_end",
                                   "contentIndex": 0, "content": full}})
    out({"type": "message_update", "usage": {},
         "assistantMessageEvent": {"type": "text_delta",
                                   "contentIndex": 1, "delta": "Listo."}})
    out({"type": "message_end", "message": {
        "role": "assistant",
        "content": [{"type": "thinking", "thinking": full},
                    {"type": "text", "text": "Listo."}],
        "usage": USAGE}})
    out({"type": "agent_end", "messages": [], "willRetry": False})
    out({"type": "agent_settled"})


def summary_turn():
    """El resumen al parar: el puente lo pide con un prompt tras abortar. Una
    sola linea: confirmacion + estaba + lo que hacia."""
    out({"type": "agent_start"})
    say(["Vale, paro. Estaba revisando la configuracion del proyecto."],
        "Vale, paro. Estaba revisando la configuracion del proyecto.")
    out({"type": "agent_end", "messages": [], "willRetry": False})
    out({"type": "agent_settled"})


def slow_turn(text):
    """Arranca el turno pero se demora antes de generar: es la ventana para
    deshacer el envio. Si llega abort en esa pausa, para sin generar nada."""
    out({"type": "agent_start"})
    for _ in range(40):                  # ~2 s de margen, revisando el abort
        if ABORT.is_set():
            out({"type": "agent_settled"})
            return
        time.sleep(0.05)
    say(["Ya ", "voy."], "Ya voy.")
    out({"type": "agent_end", "messages": [], "willRetry": False})
    out({"type": "agent_settled"})


def image_turn(nimg):
    """Confirma cuantas imagenes llegaron: prueba el passthrough del puente."""
    plural = "es" if nimg != 1 else ""
    out({"type": "agent_start"})
    say(["Veo ", "%d imagen%s." % (nimg, plural)],
        "Veo %d imagen%s." % (nimg, plural))
    out({"type": "agent_end", "messages": [], "willRetry": False})
    out({"type": "agent_settled"})


def big_png_b64(w=1000, h=700):
    """PNG de ruido (no comprime): ~2.8 MB en base64, sobre IMG_CAP. Como
    la captura de 1280x960 de JP que el puente tiraba."""
    import base64, struct, zlib
    raw = b"".join(b"\x00" + os.urandom(w * 3) for _ in range(h))
    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 1)) + chunk(b"IEND", b""))
    return base64.b64encode(png).decode()


def readimg_turn(big=False):
    """Una herramienta `read` que devuelve una imagen: prueba que el puente
    reenvia el ImageContent del tool result al cliente."""
    call = "cimg"
    out({"type": "agent_start"})
    out({"type": "message_start",
         "message": {"role": "assistant", "content": []}})
    out({"type": "tool_execution_start", "toolCallId": call,
         "toolName": "read", "args": {"path": "shot.png"}})
    time.sleep(0.15)
    out({"type": "tool_execution_end", "toolCallId": call, "toolName": "read",
         "result": {"content": [
             {"type": "text", "text": "Read image file [image/png]"},
             {"type": "image", "data": big_png_b64() if big else PNG_B64,
              "mimeType": "image/png"}]},
         "isError": False})
    out({"type": "message_end", "message": {
        "role": "assistant",
        "content": [{"type": "toolCall", "id": call, "name": "read"}],
        "usage": USAGE}})
    out({"type": "agent_end", "messages": [], "willRetry": False})
    out({"type": "agent_settled"})


def tool_turn(text):
    """Una herramienta que lanza un proceso hijo. `hangtool` IGNORA el abort
    (como ctx_execute de context-mode: pi espera a que el proceso acabe);
    `slowtool` lo respeta y mata su hijo al instante. El PID del hijo sale en
    los args para que el probe compruebe si sigue vivo."""
    hang = "hangtool" in text
    ABORT.clear()
    out({"type": "agent_start"})
    child = subprocess.Popen([sys.executable, "-c",
                              "import time; time.sleep(90)"])
    out({"type": "tool_execution_start", "toolCallId": "k1",
         "toolName": "ctx_execute" if hang else "slow_tool",
         "args": {"language": "shell", "code": "gradlew", "pid": child.pid}})
    while child.poll() is None:
        if not hang and ABORT.is_set():
            child.kill()
            break
        time.sleep(0.05)
    child.wait()
    out({"type": "tool_execution_end", "toolCallId": "k1",
         "toolName": "ctx_execute" if hang else "slow_tool",
         "result": {"content": [{"type": "text", "text": "ended"}]},
         "isError": True})
    out({"type": "agent_end", "messages": [], "willRetry": False})
    out({"type": "agent_settled"})


# el caso de Fision tal cual: un hijo con la salida entubada (la shell de
# ctx_execute) lanza un nieto (el daemon de Gradle) que HEREDA esa tuberia y
# el hijo termina (el cliente gradlew). El nieto queda huerfano y la tuberia
# sigue abierta: leer hasta EOF no vuelve mientras el nieto viva
ORPHAN_CHILD = (
    "import subprocess, sys, time\n"
    "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(90)'],"
    " stdout=sys.stdout)\n"
    "print(g.pid, flush=True)\n"
    "time.sleep(2)\n")


def orphan_turn():
    ABORT.clear()
    out({"type": "agent_start"})
    child = subprocess.Popen([sys.executable, "-c", ORPHAN_CHILD],
                             stdout=subprocess.PIPE)
    gpid = int(child.stdout.readline())
    out({"type": "tool_execution_start", "toolCallId": "o1",
         "toolName": "ctx_execute",
         "args": {"language": "shell", "code": "gradlew",
                  "pid": child.pid, "gpid": gpid}})
    child.stdout.read()                  # EOF: solo cuando muere el nieto
    child.wait()
    out({"type": "tool_execution_end", "toolCallId": "o1",
         "toolName": "ctx_execute",
         "result": {"content": [{"type": "text", "text": "ended"}]},
         "isError": True})
    out({"type": "agent_end", "messages": [], "willRetry": False})
    out({"type": "agent_settled"})


RETRY_ABORT = threading.Event()


def retry_turn():
    """Como pi con el modelo caido: auto_retry_start con espera creciente
    hasta 3; abort_retry lo corta y acaba con el error."""
    RETRY_ABORT.clear()
    out({"type": "agent_start"})
    for n in (1, 2, 3):
        out({"type": "auto_retry_start", "attempt": n, "maxAttempts": 3,
             "delayMs": 2000, "errorMessage": "fetch failed"})
        if RETRY_ABORT.wait(2):
            out({"type": "auto_retry_end", "success": False, "attempt": n,
                 "finalError": "Retry cancelled"})
            break
    out({"type": "agent_end", "messages": [], "willRetry": False})
    out({"type": "agent_settled"})


def turn(text, nimg=0):
    if "[Attached files]" in text:   # upload_probe: devuelve lo que le llego
        echo = "RECIBIDO:%d:" % nimg + json.dumps(text)
        out({"type": "agent_start"})
        say([echo], echo)
        out({"type": "agent_end", "messages": [], "willRetry": False})
        out({"type": "agent_settled"})
        return
    if nimg:
        image_turn(nimg)
        return
    if "orphantool" in text:
        orphan_turn()
        return
    if "retryfail" in text:          # health_probe: el endpoint no contesta
        retry_turn()
        return
    if "hangtool" in text or "slowtool" in text:
        tool_turn(text)
        return
    if "readimg" in text:
        readimg_turn(big="big" in text)
        return
    if "genrate" in text:     # mide el tk/s: stream corto + cola larga tras el
        out({"type": "agent_start"})   # ultimo token (el bug contaba la cola)
        out({"type": "message_start",
             "message": {"role": "assistant", "content": []}})
        for _ in range(10):
            out({"type": "message_update", "assistantMessageEvent":
                 {"type": "text_delta", "contentIndex": 0, "delta": "tok "}})
            time.sleep(0.1)            # ~1s de streaming real
        time.sleep(2.0)               # cola: pi finaliza / prepara la siguiente
        out({"type": "message_end", "message": {
            "role": "assistant",
            "content": [{"type": "text", "text": "tok " * 10}],
            "usage": {"input": 100, "output": 50, "totalTokens": 150,
                      "reasoning": 0, "cost": {"total": 0}}}})
        out({"type": "agent_end", "messages": [], "willRetry": False})
        out({"type": "agent_settled"})
        return
    if "subagentrun" in text:   # extension subagent: cadena scout -> planner
        def res(agent, ctx, turns, tool=None, code=-1):
            msgs = []
            if tool:
                msgs.append({"role": "assistant", "content": [
                    {"type": "toolCall", "name": tool[0],
                     "arguments": tool[1]}]})
            return {"agent": agent, "exitCode": code, "messages": msgs,
                    "usage": {"contextTokens": ctx, "turns": turns},
                    "model": "qwen"}
        args = {"chain": [{"agent": "scout", "task": "busca"},
                          {"agent": "planner", "task": "{previous}"}]}
        out({"type": "agent_start"})
        say(["Lanzo un scout."], "Lanzo un scout.")
        out({"type": "message_start",
             "message": {"role": "assistant", "content": []}})
        out({"type": "tool_execution_start", "toolCallId": "sa1",
             "toolName": "subagent", "args": args})
        hold = 1.2 if "slow" in text else 0.6
        for details in (
                [res("scout", 40000, 1, ("bash", {"command":
                    "grep -rn 'EFB copy' Source/Core/VideoCommon/"
                    " --include=*.cpp | head -40  # dolphin"}))],
                [res("scout", 52000, 2, ("read", {"path": "gx/tev.cpp"}), 0),
                 res("planner", 9000, 1)]):
            time.sleep(hold)
            out({"type": "tool_execution_update", "toolCallId": "sa1",
                 "toolName": "subagent", "args": args, "partialResult": {
                     "content": [{"type": "text", "text": "..."}],
                     "details": {"mode": "chain", "results": details}}})
        time.sleep(hold)
        out({"type": "tool_execution_end", "toolCallId": "sa1",
             "toolName": "subagent", "isError": False, "result": {
                 "content": [{"type": "text", "text": "plan listo"}]}})
        out({"type": "message_end", "message": {
            "role": "assistant", "content": [], "usage": USAGE}})
        say(["Hecho."], "Hecho.")
        out({"type": "agent_end", "messages": [], "willRetry": False})
        out({"type": "agent_settled"})
        return
    if "bgrunrow" in text or "bgwatchrow" in text:
        # el agente lanza una tarea (o una vigilancia) entre dos lecturas
        bgw = "bgwatchrow" in text
        out({"type": "agent_start"})
        out({"type": "message_start",
             "message": {"role": "assistant", "content": []}})
        for cid, name, args, res in (
                ("r1", "read", {"path": "a.py"}, {"content": [
                    {"type": "text", "text": "x"}]}),
                ("b1", "bg_watch" if bgw else "bg_run",
                 {"command": "make all", "label": "tarea 1"},
                 {"content": [{"type": "text", "text": "Started task #1"}],
                  "details": {"id": 30 if bgw else 1}}),
                ("r2", "read", {"path": "b.py"}, {"content": [
                    {"type": "text", "text": "y"}]})):
            out({"type": "tool_execution_start", "toolCallId": cid,
                 "toolName": name, "args": args})
            time.sleep(0.1)
            out({"type": "tool_execution_end", "toolCallId": cid,
                 "toolName": name, "result": res, "isError": False})
        out({"type": "message_end", "message": {
            "role": "assistant", "content": [], "usage": USAGE}})
        say(["Lanzada."], "Lanzada.")
        out({"type": "agent_end", "messages": [], "willRetry": False})
        out({"type": "agent_settled"})
        return
    if "sendfile" in text:     # send_file.ts: rutas del cwd (el proyecto)
        names = ["song.wav", "doc.pdf", "pic.png", "page.html", "gone.mp3"]
        files = [{"path": os.path.abspath(n), "name": n,
                  "size": os.path.getsize(n) if os.path.exists(n) else 0}
                 for n in names]
        out({"type": "agent_start"})
        out({"type": "message_start",
             "message": {"role": "assistant", "content": []}})
        out({"type": "tool_execution_start", "toolCallId": "csend",
             "toolName": "send_file", "args": {"paths": names}})
        time.sleep(0.15)
        out({"type": "tool_execution_end", "toolCallId": "csend",
             "toolName": "send_file", "result": {
                 "content": [{"type": "text", "text": "Shown to the user"}],
                 "details": {"files": files}}, "isError": False})
        out({"type": "message_end", "message": {
            "role": "assistant",
            "content": [{"type": "toolCall", "id": "csend",
                         "name": "send_file"}], "usage": USAGE}})
        say(["Ahí los tienes."], "Ahí los tienes.")
        out({"type": "agent_end", "messages": [], "willRetry": False})
        out({"type": "agent_settled"})
        return
    if "bgwakelater" in text:  # turno normal; luego una tarea lo despierta
        out({"type": "agent_start"})
        say(["Lanzada."], "Lanzada.")
        out({"type": "agent_end", "messages": [], "willRetry": False})
        out({"type": "agent_settled"})
        time.sleep(float(os.environ.get("PI_FAKE_WAKE", "2.5")))
        out({"type": "agent_start"})          # sin prompt: lo dispara bg
        say(["Tarea ", "lista."], "Tarea lista.")
        out({"type": "agent_end", "messages": [], "willRetry": False})
        out({"type": "agent_settled"})
        return
    if "bgwakelimit" in text:  # background.ts llego al tope de despertares
        out({"type": "extension_ui_request", "id": "n-wake", "method": "notify",
             "message": "pi-remote:bg-wake-limit", "notifyType": "warning"})
        say(["ok"], "ok")
        out({"type": "agent_settled"})
        return
    if "bgnotify" in text:    # la extension de tareas avisa de que una acabo
        msg = {"role": "custom", "customType": "pi-remote:bg", "display": True,
               "content": "Background task #7 build: failed (exit code 2) "
                          "after 3s.\nLast lines of its output:\nerror: x",
               "details": {"id": 7, "status": "failed", "code": 2,
                           "label": "build"}}
        out({"type": "agent_start"})
        out({"type": "message_start", "message": msg})
        out({"type": "message_end", "message": msg})
        say(["Visto: fallo el build."], "Visto: fallo el build.")
        out({"type": "agent_end", "messages": [], "willRetry": False})
        out({"type": "agent_settled"})
        return
    if "cachehit" in text:    # turno de dos llamadas: la segunda tira de cache
        out({"type": "agent_start"})
        out({"type": "message_start",
             "message": {"role": "assistant", "content": []}})
        out({"type": "message_end", "message": {
            "role": "assistant", "content": [],
            "usage": {"input": 9000, "output": 60, "cacheRead": 0}}})
        out({"type": "message_start",
             "message": {"role": "assistant", "content": []}})
        for _ in range(12):           # ~1.2 s a 40 car/0.1 s: ~100 tok/s
            out({"type": "message_update", "assistantMessageEvent":
                 {"type": "text_delta", "contentIndex": 0, "delta": "x" * 40}})
            time.sleep(0.1)
        out({"type": "message_end", "message": {
            "role": "assistant",
            "content": [{"type": "text", "text": "x" * 480}],
            "usage": {"input": 500, "output": 120, "cacheRead": 9000}}})
        out({"type": "agent_end", "messages": [], "willRetry": False})
        out({"type": "agent_settled"})
        return
    if "<hint:" in text:      # el puente inyecto la instruccion de sugerencia
        out({"type": "agent_start"})
        # el marcador se streamea como un chunk mas (el pi real lo genera token
        # a token, no aparte): asi el cliente lo ve llegar y lo stripea
        say(["Hecho. ", "Cuando digas, push.",
             "\n<hint: Vale, haz el push.>",
             "\n<hint: Espera, revisa antes.>",
             "\n<hint: Muestrame el diff.>"],
            "Hecho. Cuando digas, push.\n<hint: Vale, haz el push.>"
            "\n<hint: Espera, revisa antes.>\n<hint: Muestrame el diff.>")
        out({"type": "agent_end", "messages": [], "willRetry": False})
        out({"type": "agent_settled"})
        return
    if "slow" in text:
        slow_turn(text)
        return
    if "stopme" in text:
        stoppable_turn()
        return
    if "interrupted" in text:        # el puente pide el resumen tras abortar
        summary_turn()
        return
    if "multi" in text:
        multi_turn()
        return
    if "think" in text:
        think_turn()
        return
    out({"type": "agent_start"})
    out({"type": "message_start", "message": {"role": "assistant", "content": []}})
    time.sleep(0.4)                      # prefill: tiempo hasta el primer token
    for chunk in ["Looking at ", "**that** now.\n\n", "Here is `code`:\n",
                  "```py\nx = 5 < 6\n```\n"]:
        time.sleep(0.15)
        out({"type": "message_update", "usage": {},
             "assistantMessageEvent": {"type": "text_delta",
                                       "contentIndex": 0, "delta": chunk}})
    out({"type": "tool_execution_start", "toolCallId": "c0",
         "toolName": "edit",
         "args": {"path": "app/main.py", "edits": [
             {"oldText": "def run():\n    print('viejo')\n    return 1",
              "newText": "def run():\n    print('nuevo')\n"
                         "    log('ok')\n    return 0"}]}})
    out({"type": "tool_execution_end", "toolCallId": "c0", "toolName": "edit",
         "result": {"content": [{"type": "text", "text": "1 edit applied"}]},
         "isError": False})
    out({"type": "tool_execution_start", "toolCallId": "c1",
         "toolName": "bash", "args": {"command": "ls -la"}})
    time.sleep(0.3)
    out({"type": "tool_execution_end", "toolCallId": "c1", "toolName": "bash",
         "result": {"content": [{"type": "text", "text": "total 48\ndrwx 4 x"}]},
         "isError": False})
    if "compactfail" in text:
        # pi no pudo compactar: compaction_end sin result, con el error.
        # (session_compact_failed solo va a las extensiones, no aqui)
        out({"type": "compaction_start"})
        time.sleep(0.2)
        out({"type": "compaction_end", "reason": "overflow",
             "aborted": False, "willRetry": False,
             "errorMessage": "Auto-compaction failed: empty summary"})
        finish()
        return
    if "compactabort" in text:
        out({"type": "compaction_start"})
        time.sleep(0.2)
        out({"type": "compaction_end", "reason": "overflow",
             "aborted": True, "willRetry": False, "result": None})
        finish()
        return
    if "compact" in text:
        global TOKENS
        out({"type": "compaction_start"})
        time.sleep(0.3)
        before = TOKENS
        out({"type": "compaction_end",
             "result": {"tokensBefore": before,
                        "estimatedTokensAfter": 5200}})
        TOKENS = 5200
        # el prefill rehace el contexto y sube en un par de pasos, como el
        # de verdad: la barra tiene que ir subiendo con la rafaga de sondeos
        def refill():
            global TOKENS
            for v in (11000, 16000):
                time.sleep(1.8)
                TOKENS = v
        threading.Thread(target=refill, daemon=True).start()
        finish()
        return
    if "askexpire" in text or "askabort" in text:
        # pi cierra el dialogo SOLO y no avisa al host: con `timeout` lo
        # resuelve al vencer; con senal de aborto, al abortarse. Aqui se
        # imitan ambos: nadie contesta y el turno sigue y asienta
        exp = "askexpire" in text
        req = {"type": "extension_ui_request", "id": "uuid-x",
               "method": "confirm", "title": "Proceed?", "message": "x"}
        if exp:
            req["timeout"] = 700
        out(req)
        time.sleep(1.2 if exp else 0.8)
        if exp:
            finish()                    # el timeout resolvio y el turno sigue
        else:
            out({"type": "agent_end", "messages": [], "willRetry": False})
            out({"type": "agent_settled"})
        return
    if "quiz" in text:
        # ask_user en RPC: el cuestionario entero en UN dialogo editor, con
        # el titulo marcador y las preguntas en JSON en el prefill
        out({"type": "tool_execution_start", "toolCallId": "cq",
             "toolName": "ask_user", "args": {}})
        global QUIZ_N
        QUIZ_N += 1                 # pi da un id unico por dialogo
        out({"type": "extension_ui_request", "id": "uuid-q%d" % QUIZ_N,
             "method": "editor", "title": "pi-remote:ask_user",
             "prefill": json.dumps({"questions": [
                 {"question": "Where are playlists stored?",
                  "header": "Storage", "recommended": 1, "options": [
                      {"label": "Phone only",
                       "description": "Local Room database."},
                      {"label": "Phone + server",
                       "description": "Synced with the server."}]},
                 {"question": "Which extras?", "header": "Extras",
                  "multiSelect": True, "options": [
                      {"label": "Covers"}, {"label": "Lyrics"},
                      {"label": "Stats"}]}]})})
        return                      # bloquea hasta la respuesta
    if "danger" in text:
        # la herramienta se queda en marcha mientras se pide permiso:
        # es de ahi de donde el puente saca que comando va a ejecutarse
        out({"type": "tool_execution_start", "toolCallId": "c2",
             "toolName": "bash",
             "args": {"command": "rm -rf ./build 2>/dev/null"}})
        out({"type": "extension_ui_request", "id": "uuid-1", "method": "select",
             "title": "Allow dangerous command?",
             "message": "rm -rf ./build",
             "options": ["Allow once", "Allow for session", "Deny"]})
        return                      # blocks until the client answers
    finish()

QUIZ_N = 0

def finish():
    out({"type": "message_end", "message": {
        "role": "assistant",
        "content": [{"type": "text",
                     "text": "Looking at **that** now.\n\nHere is `code`:\n"
                             "```py\nx = 5 < 6\n```\n"}],
        "usage": {"input": 12000, "output": 240, "cacheRead": 0,
                  "cacheWrite": 0, "reasoning": 30, "totalTokens": 12270,
                  "cost": {"total": 0}}}})
    out({"type": "agent_end", "messages": [], "willRetry": False})
    out({"type": "agent_settled"})

MESSAGES = [
    {"role": "user", "content": "primer encargo de la sesion",
     "timestamp": 1756000000000},
    {"role": "assistant", "timestamp": 1756000001000, "content": [
        {"type": "thinking", "thinking": "razonamiento guardado"},
        {"type": "text", "text": "Miro el fichero."},
        {"type": "toolCall", "id": "h1", "name": "read_file",
         "arguments": {"path": "app/build.gradle"}}]},
    {"role": "assistant", "timestamp": 1756000001500, "content": [
        {"type": "toolCall", "id": "h2", "name": "edit", "arguments": {
            "path": "app/main.py", "edits": [
                {"oldText": "def run():\n    print('viejo')\n    return 1",
                 "newText": "def run():\n    print('nuevo')\n"
                            "    log('ok')\n    return 0"}]}}]},
    {"role": "toolResult", "toolCallId": "h2", "toolName": "edit",
     "isError": False, "timestamp": 1756000001800,
     "content": [{"type": "text", "text": "1 edit applied"}]},
    {"role": "toolResult", "toolCallId": "h1", "toolName": "read_file",
     "isError": False, "timestamp": 1756000002000,
     "content": [{"type": "text", "text": "plugins { id 'com.android...' }"}]},
    {"role": "assistant", "timestamp": 1756000003000, "content": [
        {"type": "text", "text": "Listo, **ya esta**."}]},
    # un comando que se corto: la llamada nunca recibio resultado y el turno
    # siguio. En historial debe salir stale (no "running", no parpadeo).
    {"role": "assistant", "timestamp": 1756000003500, "content": [
        {"type": "toolCall", "id": "cortado", "name": "bash",
         "arguments": {"command": "sleep 999"}}]},
    {"role": "user", "content": [{"type": "text", "text": "segundo encargo"}],
     "timestamp": 1756000004000},
    {"role": "toolResult", "toolCallId": "huerfano", "toolName": "bash",
     "isError": True, "timestamp": 1756000005000,
     "content": [{"type": "text", "text": "exit 1"}]},
    # mensaje enviado con sugerencias activas: pi guarda el prompt entero,
    # asi que la instruccion viaja pegada. La burbuja debe salir limpia.
    {"role": "user", "timestamp": 1756000006000, "content": [{"type": "text",
     "text": "tercer encargo\n\n[Reply normally to the message above. Then, "
             "on a new final line, output exactly: <hint: R> where R is a "
             "short, natural message the user might send next, in the user's "
             "language. Put nothing after it. If nothing fits, omit the "
             "line.]"}]},
    # mismo caso con el formato nuevo (tres hints, orden tajante)
    {"role": "user", "timestamp": 1756000007000, "content": [{"type": "text",
     "text": "cuarto encargo\n\n[After your reply, always end with exactly "
             "three suggestion lines: three short, natural messages the user "
             "might send next, in the user's language, each on its own final "
             "line in exactly this form:\n<hint: Sounds good, go ahead.>\n"
             "<hint: Wait, show me the diff first.>\n<hint: What about the "
             "tests?>\nReplace the example text with suggestions that fit. "
             "Always write all three lines. Write nothing after the third.]"}]},
    # el prompt inyectado del resumen-al-parar: pi lo guarda como mensaje de
    # usuario, pero NO lo escribio el usuario -> no debe salir en el transcripto.
    {"role": "user", "timestamp": 1756000008000, "content": [{"type": "text",
     "text": "You were just interrupted by the user. Reply with a single "
             "short line of plain text, in the user's language."}]},
    {"role": "assistant", "timestamp": 1756000008500, "content": [
        {"type": "text", "text": "Parado. Estaba mirando el build."}]},
    # foto adjunta: pi la guarda como bloque de imagen. El mime a veces
    # llega con ";base64" (pegado en Android) y debe normalizarse,
    # o la imagen se pierde al reconstruir el historial.
    {"role": "user", "timestamp": 1756000009000, "content": [
        {"type": "text", "text": "mira esta foto"},
        {"type": "image", "mimeType": "image/jpeg;base64",
         "data": "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
                 "AAAADUlEQVR4nGNgYPj/PwAG9wJhQAAAAABJRU5ErkJggg=="}]},
    # foto sola, sin texto: el puente la tiraba por no tener texto
    {"role": "user", "timestamp": 1756000009500, "content": [
        {"type": "image", "mimeType": "image/jpeg",
         "data": "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
                 "AAAADUlEQVR4nGNgYPj/PwAG9wJhQAAAAABJRU5ErkJggg=="}]},
]

# Sesiones grabadas por pi traen `arguments` a veces como string JSON (y
# cada `edits` tambien). El puente con `args.get("edits")` reventaba ahi
# `load_history` ('str' object has no attribute 'get') y el transcripto salia
# pintado a medias. Este bloque es ese caso, y solo lo ve el probe que pone
# PI_FAKE_LOOSE_ARGS=1 en el entorno del puente.
LOOSE = [
    {"role": "assistant", "timestamp": 1756000010000, "content": [
        {"type": "toolCall", "id": "l1", "name": "edit",
         "arguments": json.dumps(
             {"path": "app/board.py",
              "edits": [json.dumps({"oldText": "V = 12\nI = 3",
                                    "newText": "V = 24\nI = 5\nK = 1"})]})}]},
    {"role": "toolResult", "toolCallId": "l1", "toolName": "edit",
     "isError": False, "timestamp": 1756000010500,
     "content": [{"type": "text", "text": "3 edits applied"}]},
    # ask_user con `arguments` en string: su tarjeta debe salir igual (antes
    # se iba al garete en silencio: json.loads de un string no trae questions)
    {"role": "assistant", "timestamp": 1756000011000, "content": [
        {"type": "toolCall", "id": "l2", "name": "ask_user",
         "arguments": json.dumps({"questions": [
             {"question": "\u00bfQue rama uso?", "header": "Rama",
              "options": [{"label": "main"}, {"label": "develop"}]}]})}]},
    {"role": "toolResult", "toolCallId": "l2", "toolName": "ask_user",
     "isError": False, "timestamp": 1756000011500,
     "content": [{"type": "text", "text": "main"}]},
    # lo que sigue tiene que pintarse: aqui se cortaba el historial
    {"role": "assistant", "timestamp": 1756000012000, "content": [
        {"type": "text", "text": "sigue el hilo despues de lo suelto"}]},
]

if os.environ.get("PI_FAKE_LOOSE_ARGS") == "1":
    MESSAGES = MESSAGES + LOOSE
# --no-session (chat incognito): arranca vacio, como pi de verdad
if "--no-session" in sys.argv:
    MESSAGES = []

TOKENS = 9000

MODELS = [
    {"id": "qwen3-8b", "name": "Qwen3 8B", "provider": "local",
     "contextWindow": 32768},
    {"id": "swift-27b", "name": "swift-27b", "provider": "swift",
     "contextWindow": 150000},
    {"id": "ornith15", "name": "ornith15", "provider": "ornith",
     "contextWindow": 132000},
]

STATE = {"model": MODELS[0],
         "thinkingLevel": "medium", "isStreaming": False,
         "sessionName": "fake session", "sessionId": "abc123",
         "sessionFile": "/tmp/fake.jsonl", "messageCount": 4}
# --provider/--model al arrancar, como pi (sin tocar el default)
if "--model" in sys.argv:
    _mi = sys.argv[sys.argv.index("--model") + 1]
    _pv = sys.argv[sys.argv.index("--provider") + 1] if "--provider" in sys.argv else None
    STATE["model"] = next((m for m in MODELS if m["id"] == _mi
                           and (_pv is None or m["provider"] == _pv)),
                          {"id": _mi, "name": _mi, "provider": _pv})

# arranque lento, como pi cargando extensiones (3-5 s): preview_probe
if os.environ.get("PI_FAKE_BOOT"):
    time.sleep(float(os.environ["PI_FAKE_BOOT"]))

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    cmd = json.loads(line)
    t = cmd.get("type")
    if t == "prompt":
        ABORT.clear()
        nimg = len(cmd.get("images") or [])
        threading.Thread(target=turn, args=(cmd.get("message", ""), nimg),
                         daemon=True).start()
    elif t == "extension_ui_response":
        out({"type": "response", "command": "ui", "success": True})
        if os.environ.get("PI_FAKE_UI_LOG"):      # que contesto quien manda
            with open(os.environ["PI_FAKE_UI_LOG"], "a", encoding="utf-8") as fh:
                fh.write(json.dumps(cmd) + "\n")
        if str(cmd.get("id")).startswith("uuid-q"):   # el probe lee lo que llego a pi
            out({"type": "extension_ui_request", "id": "n-q",
                 "method": "notify",
                 "message": "ui:" + json.dumps(cmd.get("value"))})
        threading.Thread(target=finish, daemon=True).start()
    elif t == "get_state":
        out({"type": "response", "command": "get_state", "success": True,
             "data": STATE})
    elif t == "get_session_stats":
        out({"type": "response", "command": "get_session_stats",
             "success": True,
             "data": {"cost": 0.0, "tokens": {"total": TOKENS},
                      "contextUsage": {"tokens": TOKENS,
                                       "contextWindow": 32768,
                                       "percent": round(100.0 * TOKENS / 32768,
                                                        2)}}})
    elif t == "switch_session":
        # PI_FAKE_SESSION_MSGS=1: los mensajes salen del fichero (rama
        # activa), como pi; si no, los de siempre (preview_probe usa ambos)
        if os.environ.get("PI_FAKE_SESSION_MSGS") == "1":
            by, last = {}, None
            with open(cmd.get("sessionPath"), encoding="utf-8") as fh:
                for ln in fh:
                    e = json.loads(ln)
                    if e.get("id"):
                        by[e["id"]] = e
                        last = e
            chain = []
            while last:
                chain.append(last)
                last = by.get(last.get("parentId"))
            MESSAGES[:] = [e["message"] for e in reversed(chain)
                           if e.get("type") == "message"]
            STATE["sessionName"] = next(
                (e.get("name") for e in reversed(list(by.values()))
                 if e.get("type") == "session_info"), STATE["sessionName"])
        out({"type": "response", "command": "switch_session", "success": True,
             "data": {"cancelled": False}})
    elif t == "get_messages":
        out({"type": "response", "command": "get_messages", "success": True,
             "data": {"messages": MESSAGES}})
    elif t == "get_available_models":
        out({"type": "response", "command": "get_available_models",
             "success": True, "data": {"models": MODELS}})
    elif t == "set_model":
        found = next((m for m in MODELS if m["provider"] == cmd.get("provider")
                      and m["id"] == cmd.get("modelId")), None)
        if found:
            STATE["model"] = found
            # pi recalcula el razonamiento al cambiar de modelo (override de
            # ese modelo o el global); la respuesta no trae el nivel.
            # FAKE_SET_MODEL_THINKING = {"prov/id": nivel} lo imita
            lv = json.loads(os.environ.get("FAKE_SET_MODEL_THINKING") or "{}")
            key = "%s/%s" % (found["provider"], found["id"])
            if key in lv:
                STATE["thinkingLevel"] = lv[key]
            out({"type": "response", "command": "set_model",
                 "success": True, "data": found})
        else:
            out({"type": "response", "command": "set_model", "success": False,
                 "error": "Model not found: %s/%s"
                          % (cmd.get("provider"), cmd.get("modelId"))})
    elif t == "set_thinking_level":
        # como pi: el nivel queda en la sesion y get_state lo reporta
        STATE["thinkingLevel"] = cmd.get("level")
        out({"type": "response", "command": "set_thinking_level",
             "success": True})
    elif t == "set_session_name":
        STATE["sessionName"] = cmd.get("name")
        out({"type": "response", "command": "set_session_name",
             "success": True})
    elif t == "new_session":
        # una sesion nueva nace sin nombre (el puente la autonombra o no)
        # FAKE_NEW_SESSION_DELAY: pi tarda en crearla; lo que llegue mientras
        # espera en stdin, como en el real (el probe del prompt temprano)
        time.sleep(float(os.environ.get("FAKE_NEW_SESSION_DELAY") or 0))
        STATE["sessionName"] = None
        out({"type": "response", "command": "new_session", "success": True,
             "data": {}})
    elif t == "abort_retry":
        RETRY_ABORT.set()
        out({"type": "response", "command": "abort_retry", "success": True})
    elif t == "abort":
        ABORT.set()
        out({"type": "response", "command": "abort", "success": True})
    elif t == "bash":
        # /bash del usuario: pi lo ejecuta y responde al final (en RPC no
        # hay salida parcial). Tarda un poco, para ver la tarjeta en marcha
        BASH_Q.put((cmd.get("command", ""), 1.5))
    elif t == "fork":
        out({"type": "response", "command": "fork", "success": True,
             "data": {"cancelled": False, "text": "forked here"}})
    elif t == "get_tree":
        # u1 -> a1 -> u2 -> a2 (abandonada)
        #             \-> u3 -> tool -> a3 (activa, hoja a3)
        def msg(i, p, role, content):
            return {"entry": {"type": "message", "id": i, "parentId": p,
                              "message": {"role": role, "content": content}},
                    "children": []}
        u1 = msg("u1", None, "user", "primera pregunta")
        a1 = msg("a1", "u1", "assistant",
                 [{"type": "text", "text": "primera respuesta"}])
        u2 = msg("u2", "a1", "user", "camino que se dejo")
        a2 = msg("a2", "u2", "assistant", [{"type": "text", "text": "rama vieja"}])
        u3 = msg("u3", "a1", "user", [{"type": "text", "text": "camino bueno"}])
        tc = msg("t3", "u3", "assistant", [{"type": "toolCall", "id": "c"}])
        tr = msg("r3", "t3", "toolResult", [{"type": "text", "text": "ok"}])
        a3 = msg("a3", "r3", "assistant", [{"type": "text", "text": "hecho"}])
        u2["children"] = [a2]
        tr["children"] = [a3]
        tc["children"] = [tr]
        u3["children"] = [tc]
        a1["children"] = [u3, u2]
        u1["children"] = [a1]
        out({"type": "response", "command": "get_tree", "success": True,
             "data": {"tree": [u1], "leafId": "a3"}})
    elif t == "get_fork_messages":
        out({"type": "response", "command": "get_fork_messages",
             "success": True, "data": {"messages": [
                 {"entryId": "e1", "text": "first question"},
                 {"entryId": "e2", "text": "do the thing\n\n[After your reply, "
                  "always end with exactly three suggestion lines: "
                  "<hint: a>\n<hint: b>\n<hint: c>]"},
                 {"entryId": "e3", "text": "You were just interrupted by the "
                  "user. Reply with a single short line of what you were doing."},
             ]}})
    else:
        out({"type": "response", "command": t, "success": True, "data": {}})
