"""Recordings of agent runs: written by live runs, replayed in replay mode (the default), so the walkthrough
needs no API key and costs nothing. A recording is refused if anything secret-looking is in it."""

import json
import os
import re
from pathlib import Path
from typing import List, Optional

from ops import config

SECRET_PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}"),                # Anthropic API keys / OAuth tokens
    re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{8,}"),           # bearer headers
    re.compile(r"\bdev-[a-z]+-token\b"),                      # simulator dev tokens
    re.compile(r"(?i)\b(?:api[_-]?key|secret|password)\b\s*[:=]\s*\S+"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]


class SecretInRecording(Exception):
    pass


def recordings_dir(kind: str = "analysis") -> Path:
    d = config.ROOT / config.agents().get("recordings_dir", "recordings") / kind
    return d


def _secret_values() -> List[str]:
    vals = [s.token for s in config.services().values()]
    vals += [os.environ.get(k, "") for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")]
    return [v for v in vals if v and len(v) >= 8]


def scan(text: str) -> List[str]:
    hits = [p.pattern for p in SECRET_PATTERNS if p.search(text)]
    hits += ["<configured credential value>" for v in _secret_values() if v in text]
    return hits


def _name(finding_id: str, as_of: str) -> str:
    return f"{finding_id}__{as_of.replace(':', '').replace('-', '')}.json"


def save(rec: dict, kind: str = "analysis", directory: Optional[Path] = None) -> Path:
    text = json.dumps(rec, indent=1, sort_keys=False, default=str)
    hits = scan(text)
    if hits:
        raise SecretInRecording(f"refusing to write recording: secret-like content matched {hits}")
    d = directory or recordings_dir(kind)
    d.mkdir(parents=True, exist_ok=True)
    path = d / _name(rec["finding_id"], rec["as_of"])
    path.write_text(text)
    return path


def find(finding_id: str, as_of: Optional[str] = None, kind: str = "analysis",
         directory: Optional[Path] = None) -> Optional[dict]:
    """The recording for this finding at this simulated time if there is one, else the latest."""
    d = directory or recordings_dir(kind)
    if not d.exists():
        return None
    if as_of:
        exact = d / _name(finding_id, as_of)
        if exact.exists():
            return json.loads(exact.read_text())
    paths = sorted(d.glob(f"{finding_id}__*.json"))
    return json.loads(paths[-1].read_text()) if paths else None


def list_recordings(kind: str = "analysis", directory: Optional[Path] = None) -> List[dict]:
    d = directory or recordings_dir(kind)
    out = []
    for p in sorted(d.glob("*.json")) if d.exists() else []:
        r = json.loads(p.read_text())
        out.append({"file": p.name, "finding_id": r["finding_id"], "as_of": r["as_of"], "status": r["status"],
                    "model": r.get("models_used"), "cost_usd": r.get("cost_usd")})
    return out
