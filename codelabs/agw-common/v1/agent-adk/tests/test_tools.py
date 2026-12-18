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

"""Unit tests for app.tools and app.auth helpers."""

from __future__ import annotations

import base64
import json

import httpx
import pytest

from app import tools as tools_mod
from app.auth import extract_trace_headers
from app.auth import get_auth_headers
from app.auth import summarize_auth_header
from app.config import AgentConfig


def _tool_map(cfg: AgentConfig) -> dict[str, object]:
  return {fn.__name__: fn for fn in tools_mod.build_local_tools(cfg)}


def test_whoami_and_echo_check_contracts() -> None:
  cfg = AgentConfig.from_env({
      "AGENT_NAME": "agent-alice",
      "AGENT_ROLE": "CRM assistant",
      "K_SERVICE": "agent-alice",
      "GOOGLE_CLOUD_PROJECT": "demo-proj",
      "GOOGLE_CLOUD_LOCATION": "global",
  })
  tmap = _tool_map(cfg)
  assert set(tmap) == {"whoami", "echo_check"}

  info = tmap["whoami"]()
  assert info["agent"] == "agent-alice"
  assert info["agent_id"] == "agent_alice"
  assert info["runtime"] == "cloud-run"
  assert info["project"] == "demo-proj"
  assert info["model"] == cfg.gemini_model

  echo = tmap["echo_check"]("hello", tag="t1")
  assert echo["status"] == "ok"
  assert echo["echo"] == "hello"
  assert echo["tag"] == "t1"
  assert echo["agent"] == "agent-alice"
  assert echo["timestamp_utc"]


async def test_fetch_url_gated_and_validates_scheme(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
  cfg = AgentConfig.from_env({
      "ENABLE_HTTP_TOOL": "true",
      "EXTRA_HEADERS": "X-Team=platform",
  })
  tmap = _tool_map(cfg)
  assert "fetch_url" in tmap
  fetch_url = tmap["fetch_url"]

  bad = await fetch_url("file:///etc/passwd")
  assert bad["error"] == "ValueError"
  meta = await fetch_url("http://169.254.169.254/computeMetadata/v1/")
  assert meta["error"] == "ValueError"

  seen_headers: dict[str, str] = {}

  def _handler(request: httpx.Request) -> httpx.Response:
    seen_headers.update(request.headers)
    return httpx.Response(
        200, headers={"content-type": "text/plain"}, text="hello upstream"
    )

  monkeypatch.setattr(
      tools_mod,
      "build_async_http_client",
      lambda **_: httpx.AsyncClient(transport=httpx.MockTransport(_handler)),
  )
  res = await fetch_url("https://example.com/ok")
  assert res["status_code"] == 200
  assert res["body_snippet"] == "hello upstream"
  assert seen_headers["x-team"] == "platform"


def test_auth_helpers_none_and_bearer() -> None:
  assert get_auth_headers("none", "https://example.com") == {}
  assert get_auth_headers(
      "bearer", "https://example.com", bearer_token="tok"
  ) == {"Authorization": "Bearer tok"}
  with pytest.raises(ValueError):
    get_auth_headers("bearer", "https://example.com")
  with pytest.raises(ValueError):
    get_auth_headers("impersonate", "https://example.com")


def test_extract_trace_headers() -> None:
  out = extract_trace_headers({
      "TraceParent": "00-abc-def-01",
      "X-Cloud-Trace-Context": "abc/1;o=1",
      "Authorization": "Bearer secret",
  })
  assert out == {
      "traceparent": "00-abc-def-01",
      "x-cloud-trace-context": "abc/1;o=1",
  }


def test_summarize_auth_header_redacts_token_and_keeps_safe_claims() -> None:
  assert summarize_auth_header(None) == {"present": False}
  assert summarize_auth_header("raw-secret-no-space") == {
      "present": True,
      "scheme": "unknown",
      "format": "empty",
  }
  assert summarize_auth_header("Bearer not-a-jwt") == {
      "present": True,
      "scheme": "Bearer",
      "format": "opaque",
  }

  payload = {
      "iss": "https://accounts.google.com",
      "sub": "12345",
      "email": "sa@example.com",
      "aud": "https://svc.example.com",
      "secret_claim": "must-not-appear",
  }
  b64 = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
  summary = summarize_auth_header(f"Bearer hdr.{b64}.sig")
  assert summary["format"] == "jwt"
  assert summary["claims"]["email"] == "sa@example.com"
  assert "secret_claim" not in summary["claims"]
  assert b64 not in json.dumps(summary)
