"""Scan a remote Git repository by URL: shallow-clone into a local cache, then scan it like a local path.

Safety:
* Only https:// URLs and GitHub ``owner/repo`` shorthand / ``git@github.com:`` SSH are accepted;
  the URL is validated with a strict regex, so it can't smuggle git options (``--upload-pack=...``)
  or local/file transports.
* ``git clone --depth 1 --no-recurse-submodules --single-branch``: latest commit only, no submodules.
  Cloning downloads files; it runs nothing from the repo (git hooks are never cloned).
* ``GIT_TERMINAL_PROMPT=0``: never hang on a credential prompt. Private repos work only if the
  user's existing git credential helper already has access.
* ``GIT_LFS_SKIP_SMUDGE=1``: don't download large LFS blobs.
* The exact commit SHA is recorded on the run, so evidence is tied to a precise version.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

_SEG = r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,99}"
_REF = r"[A-Za-z0-9][A-Za-z0-9_./\-]{0,199}"
HTTPS_RE = re.compile(
    rf"^https://(?P<host>[A-Za-z0-9.\-]+\.[A-Za-z]{{2,}})/(?P<owner>{_SEG})/(?P<repo>{_SEG}?)(?:\.git)?"
    rf"(?:/tree/(?P<ref>{_REF}))?/?$"
)
SSH_RE = re.compile(rf"^git@github\.com:(?P<owner>{_SEG})/(?P<repo>{_SEG}?)(?:\.git)?$")
SHORT_RE = re.compile(rf"^(?P<owner>{_SEG})/(?P<repo>{_SEG})$")
CLONE_TIMEOUT_S = 600


class RemoteError(ValueError):
    pass


@dataclass
class RemoteSpec:
    clone_url: str
    display: str  # e.g. github.com/owner/repo
    owner: str
    repo: str
    ref: str | None = None


@dataclass
class FetchedRepo:
    path: Path
    spec: RemoteSpec
    commit: str
    reused_cache: bool

    @property
    def label(self) -> str:
        return f"{self.spec.display}@{self.commit[:12]}"


def looks_remote(s: str) -> bool:
    s = s.strip()
    return s.startswith(("https://", "http://", "git@")) or (bool(SHORT_RE.match(s)) and not Path(s).exists())


def parse_remote(s: str) -> RemoteSpec:
    s = s.strip()
    if s.startswith("http://"):
        raise RemoteError("Only https:// URLs are accepted.")
    m = HTTPS_RE.match(s)
    if m:
        repo = m["repo"].removesuffix(".git")
        if not repo:
            raise RemoteError(f"Not a repository URL: {s}")
        return RemoteSpec(f"https://{m['host']}/{m['owner']}/{repo}.git", f"{m['host']}/{m['owner']}/{repo}", m["owner"], repo, m["ref"])
    m = SSH_RE.match(s)
    if m:
        repo = m["repo"].removesuffix(".git")
        return RemoteSpec(f"git@github.com:{m['owner']}/{repo}.git", f"github.com/{m['owner']}/{repo}", m["owner"], repo)
    m = SHORT_RE.match(s)
    if m:
        return RemoteSpec(f"https://github.com/{m['owner']}/{m['repo']}.git", f"github.com/{m['owner']}/{m['repo']}", m["owner"], m["repo"])
    raise RemoteError(f"Not a recognized repository URL: {s!r} (use https://github.com/owner/repo)")


def _git_env() -> dict[str, str]:
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_LFS_SKIP_SMUDGE": "1", "GCM_INTERACTIVE": "never"}


def _git(args: list[str], cwd: Path | None = None, timeout: int = 120) -> subprocess.CompletedProcess:
    exe = shutil.which("git")
    if not exe:
        raise RemoteError("git is not installed")
    return subprocess.run([exe, *args], cwd=cwd, capture_output=True, text=True, timeout=timeout, env=_git_env())


def remote_head(spec: RemoteSpec) -> str | None:
    """Resolve the commit SHA without cloning (lets us reuse the cache)."""
    ref = spec.ref or "HEAD"
    try:
        proc = _git(["ls-remote", "--", spec.clone_url, ref], timeout=60)
    except subprocess.TimeoutExpired:
        return None
    if proc.returncode != 0:
        raise RemoteError(f"Cannot reach repository ({proc.stderr.strip()[:300] or 'git ls-remote failed'})")
    for line in proc.stdout.splitlines():
        sha, _, name = line.partition("\t")
        if name in (ref, f"refs/heads/{ref}", f"refs/tags/{ref}") or ref == "HEAD":
            return sha.strip()
    return None


def fetch_repo(url: str, cache_dir: Path, _allow_local_for_tests: str | None = None) -> FetchedRepo:
    spec = parse_remote(url) if _allow_local_for_tests is None else RemoteSpec(_allow_local_for_tests, "local/test", "local", "test")
    cache_dir = Path(cache_dir).resolve()
    cache_dir.mkdir(parents=True, exist_ok=True)
    sha = remote_head(spec)
    stem = f"{spec.owner}__{spec.repo}"
    if sha:
        cached = cache_dir / f"{stem}@{sha[:12]}"
        if (cached / ".git").is_dir():
            return FetchedRepo(cached, spec, sha, True)

    tmp = Path(tempfile.mkdtemp(prefix=f".{stem}-", dir=cache_dir))
    args = ["-c", "core.symlinks=false", "-c", "protocol.file.allow=" + ("always" if _allow_local_for_tests else "never"),
            "clone", "--depth", "1", "--no-recurse-submodules", "--single-branch", "--no-tags"]
    if spec.ref:
        args += ["--branch", spec.ref]
    args += ["--", spec.clone_url, str(tmp / "repo")]
    try:
        proc = _git(args, timeout=CLONE_TIMEOUT_S)
    except subprocess.TimeoutExpired as e:
        shutil.rmtree(tmp, ignore_errors=True)
        raise RemoteError(f"git clone timed out after {CLONE_TIMEOUT_S}s") from e
    if proc.returncode != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        raise RemoteError(f"git clone failed: {proc.stderr.strip()[-400:]}")
    sha = _git(["rev-parse", "HEAD"], cwd=tmp / "repo").stdout.strip()
    final = cache_dir / f"{stem}@{sha[:12]}"
    if final.exists():
        shutil.rmtree(tmp, ignore_errors=True)
        return FetchedRepo(final, spec, sha, True)
    (tmp / "repo").rename(final)
    shutil.rmtree(tmp, ignore_errors=True)
    return FetchedRepo(final, spec, sha, False)
