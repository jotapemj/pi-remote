"""Extensiones de fichero y como se dicen, para la voz.

Valor "": se deletrea (las letras en el idioma de la frase: "pe ene ge" /
"P N G"). Valor con texto: se dice asi, con fonemas ingleses, que es como
se nombran; las letras sueltas y las cifras del valor van en el idioma de
la frase ("doc X" -> "doc equis").
"""

FORMATS = {
    # ---- codigo
    "py": "pie", "pyc": "pie C", "pyw": "pie W", "pyi": "pie I",
    "pyx": "pie X", "ipynb": "notebook", "js": "", "mjs": "", "cjs": "",
    "ts": "", "mts": "", "cts": "", "tsx": "", "jsx": "", "vue": "view",
    "svelte": "svelte", "astro": "astro", "c": "", "h": "", "cpp": "",
    "cc": "", "cxx": "", "hpp": "", "hh": "", "hxx": "", "cs": "",
    "java": "java", "class": "class", "jar": "jar", "kt": "", "kts": "",
    "scala": "scala", "groovy": "groovy", "gradle": "gradle", "go": "go",
    "rs": "", "rb": "", "erb": "", "php": "", "pl": "", "pm": "",
    "lua": "lua", "r": "", "jl": "", "swift": "swift", "m": "", "mm": "",
    "dart": "dart", "ex": "", "exs": "", "erl": "", "hs": "", "elm": "elm",
    "clj": "", "cljs": "", "fs": "", "fsx": "", "ml": "", "mli": "",
    "nim": "nim", "zig": "zig", "v": "", "sv": "", "vhd": "", "vhdl": "",
    "asm": "", "s": "", "ino": "ino", "pde": "", "sol": "sol",
    "wasm": "wasm", "wat": "wat", "d": "", "cr": "", "coffee": "coffee",
    "cmake": "cmake", "mk": "", "make": "make", "dockerfile": "dockerfile",
    # ---- scripts
    "sh": "", "bash": "bash", "zsh": "", "fish": "fish", "ps1": "",
    "psm1": "", "psd1": "", "bat": "bat", "cmd": "", "vbs": "",
    "ahk": "", "awk": "awk", "sed": "sed",
    # ---- web
    "html": "", "htm": "", "xhtml": "", "css": "", "scss": "", "sass": "sass",
    "less": "less", "styl": "", "ejs": "", "hbs": "", "pug": "pug",
    "jinja": "jinja", "j2": "",
    # ---- datos y configuracion
    "json": "jason", "jsonl": "jason L", "ndjson": "", "json5": "jason 5",
    "yaml": "yamel", "yml": "yamel", "toml": "tomel", "ini": "", "cfg": "config",
    "conf": "conf", "env": "env", "properties": "properties", "xml": "",
    "xsd": "", "xsl": "", "xslt": "", "plist": "plist", "csv": "", "tsv": "",
    "parquet": "parquet", "avro": "avro", "orc": "", "feather": "feather",
    "arrow": "arrow", "sqlite": "sequel lite", "sqlite3": "sequel lite 3",
    "db": "", "sql": "sequel", "mdb": "", "accdb": "", "dbf": "",
    "proto": "proto", "pb": "", "graphql": "graph Q L", "gql": "",
    "hcl": "", "tf": "", "tfvars": "", "lock": "lock", "reg": "reg",
    "inf": "", "editorconfig": "editor config", "gitignore": "git ignore",
    "gitattributes": "git attributes", "npmrc": "", "nvmrc": "",
    "prettierrc": "prettier", "eslintrc": "", "babelrc": "",
    # ---- documentos
    "md": "markdown", "markdown": "markdown", "mdx": "", "rst": "", "txt": "",
    "rtf": "", "tex": "tech", "bib": "bib", "pdf": "", "doc": "doc",
    "docx": "doc X", "odt": "", "xls": "", "xlsx": "", "ods": "", "ppt": "",
    "pptx": "", "odp": "", "epub": "E pub", "mobi": "mobi", "azw3": "",
    "djvu": "", "pages": "pages", "numbers": "numbers", "key": "key",
    "log": "log", "org": "org", "adoc": "",
    # ---- imagen
    "png": "", "jpg": "", "jpeg": "J peg", "gif": "gif", "bmp": "",
    "tif": "tiff", "tiff": "tiff", "webp": "web P", "avif": "", "heic": "heic",
    "heif": "", "ico": "", "icns": "", "svg": "", "eps": "", "ai": "",
    "psd": "", "xcf": "", "raw": "raw", "cr2": "", "cr3": "", "nef": "",
    "arw": "", "dng": "", "exr": "", "hdr": "", "tga": "", "dds": "",
    "ktx": "", "ktx2": "", "jxl": "",
    # ---- audio
    "mp3": "", "wav": "wave", "flac": "flac", "aac": "", "m4a": "",
    "ogg": "", "oga": "", "opus": "opus", "wma": "", "aiff": "", "aif": "",
    "mid": "midi", "midi": "midi", "amr": "", "ape": "", "alac": "",
    "musicxml": "music X M L", "mscz": "", "sf2": "", "sfz": "",
    # ---- video
    "mp4": "", "m4v": "", "mkv": "", "mov": "", "avi": "", "wmv": "",
    "flv": "", "webm": "web M", "mpg": "", "mpeg": "M peg", "3gp": "",
    "vob": "", "m2ts": "",
    # ---- 3D y CAD
    "obj": "", "fbx": "", "stl": "", "gltf": "", "glb": "", "blend": "blend",
    "dae": "", "3ds": "", "ply": "", "usd": "", "usdz": "", "step": "step",
    "stp": "", "iges": "", "igs": "", "dwg": "", "dxf": "", "skp": "",
    "3mf": "", "gcode": "G code", "f3d": "", "scad": "", "mat": "",
    "shader": "shader", "glsl": "", "hlsl": "", "frag": "frag",
    "vert": "vert", "comp": "comp", "spv": "",
    # ---- electronica, EDA y firmware
    "kicad_pcb": "kicad P C B", "kicad_sch": "kicad schematic",
    "kicad_pro": "kicad project", "kicad_mod": "kicad module",
    "kicad_sym": "kicad symbol", "sch": "", "brd": "", "pcb": "", "pcbdoc": "",
    "schdoc": "", "prjpcb": "", "gbr": "", "gbl": "", "gtl": "", "gbs": "",
    "gts": "", "gbo": "", "gto": "", "gko": "", "gm1": "", "drl": "",
    "xln": "", "gerber": "gerber", "hex": "hex", "bin": "bin", "elf": "elf",
    "map": "map", "lst": "", "ld": "", "uf2": "", "svd": "", "dts": "",
    "dtsi": "", "dtb": "", "bit": "bit", "bitstream": "bitstream",
    "xdc": "", "qsf": "", "ucf": "", "sdc": "", "ibs": "", "spice": "spice",
    "cir": "", "net": "net", "asc": "", "asy": "", "lib": "lib",
    "kicad_wks": "kicad worksheet", "fzz": "", "ioc": "", "uvprojx": "",
    "ewp": "", "sdkconfig": "S D K config",
    # ---- comprimidos, paquetes y binarios
    "zip": "zip", "rar": "rar", "7z": "7 zip", "tar": "tar", "gz": "",
    "tgz": "", "bz2": "", "xz": "", "zst": "", "lz4": "", "cab": "cab",
    "iso": "", "dmg": "", "img": "image", "apk": "", "aab": "", "ipa": "",
    "deb": "deb", "rpm": "", "msi": "", "exe": "", "dll": "", "so": "",
    "dylib": "dylib", "a": "", "o": "", "pkg": "", "appimage": "app image",
    "snap": "snap", "flatpak": "flatpak", "whl": "wheel", "egg": "egg",
    "gem": "gem", "nupkg": "", "crx": "", "xpi": "", "vsix": "",
    "sys": "sys", "drv": "", "efi": "", "rom": "rom",
    "vhdx": "", "vmdk": "", "qcow2": "", "ova": "", "ovf": "",
    # ---- fuentes
    "ttf": "", "otf": "", "woff": "woff", "woff2": "woff 2", "eot": "",
    "fnt": "",
    # ---- modelos de IA y numeros
    "onnx": "onyx", "pt": "", "pth": "", "ckpt": "checkpoint",
    "safetensors": "safe tensors", "gguf": "", "ggml": "", "h5": "",
    "hdf5": "", "tflite": "T F lite", "npy": "", "npz": "", "pkl": "pickle",
    "pickle": "pickle", "joblib": "job lib", "mlmodel": "M L model",
    "engine": "engine", "trt": "", "mlpackage": "M L package",
    # ---- claves, certificados y seguridad
    "jks": "", "keystore": "keystore", "p12": "", "pfx": "", "pem": "pem",
    "crt": "", "cer": "", "der": "", "pub": "pub", "csr": "", "kdbx": "",
    "gpg": "", "sig": "sig", "ppk": "",
    # ---- texto plano, subtitulos, listas y varios
    "srt": "", "vtt": "", "ass": "", "sub": "sub", "cue": "cue",
    "m3u": "", "m3u8": "", "pls": "", "nfo": "", "ics": "", "vcf": "",
    "eml": "", "msg": "", "url": "", "lnk": "link", "desktop": "desktop",
    "service": "service", "timer": "timer", "torrent": "torrent",
    "bak": "back up", "tmp": "temp", "swp": "swap", "old": "old",
    "orig": "orig", "patch": "patch", "diff": "diff", "out": "out",
    "pid": "", "sock": "sock", "cache": "cache", "dat": "dat", "data": "data",
    "dump": "dump", "core": "core", "trace": "trace", "prof": "prof",
    "har": "", "pcap": "P cap", "pcapng": "P cap N G",
    # ---- Windows, .NET y Apple
    "sln": "solution", "csproj": "C sharp project", "vcxproj": "",
    "props": "props", "targets": "targets", "resx": "", "xaml": "zamel",
    "manifest": "manifest", "rc": "", "def": "def", "pdb": "", "xcodeproj": "",
    "xcworkspace": "", "storyboard": "storyboard", "xib": "", "pbxproj": "",
    "entitlements": "entitlements", "strings": "strings", "nib": "nib",
    "aar": "", "dex": "dex", "smali": "smali", "arsc": "", "prop": "prop",
}
