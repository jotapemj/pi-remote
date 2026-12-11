// La extension de tareas en segundo plano, ejecutada de verdad con Node
// (que ya quita los tipos de TypeScript) contra un `pi` falso: registra las
// herramientas, recoge los sendMessage y contesta los dialogos. Los comandos
// corren de verdad en el bash de pi. Escribe un JSON de comprobaciones que
// lee bg_probe.py. Sin modelo.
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

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "pi-bg-"));
const proj = path.join(tmp, "proj"), other = path.join(tmp, "other");
fs.mkdirSync(proj); fs.mkdirSync(other);
process.env.PI_REMOTE_JOBS = path.join(tmp, "jobs");
const cfg = path.join(tmp, "perm.json");
fs.writeFileSync(cfg, JSON.stringify({ permission: { "*": "allow" } }));
process.env.PI_REMOTE_PERMCFG = cfg;

const mod = await import(pathToFileURL(path.resolve("extensions/background.ts")).href);
const tools = {}, handlers = {}, sent = [];
const pi = {
  registerTool: (t) => (tools[t.name] = t),
  on: (ev, f) => (handlers[ev] ||= []).push(f),
  sendMessage: (m, o) => sent.push({ m, o }),
};
mod.default(pi);

let answer = "Allow once", asked = [], notes = [];
const sm = (id) => ({ getSessionId: () => id });
const ctx = (over = {}) => ({
  cwd: proj, hasUI: true, mode: "rpc", sessionManager: sm("A"),
  ui: { select: async (title, opts) => { asked.push({ title, opts }); return answer; },
        notify: (m) => notes.push(m) },
  ...over,
});
const run = (name, params, c = ctx()) =>
  tools[name].execute("t", params, undefined, undefined, c);
const out = (r) => r.content[0].text;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const checks = [];
const ok = (name, cond, info) => { checks.push([name, !!cond]); if (!cond && info !== undefined) console.error(name, info); };

await handlers.session_start[0]({}, ctx());

ok("registra las cinco herramientas",
   ["bg_run", "bg_list", "bg_log", "bg_wait", "bg_kill"].every((n) => tools[n]));

// --- permiso
answer = "Deny"; asked = [];
let r = await run("bg_run", { command: "echo nunca" });
ok("sin permission-system pregunta, con el comando en el dialogo",
   asked.length === 1 && asked[0].title.includes("echo nunca")
   && asked[0].opts.length === 3, asked);
ok("denegar no lanza nada", out(r).startsWith("Denied") && mod.allJobs().length === 0);

r = await run("bg_run", { command: "echo x" }, ctx({ hasUI: false }));
ok("sin nadie a quien preguntar, deniega", out(r).startsWith("Denied") && mod.allJobs().length === 0);

answer = "Allow this command for this session"; asked = [];
r = await run("bg_run", { command: "echo uno; exit 7", label: "prueba" });
const id1 = r.details.id;
await run("bg_run", { command: "echo uno; exit 7" });
ok("permitir en la sesion: el mismo comando no vuelve a preguntar", asked.length === 1, asked);

fs.writeFileSync(cfg, JSON.stringify({ shellTools: { bg_run: { commandArgument: "command" } } }));
asked = [];
const rg = await run("bg_run", { command: "echo gated" });
ok("con shellTools.bg_run decide permission-system: no pregunta dos veces",
   asked.length === 0 && rg.details.id > 0);
fs.writeFileSync(cfg, JSON.stringify({ permission: {} }));

// --- resultado y codigo de salida
answer = "Allow once";
r = await run("bg_wait", { id: id1, seconds: 20 });
let j = mod.readJob(id1);
ok("un exit dentro del comando no se come el codigo (7)",
   j.status === "failed" && j.code === 7, j);
ok("bg_wait devuelve el estado y la salida", /failed \(exit code 7\)/.test(out(r)) && out(r).includes("uno"), out(r));

// --- barras de progreso y colores
r = await run("bg_run", { command: "printf 'cargando\\r50%%\\r100%%\\n\\033[31mrojo\\033[0m\\nwarning: ojo\\n'" });
await run("bg_wait", { id: r.details.id, seconds: 20 });
const lines = mod.tail(r.details.id, 10);
ok("la salida llega limpia: sin \\r de la barra ni colores",
   JSON.stringify(lines) === JSON.stringify(["100%", "rojo", "warning: ojo"]), lines);
r = await run("bg_log", { id: r.details.id, grep: "WARN" });
ok("bg_log filtra sin distinguir mayusculas", out(r).split("\n").slice(1).join("|") === "warning: ojo", out(r));

