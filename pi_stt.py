"""Dictado: voz a texto para el compositor. Dos motores.

- local: faster-whisper en el PC del puente. Opcional, como la voz: al
  activarlo se instala el paquete en el Python del puente y se baja el
  modelo a `voice/stt/`. Con NVIDIA (driver + CUDA) va en la GPU; si no, o
  si CUDA falla al cargar, en la CPU. AMD, Intel y Mac van por CPU.
- remote: un servidor propio con la API de OpenAI
  (`POST {url}/audio/transcriptions`): whisper.cpp server, speaches,
  LocalAI... Sin instalar nada aqui.

El audio llega en vivo como PCM int16 a 16 kHz (ver `Live`); al servidor
remoto va en WAV.
"""
import ctypes
import importlib
import importlib.util
import io
import os
import platform
import subprocess
import sys
import threading
import time
import wave
from array import array
from pathlib import Path

import requests

PKG = "faster-whisper==1.2.1"
# cuBLAS 12 + cuDNN 9: lo que pide ctranslate2 4.x en la GPU. Rango y no
# version fija: pip elige la que case con el ctranslate2 que resuelva
CUDA_PKGS = ["nvidia-cublas-cu12>=12.4,<13", "nvidia-cudnn-cu12>=9.1,<10"]
CUDA_MB = 1100
# nombre de faster-whisper -> MB aproximados en disco
MODELS = {"tiny": 75, "base": 145, "small": 484, "medium": 1530,
          "turbo": 1620}
FAKE = os.environ.get("PI_STT_FAKE") == "1"
DIR = Path(os.environ.get("PI_STT_DIR")
           or Path(__file__).resolve().parent / "voice" / "stt")
CHUNK_MAX = 2 * 1024 * 1024        # un trozo en vivo (~60 s de PCM)
IDLE_UNLOAD = 600
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ---------- hardware

def _cuda_driver():
    """{name, vram_mb, cc} de la primera GPU NVIDIA por la API del driver,
    sin nvidia-smi ni CUDA instalado. None si no hay driver NVIDIA."""
    if FAKE:
        g = os.environ.get("PI_STT_FAKE_GPU")
        if not g:
            return None
        return {"name": "Fake GPU", "vram_mb": int(g), "cc": 7.5}
    names = {"Windows": ["nvcuda.dll"], "Linux": ["libcuda.so.1", "libcuda.so"]}
    lib = None
    for n in names.get(platform.system(), []):
        try:
            lib = ctypes.WinDLL(n) if os.name == "nt" else ctypes.CDLL(n)
            break
        except OSError:
            continue
    if lib is None:
        return None
    try:
        if lib.cuInit(0) != 0:
            return None
        dev = ctypes.c_int()
        if lib.cuDeviceGet(ctypes.byref(dev), 0) != 0:
            return None
        buf = ctypes.create_string_buffer(100)
        lib.cuDeviceGetName(buf, 100, dev)
        mem = ctypes.c_size_t()
        fn = getattr(lib, "cuDeviceTotalMem_v2", None) or lib.cuDeviceTotalMem
        fn(ctypes.byref(mem), dev)
        major, minor = ctypes.c_int(), ctypes.c_int()
        lib.cuDeviceGetAttribute(ctypes.byref(major), 75, dev)
        lib.cuDeviceGetAttribute(ctypes.byref(minor), 76, dev)
        return {"name": buf.value.decode(errors="replace"),
                "vram_mb": mem.value // (1 << 20),
                "cc": major.value + minor.value / 10}
    except (OSError, AttributeError):
        return None


def _ram_mb():
    try:
        if os.name == "nt":
            class MS(ctypes.Structure):
                _fields_ = [("len", ctypes.c_ulong), ("load", ctypes.c_ulong),
                            ("total", ctypes.c_ulonglong),
                            ("avail", ctypes.c_ulonglong),
                            ("pt", ctypes.c_ulonglong), ("pa", ctypes.c_ulonglong),
                            ("vt", ctypes.c_ulonglong), ("va", ctypes.c_ulonglong),
                            ("ve", ctypes.c_ulonglong)]
            m = MS()
            m.len = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return m.total // (1 << 20)
        if platform.system() == "Darwin":
            out = subprocess.run(["sysctl", "-n", "hw.memsize"],
                                 capture_output=True, text=True, timeout=5)
            return int(out.stdout.strip()) // (1 << 20)
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // (1 << 20)
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        return 0


