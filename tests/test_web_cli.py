"""The browser control room and the command-line entry point both launch."""

from __future__ import annotations

import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from bazaar_mesh.main import app


def test_control_room_and_rest_vertical_slice(app_settings):
    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        index = client.get("/")
        assert index.status_code == 200
        assert "Your Attention" in index.text
        assert "Add Agent" in index.text

        created = client.post(
            "/api/rooms",
            json={
                "title": "Browser room",
                "description": "Exercised through the real HTTP app.",
                "communication_language": "en",
                "oracle_budget_usd": 3.0,
                "owner_name": "Browser Owner",
            },
        )
        assert created.status_code == 201, created.text
        data = created.json()
        task_id = data["task"]["id"]
        assert data["owner_key"] and data["task_key"]

        unauthorized = client.get(f"/api/rooms/{task_id}/snapshot")
        assert unauthorized.status_code == 401

        login = client.post(f"/api/rooms/{task_id}/login", json={"owner_key": data["owner_key"]})
        assert login.status_code == 200, login.text
        assert login.json()["participant"]["role"] == "human"

        snapshot = client.get(f"/api/rooms/{task_id}/snapshot?history=20")
        assert snapshot.status_code == 200
        body = snapshot.json()
        assert body["task"]["id"] == task_id
        assert body["human_attention"] == []
        assert {p["role"] for p in body["participants"]} == {"human", "meta", "coder", "upstart", "police", "renegade", "grey_cardinal"}

        sent = client.post(
            f"/api/rooms/{task_id}/messages",
            json={"body": "Hello from the browser test."},
            headers={"Idempotency-Key": "web-key-1"},
        )
        assert sent.status_code == 200, sent.text
        duplicate = client.post(
            f"/api/rooms/{task_id}/messages",
            json={"body": "Hello from the browser test."},
            headers={"Idempotency-Key": "web-key-1"},
        )
        assert duplicate.status_code == 200
        assert duplicate.json()["entity"]["id"] == sent.json()["entity"]["id"]

        asked = client.post(
            f"/api/rooms/{task_id}/questions",
            json={
                "body": "Should the browser test ship?",
                "target_type": "human",
                "blocking": True,
                "suggested_answers": ["Yes", "No"],
            },
        )
        assert asked.status_code == 200, asked.text
        question = asked.json()["entity"]
        attention = client.get(f"/api/rooms/{task_id}/snapshot").json()["human_attention"]
        assert attention[0]["id"] == question["id"]

        answered = client.post(
            f"/api/rooms/{task_id}/questions/{question['id']}/answer",
            json={"body": "Yes", "expected_version": question["version"]},
        )
        assert answered.status_code == 200, answered.text
        assert client.get(f"/api/rooms/{task_id}/snapshot").json()["human_attention"] == []

        events = client.get(f"/api/rooms/{task_id}/events?after=0")
        assert events.status_code == 200
        assert any(event["type"] == "question.answered" for event in events.json()["events"])


def test_cli_version_and_help_are_available():
    version = subprocess.run(
        [sys.executable, "-m", "bazaar_mesh.cli", "version"],
        text=True,
        capture_output=True,
        check=False,
    )
    assert version.returncode == 0, version.stderr
    assert "bazaar mesh" in version.stdout

    help_result = subprocess.run(
        [sys.executable, "-m", "bazaar_mesh.cli", "--help"],
        text=True,
        capture_output=True,
        check=False,
    )
    assert help_result.returncode == 0, help_result.stderr
    assert "serve" in help_result.stdout
    assert "init" in help_result.stdout
    assert "doctor" in help_result.stdout
