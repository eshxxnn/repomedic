"""Remote repository input: strict URL parsing, shallow clone into cache, provenance on the run."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from repomedic import engine as engine_mod
from repomedic.engine import ScanConfig, scan_repository
from repomedic.provider import FakeProvider
from repomedic.remote import RemoteError, fetch_repo, looks_remote, parse_remote


@pytest.mark.parametrize(
    "url, clone, display, ref",
    [
        ("https://github.com/octocat/Hello-World", "https://github.com/octocat/Hello-World.git", "github.com/octocat/Hello-World", None),
        ("https://github.com/octocat/Hello-World.git", "https://github.com/octocat/Hello-World.git", "github.com/octocat/Hello-World", None),
        ("https://github.com/psf/requests/tree/v2.31.0", "https://github.com/psf/requests.git", "github.com/psf/requests", "v2.31.0"),
        ("https://gitlab.com/group/proj/", "https://gitlab.com/group/proj.git", "gitlab.com/group/proj", None),
        ("git@github.com:octocat/Hello-World.git", "git@github.com:octocat/Hello-World.git", "github.com/octocat/Hello-World", None),
        ("octocat/Hello-World", "https://github.com/octocat/Hello-World.git", "github.com/octocat/Hello-World", None),
    ],
)
def test_parse_valid(url, clone, display, ref):
    spec = parse_remote(url)
    assert (spec.clone_url, spec.display, spec.ref) == (clone, display, ref)


@pytest.mark.parametrize(
    "bad",
    [
        "http://github.com/a/b",  # plaintext
        "file:///etc/passwd",
        "ext::sh -c touch% /tmp/pwned",
        "--upload-pack=touch /tmp/x",
        "https://github.com/a/b;rm -rf ~",
        "https://github.com/../../etc",
        "https://github.com/-oops/repo",
        "https://github.com/a/b/tree/--exec=x",
        "C:\\not\\a\\url",
    ],
)
def test_parse_rejects_unsafe_or_invalid(bad):
    with pytest.raises(RemoteError):
        parse_remote(bad)


def test_looks_remote_prefers_existing_local_paths(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "owner" / "repo").mkdir(parents=True)
    assert not looks_remote("owner/repo")  # exists locally -> local path
    assert looks_remote("someone/else")
    assert looks_remote("https://github.com/a/b")
    assert not looks_remote(str(tmp_path))


def _make_git_repo(path: Path) -> str:
    path.mkdir(parents=True)
    (path / "app.js").write_text("function add(a, b) {\n  return a + b;\n}\n", encoding="utf-8")
    (path / "util.py").write_text("def double(x):\n    return x * 2\n", encoding="utf-8")
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    import os

    full_env = {**os.environ, **env}
    for args in (["init", "-q", "-b", "main"], ["add", "."], ["commit", "-q", "-m", "init"]):
        subprocess.run(["git", *args], cwd=path, check=True, env=full_env, capture_output=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=path, capture_output=True, text=True).stdout.strip()


def test_fetch_clones_shallow_and_reuses_cache(tmp_path):
    sha = _make_git_repo(tmp_path / "origin")
    first = fetch_repo("ignored", tmp_path / "cache", _allow_local_for_tests=str(tmp_path / "origin"))
    assert first.commit == sha and not first.reused_cache
    assert first.path.name == f"local__test@{sha[:12]}" and (first.path / "app.js").is_file()
    depth = subprocess.run(["git", "rev-list", "--count", "HEAD"], cwd=first.path, capture_output=True, text=True).stdout.strip()
    assert depth == "1"
    again = fetch_repo("ignored", tmp_path / "cache", _allow_local_for_tests=str(tmp_path / "origin"))
    assert again.reused_cache and again.path == first.path


def test_scan_by_url_records_provenance(tmp_path, monkeypatch):
    sha = _make_git_repo(tmp_path / "origin")
    real_fetch = fetch_repo
    monkeypatch.setattr(engine_mod, "fetch_repo", lambda url, cache: real_fetch(url, cache, _allow_local_for_tests=str(tmp_path / "origin")))
    store = scan_repository(ScanConfig(repo_path="https://github.com/someone/project", runs_dir=tmp_path / "runs"),
                            provider=FakeProvider(lambda *a: {"summary": "ok", "hypotheses": []}))
    m = store.read_manifest()
    assert m.source["kind"] == "git" and m.source["commit"] == sha
    assert m.repo_root == f"local/test@{sha[:12]}"
    assert (m.selected_units, m.completed_units) == (2, 2)  # JS + Python units from the cloned repo
    assert {u.language for u in store.read_snapshot().units} == {"javascript", "python"}


def test_bad_url_fails_before_any_run(tmp_path):
    with pytest.raises(RemoteError):
        scan_repository(ScanConfig(repo_path="https://github.com/a/b;rm", runs_dir=tmp_path / "runs"),
                        provider=FakeProvider(lambda *a: {"summary": "ok", "hypotheses": []}))
    assert not any((tmp_path / "runs").glob("run_*"))
