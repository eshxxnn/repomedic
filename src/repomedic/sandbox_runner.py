"""Probe runner executed INSIDE the Docker sandbox (never on the host).

Usage (in container): python /rm/sandbox_runner.py /rm/spec.json

It imports the target module, then for each probe (control first, then bug):
  1. executes the probe's setup statements in a fresh namespace,
  2. evaluates the call expression (awaits it if it returns a coroutine),
  3. optionally evaluates an observe expression (``result`` is bound to the call's value),
  4. records what HAPPENED: a value (JSON + repr) or the exception type/message.

It makes no judgement. The host compares observations to the expectations. Output is a
single line prefixed with a per-run nonce so ordinary prints from target code can't be
mistaken for the result.
"""

import asyncio
import importlib
import inspect
import json
import sys


def _observe(value):
    out = {"outcome": "value", "type": type(value).__name__, "repr": repr(value)[:2000]}
    try:
        json.dumps(value)
        out["json"] = value
    except (TypeError, ValueError):
        pass
    return out


def _fingerprint(mod):
    """Identity of every module attribute and every attribute of classes defined in the module.

    If setup/call code patches the target module or its classes (e.g. via an alias import),
    a fingerprint taken before and after will differ and the probe is flagged as tampering.
    """
    fp = {}
    for k, v in vars(mod).items():
        fp[k] = id(v)
        if isinstance(v, type) and getattr(v, "__module__", None) == mod.__name__:
            for ak, av in vars(v).items():
                fp[f"{k}.{ak}"] = id(av)
    return fp


def main(spec_path):
    with open(spec_path, encoding="utf-8") as f:
        spec = json.load(f)
    nonce = spec["nonce"]
    sys.path[:0] = spec["sys_path"]
    report = {"probes": []}
    mod, errors = None, []
    for name in spec.get("modules") or [spec["module"]]:
        try:
            mod = importlib.import_module(name)
            report["module"] = name
            break
        except BaseException as e:  # noqa: BLE001 - we must report everything
            errors.append(f"{name}: {type(e).__name__}: {e}"[:500])
    if mod is None:
        report["import_error"] = " | ".join(errors)[:1500]
        print(f"{nonce} {json.dumps(report)}")
        return
    base_ns = {k: getattr(mod, k) for k in dir(mod) if not (k.startswith("__") and k.endswith("__"))}
    before = _fingerprint(mod)

    for probe in spec["probes"]:
        ns = {"__name__": "repomedic_probe", **base_ns}
        rec = {"name": probe["name"]}
        try:
            _run_probe(probe, ns, rec)
        finally:
            after = _fingerprint(mod)
            changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
            if changed:
                rec["tampered"] = changed[:20]
        report["probes"].append(rec)
    print(f"{nonce} {json.dumps(report, default=repr)}")


def _run_probe(probe, ns, rec):
    try:
        exec(compile(probe["setup"] or "pass", "<setup>", "exec"), ns)
    except BaseException as e:  # noqa: BLE001
        rec.update(outcome="setup_error", exc_type=type(e).__name__, exc_msg=str(e)[:500])
        return
    try:
        value = eval(compile(probe["call"], "<call>", "eval"), ns)
        if inspect.iscoroutine(value):
            value = asyncio.run(value)
        if probe.get("observe"):
            ns["result"] = value
            value = eval(compile(probe["observe"], "<observe>", "eval"), ns)
        rec.update(_observe(value))
    except BaseException as e:  # noqa: BLE001
        rec.update(outcome="raised", exc_type=type(e).__name__, exc_msg=str(e)[:500])


if __name__ == "__main__":
    main(sys.argv[1])