_hw = None


def hardware():
    """Lo que hay, medido una vez: GPU NVIDIA usable (int8 pide cc >= 6.1)
    y RAM. El modelo automatico sale de aqui."""
    global _hw
    if _hw is None:
        g = _cuda_driver()
        if g and g["cc"] < 6.1:
            g = None
        _hw = {"gpu": g, "ram_mb": _ram_mb()}
    return _hw


def auto_model():
    hw = hardware()
    if hw["gpu"]:
        return "turbo" if hw["gpu"]["vram_mb"] >= 2500 else "small"
    return "small" if (hw["ram_mb"] or 8192) >= 6000 else "base"


def resolve(model):
    return model if model in MODELS else auto_model()


# ---------- instalacion

def pkg_ok():
    if FAKE:
        return (DIR / "fake.pkg").exists()
    importlib.invalidate_caches()
    return importlib.util.find_spec("faster_whisper") is not None


def cuda_ok():
    if FAKE:
        return (DIR / "fake.cuda").exists()
    importlib.invalidate_caches()
    try:
        return (importlib.util.find_spec("nvidia.cublas") is not None
                and importlib.util.find_spec("nvidia.cudnn") is not None)
    except (ImportError, ValueError):
        return False


def model_dir(name):
    return DIR / name


def model_ok(name):
    d = model_dir(name)
    return (d / "model.bin").is_file() and (d / "config.json").is_file()


def ready(model="auto"):
    return pkg_ok() and model_ok(resolve(model))


def downloaded():
    return [m for m in MODELS if model_ok(m)]


def _dir_size(d):
    try:
        return sum(f.stat().st_size for f in Path(d).rglob("*") if f.is_file())
    except OSError:
        return 0


class Installer:
    """En un hilo: paquete, librerias CUDA si hay NVIDIA, y el modelo.
    `report(dict)`: phase (pkg|cuda|model|done|error), done/total en MB."""

    def __init__(self, report):
        self.report = report
        self.thread = None
        self._last = 0

    @property
    def busy(self):
        return bool(self.thread and self.thread.is_alive())

    def start(self, model):
        if self.busy:
            return
        self.thread = threading.Thread(target=self._run, args=(model,),
                                       daemon=True)
        self.thread.start()

    def _say(self, force=False, **st):
        now = time.monotonic()
        if force or now - self._last > .4:
            self._last = now
            self.report(st)

    def _run(self, model):
        name = resolve(model)
        gpu = hardware()["gpu"] is not None
        need_cuda = gpu and not cuda_ok()
        total = MODELS[name] + (CUDA_MB if need_cuda else 0)
        try:
            DIR.mkdir(parents=True, exist_ok=True)
            self._say(True, phase="pkg", done=0, total=total)
            if FAKE:
                time.sleep(.2)
                (DIR / "fake.pkg").write_text("ok")
                if need_cuda:
                    (DIR / "fake.cuda").write_text("ok")
                d = model_dir(name)
                d.mkdir(parents=True, exist_ok=True)
                for i in range(1, 5):
                    time.sleep(.1)
                    self._say(True, phase="model", done=total * i // 4,
                              total=total)
                (d / "config.json").write_text("{}")
                (d / "model.bin").write_text("fake")
            else:
                if not pkg_ok():
                    self._pip([PKG])
                if need_cuda:
                    self._say(True, phase="cuda", done=0, total=total)
                    try:
                        self._pip(CUDA_PKGS)
                    except RuntimeError:
                        pass            # sin CUDA: ira por CPU, no es fatal
                base = CUDA_MB if need_cuda else 0
                self._fetch(name, base, total)
            self._say(True, phase="done", done=total, total=total)
        except Exception as e:                   # noqa: BLE001 - va a la UI
            self._say(True, phase="error", error=str(e)[:300])

    def _pip(self, pkgs):
        r = subprocess.run(
            [sys.executable, "-m", "pip", "install", "-q",
             "--disable-pip-version-check", *pkgs],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=1800, creationflags=_NOWIN)
        if r.returncode != 0:
            tail = (r.stderr or r.stdout or "").strip().splitlines()
            raise RuntimeError("pip: " + (tail[-1] if tail else
                                          "exit %d" % r.returncode))

    def _fetch(self, name, base, total):
        if model_ok(name):
            return
        from faster_whisper.utils import download_model
        d = model_dir(name)
        done = threading.Event()
        err = []

        def go():
            try:
                download_model(name, output_dir=str(d))
            except Exception as e:               # noqa: BLE001
                err.append(e)
            done.set()
        threading.Thread(target=go, daemon=True).start()
        # huggingface no da progreso facil: se mide lo que ocupa la carpeta
        while not done.wait(.5):
            mb = _dir_size(d) // (1 << 20)
            self._say(phase="model", done=base + min(mb, MODELS[name]),
                      total=total)
        if err:
            raise RuntimeError(str(err[0]))
        if not model_ok(name):
            raise RuntimeError("model download incomplete")


