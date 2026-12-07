"""Verifier for AI-written output. Nothing model-written reaches a person or the approval queue
unless verify() returns no errors. Never weaken these rules to make output pass.

Rules:
  1. No untraced numbers: digits may appear only inside {F#} placeholders, allowed identifiers
     (JOB-..., PRO-..., RGN-..., S1-S5/NS, R1-R4/W1, hypothesis ids H1..) or identifiers/slice values
     a tool returned in this run (known terms). Number words ("doubled", "three times") count too.
  2. Every placeholder must name a fact registered in this run.
  3. Every statement cites at least one registered fact.
  4. No claim that an action already happened; agents only recommend.
  5. Recommendations must use an allowed playbook action (when a list is given) and cite facts.
  6. No effectiveness claims without experimental evidence (Rule 5): no "proven", "guaranteed",
     "will reduce/fix/...". Root causes are labelled observational.
  7. Entity identifiers (JOB-/PRO-/RGN-/CUS-/TKT-) must be ones a tool returned (when known terms
     are given), so the model cannot invent a job or a Pro.
"""

import re
from typing import Dict, Iterable, List, Optional, Set

from ops.facts import FactRegistry

PLACEHOLDER = re.compile(r"\{(F\d+)\}")
ALLOWED_IDS = re.compile(
    r"\b(?:JOB|PRO|RGN|CUS|TKT|BKG|FND|REC|ACT|POL|EXP)-[A-Za-z0-9_-]*[A-Za-z0-9]\b"
    r"|\b(?:S[1-5]|NS|R[1-4]|W1|H\d{1,2})\b"
)
ENTITY_IDS = re.compile(r"\b(?:JOB|PRO|RGN|CUS|TKT)-[A-Za-z0-9]+\b")
NUMBER_WORDS = re.compile(
    r"\b(?:two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|forty|fifty|"
    r"hundred|thousand|million|dozens?|half|halved|twice|double[ds]?|doubling|triple[ds]?|tripling|"
    r"quadrupled?|tenfold|percent|per cent)\b", re.I)
ACTION_CLAIMS = [
    re.compile(p, re.I) for p in [
        r"\b(?:I|we|the agent)\s+(?:have\s+|has\s+)?(?:reassigned|sent|messaged|contacted|paid|offered|"
        r"cancelled|canceled|executed|applied|notified|emailed|texted|called|scheduled)\b",
        r"\bhas been (?:sent|reassigned|executed|applied|paid|offered|cancelled|notified|scheduled)\b",
        r"\bhave been (?:sent|reassigned|executed|applied|paid|offered|cancelled|notified|scheduled)\b",
        r"\bwas (?:sent|reassigned|executed|applied|paid|offered|notified) (?:by|to)\b",
        r"\b(?:I|we) will now\b",
        r"\b(?:I|we)'ve (?:sent|reassigned|executed|applied|offered|contacted)\b",
    ]
]
EFFECT_CLAIMS = [
    re.compile(p, re.I) for p in [
        r"\bprov(?:en|es|ed)\b", r"\bproof\b", r"\bguarantee[sd]?\b", r"\bcertainly\b", r"\bdefinitely\b",
        r"\bwill (?:reduce|increase|improve|fix|eliminate|resolve|cut|raise|lower|prevent|solve|restore)\b",
    ]
]
HYP_CATEGORIES = {"capacity", "pro_behavior", "pricing", "weather", "demand_mix", "quality", "seasonality",
                  "data_issue", "other"}


def _strip_known(text: str, known_terms: Optional[Iterable[str]]) -> str:
    for t in sorted({t for t in (known_terms or []) if any(c.isdigit() for c in t)}, key=len, reverse=True):
        text = re.sub(rf"(?<![A-Za-z0-9_]){re.escape(t)}(?![A-Za-z0-9_])", " ", text)
    return text


def untraced_numbers(text: str, known_terms: Optional[Iterable[str]] = None) -> List[str]:
    stripped = PLACEHOLDER.sub(" ", text)
    stripped = _strip_known(stripped, known_terms)
    stripped = ALLOWED_IDS.sub(" ", stripped)
    return re.findall(r"\d[\d,.:%/-]*", stripped)


