# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Unit tests for the Starlette HTTP wrapper in app.server."""

from __future__ import annotations

import base64
from collections.abc import AsyncGenerator
import json

from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.genai import types
import httpx
from pydantic import PrivateAttr
import pytest
from starlette.testclient import TestClient

from app import server as server_mod
from app.agent import build_agent
from app.config import AgentConfig
from app.server import create_app
from app.server import extract_prompt


class FakeLlm(BaseLlm):
  """Deterministic BaseLlm returning queued LlmResponse objects."""

  _responses: list[LlmResponse] = PrivateAttr(default_factory=list)

  def __init__(self, *, responses: list[LlmResponse]) -> None:
    super().__init__(model="fake-model")
    self._responses = list(responses)

  async def generate_content_async(
      self, llm_request, stream: bool = False
  ) -> AsyncGenerator[LlmResponse, None]:
    del llm_request, stream
    yield self._responses.pop(0)


def _text_response(text: str, *, prompt_tokens: int = 10, out_tokens: int = 5) -> LlmResponse:
  return LlmResponse(
      content=types.Content(role="model", parts=[types.Part(text=text)]),
      usage_metadata=types.GenerateContentResponseUsageMetadata(
          prompt_token_count=prompt_tokens,
          candidates_token_count=out_tokens,
          total_token_count=prompt_tokens + out_tokens,
      ),
  )


def test_extract_prompt_shapes() -> None:
  assert extract_prompt({"prompt": "hi"}) == "hi"
  assert (
      extract_prompt({
          "contents": [{"role": "user", "parts": [{"text": "a"}, {"text": "b"}]}]
      })
      == "a b"
  )
  assert (
      extract_prompt({"messages": [{"role": "user", "content": "hello"}]})
      == "hello"
  )
  assert (
      extract_prompt({
          "messages": [{
              "role": "user",
              "content": [{"type": "text", "text": "part1"}],
          }]
      })
      == "part1"
  )
  assert extract_prompt({}) == ""


def test_health_and_diag_disabled_by_default() -> None:
  cfg = AgentConfig.from_env({"AGENT_NAME": "agent-alice"})
  adk_agent = build_agent(cfg, model_override=FakeLlm(responses=[]))
  client = TestClient(create_app(cfg, agent=adk_agent))

  res = client.get("/health")
  assert res.status_code == 200
  data = res.json()
  assert data["status"] == "ok"
  assert data["agent"] == "agent-alice"
  assert data["features"]["diag"] is False

  assert client.get("/diag/headers").status_code == 404
  assert client.post("/diag/egress", json={}).status_code == 404


def test_query_routes_and_usage_metadata() -> None:
  cfg = AgentConfig.from_env({"AGENT_NAME": "agent-alice"})
  fake = FakeLlm(
      responses=[
          _text_response("reply-1", prompt_tokens=12, out_tokens=4),
          _text_response("reply-2", prompt_tokens=8, out_tokens=3),
          _text_response("reply-3", prompt_tokens=5, out_tokens=2),
      ]
  )
  client = TestClient(create_app(cfg, agent=build_agent(cfg, model_override=fake)))

  r1 = client.post("/query", json={"prompt": "hi"})
  assert r1.status_code == 200
  j1 = r1.json()
  assert j1["response"] == "reply-1"
  assert j1["candidates"][0]["content"]["parts"][0]["text"] == "reply-1"
  assert j1["usage_metadata"]["total_token_count"] == 16
  assert j1["usage_metadata"]["llm_calls"] == 1

  r2 = client.post(
      "/v1/agents/alice:query",
      json={"contents": [{"role": "user", "parts": [{"text": "hi"}]}]},
  )
  assert r2.status_code == 200
  assert r2.json()["output"] == {"response": "reply-2", "agent": "agent-alice"}

  r3 = client.post(
      "/query",
      json={"messages": [{"role": "user", "content": "hi"}]},
  )
  assert r3.status_code == 200
  assert r3.json()["response"] == "reply-3"

  assert client.post("/query", json={}).status_code == 400
  assert client.post("/query", content=b"{bad").status_code == 400


