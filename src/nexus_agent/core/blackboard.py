"""Artifact Blackboard: central bus for shared verifiable work products."""

from __future__ import annotations

import hashlib
import os
import uuid

from nexus_agent.models.envelope import Artifact


class ArtifactBlackboard:
    """Central repository and verified bus for artifacts exchanged between agents."""

    def __init__(self, storage_dir: str | None = None) -> None:
        self.storage_dir = storage_dir or os.path.join(os.getcwd(), ".artifacts")
        self._registry: dict[str, Artifact] = {}
        os.makedirs(self.storage_dir, exist_ok=True)

    def register_artifact(self, artifact: Artifact) -> None:
        """Register an existing artifact into the blackboard."""
        self._registry[artifact.artifact_id] = artifact

    def get_artifact(self, artifact_id: str) -> Artifact | None:
        """Retrieve an artifact by its unique ID."""
        return self._registry.get(artifact_id)

    def list_artifacts(self) -> list[Artifact]:
        """List all registered artifacts."""
        return list(self._registry.values())

    def save_text_artifact(
        self,
        name: str,
        text: str,
        artifact_type: str = "text",
        metadata: dict | None = None,
    ) -> Artifact:
        """Write text to the artifact storage directory and register it with SHA-256 hash."""
        artifact_id = f"art_{str(uuid.uuid4())[:8]}"
        file_path = os.path.join(self.storage_dir, f"{artifact_id}_{name}")

        encoded = text.encode("utf-8")
        content_hash = hashlib.sha256(encoded).hexdigest()

        with open(file_path, "wb") as f:
            f.write(encoded)

        artifact = Artifact(
            artifact_id=artifact_id,
            name=name,
            artifact_type=artifact_type,
            uri=file_path,
            content_hash=content_hash,
            metadata=metadata or {},
        )
        self.register_artifact(artifact)
        return artifact

    def verify_artifact(self, artifact_id: str) -> bool:
        """Verify the cryptographic integrity of an on-disk artifact against its registered hash."""
        artifact = self.get_artifact(artifact_id)
        if not artifact or not artifact.content_hash or not os.path.exists(artifact.uri):
            return False

        with open(artifact.uri, "rb") as f:
            current_hash = hashlib.sha256(f.read()).hexdigest()
        return current_hash == artifact.content_hash
