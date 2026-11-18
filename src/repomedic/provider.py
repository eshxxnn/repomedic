"""LLM provider adapters.

Real provider: Claude Code headless mode (``claude -p``) authenticated with the
user's claude.ai subscription. Every call is locked down:

* ``--tools ""``            no tools at all: the model cannot read files, run commands or browse.
                             It only sees the bounded context we put in the prompt.
* ``--json-schema``          Claude Code enforces structured output; we re-validate with Pydantic.
* ``--setting-sources ""``   ignore user/project settings, hooks, CLAUDE.md, memory.
* ``--strict-mcp-config``    no MCP servers.
* ``--no-session-persistence``  nothing saved/resumable.
* empty scratch cwd          nothing nearby to discover.

Billing guards (zero additional spend):

* Preflight ``claude auth status`` must report authMethod == "claude.ai" (subscription).
* API-key / third-party-cloud env vars are stripped from the child environment.
* ``--bare`` is never used: it forces ANTHROPIC_API_KEY authentication.
* ``total_cost_usd`` in the CLI output is a list-price estimate; we record it as
  ``notional_cost_usd`` and never treat it as a charge.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from . import metrics

BILLING_ENV_VARS = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
    "AWS_BEARER_TOKEN_BEDROCK",
)
DEFAULT_MODEL = "sonnet"
DEFAULT_TIMEOUT_S = 240


class ProviderUnavailable(RuntimeError):
    """Raised when no permitted provider can run. Never triggers a paid fallback."""


class ProviderCallError(RuntimeError):
    """A single model call failed (timeout, CLI error, malformed output)."""


class ProviderLimitReached(ProviderCallError):
    """The subscription's usage limit was hit (HTTP 429). Stop at once; the run can be resumed later."""


@dataclass
class StructuredResult:
    output: dict[str, Any]
    model_info: dict[str, Any]  # provider, provider_kind, model, durations, token usage, notional cost


class Provider(Protocol):
    name: str
    kind: str  # "real" | "fake"

    def call_structured(self, system_prompt: str, user_prompt: str, schema: dict[str, Any]) -> StructuredResult: ...


# --------------------------------------------------------------------------- Claude Code


def find_claude_binary() -> Path | None:
    override = os.environ.get("REPOMEDIC_CLAUDE_BIN")
    if override:
        p = Path(override)
        return p if p.is_file() else None
    found = shutil.which("claude")
    if found:
        return Path(found)
    # Claude Code's VS Code extension bundles a native binary that is not on PATH.
    candidates: list[Path] = []
    for ext_dir in (Path.home() / ".vscode" / "extensions", Path.home() / ".vscode-insiders" / "extensions"):
        if ext_dir.is_dir():
            for name in ("claude.exe", "claude"):
                candidates += ext_dir.glob(f"anthropic.claude-code-*/resources/native-binary/{name}")
    if not candidates:
        return None

    def version_key(p: Path):
        ver = p.parts[-4].removeprefix("anthropic.claude-code-").split("-")[0]
        return tuple(int(x) if x.isdigit() else 0 for x in ver.split("."))

    return max(candidates, key=version_key)


def sanitized_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in BILLING_ENV_VARS}
    env.pop("CLAUDE_CODE_SIMPLE", None)  # set by --bare; must not leak in
    return env


