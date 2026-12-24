"""Lanza todas las pruebas. Cada una arranca su propio puente contra fake_pi.

    python tests/run.py            todas
    python tests/run.py rail       solo las que casen con "rail"

En paralelo: N workers, cada uno con su puerto de puente (PI_TEST_PORT +
slot*10) y su offset de puertos Chrome (CHROME_PORT_OFFSET = slot*100), asi
no pisan ficheros ni puertos entre si. PI_TEST_WORKERS cambia N (default 3).
Un probe que falla se relanza una vez antes de darlo por caido: los checks
de tiempo a fijo son sensibles a la carga y el ruido de la maquina.
"""
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent

# las de navegador van solas dentro de su worker: cada una levanta su Chrome
ORDER = ["static_check", "theme_check", "label_check", "title_check", "notes_check",
         "trash_test",
         "history_probe", "looseargs_probe", "projects_probe", "sec_probe",
         "browser_probe",
         "anim_probe",
         "plate_probe", "slash_probe", "cmdfeedback_probe", "confirm_probe", "rail_probe",
         "marquee_probe", "compose_probe", "paste_probe", "camera_probe",
         "readout_probe",
         "prefill_probe", "suggest_probe",
         "diff_probe", "restart_probe", "selfrestart_probe", "restore_probe",
         "fork_probe", "trash_probe", "pending_probe", "earlyprompt_probe", "linkconfirm_probe",
         "wide_probe",
         "compact_probe", "group_probe", "table_probe", "think_probe",
         "functions_probe", "blockmode_probe", "model_probe", "modeledit_probe",
         "modelpriority_probe",
         "trust_probe", "whitelist_probe", "projset_probe",
         "compaction_probe", "compset_probe",
         "providers_probe", "skills_probe", "stream_probe",
         "autoname_probe", "notify_probe",
         "undo_probe", "header_probe", "navback_probe", "railui_probe",
         "macros_probe",
         "image_probe",
         "toolimg_probe", "stats_probe", "tokline_probe", "readout_fit_probe", "servelinks_probe", "pair_probe", "typeface_probe", "tts_probe", "stt_probe", "subagent_probe", "preview_probe", "sendfile_probe", "upload_probe", "visuals_probe", "smooth_probe", "androidsync_probe", "health_probe", "sched_probe", "schedtask_probe", "bg_probe", "bgpanel_probe", "restartkeep_probe", "gitchanges_probe", "files_probe", "pdf_probe", "pdfzoom_probe", "tree_probe", "worktree_probe", "multi_probe", "pwa_probe",
         "gesture_probe", "kb_anchor_probe",
         "store_probe", "restartcurtain_probe", "edgefade_probe",
         "overstretch_probe", "composerscroll_probe", "update_probe", "hscroll_probe", "activity_probe", "timesep_probe", "piexit_probe", "askexpire_probe", "pkgdetail_probe", "instructions_probe", "aggrabort_probe", "bashrow_probe", "msgmenu_probe", "restartnow_probe", "askuser_probe", "link_probe", "tablestream_probe", "chatsize_probe", "greet_probe", "title_probe", "chat_probe", "delnote_probe", "mkdir_probe"]

BASE_PORT = 8811      # el puente vivo del usuario va en 8770

# tope por probe: un cuelgue (bucle del fake, espera infinita) no puede
# secuestrar la suite entera. PI_TEST_TIMEOUT lo cambia, en segundos.
PROBE_TIMEOUT = int(os.environ.get("PI_TEST_TIMEOUT", "180"))


def run_one(name, slot):
    env = dict(os.environ)
    env["PI_TEST_PORT"] = str(BASE_PORT + slot * 10)
    env["CHROME_PORT_OFFSET"] = str(slot * 100)
    t0 = time.time()
    try:
        r = subprocess.run([sys.executable, str(HERE / (name + ".py"))],
                           capture_output=True, text=True, cwd=str(HERE),
                           env=env, timeout=PROBE_TIMEOUT)
    except subprocess.TimeoutExpired as e:
        out = ((e.stdout or "") + "\n" + (e.stderr or "")
               + "\nCUELGA: probe sin terminar tras %ds" % PROBE_TIMEOUT)
        return False, out, time.time() - t0
    out = (r.stdout or "") + (r.stderr or "")
    ok = r.returncode == 0 and "FALLA" not in out
    return ok, out, time.time() - t0


# PI_TEST_RESUME=<fichero>: cada resultado se apunta al acabar; relanzar con
# el mismo fichero sigue donde se quedo (la suite muere a veces por memoria)
RESUME = os.environ.get("PI_TEST_RESUME", "")


def load_done():
    done = {}
    if RESUME and os.path.exists(RESUME):
        with open(RESUME, encoding="utf-8") as fh:
            for line in fh:
                tag, _, name = line.strip().partition(" ")
                if name:
                    done[name] = tag == "ok"
    return done


def worker(slot, q, results, lock):
    while True:
        try:
            name = q.get_nowait()
        except queue.Empty:
            return
        ok, out, dt = run_one(name, slot)
        retried = False
        if not ok:
            # reintento unico: el fallo suele ser jitter, no el cambio
            ok, out, dt2 = run_one(name, slot)
            retried = True
            dt += dt2
        with lock:
            tag = "ok   " if ok else "FALLA"
            if ok and retried:
                tag = "ok*"
            print("  %s  %s  %4.1fs" % (tag, name, dt), flush=True)
            if not ok:
                for line in out.strip().splitlines()[-8:]:
                    print("        " + line, flush=True)
            if RESUME:
                with open(RESUME, "a", encoding="utf-8") as fh:
                    fh.write("%s %s\n" % ("ok" if ok else "FALLA", name))
        results[name] = ok


def main():
    want = sys.argv[1] if len(sys.argv) > 1 else ""
    names = [n for n in ORDER if (HERE / (n + ".py")).exists()
             and (not want or want in n)]
    if not names:
        print("no hay pruebas que casen con", repr(want))
        return 1

    workers = int(os.environ.get("PI_TEST_WORKERS", "3"))
    results = load_done()
    if results:
        print("reanudando: %d ya hechas, faltan %d"
              % (sum(n in results for n in names),
                 sum(n not in results for n in names)), flush=True)
    q = queue.Queue()
    for n in names:
        if n not in results:
            q.put(n)
    lock = threading.Lock()
    t0 = time.time()
    threads = [threading.Thread(target=worker, args=(s, q, results, lock))
               for s in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    failed = [n for n in names if not results.get(n)]
    if failed:
        print("fallan:", ", ".join(failed))
    print("\n%d de %d en %.0fs (%d workers)"
          % (len(names) - len(failed), len(names), time.time() - t0,
             workers))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
