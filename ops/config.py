"""Load ops configuration (config/*.yaml) and service credentials (environment / .env)."""

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "config"


def _load_dotenv(path: Path = ROOT / ".env"):
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


_load_dotenv()

DEV_TOKENS = {  # dev-only defaults that match the simulators; real systems need real env vars
    "MARKETPLACE_TOKEN": "dev-marketplace-token", "DISPATCH_TOKEN": "dev-dispatch-token",
    "WEATHER_TOKEN": "dev-weather-token", "CRM_TOKEN": "dev-crm-token", "ACTIONS_TOKEN": "dev-actions-token",
}


def load_yaml(name: str) -> dict:
    return yaml.safe_load((CONFIG_DIR / name).read_text())


@dataclass
class ServiceConfig:
    name: str
    base_url: str
    token: str
    stands_in_for: str
    simulated: bool = False


def services() -> Dict[str, ServiceConfig]:
    cfg = load_yaml("services.yaml")
    out = {}
    for name, s in cfg["services"].items():
        tok = os.environ.get(s["token_env"], DEV_TOKENS.get(s["token_env"], ""))
        out[name] = ServiceConfig(name, s["base_url"].rstrip("/"), tok, s.get("stands_in_for", ""),
                                  bool(s.get("simulated", False)))
    return out


def ops_settings() -> dict:
    return load_yaml("services.yaml")["ops"]


def clock_source() -> str:
    return load_yaml("services.yaml")["clock"]["source"]


def standards() -> dict:
    return load_yaml("standards.yaml")


def detection() -> dict:
    return load_yaml("detection.yaml")


def agents() -> dict:
    return load_yaml("agents.yaml")


def experiments() -> dict:
    return load_yaml("experiments.yaml")


def playbook() -> dict:
    return load_yaml("playbook.yaml")


def agent_mode() -> str:
    """replay (recorded runs, default) | offline (scripted stand-in, no model) | live (Claude API, billed).
    The older names demo and fake are accepted for replay and offline."""
    mode = os.environ.get("AGENT_MODE", "replay").strip().lower()
    mode = {"demo": "replay", "fake": "offline"}.get(mode, mode)
    if mode not in ("replay", "offline", "live"):
        raise ValueError(f"AGENT_MODE must be replay, offline or live, not {mode!r}")
    return mode
