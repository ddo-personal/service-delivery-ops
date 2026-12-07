"""Fact registry: every number an agent may use is a fact computed by code.

A fact has an id (F1, F2, ...), an unrounded value, a kind (controls display rounding), a label,
and its source: service, endpoint, query, as-of time, plus sample job ids where useful. Agent text
refers to numbers only as {F12} placeholders; rendering substitutes the formatted value.
"""

import math
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


def fmt(value: Any, kind: str) -> str:
    if value is None:
        return "n/a"
    if kind == "rate":
        return f"{value * 100:.1f}%"
    if kind == "count":
        return f"{int(round(value)):,}"
    if kind == "ratio":
        return "∞" if math.isinf(value) else f"{value:.1f}×"
    if kind == "p_value":
        return "<0.001" if value < 0.001 else f"{value:.3f}"
    if kind == "hours":
        return f"{value:.0f} h"
    if kind == "usd":
        return f"${value:,.2f}"
    if kind == "multiple":
        return f"{value:.2f}×"
    if kind in ("date", "text"):
        return str(value)
    if kind == "number":
        return f"{value:,.2f}"
    raise ValueError(kind)


@dataclass
class Fact:
    id: str
    value: Any
    kind: str
    label: str
    source: Dict[str, Any]
    sample_ids: List[str] = field(default_factory=list)

    @property
    def display(self) -> str:
        return fmt(self.value, self.kind)


class FactRegistry:
    def __init__(self):
        self.facts: Dict[str, Fact] = {}

    def add(self, value: Any, kind: str, label: str, source: Dict[str, Any],
            sample_ids: Optional[List[str]] = None) -> str:
        fid = f"F{len(self.facts) + 1}"
        self.facts[fid] = Fact(fid, value, kind, label, source, list(sample_ids or []))
        return fid

    def ref(self, value: Any, kind: str, label: str, source: Dict[str, Any],
            sample_ids: Optional[List[str]] = None) -> Dict[str, str]:
        """Register a fact and return the compact reference given to the model."""
        fid = self.add(value, kind, label, source, sample_ids)
        return {"fact": fid, "display": self.facts[fid].display}

    def __contains__(self, fid: str) -> bool:
        return fid in self.facts

    def get(self, fid: str) -> Fact:
        return self.facts[fid]

    def to_json(self) -> Dict[str, dict]:
        return {k: {**asdict(v), "display": v.display} for k, v in self.facts.items()}

    @classmethod
    def from_json(cls, data: Dict[str, dict]) -> "FactRegistry":
        reg = cls()
        for k, v in data.items():
            reg.facts[k] = Fact(v["id"], v["value"], v["kind"], v["label"], v["source"], v.get("sample_ids", []))
        return reg
