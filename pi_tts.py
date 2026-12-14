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
import unicodedata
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
           ("→", " a "), ("⇒", " entonces "), ("€", " euros"), ("&", " y "),
           ("+", " más "), ("−", " menos "), ("×", " por "), ("–", " a "),
           # espeak en espanol calla estos o los dice en ingles
           ("≤", " menor o igual que "), ("≥", " mayor o igual que "),
           ("≠", " distinto de "), ("±", " más menos "), ("∞", " infinito "),
           ("÷", " entre "), ("√", " raíz de "), ("½", " un medio"),
           ("¼", " un cuarto"), ("¾", " tres cuartos"), ("²", " al cuadrado"),
           ("³", " al cubo"), ("℃", " grados"),
           # electronica: kΩ salia "ka omega", µ con acento ingles
           ("kΩ", " kiloohmios"), ("MΩ", " megaohmios"), ("mΩ", " miliohmios"),
           ("Ω", " ohmios"), ("µ", "micro"), ("μ", "micro")],
    "en": [("≈", " approximately "), ("~", " about "), ("↔", " and "),
           ("→", " to "), ("⇒", " so "), ("€", " euros"), ("&", " and "),
           ("+", " plus "), ("−", " minus "), ("×", " times "), ("–", " to "),
           ("≤", " less than or equal to "), ("≥", " greater than or equal to "),
           ("≠", " not equal to "), ("±", " plus or minus "),
           ("∞", " infinity "), ("÷", " divided by "), ("√", " square root of "),
           ("½", " one half"), ("¼", " one quarter"), ("¾", " three quarters"),
           ("²", " squared"), ("³", " cubed"), ("℃", " degrees"),
           ("kΩ", " kilohms"), ("MΩ", " megohms"), ("mΩ", " milliohms"),
           ("Ω", " ohms"), ("µ", "micro"), ("μ", "micro")],
}
NUMBER_SIGN = {"es": "número ", "en": "number "}
# lo que espeak no sabe leer lo deletrea por su NOMBRE ("Japanese letter"
# por cada caracter, "marca de verificacion negra", "circunflejo"...). Pasa
# solo lo que suena: letras latinas y griegas, cifras ASCII, puntuacion
# normal y estos signos
ASCII_MUTE = set("*^\\|`_<>{}[]#~")
KEEP_MARKS = set("¿¡«»“”‘’„‚…—§°ºª")       # 1º = primero


def speakable(text):
    out = []
    for ch in unicodedata.normalize("NFC", text):
        if ch.isascii():
            out.append(" " if ch in ASCII_MUTE else ch)
            continue
        cat = unicodedata.category(ch)
        if ch in KEEP_MARKS or ch == EN_MARK:    # antes: º y ª son letras
            out.append(ch)
        elif cat[0] == "L":
            name = unicodedata.name(ch, "")
            out.append(ch if name.startswith(("LATIN", "GREEK")) else " ")
        elif cat == "Sc":
            out.append(ch)
        elif cat[0] in "NSPZ":
            out.append(" ")
        # marcas combinantes y de control (ZWJ, selector de emoji): fuera
    return "".join(out)
ES_RE = re.compile(r"[áéíóúñ¿¡]|\b(el|la|los|las|que|de|en|y|es|un|una|por"
                   r"|para|con|no|lo|se|del|al|pero|como)\b", re.I)
EN_RE = re.compile(r"\b(the|and|is|of|to|in|that|it|for|with|you|this|are"
                   r"|be|on|as|not|but|can|if)\b", re.I)
EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF☀-➿️‍]")
PATH_RE = re.compile(r"(?:[A-Za-z]:)?(?:[\w.~-]*[\\/]){2,}([\w.-]+)")


# ---------- normalizacion: lo que espeak lee mal, a palabras (es y en)
# Medido sobre ~5300 respuestas reales: siglas, identificadores, ficheros,
# unidades, versiones y codigo en linea son casi todo el ruido.