// --- aviso al terminar y despertar al agente
sent.length = 0;
r = await run("bg_run", { command: "sleep 1; echo hecho", label: "build" });
const idw = r.details.id;
const forW = () => sent.find((x) => x.m.details.id === idw);
for (let k = 0; k < 30 && !forW(); k++) await sleep(250);
const s0 = forW();
ok("al terminar avisa solo, con su salida",
   s0 && s0.m.customType === "pi-remote:bg" && s0.m.content.includes("#" + idw)
   && s0.m.content.includes("hecho") && s0.m.details.status === "done", s0);
ok("y despierta al agente al acabar su turno",
   s0 && s0.o.triggerTurn === true && s0.o.deliverAs === "followUp", s0 && s0.o);
await sleep(2500);
ok("avisa una sola vez", sent.filter((x) => x.m.details.id === idw).length === 1, sent.length);

// --- tope de despertares seguidos sin el usuario (contando desde cero)
await handlers.input[0]({}, ctx());
sent.length = 0;
for (let k = 0; k < 6; k++) {
  const rr = await run("bg_run", { command: "true" });
  await run("bg_wait", { id: rr.details.id, seconds: 10 });
  const jj = mod.readJob(rr.details.id); jj.notified = false; // que avise el sondeo
  fs.writeFileSync(path.join(process.env.PI_REMOTE_JOBS, rr.details.id + ".json"), JSON.stringify(jj));
  for (let t = 0; t < 20 && sent.length <= k; t++) await sleep(200);
}
const trig = sent.map((x) => !!x.o.triggerTurn);
ok("tras 5 despertares seguidos deja de despertar (avisa sin turno)",
   JSON.stringify(trig) === "[true,true,true,true,true,false]"
   && sent[5].o.deliverAs === "nextTurn", trig);
await handlers.input[0]({}, ctx());
sent.length = 0;
const rr = await run("bg_run", { command: "true" });
for (let t = 0; t < 20 && !sent.length; t++) await sleep(200);
ok("cuando el usuario escribe, vuelve a despertar", sent[0] && sent[0].o.triggerTurn === true, sent);

// --- al llegar al tope lo dice en pantalla (notify con marca), una vez
ok("al tope, aviso en pantalla una sola vez",
   notes.filter((m) => m === mod.WAKE_LIMIT).length === 1, notes);

// --- el tope sale de wake.json (lo escribe pi remote): 2, y 0 = sin limite
async function chain(n) {
  await handlers.input[0]({}, ctx());
  sent.length = 0; notes.length = 0;
  for (let k = 0; k < n; k++) {
    const r2 = await run("bg_run", { command: "true" });
    await run("bg_wait", { id: r2.details.id, seconds: 10 });
    const j2 = mod.readJob(r2.details.id); j2.notified = false;
    fs.writeFileSync(path.join(process.env.PI_REMOTE_JOBS, r2.details.id + ".json"), JSON.stringify(j2));
    for (let t = 0; t < 20 && sent.length <= k; t++) await sleep(200);
  }
  return sent.map((x) => !!x.o.triggerTurn);
}
const wf = path.join(process.env.PI_REMOTE_JOBS, "wake.json");
fs.writeFileSync(wf, JSON.stringify({ wakeMax: 2 }));
const t2 = await chain(3);
ok("con tope 2, el tercero ya no despierta",
   JSON.stringify(t2) === "[true,true,false]" && notes.length === 1, [t2, notes]);
fs.writeFileSync(wf, JSON.stringify({ wakeMax: 0 }));
const t0 = await chain(7);
ok("sin limite (0), siempre despierta",
   t0.length === 7 && t0.every(Boolean) && notes.length === 0, [t0, notes]);
fs.unlinkSync(wf);

// --- tope de tareas y parar
const longs = [];
for (let k = 0; k < 3; k++) longs.push((await run("bg_run", { command: "sleep 30" })).details.id);
r = await run("bg_run", { command: "sleep 30" });
ok("como mucho 3 a la vez", out(r).startsWith("Error: 3 tasks"), out(r));
r = await run("bg_list", {});
ok("bg_list las enumera", longs.every((i) => out(r).includes("#" + i)) && out(r).includes("running"), out(r));
const pid = mod.readJob(longs[0]).pid;
sent.length = 0;
r = await run("bg_kill", { id: longs[0] });
await sleep(800);
let alive = true; try { process.kill(pid, 0); } catch { alive = false; }
ok("bg_kill para la tarea entera", out(r).startsWith("Stopped") && !alive
   && mod.readJob(longs[0]).status === "killed");
