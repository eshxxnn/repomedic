"""Per-language sandbox toolchains and dependency installation recipes.

For a unit we find its *project*: the nearest folder (from the unit's file up to the repo root)
holding a manifest for that language (package.json, go.mod, requirements.txt, ...). The project's
manifests (never its source code) are used to build a cached "deps image" with dependencies
installed. Network is only available during that build; experiments always run with --network none.
"""

from __future__ import annotations

import hashlib
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath


@dataclass(frozen=True)
class Toolchain:
    name: str
    base_image: str
    manifests: tuple[str, ...]  # filenames that mark a project for this toolchain (copied into the deps build)
    extra_files: tuple[str, ...] = ()  # lockfiles etc. copied if present
    run_env: tuple[tuple[str, str], ...] = ()


TOOLCHAINS: dict[str, Toolchain] = {
    "python": Toolchain("python", "python:3.12-slim", ("requirements.txt", "pyproject.toml", "Pipfile"),
                        ("requirements-dev.txt", "constraints.txt")),
    "node": Toolchain("node", "node:22-slim", ("package.json",), ("package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml"),
                      (("NODE_OPTIONS", "--experimental-strip-types --no-warnings"),)),
    "go": Toolchain("go", "golang:1.23-bookworm", ("go.mod",), ("go.sum",),
                    (("GOMODCACHE", "/deps/gomod"), ("GOCACHE", "/tmp/gocache"), ("GOFLAGS", "-mod=mod"), ("GOPROXY", "off"),
                     ("GOTOOLCHAIN", "local"))),
    "rust": Toolchain("rust", "rust:1-slim-bookworm", ("Cargo.toml",), ("Cargo.lock",),
                      (("CARGO_HOME", "/tmp/cargo"), ("CARGO_TARGET_DIR", "/tmp/target"), ("CARGO_NET_OFFLINE", "true"))),
    "jvm": Toolchain("jvm", "maven:3.9-eclipse-temurin-21", ("pom.xml",), (), (("MAVEN_OPTS", "-Dmaven.repo.local=/deps/m2"),)),
    "c": Toolchain("c", "gcc:14-bookworm", ()),
    "dotnet": Toolchain("dotnet", "mcr.microsoft.com/dotnet/sdk:8.0", (), (),
                        (("DOTNET_CLI_HOME", "/tmp"), ("DOTNET_NOLOGO", "1"), ("DOTNET_CLI_TELEMETRY_OPTOUT", "1"),
                         ("NUGET_PACKAGES", "/deps/nuget"))),
    "ruby": Toolchain("ruby", "ruby:3.3-slim", ("Gemfile",), ("Gemfile.lock",), (("BUNDLE_PATH", "/deps/bundle"),)),
    "php": Toolchain("php", "composer:2", ("composer.json",), ("composer.lock",)),
    "powershell": Toolchain("powershell", "mcr.microsoft.com/powershell:lts-debian-12", ()),
    "shell": Toolchain("shell", "debian:bookworm-slim", ()),
    "generic": Toolchain("generic", "debian:bookworm-slim", ()),  # anything else: packages via the escape hatch
}

LANGUAGE_TOOLCHAIN = {
    "python": "python", "javascript": "node", "typescript": "node", "tsx": "node",
    "go": "go", "rust": "rust", "java": "jvm", "kotlin": "jvm", "scala": "jvm", "groovy": "jvm",
    "c": "c", "cpp": "c", "objc": "c", "csharp": "dotnet", "ruby": "ruby", "php": "php",
    "powershell": "powershell", "bash": "shell", "dockerfile": "shell", "make": "shell", "sql": "python",
}

# Escape hatch (D53): the experiment may ask for extra packages. Names only, strictly validated, so this
# can never become arbitrary shell. Installed during the network-on build step.
PKG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+\-]{0,80}(==[A-Za-z0-9.*+\-]{1,40}|@[A-Za-z0-9.^~*+\-]{1,40})?$")
MAX_EXTRA_PACKAGES = 12


@dataclass
class Project:
    toolchain: Toolchain
    rel_dir: str  # repo-relative project folder ("" = root)
    manifests: dict[str, bytes] = field(default_factory=dict)  # filename -> content

    @property
    def fingerprint(self) -> str:
        h = hashlib.sha256(self.toolchain.base_image.encode())
        for name in sorted(self.manifests):
            h.update(name.encode() + b"\0" + self.manifests[name] + b"\0")
        return h.hexdigest()[:16]


def toolchain_for(language: str) -> Toolchain:
    return TOOLCHAINS[LANGUAGE_TOOLCHAIN.get(language, "generic")]


def find_project(repo_root: Path, source_path: str, language: str) -> Project:
    tc = toolchain_for(language)
    parent = PurePosixPath(source_path).parent
    candidates = [parent, *parent.parents]
    rel_dir = ""
    for d in candidates:
        rel = "" if str(d) == "." else d.as_posix()
        folder = repo_root / rel if rel else repo_root
        if tc.manifests and any((folder / m).is_file() for m in tc.manifests):
            rel_dir = rel
            break
    folder = repo_root / rel_dir if rel_dir else repo_root
    manifests = {}
    for name in tc.manifests + tc.extra_files:
        f = folder / name
        if f.is_file() and not f.is_symlink() and f.stat().st_size < 2_000_000:
            manifests[name] = f.read_bytes()
    return Project(tc, rel_dir, manifests)


