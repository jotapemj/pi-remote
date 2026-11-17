"""Voz: lee en alto las respuestas con Kokoro (onnx), en este PC.

Opcional. El repo no trae nada: al activarla, el puente instala el paquete
`kokoro-onnx` en su propio Python y baja el modelo (~360 MB) a `voice/`,
comprobando el SHA-256. Medido en un i7-7700HQ: fp32 ~2x tiempo real y la
primera frase en ~0.4 s; el int8 va a 0.7x en CPUs sin VNNI, no sirve.

Voces: mezclas de estilo. La inglesa pone la entonacion (af_heart es la
mejor del modelo) y la espanola la pronunciacion. En ingles, la pura.
"""
import hashlib
import importlib
import importlib.util
import io
import math
import os
import re
import struct
import subprocess
import sys
import threading
import time
import wave
from collections import OrderedDict
from pathlib import Path

import requests

PKG = "kokoro-onnx==0.6.1"
BASE = ("https://github.com/thewh1teagle/kokoro-onnx/releases/download/"
        "model-files-v1.0/")
FILES = [
    ("kokoro-v1.0.onnx", 325532387,
     "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5"),
    ("voices-v1.0.bin", 28214398,
     "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d"),
]
TOTAL = sum(f[1] for f in FILES)
# el harness no baja 360 MB: instalacion simulada y un tono por frase
FAKE = os.environ.get("PI_TTS_FAKE") == "1"
DIR = Path(os.environ.get("PI_TTS_DIR")
           or Path(__file__).resolve().parent / "voice")
RATE = 24000
SPEED_BASE = 1.1                 # el 1x de la interfaz (decision de JP)
SPEEDS = (0.8, 1.0, 1.2, 1.5)
VOICES = {
    "female": {"es": [("af_heart", .6), ("ef_dora", .4)],
               "en": [("af_heart", 1.0)]},
    "male": {"es": [("am_michael", .6), ("em_alex", .4)],
             "en": [("am_michael", 1.0)]},
}
PAUSE_S, PAUSE_P = .18, .45      # silencio tras frase y tras parrafo
IDLE_UNLOAD = 600                # sin uso 10 min: fuera de la RAM

_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ---------- estado de la instalacion

def pkg_ok():
    if FAKE:
        return (DIR / "fake.pkg").exists()
    importlib.invalidate_caches()
    return importlib.util.find_spec("kokoro_onnx") is not None


def files_ok():
    if FAKE:
        return (DIR / "fake.model").exists()
    return all((DIR / n).is_file() and (DIR / n).stat().st_size == size
               for n, size, _ in FILES)


def ready():
    return pkg_ok() and files_ok()


class Installer:
    """Instala en un hilo. `report(dict)` recibe el progreso: phase
    (pkg|model|done|error), done/total en bytes y error."""

    def __init__(self, report):
        self.report = report
        self.thread = None
        self._last = 0

    @property
    def busy(self):
        return bool(self.thread and self.thread.is_alive())

    def start(self):
        if self.busy:
            return
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _say(self, force=False, **st):
        now = time.monotonic()
        if force or now - self._last > .4:      # no inundar el websocket
            self._last = now
            self.report(st)

    def _run(self):
        try:
            DIR.mkdir(parents=True, exist_ok=True)
            self._say(True, phase="pkg", done=0, total=TOTAL)
            if FAKE:
                time.sleep(.3)
                (DIR / "fake.pkg").write_text("ok")
                for i in range(1, 6):
                    time.sleep(.15)
                    self._say(True, phase="model", done=TOTAL * i // 5,
                              total=TOTAL)
                (DIR / "fake.model").write_text("ok")
            else:
                if not pkg_ok():
                    self._pip()
                base = 0
                for name, size, sha in FILES:
                    self._fetch(name, size, sha, base)
                    base += size
            self._say(True, phase="done", done=TOTAL, total=TOTAL)
        except Exception as e:                   # noqa: BLE001 - va a la UI
            self._say(True, phase="error", error=str(e)[:300])

    def _pip(self):
        r = subprocess.run(
            [sys.executable, "-m", "pip", "install", "-q",
             "--disable-pip-version-check", PKG],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=900, creationflags=_NOWIN)
        if r.returncode != 0 or not pkg_ok():
            tail = (r.stderr or r.stdout or "").strip().splitlines()
            raise RuntimeError("pip: " + (tail[-1] if tail else
                                          "exit %d" % r.returncode))

    def _fetch(self, name, size, sha, base):
        dest = DIR / name
        if dest.is_file() and dest.stat().st_size == size:
            return
        part = DIR / (name + ".part")
        h = hashlib.sha256()
        have = part.stat().st_size if part.exists() else 0
        if have > size:
            part.unlink()
            have = 0
        if have:                                 # reanuda lo ya bajado
            with open(part, "rb") as f:
                for blk in iter(lambda: f.read(1 << 20), b""):
                    h.update(blk)
        hdr = {"Range": "bytes=%d-" % have} if have else {}
        with requests.get(BASE + name, headers=hdr, stream=True,
                          timeout=30) as r:
            if have and r.status_code != 206:    # no reanuda: de cero
                have = 0
                h = hashlib.sha256()
            r.raise_for_status()
            with open(part, "ab" if have else "wb") as f:
                for blk in r.iter_content(1 << 16):
                    f.write(blk)
                    h.update(blk)
                    have += len(blk)
                    self._say(phase="model", done=base + have, total=TOTAL)
        if have != size or h.hexdigest() != sha:
            part.unlink(missing_ok=True)
            raise RuntimeError("%s: checksum mismatch" % name)
        part.replace(dest)