EN_MARK = "\ue000"          # prefijo: esta palabra va con fonemas ingleses
TABLE_SAY = {"es": "Ver tabla en el chat.", "en": "See the table in the chat."}
CODE_SAY = {"es": "Ver código en el chat.", "en": "See the code in the chat."}
CODE_SLOT = "\ue001"         # hueco de un bloque de codigo, linea propia
MONTHS = {
    "es": ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
           "agosto", "septiembre", "octubre", "noviembre", "diciembre"],
    "en": ["January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December"],
}
WORDS = {
    "point": {"es": " punto ", "en": " point "},
    "version": {"es": "versión ", "en": "version "},
    "to": {"es": " a ", "en": " to "},
    "of": {"es": " de ", "en": " of "},
    "or": {"es": " o ", "en": " or "},
    "minus": {"es": "menos ", "en": "minus "},
    "times": {"es": " veces", "en": " times"},
    "by": {"es": "por ", "en": "times "},
    "dot": {"es": " punto ", "en": " dot "},
    "per_s": {"es": " por segundo", "en": " per second"},
}
# (singular, plural) por idioma; solo tras un numero ("A" suelta es letra)
UNITS = {
    "px": (("píxel", "píxeles"), ("pixel", "pixels")),
    "KB": (("kilobyte", "kilobytes"), ("kilobyte", "kilobytes")),
    "kB": (("kilobyte", "kilobytes"), ("kilobyte", "kilobytes")),
    "KiB": (("kilobyte", "kilobytes"), ("kilobyte", "kilobytes")),
    "MB": (("mega", "megas"), ("megabyte", "megabytes")),
    "MiB": (("mega", "megas"), ("megabyte", "megabytes")),
    "GB": (("giga", "gigas"), ("gigabyte", "gigabytes")),
    "GiB": (("giga", "gigas"), ("gigabyte", "gigabytes")),
    "TB": (("tera", "teras"), ("terabyte", "terabytes")),
    "s": (("segundo", "segundos"), ("second", "seconds")),
    "seg": (("segundo", "segundos"), ("second", "seconds")),
    "ms": (("milisegundo", "milisegundos"), ("millisecond", "milliseconds")),
    "µs": (("microsegundo", "microsegundos"), ("microsecond", "microseconds")),
    "us": (("microsegundo", "microsegundos"), ("microsecond", "microseconds")),
    "ns": (("nanosegundo", "nanosegundos"), ("nanosecond", "nanoseconds")),
    "min": (("minuto", "minutos"), ("minute", "minutes")),
    "h": (("hora", "horas"), ("hour", "hours")),
    "fps": (("fotograma por segundo", "fotogramas por segundo"),
            ("frame per second", "frames per second")),
    "t/s": (("token por segundo", "tokens por segundo"),
            ("token per second", "tokens per second")),
    "tok/s": (("token por segundo", "tokens por segundo"),
              ("token per second", "tokens per second")),
    "kbps": (("kilobit por segundo", "kilobits por segundo"),
             ("kilobit per second", "kilobits per second")),
    "Mbps": (("megabit por segundo", "megabits por segundo"),
             ("megabit per second", "megabits per second")),
    "Gbps": (("gigabit por segundo", "gigabits por segundo"),
             ("gigabit per second", "gigabits per second")),
    "rpm": (("revolución por minuto", "revoluciones por minuto"),
            ("revolution per minute", "revolutions per minute")),
    "V": (("voltio", "voltios"), ("volt", "volts")),
    "mV": (("milivoltio", "milivoltios"), ("millivolt", "millivolts")),
    "kV": (("kilovoltio", "kilovoltios"), ("kilovolt", "kilovolts")),
    "A": (("amperio", "amperios"), ("amp", "amps")),
    "mA": (("miliamperio", "miliamperios"), ("milliamp", "milliamps")),
    "µA": (("microamperio", "microamperios"), ("microamp", "microamps")),
    "uA": (("microamperio", "microamperios"), ("microamp", "microamps")),
    "W": (("vatio", "vatios"), ("watt", "watts")),
    "mW": (("milivatio", "milivatios"), ("milliwatt", "milliwatts")),
    "kW": (("kilovatio", "kilovatios"), ("kilowatt", "kilowatts")),
    "Wh": (("vatio hora", "vatios hora"), ("watt hour", "watt hours")),
    "kWh": (("kilovatio hora", "kilovatios hora"),
            ("kilowatt hour", "kilowatt hours")),
    "mAh": (("miliamperio hora", "miliamperios hora"),
            ("milliamp hour", "milliamp hours")),
    "Hz": (("hercio", "hercios"), ("hertz", "hertz")),
    "kHz": (("kilohercio", "kilohercios"), ("kilohertz", "kilohertz")),
    "MHz": (("megahercio", "megahercios"), ("megahertz", "megahertz")),
    "GHz": (("gigahercio", "gigahercios"), ("gigahertz", "gigahertz")),
    "F": (("faradio", "faradios"), ("farad", "farads")),
    "mF": (("milifaradio", "milifaradios"), ("millifarad", "millifarads")),
    "µF": (("microfaradio", "microfaradios"), ("microfarad", "microfarads")),
    "uF": (("microfaradio", "microfaradios"), ("microfarad", "microfarads")),
    "nF": (("nanofaradio", "nanofaradios"), ("nanofarad", "nanofarads")),
    "pF": (("picofaradio", "picofaradios"), ("picofarad", "picofarads")),
    "H": (("henrio", "henrios"), ("henry", "henries")),
    "mH": (("milihenrio", "milihenrios"), ("millihenry", "millihenries")),
    "µH": (("microhenrio", "microhenrios"), ("microhenry", "microhenries")),
    "uH": (("microhenrio", "microhenrios"), ("microhenry", "microhenries")),
    "dB": (("decibelio", "decibelios"), ("decibel", "decibels")),
    "dBm": (("decibelio milivatio", "decibelios milivatio"),
            ("dBm", "dBm")),
    "mm": (("milímetro", "milímetros"), ("millimeter", "millimeters")),
    "cm": (("centímetro", "centímetros"), ("centimeter", "centimeters")),
    "km": (("kilómetro", "kilómetros"), ("kilometer", "kilometers")),
    "kg": (("kilo", "kilos"), ("kilogram", "kilograms")),
    "g": (("gramo", "gramos"), ("gram", "grams")),
    "mg": (("miligramo", "miligramos"), ("milligram", "milligrams")),
    "°C": (("grado centígrado", "grados centígrados"),
           ("degree Celsius", "degrees Celsius")),
    "ºC": (("grado centígrado", "grados centígrados"),
           ("degree Celsius", "degrees Celsius")),
    "kΩ": (("kiloohmio", "kiloohmios"), ("kilohm", "kilohms")),
    "MΩ": (("megaohmio", "megaohmios"), ("megohm", "megohms")),
    "Ω": (("ohmio", "ohmios"), ("ohm", "ohms")),
}
UNIT_RE = re.compile(
    r"(?<![\w.,])(-?\d+(?:[.,]\d+)?)\s?("
    + "|".join(re.escape(u) for u in sorted(UNITS, key=len, reverse=True))
    + r")(/s)?(?![\w/])")
