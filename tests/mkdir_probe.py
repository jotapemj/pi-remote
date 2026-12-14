"""Crear carpeta desde el selector de proyecto (v0.139.0).

- boton con carpeta+ en la fila de la ruta, pintado;
- dialogo 'Crear directorio' con campo, Confirmar apagado sin nombre;
- confirmar crea la carpeta en la que se muestra y la lista se refresca;
- repetida o con nombre invalido: aviso, nada en disco;
- el puente rechaza nombres raros, zona bloqueada y token malo.
"""
import asyncio
import json
import os

from harness import Bridge, FakeProject, Page, report

OPEN = "$('#modal').classList.contains('open')"


async def main():
    checks = []
    with FakeProject("mkdir") as proj, Bridge():
        async with Page(port=9357, collect_errors=True) as p:
            js = p.js
            await p.go()
            await js("setLang('es')")
            await js("browse(%s)" % json.dumps(str(proj.path)))
            await asyncio.sleep(0.6)

            btn = await js("(() => { const b = $('#sheetBody .nav .mkdir');"
                           " if(!b) return null; const r = b.getBoundingClientRect();"
                           " return [r.width, r.height, b.title,"
                           " !!b.querySelector('svg path')]; })()")
            print("   boton:", btn)
            checks.append(("boton carpeta+ pintado en la fila de la ruta",
                           bool(btn) and btn[0] > 20 and btn[1] > 20
                           and btn[2] == "Crear directorio" and btn[3]))

            await js("$('#sheetBody .nav .mkdir').click()")
            await asyncio.sleep(0.4)
            dlg = await js("[%s, $('#modalTitle').textContent,"
                           " !!$('#modalInput'), $('#modalOk').disabled,"
                           " $('#modalOk').textContent, $('#modalNo').hidden,"
                           " $('#modalNo').textContent,"
                           " document.activeElement === $('#modalInput')]" % OPEN)
            print("   dialogo:", dlg)
            checks += [
                ("dialogo 'Crear directorio' con campo",
                 dlg[0] and dlg[1] == "Crear directorio" and dlg[2]),
                ("Confirmar apagado sin nombre", dlg[3] is True),
                ("Confirmar y Cancelar", dlg[4] == "Confirmar"
                 and dlg[5] is False and dlg[6].lower() == "cancelar"),
                ("el campo toma el foco", dlg[7] is True),
            ]

            async def typed(name):
                await js("(() => { const i = $('#modalInput'); i.value = %s;"
                         " i.dispatchEvent(new Event('input')); })()"
                         % json.dumps(name))

            await typed("nueva")
            on = await js("!$('#modalOk').disabled")
            await js("$('#modalOk').click()")
            await asyncio.sleep(0.8)
            made = (proj.dir / "nueva").is_dir()
            listed = await js("[...$('#sheetBody').querySelectorAll('.pick .txt')]"
                              ".some(x => x.textContent.trim() === 'nueva')")
            after = await js("[%s, $('#sheet').classList.contains('open'),"
                             " $('#sheetBody .nav .path').textContent]" % OPEN)
            print("   crear:", on, made, listed, after)
            checks += [
                ("con nombre, Confirmar se enciende", on is True),
                ("la carpeta existe en disco", made),
                ("la lista se refresca con ella", listed is True),
                ("el dialogo cierra, el selector sigue en la carpeta",
                 after[0] is False and after[1] is True
                 and after[2].endswith(proj.dir.name)),
            ]

            # cancelar no crea nada
            await js("$('#sheetBody .nav .mkdir').click()")
            await asyncio.sleep(0.3)
            await typed("cancelada")
            await js("$('#modalNo').click()")
            await asyncio.sleep(0.3)
            checks.append(("Cancelar no crea nada",
                           not (proj.dir / "cancelada").exists()
                           and not await js(OPEN)))

            # repetida: aviso
            await js("$('#sheetBody .nav .mkdir').click()")
            await asyncio.sleep(0.3)
            await typed("nueva")
            await js("$('#modalOk').click()")
            await asyncio.sleep(0.6)
            dup = await js("[%s, $('#modalTitle').textContent,"
                           " $('#modalBody').textContent]" % OPEN)
            await js("closeModal()")
            # invalida: aviso
            await js("$('#sheetBody .nav .mkdir').click()")
            await asyncio.sleep(0.3)
            await typed("a:b")
            await js("$('#modalOk').click()")
            await asyncio.sleep(0.6)
            bad = await js("[%s, $('#modalBody').textContent]" % OPEN)
            await js("closeModal()")
            print("   repetida:", dup, "invalida:", bad)
            checks += [
                ("repetida: aviso de que ya existe",
                 dup[0] and dup[1] == "No se pudo crear la carpeta"
                 and "Ya existe" in dup[2]),
                ("invalida: aviso de nombre no valido, nada en disco",
                 bad[0] and "no v\u00e1lido" in bad[1]
                 and not any(x.name.startswith("a") for x in proj.dir.iterdir())),
            ]

            # el puente por su cuenta
            async def post(body, token=True):
                return await js(
                    "fetch('/api/mkdir?token=' + encodeURIComponent(%s),"
                    " {method:'POST', headers:{'Content-Type':'application/json'},"
                    " body: %s}).then(r => r.status)"
                    % ("TOKEN" if token else "'x'", json.dumps(json.dumps(body))))

            here = str(proj.path)
            win = os.environ.get("SystemRoot", r"C:\Windows")
            codes = {
                "dotdot": await post({"path": here, "name": ".."}),
                "slash": await post({"path": here, "name": "x/y"}),
                "trail": await post({"path": here, "name": "fin."}),
                "con": await post({"path": here, "name": "con"}),
                "blank": await post({"path": here, "name": "   "}),
                "nopath": await post({"path": "", "name": "z"}),
                "blocked": await post({"path": win, "name": "pi-probe"}),
                "token": await post({"path": here, "name": "t"}, token=False),
                "ok": await post({"path": here, "name": "dos"}),
            }
            print("   puente:", codes)
            checks += [
                ("nombres raros: 400", all(codes[k] == 400 for k in
                 ("dotdot", "slash", "trail", "con", "blank", "nopath"))),
                ("zona bloqueada: 403, nada creado", codes["blocked"] == 403
                 and not os.path.exists(os.path.join(win, "pi-probe"))),
                ("token malo: 403", codes["token"] == 403
                 and not (proj.dir / "t").exists()),
                ("nombre bueno: 200", codes["ok"] == 200
                 and (proj.dir / "dos").is_dir()),
            ]

            # los 400/403/409 de /api/mkdir los provoca la prueba
            problems = [x for x in p.problems if "favicon" not in x[1]
                        and not ("/api/mkdir" in x[1] and x[0] in
                                 ("HTTP 400", "HTTP 403", "HTTP 409"))
                        and not ("Failed to load resource" in x[1]
                                 and any("status of %s" % c in x[1]
                                         for c in ("400", "403", "409")))]
            checks.append(("sin fallos en consola", not problems))
            if problems:
                print("   consola:", problems[:3])
    return checks


raise SystemExit(report(asyncio.run(main())))