def check_text(where: str, text: str, cites: Iterable[str], reg: FactRegistry,
               known_terms: Optional[Set[str]] = None) -> List[str]:
    errs = []
    for tok in untraced_numbers(text, known_terms):
        errs.append(f"{where}: untraced number '{tok}' (use a {{F#}} placeholder for every number)")
    for m in NUMBER_WORDS.finditer(PLACEHOLDER.sub(" ", text)):
        errs.append(f"{where}: number word '{m.group(0)}' (quantities must come from a fact placeholder)")
    for fid in PLACEHOLDER.findall(text):
        if fid not in reg:
            errs.append(f"{where}: placeholder {{{fid}}} is not a registered fact")
    cites = list(cites or [])
    if not cites:
        errs.append(f"{where}: no citation (every claim must cite at least one fact)")
    for fid in cites:
        if fid not in reg:
            errs.append(f"{where}: cites unknown fact {fid}")
    for fid in PLACEHOLDER.findall(text):
        if fid in reg and fid not in cites:
            errs.append(f"{where}: uses {{{fid}}} but does not list it in cites")
    for pat in ACTION_CLAIMS:
        if pat.search(text):
            errs.append(f"{where}: claims an action happened ('{pat.search(text).group(0)}'); agents only recommend")
    for pat in EFFECT_CLAIMS:
        if pat.search(text):
            errs.append(f"{where}: effectiveness claim ('{pat.search(text).group(0)}'); without a randomized test, "
                        "describe expected effects as uncertain and observational")
    if known_terms is not None:
        for ident in ENTITY_IDS.findall(text):
            if ident not in known_terms:
                errs.append(f"{where}: identifier {ident} was not returned by any tool in this run")
    return errs


def verify(output: Dict, reg: FactRegistry, allowed_actions: Optional[Iterable[str]] = None,
           known_terms: Optional[Set[str]] = None) -> List[str]:
    """Verify a structured agent output: {"statements": [...], "recommendations": [...]} plus any
    nested dicts that contain {"text", "cites"} items."""
    errs: List[str] = []
    allowed = set(allowed_actions) if allowed_actions is not None else None
    if isinstance(output.get("summary"), dict):
        s = output["summary"]
        errs += check_text("summary", s.get("text", ""), s.get("cites", []), reg, known_terms)
    for i, s in enumerate(output.get("statements", [])):
        errs += check_text(f"statements[{i}]", s.get("text", ""), s.get("cites", []), reg, known_terms)
    for i, r in enumerate(output.get("recommendations", [])):
        where = f"recommendations[{i}]"
        errs += check_text(where, r.get("text", ""), r.get("cites", []), reg, known_terms)
        if allowed is not None and r.get("action") not in allowed:
            errs.append(f"{where}: action '{r.get('action')}' is not an allowed playbook action {sorted(allowed)}")
    for key in ("hypotheses", "root_cause"):
        items = output.get(key)
        if isinstance(items, dict):
            items = [items]
        for i, h in enumerate(items or []):
            errs += check_text(f"{key}[{i}]", h.get("text", ""), h.get("cites", []), reg, known_terms)
    return errs


def _target_ok(kind: str, target: str, known_terms: Optional[Set[str]]) -> bool:
    if kind == "any":
        return True
    prefix = {"job": "JOB-", "pro": "PRO-", "region": "RGN-"}.get(kind)
    if prefix and not target.startswith(prefix):
        return False
    return known_terms is None or target in known_terms


def verify_diagnosis(d: Dict, reg: FactRegistry, playbook: Dict[str, dict],
                     known_terms: Optional[Set[str]] = None) -> List[str]:
    """Structure + content rules for an Analysis-agent diagnosis, then the text rules above."""
    errs: List[str] = []
    hyps = d.get("hypotheses") or []
    if len(hyps) < 2:
        errs.append("hypotheses: list at least two, including the alternatives you ruled out")
    if not any(h.get("status") == "rejected" for h in hyps):
        errs.append("hypotheses: none is marked rejected; test and rule out at least one alternative explanation")
    if not any(h.get("status") == "supported" for h in hyps) and (d.get("root_cause") or {}).get("confidence") != "low":
        errs.append("hypotheses: no hypothesis is supported, so root_cause confidence must be 'low'")
    for i, h in enumerate(hyps):
        if h.get("category") not in HYP_CATEGORIES:
            errs.append(f"hypotheses[{i}]: category must be one of {sorted(HYP_CATEGORIES)}")
        if h.get("status") not in ("supported", "rejected", "inconclusive"):
            errs.append(f"hypotheses[{i}]: status must be supported, rejected or inconclusive")
    rc = d.get("root_cause") or {}
    if rc.get("evidence_type") != "observational":
        errs.append("root_cause: evidence_type must be 'observational' (no randomized test has been run)")
    if rc.get("confidence") not in ("high", "medium", "low"):
        errs.append("root_cause: confidence must be high, medium or low")
    if not d.get("recommendations"):
        errs.append("recommendations: give at least one (use 'monitor' when no intervention is warranted)")
    for i, r in enumerate(d.get("recommendations") or []):
        spec = playbook.get(r.get("action"))
        if spec and not _target_ok(spec.get("target", "any"), str(r.get("target", "")), known_terms):
            errs.append(f"recommendations[{i}]: target '{r.get('target')}' is not a valid {spec.get('target')} "
                        "returned by a tool")
    errs += verify(d, reg, allowed_actions=list(playbook), known_terms=known_terms)
    return errs


def render(text: str, reg: FactRegistry) -> str:
    return PLACEHOLDER.sub(lambda m: reg.get(m.group(1)).display if m.group(1) in reg else m.group(0), text)