# por si mismas, sin numero delante
RATE_ALONE = {"t/s": ("tokens por segundo", "tokens per second"),
              "tok/s": ("tokens por segundo", "tokens per second"),
              "GB/s": ("gigas por segundo", "gigabytes per second"),
              "MB/s": ("megas por segundo", "megabytes per second")}
# extensiones: diccionario aparte (tts_formats.py, ~480 formatos)
from tts_formats import FORMATS                              # noqa: E402
_EXT_ALT = "|".join(sorted((re.escape(e) for e in FORMATS), key=len, reverse=True))
# nombre.ext[:linea]; el nombre puede llevar puntos, guiones y version
FILE_RE = re.compile(r"(?<![\w.@/])([A-Za-z_][\w.-]*?)\.((?i:" + _EXT_ALT
                     + r")|[a-z][a-z0-9]{1,7})(?::(\d+))?(?!\w|\.\w)")
EXT_ALONE_RE = re.compile(r"(?<![\w.])\.((?i:" + _EXT_ALT + r"))(?!\w|\.\w)")
# siglas que se leen como palabra (o asi)
ACR_SAY = {"OK": ("okey", "okay"), "JSON": ("yeison", "jason"),
           "YAML": ("yamel", "yaml"), "TOML": ("tomel", "toml"),
           "WIFI": ("wifi", "wifi"), "UART": ("uart", "you art"),
           "SQL": ("ese cu ele", "sequel"), "GIF": ("gif", "gif"),
           "OFF": ("off", "off"), "ON": ("on", "on"), "PREV": ("prev", "prev"),
           "FLAC": ("flac", "flac"), "NAND": ("nand", "nand"),
           "JPEG": ("jota peg", "jay peg"), "VRAM": ("uve ram", "V RAM"),
           "ASCII": ("asqui", "asky"), "LINUX": ("linux", "linux")}
