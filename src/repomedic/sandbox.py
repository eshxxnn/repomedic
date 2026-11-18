"""Docker-only execution of untrusted code (target repo + model-generated tests).

Nothing from the target repository is ever executed on the host. If Docker is not
available, callers must record verification as ``inconclusive`` (fail closed).

Restrictions applied to every container (``restricted_run_args``):

* ``--network none``                    no network at all
* ``--read-only`` + small ``--tmpfs /tmp``  immutable root filesystem
* ``--cap-drop ALL``                    no Linux capabilities
* ``--security-opt no-new-privileges``  setuid binaries cannot escalate
* ``--user 10001:10001``                non-root
* ``--memory`` / ``--cpus`` / ``--pids-limit``  resource caps (no fork bombs / memory blowups)
* repo mounted **read-only** at /repo; tests mounted read-only at /tests
* ``--rm``                              container is disposable
* host-side wall-clock timeout, then ``docker kill``

These are practical MVP controls, not a guarantee against a determined container escape.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import metrics

IMAGE = "repomedic-sandbox:0.1"
DOCKERFILE_DIR = Path(__file__).resolve().parents[2] / "docker"


class SandboxUnavailable(RuntimeError):
    pass


@dataclass
class SandboxResult:
    command: list[str]
    returncode: int | None
    stdout: str
    stderr: str
    timed_out: bool
    limits: dict = field(default_factory=dict)


def docker_binary() -> str:
    exe = shutil.which("docker")
    if not exe:
        raise SandboxUnavailable("docker CLI not found")
    return exe


def docker_available() -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            [docker_binary(), "info", "--format", "{{.ServerVersion}} {{.OSType}}"],
            capture_output=True, text=True, timeout=30,
        )
    except (SandboxUnavailable, subprocess.TimeoutExpired, OSError) as e:
        return False, str(e)
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout).strip()[:300]
    return True, proc.stdout.strip()


def docker_desktop_launch_command() -> list[str] | None:
    """How to start Docker Desktop on this machine, or None if we don't know how (e.g. Linux daemon, not installed)."""
    if sys.platform == "win32":
        roots = [os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramW6432", ""),
                 os.environ.get("LOCALAPPDATA", "")]
        for root in filter(None, roots):
            for rel in (r"Docker\Docker\Docker Desktop.exe", r"Programs\Docker\Docker\Docker Desktop.exe"):
                exe = Path(root) / rel
                if exe.is_file():
                    return [str(exe)]
        return None
    if sys.platform == "darwin":
        if Path("/Applications/Docker.app").exists() or (Path.home() / "Applications/Docker.app").exists():
            return ["open", "-a", "Docker"]
        return None
    return None  # Linux: the daemon is a system service; starting it needs root, which RepoMedic never asks for


def _launch_detached(cmd: list[str]) -> None:
    flags = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP) if sys.platform == "win32" else 0
    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=flags, start_new_session=sys.platform != "win32", close_fds=True)


DOCKER_START_TIMEOUT_S = 150

NOT_READY_ADVICE = "Start Docker Desktop yourself and run the scan again, or scan without verification (no --verify)."


