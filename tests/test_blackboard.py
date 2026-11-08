"""Unit tests for artifact blackboard."""

import os

from nexus_agent.core.blackboard import ArtifactBlackboard
from nexus_agent.models.envelope import Artifact


def test_blackboard_save_and_verify(tmp_path):
    storage = str(tmp_path / "artifacts")
    board = ArtifactBlackboard(storage_dir=storage)

    art = board.save_text_artifact(
        name="summary.md",
        text="# Project Report\nEverything looks good.",
        artifact_type="markdown",
    )

    assert art.name == "summary.md"
    assert art.content_hash is not None
    assert os.path.exists(art.uri)

    # Cryptographic integrity check
    assert board.verify_artifact(art.artifact_id) is True

    # Simulate unauthorized tampering
    with open(art.uri, "w", encoding="utf-8") as f:
        f.write("# Tampered content")

    assert board.verify_artifact(art.artifact_id) is False


def test_blackboard_registration():
    board = ArtifactBlackboard()
    art = Artifact(
        artifact_id="art_x",
        name="dataset.json",
        uri="/tmp/dataset.json",
    )
    board.register_artifact(art)
    retrieved = board.get_artifact("art_x")
    assert retrieved == art
    assert len(board.list_artifacts()) == 1
