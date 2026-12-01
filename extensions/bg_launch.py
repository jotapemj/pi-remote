"""Supervisor of one background task (extensions/background.ts).

Runs the task's bash and contains everything it starts, even what detaches
from its parent (`( cmd & )`, `nohup … &`, `setsid`), so stopping the task or
its end leaves nothing alive:

- Windows: a Job Object with KILL_ON_JOB_CLOSE. The launcher joins it and its
  children inherit it; when the launcher dies (taskkill or end), Windows kills
  the whole job.
- Linux: child subreaper, so orphans are reparented here, not to init.
- macOS and the rest: process group, plus every descendant seen while the
  task runs (an escaped `setsid` is caught if it lived at least one poll).

On SIGTERM/SIGHUP/SIGINT or when bash ends, POSIX sweeps what remains.
Usage: bg_launch.py <bash> <args…>   exit code = bash's.
"""
import os
import signal
import subprocess
import sys
import time

POLL = 1.0  # s entre fotos del arbol (POSIX)


def win_job():
    """Mete este proceso en un Job que mata todo al cerrarse. None si falla."""
    import ctypes
    from ctypes import wintypes as w

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", w.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", w.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", w.DWORD),
                    ("SchedulingClass", w.DWORD)]

    class Io(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in ("r", "w", "o", "rt", "wt", "ot")]

    class Ext(ctypes.Structure):
        _fields_ = [("Basic", Basic), ("Io", Io),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = w.HANDLE
    k.GetCurrentProcess.restype = w.HANDLE
    job = k.CreateJobObjectW(None, None)
    if not job:
        return None
    info = Ext()
    info.Basic.LimitFlags = 0x2000          # KILL_ON_JOB_CLOSE
    if (k.SetInformationJobObject(w.HANDLE(job), 9, ctypes.byref(info),
                                  ctypes.sizeof(info))
            and k.AssignProcessToJobObject(w.HANDLE(job),
                                           w.HANDLE(k.GetCurrentProcess()))):
        return job                         # el handle vive hasta que muera el proceso
    k.CloseHandle(w.HANDLE(job))
    return None


def run_windows(argv):
    win_job()                              # sin Job: igual que antes, sin contener
    p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return p.wait()


def table():
    """[(pid, ppid, pgid, inicio)] de todo el sistema. El inicio distingue un
    pid reusado del proceso que vimos."""
    rows = []
    if os.path.isdir("/proc/self"):
        for d in os.listdir("/proc"):
            if not d.isdigit():
                continue
            try:
                with open("/proc/%s/stat" % d, "rb") as f:
                    s = f.read().decode("ascii", "replace")
            except OSError:
                continue
            f = s[s.rfind(")") + 2:].split()  # tras "(comm)": campo n -> f[n-3]
            try:
                rows.append((int(d), int(f[1]), int(f[2]), f[19]))
            except (IndexError, ValueError):
                pass
        return rows
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,pgid=,lstart="],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return rows
    for line in out.splitlines():
        f = line.split(None, 3)
        try:
            rows.append((int(f[0]), int(f[1]), int(f[2]), f[3].strip()))
        except (IndexError, ValueError):
            pass
    return rows


def ours(rows, me, group, seen):
    """Lo que cuelga de mi, lo de mi grupo y lo visto antes que quedo huerfano.
    Devuelve {pid: inicio}; `seen` es un conjunto de (pid, inicio)."""
    kids = {}
    for pid, ppid, _, _ in rows:
        kids.setdefault(ppid, []).append(pid)
    out, stack = set(), [me]
    while stack:
        for c in kids.get(stack.pop(), []):
            if c not in out:
                out.add(c)
                stack.append(c)
    out |= {pid for pid, _, pg, _ in rows if pg == group}
    # visto antes (mismo pid y mismo inicio) y colgado de init: escapado
    out |= {pid for pid, ppid, _, st in rows
            if (pid, st) in seen and (ppid <= 1 or ppid in out)}
    out.discard(me)
    return {pid: st for pid, _, _, st in rows if pid in out}


def sweep(me, group, seen, child):
    for sig, wait in ((signal.SIGTERM, 0.5), (signal.SIGKILL, 0.2)):
        doomed = ours(table(), me, group, seen)
        if not doomed:
            break
        for p in doomed:
            try:
                os.kill(p, sig)
            except OSError:
                pass
        time.sleep(wait)
        reap(me, child)


def reap(me, child):
    """Recoge zombis adoptados (subreaper) sin tocar al bash, que es de Popen."""
    for pid, ppid, _, _ in table():
        if ppid == me and pid != child:
            try:
                os.waitpid(pid, os.WNOHANG)
            except OSError:
                pass


def run_posix(argv):
    me = os.getpid()
    if sys.platform.startswith("linux"):
        try:
            import ctypes
            ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0)  # PR_SET_CHILD_SUBREAPER
        except (OSError, AttributeError):
            pass
    if os.getpgid(0) != me:                # grupo propio: nunca barrer el del padre
        try:
            os.setpgid(0, 0)
        except OSError:
            pass
    group = me if os.getpgid(0) == me else None
    stop = []
    for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(s, lambda *_: stop.append(1))
    p = subprocess.Popen(argv, stdin=subprocess.DEVNULL)
    seen = set()
    while p.poll() is None and not stop:
        rows = table()                     # vivos de antes + los de ahora
        seen = (seen & {(r[0], r[3]) for r in rows}) | set(ours(rows, me, group, ()).items())
        reap(me, p.pid)
        time.sleep(POLL)
    if p.poll() is None:                   # parada: bash primero
        try:
            p.terminate()
            p.wait(2)
        except (OSError, subprocess.TimeoutExpired):
            p.kill()
    code = p.wait()
    sweep(me, group, seen, p.pid)
    return code if code >= 0 else 128 - code


def main():
    argv = sys.argv[1:]
    if not argv:
        return 2
    return run_windows(argv) if os.name == "nt" else run_posix(argv)


if __name__ == "__main__":
    sys.exit(main())