class ClaudeCodeProvider:
    name = "claude-code"
    kind = "real"

    def __init__(self, model: str = DEFAULT_MODEL, timeout_s: int = DEFAULT_TIMEOUT_S, binary: Path | None = None):
        self.model = model
        self.timeout_s = timeout_s
        self.binary = binary or find_claude_binary()

    # ---- preflight
    def auth_status(self) -> dict[str, Any]:
        """Return the non-identifying subset of `claude auth status`. Raises ProviderUnavailable."""
        if self.binary is None:
            raise ProviderUnavailable(
                "Claude Code CLI not found. Install Claude Code or set REPOMEDIC_CLAUDE_BIN."
            )
        try:
            proc = subprocess.run(
                [str(self.binary), "auth", "status"],
                capture_output=True, text=True, encoding="utf-8", timeout=60, env=sanitized_env(),
            )
            data = json.loads(proc.stdout)
        except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError) as e:
            raise ProviderUnavailable(f"Could not read Claude Code auth status: {type(e).__name__}") from e
        # Keep only what we need; never persist email or account identifiers.
        return {k: data.get(k) for k in ("loggedIn", "authMethod", "apiProvider")}

    def preflight(self) -> dict[str, Any]:
        status = self.auth_status()
        if not status.get("loggedIn"):
            raise ProviderUnavailable("Claude Code is not logged in. Run `claude` and sign in with your claude.ai account.")
        if status.get("authMethod") != "claude.ai" or status.get("apiProvider") != "firstParty":
            raise ProviderUnavailable(
                f"Refusing to scan: Claude Code auth is {status.get('authMethod')}/{status.get('apiProvider')}, "
                "not a claude.ai subscription. RepoMedic never falls back to billable API access."
            )
        return status

    # ---- call
    def call_structured(self, system_prompt: str, user_prompt: str, schema: dict[str, Any]) -> StructuredResult:
        if self.binary is None:
            raise ProviderUnavailable("Claude Code CLI not found.")
        with tempfile.TemporaryDirectory(prefix="repomedic-llm-") as scratch:
            sys_file = Path(scratch) / "system_prompt.txt"
            sys_file.write_text(system_prompt, encoding="utf-8")
            cmd = [
                str(self.binary), "-p",
                "--output-format", "json",
                "--model", self.model,
                "--tools", "",
                "--strict-mcp-config",
                "--setting-sources", "",
                "--no-session-persistence",
                "--system-prompt-file", str(sys_file),
                "--json-schema", json.dumps(schema, separators=(",", ":")),
            ]
            t0 = time.monotonic()
            try:
                proc = subprocess.run(
                    cmd, input=user_prompt, capture_output=True, text=True, encoding="utf-8",
                    timeout=self.timeout_s, cwd=scratch, env=sanitized_env(),
                )
            except subprocess.TimeoutExpired as e:
                raise ProviderCallError(f"model call timed out after {self.timeout_s}s") from e
            elapsed = round(time.monotonic() - t0, 2)

        try:
            envelope = json.loads(proc.stdout)
        except json.JSONDecodeError as e:
            tail = (proc.stderr or proc.stdout or "")[-500:]
            raise ProviderCallError(f"CLI exit {proc.returncode}, non-JSON output: {tail}") from e
        result_text = str(envelope.get("result") or "")
        if envelope.get("api_error_status") == 429 or (
            envelope.get("is_error") and re.search(r"usage limit|hit your .*limit|rate limit", result_text, re.I)
        ):
            raise ProviderLimitReached(result_text[:200] or "usage limit reached (HTTP 429)")
        if envelope.get("is_error") or envelope.get("subtype") != "success":
            raise ProviderCallError(
                f"model call failed: subtype={envelope.get('subtype')} api_error={envelope.get('api_error_status')} "
                f"result={str(envelope.get('result'))[:300]}"
            )
        output = envelope.get("structured_output")
        if not isinstance(output, dict):
            raise ProviderCallError("model returned no structured_output")

        usage = envelope.get("usage") or {}
        models_used = list((envelope.get("modelUsage") or {}).keys())
        result = StructuredResult(
            output=output,
            model_info={
                "provider": self.name,
                "provider_kind": self.kind,
                "requested_model": self.model,
                "models_used": models_used,
                "duration_s": elapsed,
                "num_turns": envelope.get("num_turns"),
                "input_tokens": (usage.get("input_tokens") or 0)
                + (usage.get("cache_creation_input_tokens") or 0)
                + (usage.get("cache_read_input_tokens") or 0),
                "cache_read_tokens": usage.get("cache_read_input_tokens") or 0,
                "cache_write_tokens": usage.get("cache_creation_input_tokens") or 0,
                "output_tokens": usage.get("output_tokens"),
                "notional_cost_usd": envelope.get("total_cost_usd"),  # list-price estimate, NOT billed
            },
        )
        metrics.record_model_call(result.model_info)
        return result


# --------------------------------------------------------------------------- Fake (mechanics only)


class FakeProvider:
    """Deterministic canned responses for testing plumbing. NEVER evidence of AI bug finding.

    Runs made with this provider are stamped provider_kind="fake" and the dashboard
    labels them TEST/FAKE PROVIDER.
    """

    name = "fake"
    kind = "fake"

    def __init__(self, responder=None, per_target: bool = True):
        """``per_target``: for batched scan prompts, call ``responder`` once per target with a single-target
        prompt and the single-target schema, then assemble the batch answer. This lets simple canned
        responders reason about one function at a time. Set False to receive the batch prompt as-is."""
        self.responder = responder or (lambda system_prompt, user_prompt, schema: {})
        self.per_target = per_target
        self.calls = 0

    def preflight(self) -> dict[str, Any]:
        return {"loggedIn": True, "authMethod": "fake", "apiProvider": "fake"}

    def _ask(self, system_prompt: str, user_prompt: str, schema: dict[str, Any]):
        self.calls += 1
        out = self.responder(system_prompt, user_prompt, schema)
        if isinstance(out, Exception):
            raise out
        return out

    def call_structured(self, system_prompt: str, user_prompt: str, schema: dict[str, Any]) -> StructuredResult:
        if self.per_target and "targets" in schema.get("properties", {}):
            from .scanner import single_target_schema, split_targets

            shared, blocks = split_targets(user_prompt)
            entries = []
            for ref, block in blocks:
                one = self._ask(system_prompt, shared + "\n\n" + block, single_target_schema())
                entries.append({"target": ref, **(one if isinstance(one, dict) else {})})
            out: Any = {"targets": entries}
        else:
            out = self._ask(system_prompt, user_prompt, schema)
        result = StructuredResult(output=out, model_info={"provider": self.name, "provider_kind": self.kind, "requested_model": "fake"})
        metrics.record_model_call(result.model_info)
        return result