ACR_SPELL = {"UI", "IO", "IP", "ID", "AI", "IA", "UX", "HTTPS", "HTTP",
             "NMEA", "GPIO", "IGBT", "AAPT", "CORS", "PID", "AVX", "DAC",
             "UV", "CI", "IQ", "UD", "EA", "TEV", "ESP", "CSV"}
VOWELS = set("AEIOU")
ROMAN_RE = re.compile(r"X{0,3}(?:IX|IV|V?I{0,3})")
CV_RE = re.compile(r"(?:[^AEIOU]?[AEIOU])+[^AEIOU]?")
ACR_RE = re.compile(r"(?<![\w.-])([A-Z]{2,7})(s?)(?:-?(\d+))?(?!\w|\.\w)")
NO_SPLIT = {"iOS", "macOS", "iPhone", "iPad", "GitHub", "GitLab",
            "JavaScript", "TypeScript", "PowerShell", "YouTube", "WiFi",
            "LiPo", "WebSocket", "OpenAI", "ChatGPT", "LaTeX", "NaN",
            "PyPI", "npm", "VSCode", "IntelliJ", "OneDrive", "MacBook",
            "dB", "dBm", "kHz", "MHz", "GHz", "KiB", "MiB", "GiB", "mAh",
            "kWh"}
IDENT_RE = re.compile(r"(?<![\w.\-/])(?:[a-z]+[A-Z][A-Za-z0-9]*|[A-Z][a-z]+"
                      r"[A-Z][A-Za-z0-9]*|[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+)"
                      r"(?![\w/])")
FLAG_RE = re.compile(r"(?<![\w-])--?([A-Za-z][\w-]*)")
CODE_SYM = re.compile(r"[=$(){};<>\"'|]|^[^\w~.]|\s-")   # rutas C:\ y ~/ pasan
SECRETS = [
    re.compile(r"(?i)\b(password|passwd|pwd|contraseña|clave|token|secret|"
               r"api[_-]?key|apikey|auth)(\s*[:=]\s*)\S+"),
    re.compile(r"[^\s:]+:\S*@\S*"),                              # user:pass@...
    re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*"),                 # correo, user@host
    re.compile(r"(?<![\w.])\d{1,3}(?:\.\d{1,3}){1,3}(?:\.[x*]|/\d{1,2})(?!\w)"),  # redes
    re.compile(r"(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?(?!\w|\.\w)"),  # IP
    re.compile(r"(?<![\w.])(?=[\w-]*\d)(?=[\w-]*[A-Za-z])[\w-]{24,}(?!\w|\.\w)"),
    re.compile(r"(?<![\w.])(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,64}(?!\w|\.\w)"),
    re.compile(r"(?<![\w.])0x[0-9A-Fa-f]+(?!\w)"),            # todo 0x
    re.compile(r"(?<![\w.])(?=[0-9A-Fa-f]*\d)(?=[0-9A-Fa-f]*[A-Fa-f])"
               r"[0-9A-Fa-f]{6,}(?!\w|\.\w)"),                  # 8002EA08
]
# mayusculas: palabras cortas que son palabra, no sigla, por idioma
FUNC = {
    "es": set("EL LA LOS LAS UN UNA UNO DE DEL AL A EN Y E O U QUE ES SON SE "
              "LO LE LES ME MI TU SU NO SI YA MUY HAY CON POR PARA SIN PERO "
              "COMO MAS".split()),
    "en": set("THE A AN OF TO IN ON AT IS ARE WAS WERE BE IT ITS THIS THAT AND "
              "OR NOT NO YES BUT IF SO DO DOES DID HAS HAVE CAN WILL MY YOUR WE "
              "YOU HE SHE THEY FOR WITH FROM BY AS ALL".split()),
}
SHORT = {
    "es": FUNC["es"] | set("ESTO ESTA ESTE ESO ESA ESE AQUI SOLO TODO NADA "
                           "BIEN MAL ASI HAZ PON MIRA OJO ALGO CADA OTRO OTRA "
                           "DOS TRES AUN VER DAR IR VOY FUE ERA HOY YO OS NI "
                           "TAN VEZ DIA MES AÑO HORA FIN SUS MIS TUS NOS".split()),
    "en": FUNC["en"] | set("GOOD BAD NEW OLD DONE STOP WAIT NOTE TODO READ "
                           "MOVE HEAD MUST ONLY JUST HERE NOW WHAT WHY HOW WHO "
                           "WHEN THEN THAN VERY WELL SURE NEXT LAST ONE TWO "
                           "SAME FIX KEEP MAKE TAKE GIVE SEE LOOK OUT OFF".split()),
}
CAPS_RUN = re.compile(r"(?:\b[A-ZÁÉÍÓÚÜÑ]+\b[\s,;:¡!¿?.]+){2,}\b[A-ZÁÉÍÓÚÜÑ]+\b")