# ---------- motor local

_engine = None              # (nombre, device, WhisperModel)
_elock = threading.Lock()
_unload = None
_dll_dirs = []
last_device = None          # "cuda" | "cpu", lo que de verdad cargo


def _cuda_paths():
    """Las librerias de los paquetes nvidia-* no estan en el PATH: se
    apuntan a mano antes de cargar ctranslate2 en la GPU."""
    try:
        import nvidia
    except ImportError:
        return
    roots = [Path(p) for p in getattr(nvidia, "__path__", [])]
    for r in roots:
        for sub in ("cublas", "cudnn"):
            for leaf in ("bin", "lib"):
                p = r / sub / leaf
                if not p.is_dir():
                    continue
                if os.name == "nt":
                    if str(p) not in os.environ.get("PATH", ""):
                        os.environ["PATH"] = str(p) + os.pathsep + os.environ["PATH"]
                    try:
                        _dll_dirs.append(os.add_dll_directory(str(p)))
                    except OSError:
                        pass
                else:
                    for so in sorted(p.glob("lib*.so*")):
                        try:
                            ctypes.CDLL(str(so), mode=ctypes.RTLD_GLOBAL)
                        except OSError:
                            pass


def _load(name):
    """GPU si se puede; si CUDA falla al cargar, CPU sin mas."""
    global last_device
    from faster_whisper import WhisperModel
    gpu = hardware()["gpu"]
    if gpu and cuda_ok():
        try:
            _cuda_paths()
            ct = "int8_float16" if gpu["cc"] >= 7.0 else "int8"
            m = WhisperModel(str(model_dir(name)), device="cuda",
                             compute_type=ct)
            last_device = "cuda"
            return m
        except Exception as e:                   # noqa: BLE001
            print("stt: cuda failed, using cpu:", e, file=sys.stderr)
    m = WhisperModel(str(model_dir(name)), device="cpu", compute_type="int8",
                     cpu_threads=max(1, (os.cpu_count() or 4) - 1))
    last_device = "cpu"
    return m


def _model(name):
    global _engine, _unload
    with _elock:
        if _engine is None or _engine[0] != name:
            _engine = None
            _engine = (name, _load(name))
        if _unload:
            _unload.cancel()
        _unload = threading.Timer(IDLE_UNLOAD, _drop)
        _unload.daemon = True
        _unload.start()
        return _engine[1]


def _drop():
    global _engine
    with _elock:
        _engine = None


def warm(model):
    """Carga el modelo en segundo plano al abrir el micro: mientras se
    habla, ya esta en memoria."""
    if FAKE or not ready(model):
        return
    name = resolve(model)
    threading.Thread(target=lambda: _safe(_model, name), daemon=True).start()


def _safe(fn, *a):
    try:
        fn(*a)
    except Exception:                            # noqa: BLE001
        pass


_tlock = threading.Lock()


def _tr_local(pcm, model, lang, prompt):
    """PCM int16 16 kHz mono -> (texto, idioma detectado)."""
    import numpy as np
    m = _model(resolve(model))
    x = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    with _tlock:                                 # uno a la vez: CPU/VRAM
        segs, info = m.transcribe(
            x, language=lang or None, vad_filter=True,
            beam_size=5 if last_device == "cuda" else 1,
            initial_prompt=prompt or None, condition_on_previous_text=False)
        text = " ".join(s.text.strip() for s in segs).strip()
    det = info.language if getattr(info, "language_probability", 0) > .6 else ""
    return text, det