def validate_packages(manager: str, packages: list[str]) -> list[str]:
    problems = []
    if manager not in ("apt", "pip", "npm", "gem", "go", "cargo"):
        problems.append(f"unknown package manager '{manager}'")
    if len(packages) > MAX_EXTRA_PACKAGES:
        problems.append(f"too many extra packages ({len(packages)} > {MAX_EXTRA_PACKAGES})")
    for p in packages:
        if not PKG_RE.match(p) or p.startswith("-"):
            problems.append(f"invalid package name '{p[:60]}'")
    return problems


def _python_requirements(manifests: dict[str, bytes]) -> list[str]:
    """Dependency names from pyproject/Pipfile WITHOUT building or executing the project."""
    reqs: list[str] = []
    if "pyproject.toml" in manifests:
        try:
            data = tomllib.loads(manifests["pyproject.toml"].decode("utf-8"))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError):
            data = {}
        reqs += list(data.get("project", {}).get("dependencies", []) or [])
        for group in (data.get("project", {}).get("optional-dependencies", {}) or {}).values():
            reqs += list(group or [])
        for group in (data.get("dependency-groups", {}) or {}).values():
            reqs += [r for r in (group or []) if isinstance(r, str)]
        poetry = data.get("tool", {}).get("poetry", {}).get("dependencies", {}) or {}
        reqs += [name for name in poetry if name.lower() != "python"]
    if "Pipfile" in manifests:
        try:
            data = tomllib.loads(manifests["Pipfile"].decode("utf-8"))
            reqs += list((data.get("packages") or {}).keys()) + list((data.get("dev-packages") or {}).keys())
        except (tomllib.TOMLDecodeError, UnicodeDecodeError):
            pass
    return [r for r in reqs if isinstance(r, str) and r.strip() and not r.strip().startswith(("-", "git+", "file:", "."))]


def install_script(project: Project, extra: dict[str, list[str]] | None = None) -> tuple[str, dict[str, bytes]]:
    """Return (bash script run during the network-on build, extra files to place in the build context)."""
    tc, m = project.toolchain, project.manifests
    lines = ["set -eu", "mkdir -p /deps/proj", "cd /deps/proj"]
    files: dict[str, bytes] = {}
    if tc.name == "python":
        lines.append("python -m pip install --no-cache-dir --disable-pip-version-check -q pytest")
        if "requirements.txt" in m:
            lines.append("python -m pip install --no-cache-dir --disable-pip-version-check -q -r requirements.txt"
                         + (" -c constraints.txt" if "constraints.txt" in m else ""))
        reqs = _python_requirements(m)
        if reqs:
            files["repomedic-reqs.txt"] = ("\n".join(reqs) + "\n").encode()
            lines.append("python -m pip install --no-cache-dir --disable-pip-version-check -q -r repomedic-reqs.txt")
    elif tc.name == "node" and "package.json" in m:
        lockfile = "package-lock.json" in m or "npm-shrinkwrap.json" in m
        # --ignore-scripts: dependency install scripts (postinstall etc.) are the riskiest part of npm; skip them.
        lines.append(("npm ci" if lockfile else "npm install") + " --ignore-scripts --no-audit --no-fund --loglevel=error")
    elif tc.name == "go" and "go.mod" in m:
        lines.append("export GOMODCACHE=/deps/gomod GOFLAGS=-mod=mod && go mod download")
    elif tc.name == "rust" and "Cargo.toml" in m:
        lines += ["mkdir -p src && touch src/lib.rs src/main.rs", "export CARGO_HOME=/deps/cargo && cargo fetch -q || true"]
    elif tc.name == "jvm" and "pom.xml" in m:
        lines.append("mvn -q -Dmaven.repo.local=/deps/m2 dependency:go-offline || true")
    elif tc.name == "ruby" and "Gemfile" in m:
        lines.append("bundle config set path /deps/bundle && bundle install --quiet")
    elif tc.name == "php" and "composer.json" in m:
        lines.append("composer install --no-scripts --no-interaction --quiet")
    for manager, pkgs in (extra or {}).items():
        if not pkgs:
            continue
        joined = " ".join(pkgs)
        lines.append({
            "apt": f"apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends {joined} && rm -rf /var/lib/apt/lists/*",
            "pip": f"python3 -m pip install --no-cache-dir -q --break-system-packages {joined} || python3 -m pip install --no-cache-dir -q {joined}",
            "npm": f"npm install -g --ignore-scripts --no-audit --no-fund --loglevel=error {joined}",
            "gem": f"gem install --no-document {joined}",
            "go": f"export GOMODCACHE=/deps/gomod && go install {joined}",
            "cargo": f"export CARGO_HOME=/deps/cargo && cargo install {joined}",
        }[manager])
    lines.append("chmod -R a+rX /deps || true")
    return "\n".join(lines) + "\n", files