def _shout(m, lang):
    """Un tramo en mayusculas que es una frase (tilde, o palabra funcional),
    a minusculas; una lista de siglas (DVD, DSP, AI) se queda."""
    run = m.group(0)
    words = re.findall(r"[A-ZÁÉÍÓÚÜÑ]+", run)
    func = sum(w in FUNC["es"] or w in FUNC["en"] for w in words)
    seps = re.findall(r"[^A-ZÁÉÍÓÚÜÑ]+", run)
    if sum("," in x for x in seps) * 2 >= len(seps) and not re.search(
            r"[ÁÉÍÓÚÜÑ]", run):
        return run                               # CLE, ALE, WE: una lista
    # una tilde, o un cuarto de palabras funcionales: "DEFAULT DE PI" si,
    # "ARAM, AI, AX, SI, GX" (un SI suelto en una lista) no
    if re.search(r"[ÁÉÍÓÚÜÑ]", run) or func and func * 4 >= len(words):
        return run.lower()
    return run


OPS = [("===", (" igual a ", " equals ")), ("!==", (" distinto de ", " not equal to ")),
       (">=", (" mayor o igual que ", " greater than or equal to ")),
       ("<=", (" menor o igual que ", " less than or equal to ")),
       ("!=", (" distinto de ", " not equal to ")), ("==", (" igual a ", " equals ")),
       ("=>", (" entonces ", " then ")), ("->", (" a ", " to ")),
       ("<-", (" desde ", " from ")), ("&&", (" y ", " and ")),
       ("||", (" o ", " or "))]


PER = {"frame", "s", "seg", "segundo", "second", "min", "minuto", "minute",
       "h", "hora", "hour", "dia", "día", "day", "bloque", "block", "pagina",
       "página", "page", "token", "tick", "ciclo", "cycle", "paso", "step",
       "request", "petición", "llamada", "call", "muestra", "sample", "vuelta",
       "iteración", "iteration", "frame", "batch", "lote", "mes", "month",
       "año", "year", "semana", "week", "usuario", "user", "core", "núcleo"}
PATHISH = {"origin", "upstream", "application", "image", "audio", "video",
           "text", "font", "multipart", "releases", "r", "u", "android", "src",
           "shaders", "docs", "tests", "static", "app", "lib", "assets", "res",
           "usr", "etc", "var", "opt", "home", "tmp", "bin", "build", "dist",
           "node_modules", "refs", "heads", "tags", "feature", "fix", "main"}


def _slash(m, lang):
    a, b = m.group(1), m.group(2)
    if b.lower() in PER:
        return a + (" por " if lang == "es" else " per ") + b
    if a.lower() in PATHISH:
        return b
    return a + WORDS["or"][lang] + b


def _li(lang):
    return 0 if lang == "es" else 1


def _en(words):
    """Cada palabra, con fonemas ingleses."""
    return " ".join(EN_MARK + w for w in words.split() if w)


def _unit(m, lang):
    num, u, per = m.group(1), m.group(2), m.group(3)
    one = num.lstrip("-") in ("1", "1.0", "1,0")
    word = UNITS[u][_li(lang)][0 if one else 1]
    num = num.replace("-", WORDS["minus"][lang], 1) if num.startswith("-") else num
    return "%s %s%s" % (num, word, WORDS["per_s"][lang] if per else "")


