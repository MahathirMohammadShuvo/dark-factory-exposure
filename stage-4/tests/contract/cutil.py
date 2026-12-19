"""Helpers for the contract suite (see conftest.py)."""

from __future__ import annotations

import os
import subprocess
import time
import uuid
from types import SimpleNamespace

import httpx
import pytest

FEED, SCANNER, OPS = "feed-tok", "scanner-tok", "ops-tok"


def team_token(team_id: str) -> str:
    return f"tok-{team_id}"


def fleet_body(deployments=None) -> dict:
    """t1 owns d1, d3; t2 owns d2. d1: crit 3, windows [0]; d2: crit 5, [0, 3]; d3: crit 1, all."""
    deps = deployments if deployments is not None else [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0]},
        {"deployment_id": "d2", "team_id": "t2", "criticality": 5, "windows": [0, 3]},
        {"deployment_id": "d3", "team_id": "t1", "criticality": 1, "windows": [0, 1, 2, 3, 4, 5, 6]},
    ]
    return {"teams": [{"team_id": "t1", "token": team_token("t1")},
                      {"team_id": "t2", "token": team_token("t2")}],
            "deployments": deps,
            "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS}




class Caller:
    def __init__(self, http: httpx.Client, token):
        self.http, self.token = http, token

    def _headers(self, key=None, token=...):
        h = {}
        tok = self.token if token is ... else token
        if tok is not None:
            h["Authorization"] = f"Bearer {tok}"
        if key is not None:
            h["Idempotency-Key"] = key
        return h

    def get(self, path, params=None, token=...):
        return self.http.get(path, params=params, headers=self._headers(token=token))

    def post(self, path, body, key="auto", token=..., raw=None):
        k = uuid.uuid4().hex if key == "auto" else key
        h = self._headers(k, token)
        if raw is not None:
            h["Content-Type"] = "application/json"
            return self.http.post(path, content=raw, headers=h)
        return self.http.post(path, json=body, headers=h)


def do_reset(http, body):
    return http.post("/_test/reset", json=body, timeout=10)


def err(resp, status, code):
    """Assert status and error envelope code."""
    assert resp.status_code == status, f"want {status} {code}, got {resp.status_code} {resp.text[:300]}"
    body = resp.json()
    assert isinstance(body, dict) and set(body) == {"error"}, body
    assert body["error"]["code"] == code, f"want {code}, got {body}"
    assert isinstance(body["error"].get("message"), str), body
    return resp


def ok(resp, status=200):
    assert resp.status_code == status, f"want {status}, got {resp.status_code} {resp.text[:300]}"
    return resp.json() if resp.content else None