await sleep(2500);
ok("parada a proposito: no despierta al agente",
   !sent.some((x) => x.m.details.id === longs[0]), sent);
for (const i of longs.slice(1)) await run("bg_kill", { id: i });

// --- solo lo de este proyecto
const ro = await run("bg_run", { command: "echo ajena" }, ctx({ cwd: other }));
await sleep(300);
r = await run("bg_log", { id: ro.details.id });
ok("una tarea de otro proyecto no se ve ni se toca desde este",
   out(r).startsWith("Error: no task"), out(r));

// --- se retoma desde disco tras reiniciar pi
const rs = await run("bg_run", { command: "sleep 2; echo tras reinicio" });
await handlers.session_shutdown[0]({}, ctx());
const tools2 = {}, h2 = {}, sent2 = [];
mod.default({ registerTool: (t) => (tools2[t.name] = t), on: (e, f) => (h2[e] ||= []).push(f),
              sendMessage: (m, o) => sent2.push({ m, o }) });
await h2.session_start[0]({}, ctx());
for (let k = 0; k < 30 && !sent2.some((x) => x.m.details.id === rs.details.id); k++) await sleep(250);
ok("un pi nuevo retoma la tarea y avisa al terminar",
   sent2.some((x) => x.m.details.id === rs.details.id && x.m.content.includes("tras reinicio")), sent2);
await h2.session_shutdown[0]({}, ctx());

// --- el aviso es de la sesion que lanzo la tarea: otra sesion del mismo
// proyecto no lo recibe ni se despierta por el (caso real: una sesion nueva
// arrancaba un turno sola por la tarea de otra)
const newPi = () => {
  const t = {}, h = {}, s = [];
  mod.default({ registerTool: (x) => (t[x.name] = x), on: (e, f) => (h[e] ||= []).push(f),
                sendMessage: (m, o) => s.push({ m, o }) });
  return { t, h, s };
};
const rA = await run("bg_run", { command: "sleep 1; echo de A", label: "deA" });
const pB = newPi();
await pB.h.session_start[0]({}, ctx({ sessionManager: sm("B") }));
await sleep(3500);
ok("otra sesion del proyecto no recibe el aviso de una tarea ajena",
   !pB.s.some((x) => x.m.details.id === rA.details.id), pB.s);
ok("y no la da por avisada", mod.readJob(rA.details.id).notified !== true, mod.readJob(rA.details.id));
await pB.h.session_shutdown[0]({}, ctx());
const pA = newPi();
await pA.h.session_start[0]({}, ctx());
for (let k = 0; k < 30 && !pA.s.some((x) => x.m.details.id === rA.details.id); k++) await sleep(250);
ok("la sesion que la lanzo si recibe el aviso al volver",
   pA.s.some((x) => x.m.details.id === rA.details.id && x.m.content.includes("de A")), pA.s);

// --- parada desde fuera (otro programa mato el proceso): se avisa sin
// despertar al agente; nadie espera ese resultado
await pA.h.input[0]({}, ctx());
const rk = await run("bg_run", { command: "sleep 30", label: "ajena" });
await sleep(800);
mod.killJob(mod.readJob(rk.details.id));        // como un taskkill desde fuera
for (let k = 0; k < 30 && !pA.s.some((x) => x.m.details.id === rk.details.id); k++) await sleep(250);
const sk = pA.s.find((x) => x.m.details.id === rk.details.id);
ok("matada desde fuera: avisa sin despertar al agente",
   sk && sk.m.details.status === "killed" && !sk.o.triggerTurn && sk.o.deliverAs === "nextTurn", sk);
await pA.h.session_shutdown[0]({}, ctx());

// --- modo avanzado: bg_watch (cada linea nueva despierta al agente)
ok("bg_run explica el patron until para esperar una condicion",
   tools.bg_run.description.includes("until "));
ok("sin PI_BG_WATCH no hay bg_watch", !tools.bg_watch);
process.env.PI_BG_WATCH = "1";
const tw = {}, hw = {}, sw = [];
mod.default({ registerTool: (t) => (tw[t.name] = t), on: (e, f) => (hw[e] ||= []).push(f),
              sendMessage: (m, o) => sw.push({ m, o }) });