def _acr(m, lang):
    letters, plural, num = m.group(1), m.group(2), m.group(3)
    if letters in ACR_SAY:
        say = ACR_SAY[letters][_li(lang)]
    elif letters in SHORT[lang] and not num:     # ESTO, SOLO, HERE: palabra
        return (letters + plural).lower()
    elif ROMAN_RE.fullmatch(letters) and not plural and not num:
        return letters                           # VI, IX, XII: espeak los cuenta
    elif letters in ACR_SPELL or not (set(letters) & VOWELS) or len(letters) == 2 or (
            len(letters) <= 4 and not CV_RE.fullmatch(letters)):
        say = " ".join(letters)
        plural = ""
    else:
        say = letters
    return say + plural + (" " + num if num else "")


def _say_ext(ext):
    """Extension -> como se dice: palabra con fonemas ingleses, o letras."""
    v = FORMATS.get(ext.lower())
    if v is None:                                # no listada: palabra si suena
        v = ext if len(ext) >= 3 and CV_RE.fullmatch(ext.upper()) else ""
    if not v:
        return " ".join(ext.upper())
    return " ".join(w if len(w) == 1 or w.isdigit() else EN_MARK + w
                    for w in v.split())


ES_END = re.compile(r"(?:[ao]s?|ción|cion|dad|mente)$")


def _spanishy(w):
    """Palabra de nombre de fichero con pinta espanola: no se fuerza ingles."""
    lw = w.lower()
    if re.search(r"[áéíóúñü]", lw):
        return True
    return (bool(ES_END.search(lw)) and lw not in EN_WORDS
            and not EN_SHAPE.search(lw))


def _say_name(name, lang):
    """Nombre de fichero: version dicha, trozos en ingles, siglas tal cual."""
    name = re.sub(r"[-_]?v?(\d+(?:\.\d+)+)", lambda m: " %s%s " % (
        WORDS["version"][lang], m.group(1).replace(".", " \ue002 ")), name)
    out = []
    for seg in name.split("."):
        seg = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", seg)
        words = []
        for w in re.split(r"[_\-\s]+", seg):
            if not w:
                continue
            if w.isupper() or w.isdigit() or w == "\ue002" or w in (
                    WORDS["version"][lang].strip(),) or _spanishy(w):
                words.append(w)                  # foto, placa: como el resto
            else:
                words.append(EN_MARK + w)
        out.append(" ".join(words))
    return WORDS["dot"][lang].join(out).replace("\ue002", WORDS["point"][lang].strip())


def _file(m, lang):
    line = m.group(3)
    return (_say_name(m.group(1), lang) + WORDS["dot"][lang] + _say_ext(m.group(2))
            + ((" línea " if lang == "es" else " line ") + line if line else ""))


def _ident(m):
    w = m.group(0)
    if w in NO_SPLIT:
        return _en(w)
    w = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|_", " ", w)
    return _en(w)


def _date(y, mo, d, lang):
    try:
        name = MONTHS[lang][int(mo) - 1]
    except (ValueError, IndexError):
        return None
    d = str(int(d))
    return ("%s de %s de %s" % (d, name, y) if lang == "es"
            else "%s %s, %s" % (name, d, y))


