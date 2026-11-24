// send_file.ts ejecutada de verdad con Node (quita los tipos de TypeScript)
// contra un `pi` falso: registra la herramienta y devuelve rutas en details.
// Escribe un JSON de comprobaciones que lee sendfile_probe.py. Sin modelo.
import { register } from "node:module";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { pathToFileURL } from "node:url";

const PI = process.env.PI_PKG;
// typebox lo trae pi: se resuelve desde su instalacion
register("data:text/javascript," + encodeURIComponent(`
  export async function resolve(spec, ctx, next) {
    if (spec === "typebox")
      return next(${JSON.stringify(pathToFileURL(path.join(PI, "node_modules", "typebox", "")).href)}
                  + "build/index.mjs", ctx).catch(() => next(spec, { ...ctx,
        parentURL: ${JSON.stringify(pathToFileURL(path.join(PI, "package.json")).href)} }));
    return next(spec, ctx);
  }`));

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "pi-send-"));
fs.writeFileSync(path.join(tmp, "a.mp3"), Buffer.alloc(2048));
fs.mkdirSync(path.join(tmp, "sub"));
const mod = await import(pathToFileURL(path.resolve("extensions/send_file.ts")).href);
const tools = {};
mod.default({ registerTool: (t) => (tools[t.name] = t), on: () => {} });

const checks = [];
const ok = (n, c) => checks.push([n, !!c]);
const run = (paths) => tools.send_file.execute("c1", { paths }, undefined, undefined, { cwd: tmp });
const txt = (r) => r.content.map((c) => c.text).join("\n");

ok("registra la herramienta send_file", tools.send_file);
let r = await run(["a.mp3"]);
const f = r.details.files[0] || {};
ok("ruta relativa al proyecto: absoluta y real en details",
   f.path === fs.realpathSync(path.join(tmp, "a.mp3")) && f.name === "a.mp3" && f.size === 2048);
ok("el modelo lee que se mostro, con su tamano", txt(r).includes("a.mp3 (2.0 KB)"));
r = await run(["nope.pdf", "sub", "a.mp3"]);
ok("lo que no existe o es carpeta se dice y no se manda",
   r.details.files.length === 1 && txt(r).includes("nope.pdf (not found)") && txt(r).includes("sub (not a file)"));
r = await run([]);
ok("sin rutas: error, sin ficheros", txt(r).startsWith("Error") && r.details.files.length === 0);
r = await run(Array(12).fill("a.mp3"));
ok("tope de 10 por llamada", r.details.files.length === 10 && txt(r).includes("first 10"));

console.log(JSON.stringify(checks));
fs.rmSync(tmp, { recursive: true, force: true });
process.exit(0);