def ensure_docker(
    timeout_s: float = DOCKER_START_TIMEOUT_S,
    poll_s: float = 3.0,
    on_status: Callable[[str], None] | None = None,
    *,
    available: Callable[[], tuple[bool, str]] | None = None,
    launch_command: Callable[[], list[str] | None] | None = None,
    launch: Callable[[list[str]], None] | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[bool, str]:
    """Make sure the Docker engine answers; if it doesn't, start Docker Desktop and wait for it.

    Returns (ok, detail). ``detail`` is the engine version when ok, else a plain-language reason that
    already says what the user can do. The keyword-only hooks exist so tests never launch real apps.
    """
    available = available or docker_available
    launch_command = launch_command or docker_desktop_launch_command
    launch = launch or _launch_detached
    say = on_status or (lambda msg: None)

    ok, info = available()
    if ok:
        return True, info
    cmd = launch_command()
    if cmd is None:
        where = "is not installed or not found" if shutil.which("docker") is None else "is not running"
        return False, f"Docker {where}, and RepoMedic can't start it automatically on this system ({info}). {NOT_READY_ADVICE}"
    say("Docker isn't running: starting Docker Desktop (this can take a minute or two)...")
    try:
        launch(cmd)
    except OSError as e:
        return False, f"Docker isn't running and Docker Desktop could not be launched ({e}). {NOT_READY_ADVICE}"
    deadline = clock() + timeout_s
    while clock() < deadline:
        sleep(poll_s)
        ok, info = available()
        if ok:
            say(f"Docker is ready ({info}).")
            return True, info
    return False, (f"Docker Desktop was started but wasn't ready after {int(timeout_s)} seconds (last error: {info}). "
                   f"{NOT_READY_ADVICE}")


def ensure_sandbox(on_status: Callable[[str], None] | None = None, **docker_hooks) -> tuple[bool, str]:
    """Docker running AND the base sandbox image built. Builds the image once if it's missing."""
    ok, info = ensure_docker(on_status=on_status, **docker_hooks)
    if not ok:
        return ok, info
    if not image_present():
        (on_status or (lambda m: None))(f"Building the sandbox image {IMAGE} (first time only, a few minutes)...")
        built, log = build_image()
        if not built:
            return False, f"Docker is running but the sandbox image {IMAGE} failed to build: {log[-300:]}"
    return True, info


def image_present() -> bool:
    proc = subprocess.run([docker_binary(), "image", "inspect", IMAGE], capture_output=True, text=True)
    return proc.returncode == 0


def build_image() -> tuple[bool, str]:
    proc = subprocess.run(
        [docker_binary(), "build", "-t", IMAGE, str(DOCKERFILE_DIR)],
        capture_output=True, text=True, timeout=900,
    )
    return proc.returncode == 0, (proc.stdout + proc.stderr)[-2000:]


def restricted_run_args(name: str, memory: str = "512m", cpus: str = "1", pids: int = 128, tmpfs_mb: int = 64) -> list[str]:
    return [
        "run", "--rm", "--name", name,
        "--network", "none",
        "--read-only", "--tmpfs", f"/tmp:rw,exec,size={tmpfs_mb}m",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--user", "10001:10001",
        "--memory", memory, "--memory-swap", memory,
        "--cpus", cpus,
        "--pids-limit", str(pids),
        "--env", "HOME=/tmp",
    ]


READY_TTL_S = 60.0
_ready_until: dict[str, float] = {}  # image -> monotonic time until which "Docker up + image present" is trusted


def _check_ready(image: str) -> None:
    """Docker answering and (for the base image) the image present. A SUCCESS is remembered for
    READY_TTL_S seconds, saving two docker CLI calls (~0.5 s) per experiment; failures are never
    cached, and a container that can't start still fails on its own, so this can't hide a dead Docker."""
    if _ready_until.get(image, 0.0) > time.monotonic():
        return
    ok, why = docker_available()
    if not ok:
        raise SandboxUnavailable(f"Docker unavailable: {why}")
    if image == IMAGE and not image_present():
        raise SandboxUnavailable(f"Sandbox image {IMAGE} not built. Run `repomedic doctor --docker-probe`.")
    _ready_until[image] = time.monotonic() + READY_TTL_S


def run_restricted(
    mounts: dict[Path, str], argv: list[str], timeout_s: int = 60, workdir: str = "/work", *,
    image: str = IMAGE, writable: dict[Path, str] | None = None, env: dict[str, str] | None = None,
    tmpfs_mb: int = 64, memory: str = "512m", cpus: str = "1", pids: int = 128,
) -> SandboxResult:
    """Run argv inside a fresh restricted container (network off, read-only root, non-root, no caps).

    mounts: host_path -> container_path, read-only. writable: host_path -> container_path, read-write
    (only ever a disposable copy, never the real repository).
    """
    _check_ready(image)
    name = f"repomedic-{uuid.uuid4().hex[:12]}"
    cmd = [docker_binary(), *restricted_run_args(name, memory=memory, cpus=cpus, pids=pids, tmpfs_mb=tmpfs_mb)]
    for key, value in (env or {}).items():
        cmd += ["--env", f"{key}={value}"]
    for host, target in mounts.items():
        cmd += ["--mount", f"type=bind,src={Path(host).resolve()},dst={target},readonly"]
    for host, target in (writable or {}).items():
        cmd += ["--mount", f"type=bind,src={Path(host).resolve()},dst={target}"]
    cmd += ["--workdir", workdir, image, *argv]
    limits = {"timeout_s": timeout_s, "memory": memory, "cpus": cpus, "pids": pids, "tmpfs_mb": tmpfs_mb, "image": image}
    t0 = time.monotonic()
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout_s)
        metrics.record_seconds("sandbox", time.monotonic() - t0)
        return SandboxResult(cmd, proc.returncode, proc.stdout, proc.stderr, False, limits)
    except subprocess.TimeoutExpired as e:
        subprocess.run([docker_binary(), "kill", name], capture_output=True)
        metrics.record_seconds("sandbox", time.monotonic() - t0)
        out = e.stdout.decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        err = e.stderr.decode(errors="replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
        return SandboxResult(cmd, None, out, err, True, limits)


PROBE_SCRIPT = r"""
import json, os, socket
r = {}
try:
    socket.create_connection(("1.1.1.1", 53), timeout=3); r["network"] = "OPEN"
except OSError:
    r["network"] = "blocked"
try:
    socket.getaddrinfo("example.com", 80); r["dns"] = "OPEN"
except OSError:
    r["dns"] = "blocked"
r["uid"] = os.getuid()
for label, path in (("repo_write", "/repo/probe.txt"), ("rootfs_write", "/usr/probe.txt")):
    try:
        open(path, "w").write("x"); r[label] = "ALLOWED"
    except OSError:
        r[label] = "blocked"
try:
    open("/tmp/probe.txt", "w").write("x"); r["tmp_write"] = "ok"
except OSError:
    r["tmp_write"] = "FAILED"
r["repo_visible"] = os.path.exists("/repo/marker.txt")
cap = [l for l in open("/proc/self/status") if l.startswith("CapEff")][0].split()[1]
r["cap_eff"] = cap
print(json.dumps(r))
"""

PROBE_EXPECTED = {
    "network": "blocked", "dns": "blocked", "uid": 10001, "repo_write": "blocked",
    "rootfs_write": "blocked", "tmp_write": "ok", "repo_visible": True, "cap_eff": "0000000000000000",
}


def isolation_probe() -> tuple[bool, dict]:
    """Start a restricted container and check, from the inside, that each restriction holds."""
    with tempfile.TemporaryDirectory(prefix="repomedic-probe-") as d:
        (Path(d) / "marker.txt").write_text("hello")
        res = run_restricted({Path(d): "/repo"}, ["python", "-c", PROBE_SCRIPT], timeout_s=90)
    try:
        observed = json.loads(res.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        return False, {"error": "probe produced no JSON", "stdout": res.stdout[-500:], "stderr": res.stderr[-500:]}
    mismatches = {k: {"expected": v, "observed": observed.get(k)} for k, v in PROBE_EXPECTED.items() if observed.get(k) != v}
    return not mismatches, {"observed": observed, "mismatches": mismatches}
