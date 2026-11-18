"""Build (and cache) the container image an experiment runs in.

* Base image per toolchain (python, node, go, rust, jvm, ...).
* If the project has manifests, or the experiment asked for extra packages, a "deps image" is built
  from ONLY the manifests + a generated install script. Network is available during this build,
  never during experiments. The repo's source code is not in the build context.
* Images are tagged by a hash of (base image, manifests, extra packages), so the same repo version
  reuses the cached image instantly.
* A disposable, writable copy of the repo ("workspace") is what experiments see, so code that writes
  files works and the real repo is never touched.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import metrics, sandbox
from .toolchains import Project, install_script

BUILD_TIMEOUT_S = 1800
WORKSPACE_SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", ".venv", "venv", "__pycache__", "target", "dist", "build",
                       "runs", ".mypy_cache", ".pytest_cache", ".next", ".gradle", "vendor"}
WORKSPACE_MAX_FILE = 5_000_000


class EnvironmentError_(RuntimeError):
    def __init__(self, message: str, log: str = ""):
        super().__init__(message)
        self.log = log


def _image_exists(tag: str) -> bool:
    return subprocess.run([sandbox.docker_binary(), "image", "inspect", tag], capture_output=True).returncode == 0


def ensure_base(image: str) -> None:
    if _image_exists(image):
        return
    with metrics.timed("dependency_setup"):
        proc = subprocess.run([sandbox.docker_binary(), "pull", "-q", image], capture_output=True, text=True, timeout=BUILD_TIMEOUT_S)
    if proc.returncode != 0:
        raise EnvironmentError_(f"could not pull sandbox base image {image}", proc.stderr[-1500:])


def ensure_environment(project: Project, install_deps: bool, extra: dict[str, list[str]] | None = None) -> tuple[str, str]:
    """Return (image tag, human description). Raises EnvironmentError_."""
    tc = project.toolchain
    extra = {k: sorted(set(v)) for k, v in (extra or {}).items() if v}
    want_deps = install_deps and bool(project.manifests)
    if not want_deps and not extra:
        ensure_base(tc.base_image)
        return tc.base_image, f"{tc.base_image} (no dependencies installed)"
    h = hashlib.sha256((project.fingerprint if want_deps else tc.base_image).encode())
    h.update(repr(sorted(extra.items())).encode())
    tag = f"repomedic-env:{tc.name}-{h.hexdigest()[:16]}"
    desc = f"{tc.base_image} + " + ", ".join(
        ([f"dependencies from {', '.join(sorted(project.manifests))}"] if want_deps else [])
        + [f"{mgr}: {' '.join(p)}" for mgr, p in extra.items()]
    )
    if _image_exists(tag):
        return tag, desc + " (cached)"
    ensure_base(tc.base_image)
    script, extra_files = install_script(project if want_deps else Project(tc, project.rel_dir, {}), extra)
    with tempfile.TemporaryDirectory(prefix="repomedic-env-") as d:
        ctx = Path(d)
        (ctx / "ctx").mkdir()
        if want_deps:
            for name, content in project.manifests.items():
                (ctx / "ctx" / name).write_bytes(content)
        for name, content in extra_files.items():
            (ctx / "ctx" / name).write_bytes(content)
        (ctx / "ctx" / ".repomedic-install.sh").write_text(script, encoding="utf-8", newline="\n")
        (ctx / "Dockerfile").write_text(
            f"FROM {tc.base_image}\nUSER root\nCOPY ctx/ /deps/proj/\nRUN sh /deps/proj/.repomedic-install.sh\n",
            encoding="utf-8", newline="\n",
        )
        try:
            with metrics.timed("dependency_setup"):
                proc = subprocess.run([sandbox.docker_binary(), "build", "-q", "-t", tag, str(ctx)],
                                      capture_output=True, text=True, timeout=BUILD_TIMEOUT_S)
        except subprocess.TimeoutExpired as e:
            raise EnvironmentError_(f"dependency install timed out after {BUILD_TIMEOUT_S}s") from e
    if proc.returncode != 0:
        raise EnvironmentError_("dependency install failed while building the sandbox image", (proc.stdout + proc.stderr)[-3000:])
    return tag, desc


def make_workspace(repo_root: Path) -> Path:
    """Disposable copy of the repo (code only, no VCS/vendored/build dirs, no symlinks)."""
    dest = Path(tempfile.mkdtemp(prefix="repomedic-ws-"))

    def ignore(dirpath: str, names: list[str]) -> set[str]:
        out = set()
        for n in names:
            p = Path(dirpath) / n
            if n in WORKSPACE_SKIP_DIRS or p.is_symlink() or getattr(p, "is_junction", lambda: False)():
                out.add(n)
            elif p.is_file() and p.stat().st_size > WORKSPACE_MAX_FILE:
                out.add(n)
        return out

    with metrics.timed("workspace"):
        shutil.copytree(repo_root, dest / "repo", ignore=ignore, symlinks=False, dirs_exist_ok=False)
    return dest / "repo"


def remove_workspace(ws: Path) -> None:
    shutil.rmtree(ws.parent, ignore_errors=True)


def file_hashes(root: Path, rel_paths: list[str]) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for rel in rel_paths:
        p = root / rel
        out[rel] = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
    return out
