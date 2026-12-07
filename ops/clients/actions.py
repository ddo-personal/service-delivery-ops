"""Client for the actions API (openapi/actions.yaml): dry-run, execute, list.

Execute is refused here unless the configured actions service is marked `simulated: true`
(config/services.yaml). The repo contains no production-enable path (Rule 2). Every execute
carries an Idempotency-Key, so retries after a timeout cannot double-execute.
"""

from typing import List, Optional

from ops.clients.base import ApiClient


class ExecutionRefused(Exception):
    pass


class ActionsClient:
    def __init__(self, api: ApiClient, simulated: bool):
        self.api, self.simulated = api, simulated

    def dry_run(self, body: dict) -> dict:
        return self.api.post("/v1/actions/dry-run", body)

    def execute(self, body: dict, idempotency_key: str) -> dict:
        if not self.simulated:
            raise ExecutionRefused("actions service is not marked simulated; execution is disabled")
        if not (body.get("approval_id") or body.get("policy_id")):
            raise ExecutionRefused("execute requires approval_id or policy_id")
        return self.api.post("/v1/actions", body, headers={"Idempotency-Key": idempotency_key})

    def get(self, action_id: str) -> dict:
        return self.api.get(f"/v1/actions/{action_id}")

    def list(self, job_id: Optional[str] = None, policy_id: Optional[str] = None) -> List[dict]:
        return self.api.paginate("/v1/actions", job_id=job_id, policy_id=policy_id)
