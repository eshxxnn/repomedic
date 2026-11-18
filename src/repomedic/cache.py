"""Content-addressed cache of inspection answers (D69).

Key = SHA-256 of everything that determines the model's answer: provider, model, prompt version, the full
system prompt, the full user prompt (target code, its doc comment, neighbours, facts, ...) and the output
schema. If ANY of that changes (the function, a callee shown as context, a fact, the prompt), the key
changes, so a stale answer can never be reused. This is the same idea as a Merkle tree: a node's hash
covers everything beneath it, so a change anywhere below is visible at the top.

Reusing an answer for byte-identical input is equivalent to asking again (up to sampling noise), so it
does not change what is inspected. It pays off on re-scans, resumes, re-runs of an eval case and newer
versions of a repository, where most functions and their context are unchanged. `--no-cache` turns it off.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .artifacts import atomic_write_text


class InspectionCache:
    def __init__(self, root: Path | str):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def key(*, provider: str, model: str, prompt_version: str, system_prompt: str, user_prompt: str, schema: dict) -> str:
        h = hashlib.sha256()
        for part in (provider, model, prompt_version, system_prompt, user_prompt, json.dumps(schema, sort_keys=True)):
            h.update(part.encode("utf-8"))
            h.update(b"\x00")
        return h.hexdigest()

    def _path(self, key: str) -> Path:
        return self.root / key[:2] / f"{key}.json"

    def get(self, key: str) -> dict | None:
        p = self._path(key)
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and "output" in data else None

    def put(self, key: str, output: dict, model_info: dict) -> None:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(p, json.dumps({"output": output, "model_info": model_info}))