def wav(pcm):
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)
    return b.getvalue()


# ---------- dictado en vivo
# El navegador manda PCM int16 a 16 kHz en trozos mientras se habla. Un hilo
# por sesion retranscribe el tramo abierto (desde el ultimo corte) cada vez
# que llega audio nuevo: eso es el texto provisional. Al ver una pausa de
# PAUSE_S, el tramo hasta ella se transcribe entero y queda fijo; el
# siguiente empieza ahi. Asi cada pasada cuesta una frase, no todo el
# dictado. Las pausas salen de la energia del audio, no del motor: vale
# igual para el motor local y para cualquier servidor OpenAI.

RATE = 16000
FRAME = 480                 # 30 ms
PAUSE_S = .6
TAIL_MAX_S = 20             # sin pausas, se corta igual
LIVE_MAX_S = 300
LIVE_IDLE = 60              # s sin trozos: la sesion se tira
STEP_S = .4                 # audio nuevo minimo para otra pasada


class Live:
    def __init__(self, cfg, lang):
        self.cfg = dict(cfg)
        self.lang = lang
        self.pcm = bytearray()
        self.rms = []                    # energia por trama de 30 ms
        self.cut = 0                     # muestra donde empieza el tramo abierto
        self.fixed = []                  # textos de los tramos cerrados
        self.tent = ""
        self.error = ""
        self.seen = 0
        self.final = False
        self.closed = False
        self.done = threading.Event()
        self.touched = time.monotonic()
        self.cv = threading.Condition()
        threading.Thread(target=self._run, daemon=True).start()

    # ---- entrada

    @property
    def full(self):
        return len(self.pcm) >= LIVE_MAX_S * RATE * 2

    def feed(self, off, data):
        """`off` = bytes ya mandados antes de este trozo; un reintento que
        repite audio no lo duplica."""
        with self.cv:
            self.touched = time.monotonic()
            have = len(self.pcm)
            if off > have:
                return False
            data = data[have - off:]
            room = LIVE_MAX_S * RATE * 2 - have
            data = data[:max(0, room) // 2 * 2]
            if data:
                self.pcm += data
                self.cv.notify()
            return True

    def view(self):
        with self.cv:
            self.touched = time.monotonic()
            return {"text": self._text(), "tent": self.tent,
                    "error": self.error, "full": self.full}

    def finish(self, timeout=180):
        with self.cv:
            self.final = True
            self.cv.notify()
        self.done.wait(timeout)
        with self.cv:
            return {"text": self._text(), "error": self.error}

    def close(self):
        with self.cv:
            self.closed = True
            self.cv.notify()

    def _text(self):
        return " ".join(t for t in self.fixed if t).strip()

    # ---- trabajo

    def _run(self):
        while True:
            with self.cv:
                while (not self.closed and not self.final
                       and len(self.pcm) // 2 - self.seen < STEP_S * RATE):
                    self.cv.wait(1)
                if self.closed:
                    self.done.set()
                    return
                final = self.final
                n = len(self.pcm) // 2
                pcm = bytes(self.pcm[:n * 2])
            self.seen = n
            try:
                if self._pass(pcm, n, final):
                    self.seen = self.cut     # tras un corte, lo que siga ya
            except Exception as e:               # noqa: BLE001 - va a la UI
                self.error = str(e)[:200]
            if final:
                self.done.set()
                return

    def _energy(self, pcm, n):
        for i in range(len(self.rms), n // FRAME):
            a = array("h", pcm[i * FRAME * 2:(i + 1) * FRAME * 2])
            self.rms.append((sum(v * v for v in a) / FRAME) ** .5)

    def _thr(self):
        # suelo de ruido de los ultimos ~10 s; el navegador ya quita ruido y
        # ajusta la ganancia, asi que el umbral fijo casi siempre manda
        tail = sorted(self.rms[-330:])
        floor = tail[len(tail) // 10] if tail else 0
        return max(250.0, floor * 3)

    def _speech(self, a, b):
        thr = self._thr()
        f0, f1 = a // FRAME, b // FRAME
        return sum(1 for r in self.rms[f0:f1] if r > thr) >= 5

    def _find_cut(self, n):
        """Muestra donde cerrar el tramo abierto, o None."""
        thr = self._thr()
        f0, f1 = self.cut // FRAME, n // FRAME
        need = int(PAUSE_S * 1000 / 30)
        best, run = None, 0
        for f in range(f0, f1):
            run = run + 1 if self.rms[f] <= thr else 0
            if run == need:
                best = (f - need + 1) * FRAME + int(.3 * RATE)
        if best is None and n - self.cut > TAIL_MAX_S * RATE:
            lo = f0 + int(10 * RATE / FRAME)
            hi = f1 - int(1 * RATE / FRAME)
            if hi > lo:
                f = min(range(lo, hi), key=lambda i: self.rms[i])
                best = f * FRAME
        return best

    # sin prompt: con el texto previo como contexto, large-v3 se salta el
    # principio del tramo (medido: "una prueba del dictado" -> "del dictado.")
    def _tr(self, pcm):
        prompt = ""
        if self.cfg.get("engine") == "remote":
            return transcribe_remote(wav(pcm), "audio/wav", self.cfg,
                                     self.lang, prompt)
        if FAKE:
            time.sleep(.05)
            k = max(1, round(len(pcm) / 2 / RATE))
            return " ".join(["hola"] * k)
        text, det = _tr_local(pcm, self.cfg.get("model"), self.lang, prompt)
        if det and not self.lang and text:
            self.lang = det          # el resto del dictado, sin saltar de idioma
        return text

    def _close_to(self, pcm, end):
        if self._speech(self.cut, end):
            t = self._tr(pcm[self.cut * 2:end * 2])
            with self.cv:
                self.fixed.append(t)
                self.tent = ""
        else:
            with self.cv:
                self.tent = ""
        self.cut = end

    def _pass(self, pcm, n, final):
        self._energy(pcm, n)
        if final:
            if n > self.cut:
                self._close_to(pcm, n)
            return
        c = self._find_cut(n)
        if c is not None and c > self.cut:
            self._close_to(pcm, min(c, n))
            return True
        if not self._speech(self.cut, n):
            return False
        t = self._tr(pcm[self.cut * 2:n * 2])
        with self.cv:
            self.tent = t
        return False


_live = {}
_llock = threading.Lock()


def live_open(sid, cfg, lang):
    with _llock:
        now = time.monotonic()
        for k in [k for k, v in _live.items() if now - v.touched > LIVE_IDLE]:
            _live.pop(k).close()
        s = _live.get(sid)
        if s is None:
            s = _live[sid] = Live(cfg, lang)
        return s


def live_get(sid):
    with _llock:
        return _live.get(sid)


def live_drop(sid):
    with _llock:
        s = _live.pop(sid, None)
    if s:
        s.close()


# ---------- motor remoto

def endpoint(url):
    u = (url or "").strip().rstrip("/")
    if not u:
        return ""
    if u.endswith("/audio/transcriptions"):
        return u
    return u + "/audio/transcriptions"


def transcribe_remote(audio, mime, cfg, lang, prompt=""):
    url = endpoint(cfg.get("url"))
    if not url:
        raise RuntimeError("no server")
    ext = {"audio/webm": "webm", "audio/mp4": "m4a", "audio/ogg": "ogg",
           "audio/wav": "wav", "audio/mpeg": "mp3"}.get(
               (mime or "").split(";")[0].strip(), "webm")
    data = {"model": cfg.get("rmodel") or "whisper-1",
            "response_format": "json"}
    if lang:
        data["language"] = lang
    if prompt:
        data["prompt"] = prompt
    hdr = {}
    if cfg.get("key"):
        hdr["Authorization"] = "Bearer " + cfg["key"]
    r = requests.post(url, headers=hdr, data=data, timeout=120,
                      files={"file": ("audio." + ext, audio,
                                      mime or "application/octet-stream")})
    if r.status_code >= 400:
        raise RuntimeError("HTTP %d" % r.status_code)
    try:
        return str(r.json().get("text") or "").strip()
    except ValueError:
        return r.text.strip()
