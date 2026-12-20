"""In-memory worker for synthetic tests. No browser or network transport."""

from httpx import AsyncClient, Response


class FakeDMWorker:
    def __init__(self, client: AsyncClient, session: dict):
        self.client = client
        self.session = session
        self.claimed = None
        self.sends = []
        self.dialog_open = False

    async def claim(self) -> bool:
        response = await self.client.post(
            "/api/v1/dm/claim", json=self.session | {"worker_id": "fake"}
        )
        response.raise_for_status()
        self.claimed = response.json() if response.status_code == 200 else None
        self.dialog_open = self.claimed is not None
        return self.dialog_open

    async def post(self, operation: str, **fields) -> Response:
        assert self.claimed
        body = {"schema_version": 1, "lease_token": self.claimed["lease_token"]} | fields
        return await self.client.post(
            f"/api/v1/actions/{self.claimed['action_id']}/{operation}", json=body
        )

    async def attempt(
        self,
        outcome="sent_confirmed",
        *,
        error=None,
        after_send=False,
        crash=False,
        closed=True,
        flipped=True,
    ) -> Response | None:
        assert self.claimed and self.dialog_open
        if outcome != "failed_known" or after_send:
            gate = await self.post("checkpoint", **self.session, stage="about_to_send")
            if not gate.is_success:
                self.dialog_open = False
                if gate.status_code == 409 and gate.json()["error"]["code"] == "PAUSED":
                    await self.post("release")
                return gate
            self.sends.append(self.claimed["action_id"])
            if crash:
                self.dialog_open = False
                return None
        self.dialog_open = False
        return await self.post(
            "ack",
            outcome=outcome,
            error_code=error,
            evidence={"dialog_closed": closed, "see_response": flipped},
        )
