"""Start a scan as a separate, one-off process (used by the dashboard's Start Scan button).

Why a process instead of running the scan inside Streamlit: Streamlit interrupts a running
script (with a BaseException) whenever the user interacts with the page, which would kill an
in-page scan midway. A separate process runs the SAME engine via the CLI, keeps going while
the page reloads, and writes the run artifacts the page reads. It exits when the scan
finishes. It is not a daemon, queue or scheduler.
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .artifacts import new_run_id


@dataclass
class Launch:
    run_id: str
    process: subprocess.Popen
    log_path: Path

    def running(self) -> bool:
        return self.process.poll() is None

    def log_tail(self, n: int = 3000) -> str:
        try:
            return self.log_path.read_text(encoding="utf-8", errors="replace")[-n:]
        except OSError:
            return ""


def build_scan_command(
    repo: str, runs_dir: Path, run_id: str, model: str, verify: bool, max_units: int | None, fake: bool, include_tests: bool,
    install_deps: bool = True,
) -> list[str]:
    cmd = [sys.executable, "-m", "repomedic.cli", "scan", repo, "--runs-dir", str(runs_dir), "--run-id", run_id, "--model", model]
    if verify:
        cmd.append("--verify")
        if not install_deps:
            cmd.append("--no-install-deps")
    if max_units:
        cmd += ["--max-units", str(int(max_units))]
    if fake:
        cmd.append("--fake")
    if include_tests:
        cmd.append("--include-tests")
    return cmd


def launch_scan(
    repo: str, runs_dir: Path, model: str = "sonnet", verify: bool = False, max_units: int | None = None,
    fake: bool = False, include_tests: bool = False, install_deps: bool = True, resume_run_id: str | None = None,
) -> Launch:
    runs_dir = Path(runs_dir).resolve()
    if resume_run_id:
        log_dir = runs_dir / "_logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"{resume_run_id}.resume.log"
        cmd = [sys.executable, "-m", "repomedic.cli", "scan", "--resume", resume_run_id, "--runs-dir", str(runs_dir)]
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        with log_path.open("w", encoding="utf-8") as log:
            proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=flags,
                                    env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        return Launch(run_id=resume_run_id, process=proc, log_path=log_path)
    run_id = new_run_id()
    log_dir = runs_dir / "_logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{run_id}.log"
    cmd = build_scan_command(repo, runs_dir, run_id, model, verify, max_units, fake, include_tests, install_deps)
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    with log_path.open("w", encoding="utf-8") as log:
        proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=flags, env=env)
    return Launch(run_id=run_id, process=proc, log_path=log_path)
