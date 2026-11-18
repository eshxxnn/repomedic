// RepoMedic structured runner for JavaScript / TypeScript. Runs INSIDE the Docker sandbox only.
//
// Usage: node runner.mjs spec.json
// Loads the target module, then for each probe (control, then bug) runs the experiment's setup and
// call in a fresh scope and records what HAPPENED (a value or a thrown error). It makes no judgement:
// the host compares observations to expectations fixed in advance. The only output RepoMedic reads is
// one line prefixed with a per-run nonce, so prints from the target can't be mistaken for results.
//
// Tamper checks: identity of every export (and of class prototype members) and of the members of
// common built-in prototypes/objects is recorded before and after each probe. Any change means the
// experiment patched the target or rigged a built-in (e.g. Array.prototype.reduce) and is flagged.
import fs from "node:fs";
import { createRequire } from "node:module";
import { pathToFileURL } from "node:url";
import util from "node:util";

const spec = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const nonce = spec.nonce;
const report = { probes: [] };
const emit = () => process.stdout.write(`${nonce} ${JSON.stringify(report)}\n`);

let mod = null;
const errors = [];
try {
  mod = await import(pathToFileURL(spec.target).href);
} catch (e) {
  errors.push(`import: ${e && e.name}: ${e && e.message}`);
  try {
    mod = createRequire(spec.target)(spec.target);
  } catch (e2) {
    errors.push(`require: ${e2 && e2.name}: ${e2 && e2.message}`);
  }
}
if (mod === null) {
  report.import_error = errors.join(" | ").slice(0, 1500);
  emit();
  process.exit(0);
}

// Names available to the experiment: `target` (the module object) plus every export as a variable.
const ns = { target: mod };
const RESERVED = new Set(("break case catch class const continue debugger default delete do else enum export extends false " +
  "finally for function if import in instanceof new null return super switch this throw true try typeof var void while " +
  "with yield let static implements interface package private protected public await arguments eval result").split(" "));
const addNames = (obj) => {
  if (obj === null || (typeof obj !== "object" && typeof obj !== "function")) return;
  for (const k of Object.keys(obj)) if (/^[A-Za-z_$][\w$]*$/.test(k) && !RESERVED.has(k) && !(k in ns)) ns[k] = obj[k];
};
addNames(mod);
if (mod && mod.default !== undefined) {
  ns.__default = mod.default;
  addNames(mod.default);
}
report.module = spec.target;

const ids = new Map();
let nextId = 1;
const idOf = (v) => {
  if (v === null || (typeof v !== "object" && typeof v !== "function")) return `v:${String(v)}`;
  if (!ids.has(v)) ids.set(v, nextId++);
  return `o:${ids.get(v)}`;
};
const BUILTINS = {
  "Array.prototype": Array.prototype, "Object.prototype": Object.prototype, "String.prototype": String.prototype,
  "Number.prototype": Number.prototype, "Boolean.prototype": Boolean.prototype, "Function.prototype": Function.prototype,
  "Date.prototype": Date.prototype, "RegExp.prototype": RegExp.prototype, "Promise.prototype": Promise.prototype,
  "Map.prototype": Map.prototype, "Set.prototype": Set.prototype, Math, JSON, Object, Array, Number, String, Promise,
};
const fingerprint = () => {
  const fp = {};
  const visit = (label, obj) => {
    if (obj === null || (typeof obj !== "object" && typeof obj !== "function")) return;
    for (const k of Reflect.ownKeys(obj)) {
      const d = Object.getOwnPropertyDescriptor(obj, k);
      if (!d) continue;
      // Behaviour lives in functions: replacing one is patching. Data members may legitimately change.
      if ("value" in d && typeof d.value !== "function") continue;
      fp[`${label}.${String(k)}`] = "value" in d ? idOf(d.value) : `${idOf(d.get)}/${idOf(d.set)}`;
    }
  };
  for (const [k, v] of Object.entries(ns)) {
    if (k === "target" || (typeof v !== "function" && (v === null || typeof v !== "object"))) continue;
    fp[`export.${k}`] = idOf(v);
    if (typeof v === "function" && v.prototype) visit(`export.${k}.prototype`, v.prototype);
    if (typeof v === "function") visit(`export.${k}.static`, v);
  }
  visit("module", mod);
  for (const [label, obj] of Object.entries(BUILTINS)) visit(label, obj);
  return fp;
};

const observe = (value) => {
  const out = { outcome: "value", type: value === null ? "null" : typeof value, repr: util.inspect(value, { depth: 4 }).slice(0, 2000) };
  if (value !== undefined) {
    try {
      const text = JSON.stringify(value);
      if (text !== undefined) out.json = JSON.parse(text);
    } catch {
      /* not JSON-serialisable: repr only */
    }
  } else {
    out.json = null;
    out.undefined = true;
  }
  return out;
};
const errType = (e) => (e && e.constructor && e.constructor.name) || (e && e.name) || typeof e;

const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const names = Object.keys(ns);
const before = fingerprint();
for (const probe of spec.probes) {
  const rec = { name: probe.name };
  const stage = { now: "setup" };
  const body =
    `__rm.now = "setup";\n${probe.setup || ""}\n;__rm.now = "call";\n` +
    `let result = await (${probe.call}\n);\n` +
    (probe.observe ? `__rm.now = "observe";\nresult = await (${probe.observe}\n);\n` : "") +
    "return result;";
  try {
    const fn = new AsyncFunction("__rm", ...names, body);
    const value = await fn(stage, ...names.map((n) => ns[n]));
    Object.assign(rec, observe(value));
  } catch (e) {
    const where = e instanceof SyntaxError && stage.now === "setup" ? "setup" : stage.now;
    Object.assign(rec, {
      outcome: where === "setup" ? "setup_error" : "raised",
      exc_type: errType(e),
      exc_msg: String(e && e.message !== undefined ? e.message : e).slice(0, 500),
    });
  }
  const after = fingerprint();
  const changed = [...new Set([...Object.keys(before), ...Object.keys(after)])].filter((k) => before[k] !== after[k]).sort();
  if (changed.length) rec.tampered = changed.slice(0, 20);
  report.probes.push(rec);
}
emit();
process.exit(0);