def normalize(p, lang):
    """Una frase de prosa -> lo que debe oirse, en es o en."""
    # codigo en linea: con simbolos de codigo, fuera; simple, se queda
    p = re.sub(r"`([^`]*)`", lambda m: "" if CODE_SYM.search(m.group(1))
               or len(m.group(1)) > 60 else m.group(1), p)
    for rx in SECRETS:                           # nunca en alto
        p = rx.sub(lambda m: m.group(1) if m.lastindex else "", p)
    p = re.sub(r"(?<!\w)%[sdfi](?!\w)", "", p)    # %s, %d de printf
    p = CAPS_RUN.sub(lambda m: _shout(m, lang), p)  # frase gritada: palabras
    p = re.sub(r"(?<![\w&])#[0-9a-fA-F]{3,8}(?!\w)", "", p)   # colores
    for op, words in OPS:                        # antes de que < > se callen
        p = re.sub(r"\s*%s\s*" % re.escape(op), words[_li(lang)], p)
    p = re.sub(r"\s?<\s?(?=\d)", (" menor que ", " less than ")[_li(lang)], p)
    p = re.sub(r"\s?>\s?(?=\d)", (" mayor que ", " greater than ")[_li(lang)], p)
    p = re.sub(r"\$(\d+(?:[.,]\d+)?)", lambda m: m.group(1)
               + (" dólares" if lang == "es" else " dollars"), p)
    p = re.sub(r"\bCtrl\b", "control", p)
    # fechas antes que rutas y rangos (14/12/2026 parecia una ruta)
    p = re.sub(r"(?<![\w.])(\d{4})-(\d{2})-(\d{2})(?:T[\d:.\-Z]+)?(?![\w])",
               lambda m: _date(m.group(1), m.group(2), m.group(3), lang)
               or m.group(0), p)
    p = re.sub(r"(?<![\w./])(\d{1,2})/(\d{1,2})/(\d{4})(?![\w/])",
               lambda m: _date(m.group(3), *((m.group(2), m.group(1))
                               if lang == "es" else (m.group(1), m.group(2))),
                               lang) or m.group(0), p)
    p = PATH_RE.sub(r"\1", p)                    # rutas largas: el fichero
    p = re.sub(r"(?<![\w.~-])(?:[\w.~-]+/)+([\w-]+\.[A-Za-z]\w{0,5})(?![\w/])",
               r"\1", p)                         # src/main.py -> main.py
    for k, v in RATE_ALONE.items():
        p = re.sub(r"(?<![\w/])%s(?![\w/])" % re.escape(k), v[_li(lang)], p)
    # numeros
    p = re.sub(r"(?<!\d)(\d{1,3})(?:[ \u00a0\u202f](\d{3}))+(?![\d.,])",
               lambda m: re.sub(r"[ \u00a0\u202f]", "", m.group(0)), p)
    p = re.sub(r"(?<![\w.])v?(\d+(?:\.\d+){2,})(?!\w|\.\w)",
               lambda m: m.group(0) if re.fullmatch(r"\d{1,3}(?:\.\d{3})+",
                                                    m.group(0))
               else (WORDS["version"][lang] if m.group(0)[0] == "v" else "")
               + WORDS["point"][lang].join(m.group(1).split(".")), p)
    p = re.sub(r"(?<![\w.])v(\d+\.\d+)(?!\w|\.\w)",
               lambda m: WORDS["version"][lang]
               + m.group(1).replace(".", WORDS["point"][lang]), p)
    if lang == "es":                             # 0.139: espeak lo leia "mil"
        p = re.sub(r"(?<![\w.])0\.(\d+)(?!\w|\.\w)",
                   lambda m: "0" + WORDS["point"][lang] + m.group(1), p)
    p = re.sub(r"(?<![\w.,/-])(\d+(?:[.,]\d+)?)(?:[-–]|\s[-–]\s)(\d+(?:[.,]\d+)?)"
               r"(?![\w/-]|[.,]\d)", lambda m: m.group(1) + WORDS["to"][lang]
               + m.group(2), p)
    p = re.sub(r"(?<![\w.,)])-(?=\d)", WORDS["minus"][lang], p)
    p = re.sub(r"(?<![\w.])(\d+(?:[.,]\d+)?)x(?!\w)",
               lambda m: m.group(1) + WORDS["times"][lang], p)
    p = re.sub(r"(?<![\w.])x(?!86|64|32)(\d+)(?!\w|\.\w)",
               lambda m: WORDS["by"][lang] + m.group(1), p)
    if lang == "es":
        p = re.sub(r"\b1er\b", "primer", p)
        p = re.sub(r"\b3er\b", "tercer", p)
    p = UNIT_RE.sub(lambda m: _unit(m, lang), p)
    p = re.sub(r"(?<![\w./])(\d+)/(\d+)(?![\w/]|\.\w)",
               lambda m: m.group(1) + WORDS["of"][lang] + m.group(2), p)
    p = re.sub(r"(?<![\w./\\-])([^\W\d_]{1,15})/([^\W\d_]{1,15})(?![\w/\\-]|\.\w)",
               lambda m: _slash(m, lang), p)
    # abreviaturas
    if lang == "es":
        p = re.sub(r"\bp\.\s?ej\.", "por ejemplo", p)
        p = re.sub(r"\be\.g\.", "por ejemplo", p)
        p = re.sub(r"\bi\.e\.", "es decir", p)
        p = re.sub(r"\bvs\.?(?=\s)", "frente a", p)
        p = re.sub(r"\b[nN]\.?\s?º", "número", p)
    else:
        p = re.sub(r"\be\.g\.", "for example", p)
        p = re.sub(r"\bi\.e\.", "that is", p)
        p = re.sub(r"\bvs\.?(?=\s)", "versus", p)
    # ficheros, flags, identificadores y siglas: lo de codigo, en ingles
    p = FILE_RE.sub(lambda m: _file(m, lang), p)
    p = EXT_ALONE_RE.sub(lambda m: WORDS["dot"][lang] + _say_ext(m.group(1)), p)
    p = FLAG_RE.sub(lambda m: _en(m.group(1).replace("-", " ")), p)
    p = IDENT_RE.sub(_ident, p)
    p = ACR_RE.sub(lambda m: _acr(m, lang), p)
    return re.sub(r"(?i)\b(versi[óo]n)\s+versi[óo]n\b", r"\1", p)


