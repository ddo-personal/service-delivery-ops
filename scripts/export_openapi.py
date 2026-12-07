"""Export each simulator's OpenAPI spec to openapi/<service>.yaml (the committed contract).

FastAPI generates paths and schemas from the simulators' typed models; this adds what a real
vendor spec states: bearer auth, the server URL, and the error responses every endpoint can return.
Run after changing a simulator:  .venv/bin/python -m scripts.export_openapi
tests/test_contracts.py fails if a committed spec drifts from the code.
"""

import copy
import importlib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SERVICES = {
    "marketplace": ("simulators.marketplace.app", "http://127.0.0.1:8101"),
    "dispatch": ("simulators.dispatch.app", "http://127.0.0.1:8102"),
    "weather": ("simulators.weather.app", "http://127.0.0.1:8103"),
    "crm": ("simulators.crm.app", "http://127.0.0.1:8104"),
    "actions": ("simulators.actions.app", "http://127.0.0.1:8105"),
}
# Extra documented errors for specific operations (path, method) -> {code: description}
EXTRA_ERRORS = {
    ("/v1/actions", "post"): {
        "403": "Execute requires approval_id (one approved proposal) or policy_id (an approved policy)",
        "422": "The action is not valid in the current state of the world (see message)",
    },
}
ERROR_SCHEMA = {"type": "object", "properties": {"error": {"type": "string"}, "message": {"type": "string"}},
                "required": ["error"]}
COMMON_ERRORS = {
    "401": "Missing or invalid bearer token",
    "429": "Rate limited; retry after the number of seconds in Retry-After",
    "503": "Transient upstream error; retry with backoff",
}


def spec_for(service: str) -> dict:
    module, url = SERVICES[service]
    app = importlib.import_module(module).app
    app.openapi_schema = None
    spec = copy.deepcopy(app.openapi())
    spec["servers"] = [{"url": url, "description": "Local simulator. Replace with the real system's base URL."}]
    comps = spec.setdefault("components", {})
    comps.setdefault("securitySchemes", {})["bearerAuth"] = {"type": "http", "scheme": "bearer"}
    comps.setdefault("schemas", {})["Error"] = ERROR_SCHEMA
    spec["security"] = [{"bearerAuth": []}]
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            # request validation errors are returned as 400 in the Error shape, never FastAPI's 422
            op["responses"].pop("422", None)
            errors = dict(COMMON_ERRORS)
            errors.update(EXTRA_ERRORS.get((path, method), {}))
            errors["400"] = "Invalid parameter (e.g. bad cursor, date or range)"
            if "{" in path:
                errors["404"] = "Resource not found (or not visible yet)"
            for code, desc in errors.items():
                resp = {"description": desc,
                        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}}}
                if code == "429":
                    resp["headers"] = {"Retry-After": {"schema": {"type": "integer"}}}
                op["responses"].setdefault(code, resp)
    for name in ("HTTPValidationError", "ValidationError"):
        comps["schemas"].pop(name, None)
    return spec


def dump(spec: dict) -> str:
    return yaml.safe_dump(spec, sort_keys=True, allow_unicode=True, width=110)


def main():
    out = ROOT / "openapi"
    out.mkdir(exist_ok=True)
    for svc in SERVICES:
        (out / f"{svc}.yaml").write_text(dump(spec_for(svc)))
        print("wrote", out / f"{svc}.yaml")


if __name__ == "__main__":
    main()