delete process.env.PI_BG_WATCH;
ok("con PI_BG_WATCH=1 registra bg_watch", !!tw.bg_watch);
await hw.session_start[0]({}, ctx());
await hw.input[0]({}, ctx());
const runw = (p) => tw.bg_watch.execute("t", p, undefined, undefined, ctx());
const ofW = (id) => sw.filter((x) => x.m.details.id === id);
const endOf = (id) => ofW(id).find((x) => x.m.details.status !== "event");
answer = "Allow once"; asked = [];
let rw = await runw({ command: "echo e1; sleep 3; echo e2; echo e3; sleep 3; echo fin; exit 2",
                      label: "eventos" });
const idv = rw.details.id;
ok("bg_watch pide permiso con su propio titulo",
   asked.length === 1 && asked[0].title.startsWith("Watch in the background"), asked);
for (let k = 0; k < 80 && !endOf(idv); k++) await sleep(250);
const evs = ofW(idv).filter((x) => x.m.details.status === "event");
const fin = endOf(idv);
console.error("watch:", JSON.stringify(ofW(idv).map((x) => [x.m.details.status, x.m.content])));
ok("cada salida nueva llega como evento y despierta al agente",
   evs.length >= 2 && evs[0].m.content.includes("e1") && !evs[0].m.content.includes("e2")
   && evs.every((x) => x.o.triggerTurn === true), evs.length);
ok("las lineas que llegan juntas van en un solo mensaje",
   evs.some((x) => x.m.content.includes("e2") && x.m.content.includes("e3")));
const all = ofW(idv).map((x) => x.m.content).join("\n");
ok("cada linea llega una sola vez",
   ["e1", "e2", "e3", "fin"].every((w) => all.split("\n").filter((l) => l === w).length === 1), all);
ok("al terminar, aviso final con el codigo y los eventos",
   fin && fin.m.details.status === "failed" && fin.m.details.code === 2
   && fin.m.details.watch === true && /exit code 2/.test(fin.m.content), fin && fin.m);

// caduca: se para y lo dice
rw = await runw({ command: "while true; do sleep 1; done", timeout: 600 });
const idt = rw.details.id;
let jt = mod.readJob(idt);
ok("el tiempo pedido se respeta (600 s)", Math.abs(jt.until - jt.started - 600e3) < 2000, jt);
jt.until = Date.now() - 1;
fs.writeFileSync(path.join(process.env.PI_REMOTE_JOBS, idt + ".json"), JSON.stringify(jt));
for (let k = 0; k < 30 && !endOf(idt); k++) await sleep(250);
const ft = endOf(idt);
await sleep(500);
let tAlive = true; try { process.kill(jt.pid, 0); } catch { tAlive = false; }
ok("al caducar para el comando y avisa para rearmarlo",
   ft && ft.m.details.reason === "timeout" && /start it again/.test(ft.m.content) && !tAlive,
   ft && ft.m);

// demasiados eventos: se para
rw = await runw({ command: "sleep 1; echo ruido; sleep 30" });
const idn = rw.details.id;
const jn = mod.readJob(idn);
jn.recent = Array(6).fill(Date.now());
fs.writeFileSync(path.join(process.env.PI_REMOTE_JOBS, idn + ".json"), JSON.stringify(jn));
for (let k = 0; k < 40 && !endOf(idn); k++) await sleep(250);
const fn = endOf(idn);
ok("mas de 6 eventos en un minuto: se para y pide afinar el filtro",
   fn && fn.m.details.reason === "noisy" && /tighter filter/.test(fn.m.content)
   && mod.readJob(idn).status === "killed", fn && fn.m);
await hw.session_shutdown[0]({}, ctx());

// --- sin huerfanos: lo que el comando suelta del padre muere con la tarea.
// bg_probe.py busca luego los sleep marcados (4242917/8) en la tabla del SO
answer = "Allow once";
const done = (id) => mod.refresh(mod.readJob(id)).status !== "running";
const ro1 = await run("bg_run", { command: "( sleep 4242917 & ); sleep 30" });
await sleep(1500);
r = await run("bg_kill", { id: ro1.details.id });
ok("huerfanos: bg_kill para la tarea", out(r).startsWith("Stopped"), out(r));
const ro2 = await run("bg_run", { command: "( sleep 4242918 & ); sleep 1; echo fin" });
for (let k = 0; k < 40 && !done(ro2.details.id); k++) await sleep(250);
ok("huerfanos: la tarea que suelta un proceso termina bien",
   mod.readJob(ro2.details.id).status === "done", mod.readJob(ro2.details.id));
await sleep(1500);                     // el supervisor barre al salir

console.log(JSON.stringify(checks));
fs.rmSync(tmp, { recursive: true, force: true });
process.exit(0);
