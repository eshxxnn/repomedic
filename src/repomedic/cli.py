"""RepoMedic command line. Nothing here runs on a timer: every command is one explicit user action."""

from __future__ import annotations

import json
import platform
import sys
from collections import Counter
from pathlib import Path

import typer

from . import sandbox
from .index import IndexError_, index_repository
from .provider import ClaudeCodeProvider, ProviderCallError, ProviderUnavailable

app = typer.Typer(add_completion=False, no_args_is_help=True, help="On-demand AI bug discovery for local Python repos.")


def _ok(label: str, detail: str = "") -> None:
    typer.echo(f"  [ OK ] {label}" + (f" - {detail}" if detail else ""))


def _fail(label: str, detail: str = "") -> None:
    typer.echo(f"  [FAIL] {label}" + (f" - {detail}" if detail else ""))


@app.command()
def doctor(
    smoke: bool = typer.Option(False, help="Make ONE tiny model call (no code sent) to prove structured output works."),
    docker_probe: bool = typer.Option(False, help="Build the sandbox image if needed and verify isolation from inside a container."),
    model: str = typer.Option("haiku", help="Model for the smoke call."),
) -> None:
    """Check the local environment: Python, Claude Code subscription auth, Docker sandbox."""
    healthy = True
    typer.echo("RepoMedic environment check")
    _ok("python", f"{platform.python_version()} ({sys.executable})")

    prov = ClaudeCodeProvider(model=model)
    if prov.binary:
        _ok("claude binary", str(prov.binary))
    else:
        _fail("claude binary", "not found (set REPOMEDIC_CLAUDE_BIN)")
        healthy = False
    try:
        status = prov.preflight()
        _ok("claude auth", f"{status['authMethod']} / {status['apiProvider']} (subscription; no API billing)")
    except ProviderUnavailable as e:
        _fail("claude auth", str(e))
        healthy = False

    if smoke and healthy:
        schema = {
            "type": "object",
            "properties": {"ok": {"type": "boolean"}, "sum": {"type": "integer"}},
            "required": ["ok", "sum"],
            "additionalProperties": False,
        }
        try:
            res = prov.call_structured("You are a connectivity check.", "Return ok=true and sum=2+3.", schema)
            good = res.output == {"ok": True, "sum": 5}
            (_ok if good else _fail)("model smoke", f"output={res.output} info={res.model_info}")
            healthy &= good
        except (ProviderCallError, ProviderUnavailable) as e:
            _fail("model smoke", str(e))
            healthy = False

    ok, info = sandbox.docker_available()
    (_ok if ok else _fail)("docker daemon", info)
    if ok:
        present = sandbox.image_present()
        if not present and docker_probe:
            typer.echo(f"  ...... building {sandbox.IMAGE} (one-time; needs network at build time only)")
            built, log = sandbox.build_image()
            if not built:
                _fail("sandbox image build", log[-800:])
            present = built
        (_ok if present else _fail)("sandbox image", sandbox.IMAGE if present else "missing - run `repomedic doctor --docker-probe`")
        if present and docker_probe:
            passed, detail = sandbox.isolation_probe()
            (_ok if passed else _fail)("sandbox isolation", json.dumps(detail))
            healthy &= passed
    else:
        typer.echo("         verification will be recorded as 'inconclusive' until Docker is running (fail closed)")

    typer.echo("Healthy." if healthy else "Problems found (see FAIL lines).")
    raise typer.Exit(0 if healthy else 1)


@app.command("index")
def index_cmd(
    repo: Path = typer.Argument(..., help="Path to an authorized local Python repository."),
    max_units: int | None = typer.Option(None, "--max-units", min=1, help="Scope cap: inspect only the first N eligible functions."),
    include_tests: bool = typer.Option(False, help="Also inventory test files/directories."),
    out: Path | None = typer.Option(None, help="Write the full snapshot JSON here."),
    list_units: bool = typer.Option(False, "--list", help="Print every eligible unit."),
) -> None:
    """Inventory functions WITHOUT importing or running any target code."""
    try:
        snap = index_repository(repo, scope_cap=max_units, include_tests=include_tests)
    except IndexError_ as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(2)

    typer.echo(f"Repository : {snap.repo_root_display}")
    typer.echo(f"Snapshot   : {snap.snapshot_hash[:16]}")
    typer.echo(f"Files      : {len(snap.files)} parsed")
    typer.echo(f"Eligible   : {snap.eligible_count} functions/methods")
    typer.echo(f"Selected   : {snap.selected_count}" + (f" (scope cap {max_units})" if max_units else ""))
    reasons = Counter(e.reason for e in snap.exclusions)
    typer.echo("Excluded   : " + (", ".join(f"{r}={n}" for r, n in sorted(reasons.items())) or "none"))
    if list_units:
        selected = set(snap.selected_unit_ids)
        for u in snap.units:
            mark = "*" if u.unit_id in selected else " "
            typer.echo(f"  {mark} {u.unit_id}  L{u.start_line}-{u.end_line}  links={len(u.static_links)}")
        for e in snap.exclusions:
            typer.echo(f"  - excluded {e.path}{'::' + e.unit_name if e.unit_name else ''} [{e.reason}] {e.detail}")
    if out:
        out.write_text(snap.model_dump_json(indent=2), encoding="utf-8")
        typer.echo(f"Wrote {out}")


if __name__ == "__main__":
    app()
