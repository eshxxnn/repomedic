"""How likely is each finding to be a real bug? A calibrated score for ranking (D73).

Every signal RepoMedic has about a finding is turned into a feature (proven by running code? disproven?
how strong is the documentation behind the expectation? how sure was the model? did whole-repo facts or
patterns point at this function? does it have near-copies?). A logistic model combines them:

    probability = 1 / (1 + e^-(w0 + w1*x1 + w2*x2 + ...))

Each weight is the change in log-odds a signal brings. Findings are RANKED by this probability; none are
hidden (owner rule D51: unproven findings stay visible).

Two sources of weights:

* **Prior (default):** hand-set weights written down below, with the reasoning for each. Honest label:
  "uncalibrated prior". A probability from a prior is a ranking aid, not a measured frequency.
* **Calibrated:** ``repomedic calibrate`` fits the weights by logistic regression (L2-regularised gradient
  descent, no extra dependencies) on findings that a person or the evaluation harness has labelled real /
  not real. Then "70%" means "about 70% of findings with this evidence were real" in that data. Use dev
  repos only; never calibrate on the repo you are scoring.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

from .models import Finding

FEATURES = (
    "proven",          # reproduced by running code with a grounded oracle
    "proven_weak",     # PROVEN* (oracle inferred from the name, confirmed by the blind check)
    "disproven",       # experiment ran and the code behaved as documented
    "inconclusive",    # experiment ran or was attempted but decided nothing
    "oracle_strong",   # docstring / comment / type hint
    "oracle_medium",   # caller usage / callee contract / language semantics
    "oracle_weak",     # function name / other
    "conf_high",
    "conf_low",
    "static_lead",     # a fact (D64) or repo pattern (D71) pointed at this function
    "has_copies",      # near-copies exist (D72)
)

PRIOR = {
    "bias": -0.4,          # before evidence, a bit under even odds (first eval: ~40% "worth fixing")
    "proven": 2.6,         # strongest evidence we have: observed exactly as predicted, control passed
    "proven_weak": 1.6,    # same, but the expectation rests on the function's name
    "disproven": -3.0,     # the code did what the docs say for the claimed input
    "inconclusive": -0.2,  # tried and failed to show anything: slight evidence against
    "oracle_strong": 0.5,  # written intent beats inference
    "oracle_medium": 0.2,
    "oracle_weak": -0.6,
    "conf_high": 0.5,
    "conf_low": -0.6,
    "static_lead": 0.4,    # independent, deterministic evidence pointed here
    "has_copies": 0.1,     # weak: copies are a risk factor, not evidence
}


def features(f: Finding, static_lead: bool = False, has_copies: bool = False) -> dict[str, float]:
    st = f.status
    weak = f.proof_qualifier == "inferred_oracle_confirmed"
    x = dict.fromkeys(FEATURES, 0.0)
    x["proven"] = float(st in ("reproduced", "confirmed") and not weak)
    x["proven_weak"] = float(st == "reproduced" and weak)
    x["disproven"] = float(st == "not_reproduced")
    x["inconclusive"] = float(st == "inconclusive")
    src = f.oracle_source
    x["oracle_strong"] = float(src in ("docstring", "comment", "type_hint"))
    x["oracle_medium"] = float(src in ("caller_usage", "callee_contract", "language_semantics"))
    x["oracle_weak"] = float(src in ("function_name", "other"))
    x["conf_high"] = float(f.confidence == "high")
    x["conf_low"] = float(f.confidence == "low")
    x["static_lead"] = float(static_lead)
    x["has_copies"] = float(has_copies)
    return x


@dataclass
class Model:
    weights: dict[str, float] = field(default_factory=lambda: dict(PRIOR))
    basis: str = "uncalibrated prior (hand-set weights, see scoring.py)"

    def probability(self, x: dict[str, float]) -> float:
        z = self.weights.get("bias", 0.0) + sum(self.weights.get(k, 0.0) * v for k, v in x.items())
        return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))

    def explain(self, x: dict[str, float]) -> str:
        parts = sorted(((k, self.weights.get(k, 0.0)) for k, v in x.items() if v), key=lambda kv: -abs(kv[1]))
        return ", ".join(f"{k} {w:+.1f}" for k, w in parts[:4]) or "no evidence beyond the base rate"

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"weights": self.weights, "basis": self.basis}, indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Path | None) -> "Model":
        if path is not None and path.is_file():
            try:
                d = json.loads(path.read_text(encoding="utf-8"))
                return cls(weights={**PRIOR, **d["weights"]}, basis=d.get("basis", "calibrated"))
            except (OSError, ValueError, KeyError):
                pass
        return cls()


def fit(rows: list[tuple[dict[str, float], int]], l2: float = 0.5, epochs: int = 4000, lr: float = 0.1) -> dict[str, float]:
    """Logistic regression by gradient descent. L2 pulls weights toward the PRIOR (not toward 0), so a
    small labelled set nudges the prior instead of overriding it."""
    w = dict(PRIOR)
    keys = ["bias", *FEATURES]
    n = max(1, len(rows))
    for _ in range(epochs):
        grad = dict.fromkeys(keys, 0.0)
        for x, y in rows:
            z = w["bias"] + sum(w[k] * x.get(k, 0.0) for k in FEATURES)
            p = 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))
            err = p - y
            grad["bias"] += err
            for k in FEATURES:
                grad[k] += err * x.get(k, 0.0)
        for k in keys:
            w[k] -= lr * (grad[k] / n + l2 * (w[k] - PRIOR[k]) / n)
    return {k: round(v, 3) for k, v in w.items()}


def brier(rows: list[tuple[dict[str, float], int]], model: Model) -> float:
    """Mean squared error of the probabilities (0 = perfect, 0.25 = coin flip). Lower is better calibrated."""
    return sum((model.probability(x) - y) ** 2 for x, y in rows) / max(1, len(rows))