def test_diag_headers_redacts_secrets() -> None:
  cfg = AgentConfig.from_env({"ENABLE_DIAG": "true"})
  client = TestClient(
      create_app(cfg, agent=build_agent(cfg, model_override=FakeLlm(responses=[])))
  )
  payload = base64.urlsafe_b64encode(
      json.dumps({"sub": "u1", "email": "u1@example.com"}).encode()
  ).rstrip(b"=").decode()

  res = client.get(
      "/diag/headers",
      headers={
          "Authorization": f"Bearer h.{payload}.s",
          "Cookie": "sid=secret",
          "X-Goog-Api-Key": "secret-key",
          "X-Goog-Authenticated-User-Email": "accounts.google.com:u1@example.com",
          "Traceparent": "00-111-222-01",
      },
  )
  assert res.status_code == 200
  body = res.json()
  assert "authorization" not in body["headers"]
  assert "cookie" not in body["headers"]
  assert "x-goog-api-key" not in body["headers"]
  assert body["headers"]["traceparent"] == "00-111-222-01"
  assert body["headers"]["x-goog-authenticated-user-email"].endswith("u1@example.com")
  assert body["authorization"]["claims"]["sub"] == "u1"
  assert payload not in res.text


def test_diag_egress_and_mcp_forward_trace_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
  cfg = AgentConfig.from_env({
      "ENABLE_DIAG": "true",
      "MCP_URL": "crm=https://crm.example.com/mcp",
      "MCP_AUTH_MODE": "none",
      "EXTRA_HEADERS": "X-Team=platform",
  })
  captured: list[httpx.Request] = []

  def _handler(request: httpx.Request) -> httpx.Response:
    captured.append(request)
    return httpx.Response(200, json={"ok": True})

  monkeypatch.setattr(
      server_mod,
      "build_async_http_client",
      lambda **_: httpx.AsyncClient(transport=httpx.MockTransport(_handler)),
  )

  client = TestClient(
      create_app(cfg, agent=build_agent(cfg, model_override=FakeLlm(responses=[])))
  )

  r_egress = client.post(
      "/diag/egress",
      headers={"traceparent": "00-aaa-bbb-01"},
      json={"url": "https://example.com/test", "method": "POST", "body": {"k": "v"}},
  )
  assert r_egress.status_code == 200
  assert r_egress.json()["status_code"] == 200
  assert captured[-1].headers["traceparent"] == "00-aaa-bbb-01"
  assert captured[-1].headers["x-team"] == "platform"

  r_mcp = client.post(
      "/diag/mcp",
      headers={"traceparent": "00-ccc-ddd-01"},
      json={
          "target": "crm",
          "payload": {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
      },
  )
  assert r_mcp.status_code == 200
  assert r_mcp.json()["target"] == "https://crm.example.com/mcp"
  assert captured[-1].headers["traceparent"] == "00-ccc-ddd-01"

  # Bad scheme rejected with 400.
  assert (
      client.post("/diag/egress", json={"url": "ftp://example.com"}).status_code
      == 400
  )
  # Metadata/link-local targets, Metadata-Flavor header, and plaintext auth rejected.
  for bad_payload in (
      {"url": "http://169.254.169.254/computeMetadata/v1/"},
      {"url": "http://metadata.google.internal./computeMetadata/v1/"},
      {"url": "https://example.com", "headers": {"Metadata-Flavor": "Google"}},
      {"url": "http://example.com", "auth": "oidc"},
  ):
    assert client.post("/diag/egress", json=bad_payload).status_code == 400

  # Unconfigured raw URL in /diag/mcp rejected with 400 (no credential forwarding).
  assert (
      client.post(
          "/diag/mcp",
          json={"target": "https://unconfigured.example.com/mcp", "payload": {}},
      ).status_code
      == 400
  )