# ---------- texto que se lee

SYMBOLS = {
    "es": [("≈", " aproximadamente "), ("~", " unos "), ("↔", " con "),
           ("→", " a "), ("€", " euros"), ("&", " y "), ("+", " más "),
           ("×", " por "), ("–", " a ")],
    "en": [("≈", " approximately "), ("~", " about "), ("↔", " and "),
           ("→", " to "), ("€", " euros"), ("&", " and "), ("+", " plus "),
           ("×", " times "), ("–", " to ")],
}
ES_RE = re.compile(r"[áéíóúñ¿¡]|\b(el|la|los|las|que|de|en|y|es|un|una|por"
                   r"|para|con|no|lo|se|del|al|pero|como)\b", re.I)
EN_RE = re.compile(r"\b(the|and|is|of|to|in|that|it|for|with|you|this|are"
                   r"|be|on|as|not|but|can|if)\b", re.I)
EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF☀-➿️‍]")
PATH_RE = re.compile(r"(?:[A-Za-z]:)?(?:[\w.~-]*[\\/]){2,}([\w.-]+)")


def lang_of(text):
    return "en" if len(EN_RE.findall(text)) > len(ES_RE.findall(text)) else "es"


def speech_parts(md):
    """Markdown de una respuesta -> (idioma, [(frase, fin de parrafo)]).
    Fuera el codigo, las tablas, los enlaces y el formato; las rutas, solo
    el fichero."""
    t = re.sub(r"\n*\[[^\]]*<hint:[\s\S]*\]\s*$", "", md or "")
    t = re.sub(r"```[\s\S]*?(?:```|$)", "\n\n", t)
    lang = lang_of(t)
    paras, cur = [], []
    for ln in t.split("\n"):
        s = ln.strip()
        if not s or s.startswith("|") or re.fullmatch(r"[-*_]{3,}", s):
            if cur:
                paras.append(" ".join(cur))
                cur = []
            continue
        s = re.sub(r"^(#{1,6}|>|[-*+]|\d+[.)])\s+", "", s)
        if not re.search(r"[.!?:;…]$", s):
            s += "."                             # cierra la entonacion
        cur.append(s)
    if cur:
        paras.append(" ".join(cur))
    out = []
    for p in paras:
        p = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", p)
        p = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", p)
        p = re.sub(r"https?://\S+", "", p)
        p = re.sub(r"`([^`]*)`", r"\1", p)
        p = re.sub(r"\*\*|__|(?<!\w)\*(?=\S)|(?<=\S)\*(?!\w)", "", p)
        p = PATH_RE.sub(r"\1", p)
        for a, b in SYMBOLS[lang]:
            p = p.replace(a, b)
        p = EMOJI_RE.sub("", p)
        p = re.sub(r"\s+", " ", p).strip()
        p = re.sub(r"(?<=[(\[¿¡]) | (?=[)\].,;:!?])", "", p)
        if not re.search(r"\w", p):
            continue
        sents = [s for s in re.split(r"(?<=[.!?;:…])\s+", p) if s]
        merged = []
        for s in sents:                          # las muy cortas, juntas
            if merged and len(merged[-1]) < 25:
                merged[-1] += " " + s
            else:
                merged.append(s)
        for s in merged:                         # las muy largas, por comas
            while len(s) > 350 and ", " in s[:350]:
                cut = s.rfind(", ", 0, 350) + 1
                out.append((s[:cut].strip(), False))
                s = s[cut:].strip()
            out.append((s, False))
        if out:
            out[-1] = (out[-1][0], True)
    # lo que tarda en sonar es lo que tarda la primera frase (~0.04 s por
    # caracter en un i7-7700HQ): se corta en la primera coma si es larga
    if out and len(out[0][0]) > 40:
        s0, end0 = out[0]
        c = s0.find(", ", 15, 90)
        if c > 0:
            out[0:1] = [(s0[:c + 1], False), (s0[c + 2:], end0)]
    return lang, out


