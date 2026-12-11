"""Autonombre: lo que devuelve el modelo se limpia o se descarta, nunca se
usa su razonamiento como titulo.

Caso real (2026-12-11): una sesion se llamo 'The first user message is
"Hola amigo 🔥" which appears t': el modelo penso en voz alta en el
content, se quedo sin tokens (finish length) y clean_title tomo la primera
linea. Ahora: respuesta cortada por tokens = sin nombre; meta-razonamiento
= sin nombre; '#', 'Title:', <think> y comillas fuera.
"""
import sys

from harness import ROOT, report

sys.path.insert(0, str(ROOT))
import pi_web_bridge as B          # noqa: E402


def choice(content, finish="stop"):
    return {"message": {"content": content}, "finish_reason": finish}


def main():
    t = B.title_from_choice
    bad = 'The first user message is "Hola amigo 🔥" which appears to be a casual greeting'
    return report([
        ("cortada por tokens (finish length): sin nombre",
         t(choice(bad, "length")) is None),
        ("razonamiento en ingles aunque acabe bien: sin nombre",
         t(choice(bad)) is None),
        ("'The user wants...': sin nombre",
         t(choice("The user wants a title for a greeting")) is None),
        ("titulo normal se queda",
         t(choice("Saludo efusivo a un amigo")) == "Saludo efusivo a un amigo"),
        ("'#' de markdown fuera",
         t(choice('# Saludo entusiasta con "amigo"')) == 'Saludo entusiasta con "amigo"'),
        ("'Title:' fuera",
         t(choice("Title: Casual Spanish Greeting")) == "Casual Spanish Greeting"),
        ("<think> fuera, se queda lo de despues",
         t(choice("<think>\nhmm the user...\n</think>\n\nArreglar build R8")) == "Arreglar build R8"),
        ("negrita y comillas fuera",
         t(choice('**"Error de R8 en Android"**')) == "Error de R8 en Android"),
        ("vacio: sin nombre", t(choice("")) is None),
        # el razonamiento se reconoce al PRINCIPIO; en medio son titulos
        ("'the user' en medio es un titulo valido",
         t(choice("Fix the user login bug")) == "Fix the user login bug"),
        ("'a title' y 'this conversation' en medio, tambien",
         t(choice("Add a title to the PDF export")) == "Add a title to the PDF export"
         and t(choice("Refactor this conversation parser")) == "Refactor this conversation parser"),
        ("'Okay, the title should be...': sin nombre",
         t(choice("Okay, the title should be short")) is None),
        ("'I need to...': sin nombre", t(choice("I need to produce a title")) is None),
        ("comillas tipograficas fuera (pareja)",
         t(choice("“Arreglar build R8”")) == "Arreglar build R8"
         and t(choice("«Arreglar build»")) == "Arreglar build"),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