def lang_of(text):
    return "en" if len(EN_RE.findall(text)) > len(ES_RE.findall(text)) else "es"


def speech_parts(md):
    """Markdown de una respuesta -> (idioma, [(frase, fin de parrafo)]).
    Fuera el codigo, las tablas, los enlaces y el formato; las rutas, solo
    el fichero."""
    t = re.sub(r"\n*\[[^\]]*<hint:[\s\S]*\]\s*$", "", md or "")
    t = re.sub(r"```[\s\S]*?(?:```|$)", "\n\n" + CODE_SLOT + "\n\n", t)
    lang = lang_of(t.replace(CODE_SLOT, ""))
    paras, cur = [], []
    in_table = False
    for ln in t.split("\n"):
        s = ln.strip()
        if s == CODE_SLOT:                       # el codigo se ve, no se lee
            if cur:
                paras.append(" ".join(cur))
                cur = []
            if not paras or paras[-1] != CODE_SAY[lang]:
                paras.append(CODE_SAY[lang])
            in_table = False
            continue
        if s.startswith("|"):                    # la tabla se ve, no se lee
            if cur:
                paras.append(" ".join(cur))
                cur = []
            if not in_table:
                paras.append(TABLE_SAY[lang])
            in_table = True
            continue
        in_table = False
        if not s or re.fullmatch(r"[-*_]{3,}", s):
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
        p = re.sub(r"\*\*|__|(?<!\w)\*(?=\S)|(?<=\S)\*(?!\w)", "", p)
        p = normalize(p, lang)
        p = re.sub(r"#(?=\d)", NUMBER_SIGN[lang], p)
        p = re.sub(r"(?<=\d)\.(?=[ºª])", "", p)      # 1.º se lee "uno o"
        for a, b in SYMBOLS[lang]:
            p = p.replace(a, b)
        p = speakable(EMOJI_RE.sub("", p))
        p = re.sub(r"\s+", " ", p).strip()
        p = re.sub(r"(?<=[(\[¿¡]) | (?=[)\].,;:!?])", "", p)
        p = re.sub(r"([,;:])(?:\s*[,;:])+", r"\1", p)   # lo callado deja ",,"
        p = re.sub(r"[,;:]\s*(?=[.!?])", "", p)
        p = re.sub(r"^\s*[,;:.]\s*", "", p)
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
        if EN_MARK in tok:                       # identificador, fichero...
            lang, tok = "en-us", tok.replace(EN_MARK, "")
        else:
            lang = "en-us" if m and is_english(m.group()) else "es"
        if not m and runs and not re.search(r"\d", tok):
            lang = runs[-1][0]                   # signos: siguen al anterior
        # las cifras, en espanol: "Python 3.10" decia "three point one zero"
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
        a, rate = k.create(text.replace(EN_MARK, ""), voice=style,
                           speed=SPEED_BASE * speed, lang="en-us")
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