# ---------- sintesis

_engine = None
_elock = threading.Lock()
_unload = None


def _model():
    global _engine, _unload
    with _elock:
        if _engine is None:
            from kokoro_onnx import Kokoro
            _engine = Kokoro(str(DIR / FILES[0][0]), str(DIR / FILES[1][0]))
        if _unload:
            _unload.cancel()
        _unload = threading.Timer(IDLE_UNLOAD, _drop)
        _unload.daemon = True
        _unload.start()
        return _engine


def warm():
    """Carga y calienta el modelo en segundo plano. La primera inferencia
    de onnxruntime cuesta ~5 s (medido); el cliente lo pide al terminar una
    respuesta para que el play responda al momento."""
    if FAKE or not ready():
        return
    def go():
        try:
            k = _model()
            if not getattr(k, "_pi_warm", False):
                k.create("Hola.", voice="ef_dora", lang="es")
                k._pi_warm = True
        except Exception:                        # noqa: BLE001
            pass
    threading.Thread(target=go, daemon=True).start()


def _drop():
    global _engine
    with _elock:
        _engine = None


def _wav(samples, rate=RATE):
    """float32 [-1, 1] -> WAV PCM 16 bits mono."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples)
    return buf.getvalue()


# Ingles metido en una respuesta en espanol: con fonemas espanoles "gate"
# sale "gate" y "OK" sale "ok". Estas palabras (y las que tienen grafias
# que el espanol no usa) se fonetizan en ingles; las demas, en espanol.
EN_WORDS = set("""
ok okay gate commit commits push pull merge branch branches release releases
tag tags deploy build builds bug bugs debug log logs prompt prompts token
tokens script scripts software hardware firmware framework frontend backend
feature features issue issues checkout stash rebase reset fork forks thread
threads bridge remote server servers cloud chat stream streaming update
updates upgrade download downloads upload driver drivers layout link links
play stop toggle slider timeout delay buffer cache hash string strings array
input output default settings setting plugin plugins widget display touch
click scroll password user users username email online offline browser
folder path tool tools agent agents model models reasoning thinking steering
abort restart worktree worktrees readme workflow pipeline benchmark test
tests testing probe probes harness snapshot patch item items state setup
install installer package packages shell bash keyboard mouse laptop
smartphone notebook desktop screenshot screen fade smooth block card cards
sheet header footer button badge spinner loader dashboard feedback frame
frames width height key keys hook hooks guardrails permission permissions
approval allow deny session sessions provider providers store queue
follow up loop job jobs worker workers runner checkpoint context gateway
select config access
""".split())
EN_SHAPE = re.compile(r"w|sh|th|ck|ing$", re.I)   # "ee"/"oo": lee, cree, coordinar
WORD_RE = re.compile(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ']+")


def is_english(word):
    w = word.lower()
    if re.search(r"[áéíóúüñ]", w):
        return False
    return w in EN_WORDS or (len(w) > 2 and bool(EN_SHAPE.search(w)))


def mixed_phonemes(phonemize, text):
    """Fonemas de una frase espanola con las palabras inglesas en ingles.
    Las palabras seguidas de un mismo idioma van juntas: asi conservan la
    prosodia del tramo ("permission gate")."""
    runs = []                                    # [[lang, texto]]
    text = re.sub(r"(?<=\w)[-_](?=\w)", " ", text)   # pi-guardrails: dos
    for tok in text.split(" "):
        m = WORD_RE.search(tok)
        lang = "en-us" if m and is_english(m.group()) else "es"
        if not m and runs:
            lang = runs[-1][0]                   # numeros y signos: siguen
        if runs and runs[-1][0] == lang:
            runs[-1][1] += " " + tok
        else:
            runs.append([lang, tok])
    return " ".join(phonemize(t, lang).strip() for lang, t in runs
                    if t.strip())


def synth(text, voice, lang, speed, para_end):
    pause = PAUSE_P if para_end else PAUSE_S
    if FAKE:                                     # tono corto, sin modelo
        n = int(RATE * min(1.0, .02 * len(text)))
        pcm = b"".join(struct.pack("<h", int(3000 * math.sin(i / 8)))
                       for i in range(n))
        return _wav(pcm + b"\0\0" * int(RATE * pause))
    import numpy as np
    k = _model()
    mix = VOICES.get(voice, VOICES["female"])[lang]
    style = sum(k.get_voice_style(n) * w for n, w in mix)
    if lang == "es":                 # las palabras inglesas, con fonemas ingleses
        a, rate = k.create(mixed_phonemes(k.tokenizer.phonemize, text),
                           voice=style, speed=SPEED_BASE * speed,
                           lang="es", is_phonemes=True)
    else:
        a, rate = k.create(text, voice=style, speed=SPEED_BASE * speed,
                           lang="en-us")
    peak = float(np.abs(a).max()) or 1.0
    a = np.concatenate([a / peak * .9, np.zeros(int(rate * pause))])
    return _wav((a * 32767).astype("<i2").tobytes(), rate)


class Job:
    """Una respuesta troceada: sintetiza frase a frase en su hilo; quien
    pide la frase i espera a que este."""

    def __init__(self, text, voice, speed):
        self.lang, self.parts = speech_parts(text)
        self.voice, self.speed = voice, speed
        self.wavs = [None] * len(self.parts)
        self.err = None
        self.cancelled = False
        self.cond = threading.Condition()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        for i, (s, end) in enumerate(self.parts):
            if self.cancelled:
                return
            try:
                w = synth(s, self.voice, self.lang, self.speed, end)
            except Exception as e:               # noqa: BLE001
                with self.cond:
                    self.err = str(e)[:300]
                    self.cond.notify_all()
                return
            with self.cond:
                self.wavs[i] = w
                self.cond.notify_all()

    def get(self, i, timeout=90):
        with self.cond:
            self.cond.wait_for(lambda: self.wavs[i] is not None
                               or self.err or self.cancelled, timeout)
            return self.wavs[i]


_jobs = OrderedDict()
_jlock = threading.Lock()


def start(text, voice, speed):
    """-> (clave, numero de frases). Misma respuesta, misma voz y velocidad:
    se reutiliza. Las demas en curso se cancelan (una voz a la vez)."""
    if voice not in VOICES:
        voice = "female"
    if speed not in SPEEDS:
        speed = 1.0
    key = hashlib.sha1(("%s|%s|%s" % (voice, speed, text))
                       .encode("utf-8")).hexdigest()[:16]
    with _jlock:
        job = _jobs.get(key)
        for k, j in _jobs.items():
            if k != key:
                j.cancelled = True
        if job is None or job.err or job.cancelled:
            job = Job(text, voice, speed)
            _jobs[key] = job
        _jobs.move_to_end(key)
        while len(_jobs) > 4:
            _jobs.popitem(last=False)
    return key, len(job.parts)


def part(key, i):
    with _jlock:
        job = _jobs.get(key)
    if not job or not 0 <= i < len(job.parts):
        return None
    return job.get(i)
