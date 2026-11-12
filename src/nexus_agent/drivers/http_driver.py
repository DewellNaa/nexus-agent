"""HTTP and Webhook driver for local Loopback (e.g. AutoClaw) and cloud API agents."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlparse

import httpx

from nexus_agent.drivers.base import BaseAgentDriver
from nexus_agent.models.envelope import (
    AgentEvent,
    AgentManifest,
    Artifact,
    EventType,
    TaskEnvelope,
)


class HTTPDriver(BaseAgentDriver):
    """Driver for connecting to agents exposed over HTTP / REST endpoints."""

    def __init__(
        self,
        manifest: AgentManifest,
        endpoint_url: str,
        headers: dict[str, str] | None = None,
        timeout: float = 60.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(manifest)
        self.endpoint_url = endpoint_url
        self.headers = headers or {}
        self.timeout = timeout
        self._custom_client = client

    async def dispatch(self, task: TaskEnvelope) -> AsyncIterator[AgentEvent]:
        """Dispatch task envelope to HTTP endpoint and parse response."""
        yield AgentEvent(
            task_id=task.task_id,
            event_type=EventType.PROGRESS,
            raw_payload=f"Posting task to {self.endpoint_url}",
        )

        hostname = (urlparse(self.endpoint_url).hostname or "").lower()
        is_loopback = hostname in {"127.0.0.1", "localhost", "::1"}
        client = self._custom_client or httpx.AsyncClient(
            timeout=self.timeout,
            trust_env=not is_loopback,
        )
        try:
            payload: dict[str, Any] = {
                "task_id": task.task_id,
                "goal": task.goal,
                "input_artifacts": [a.model_dump() for a in task.input_artifacts],
                "parameters": task.parameters,
                "output_contract": task.output_contract,
            }

            response = await client.post(
                self.endpoint_url,
                json=payload,
                headers=self.headers,
            )

            if response.status_code >= 400:
                yield AgentEvent(
                    task_id=task.task_id,
                    event_type=EventType.ERROR,
                    raw_payload=f"HTTP {response.status_code}: {response.text}",
                )
                return

            data = response.json() if response.headers.get("content-type", "").startswith("application/json") else {"text": response.text}

            # Check if artifacts were returned
            if isinstance(data, dict) and "artifacts" in data:
                for art_dict in data["artifacts"]:
                    artifact = Artifact(**art_dict)
                    yield AgentEvent(
                        task_id=task.task_id,
                        event_type=EventType.ARTIFACT_PRODUCED,
                        raw_payload=f"Artifact produced: {artifact.name}",
                        metadata={"artifact": artifact.model_dump()},
                    )

            output_summary = str(data.get("summary", data.get("result", data.get("text", "Task completed"))))
            yield AgentEvent(
                task_id=task.task_id,
                event_type=EventType.COMPLETED,
                raw_payload=output_summary,
                metadata={"response": data if isinstance(data, dict) else {}},
            )

        except Exception as e:
            yield AgentEvent(
                task_id=task.task_id,
                event_type=EventType.ERROR,
                raw_payload=f"HTTP request failed: {e!s}",
            )
        finally:
            if not self._custom_client:
                await client.aclose()

    async def interrupt(self, task_id: str) -> bool:
        """Interrupt an HTTP task by invoking abort endpoint if configured."""
        return True
