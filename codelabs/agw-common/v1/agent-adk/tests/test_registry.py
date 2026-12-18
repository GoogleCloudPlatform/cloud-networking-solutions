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

"""Hermetic unit tests for app.registry."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest

from app import auth as auth_mod
from app import registry as registry_mod
from app.auth import DynamicHeaderAuth
from app.config import AgentConfig
from app.registry import build_registry_resources
from app.registry import parse_registry_resource


class _FakeRegistry:
  """Minimal AgentRegistry double recording constructor and lookup calls."""

  def __init__(
      self,
      *,
      project_id: str,
      location: str,
      header_provider: Callable[[Any], dict[str, str]] | None = None,
      server_urls: dict[str, str] | None = None,
  ) -> None:
    self.project_id = project_id
    self.location = location
    self.header_provider = header_provider
    self._server_urls = server_urls or {}
    self.mcp_calls: list[tuple[str, str | None]] = []
    self.agent_calls: list[tuple[str, Any, str | None]] = []

  def get_mcp_server(self, resource_name: str) -> dict[str, Any]:
    url = self._server_urls.get(resource_name, "")
    return {"interfaces": [{"url": url}]} if url else {}

  def get_mcp_toolset(
      self, resource_name: str, *, continue_uri: str | None = None
  ) -> dict[str, Any]:
    self.mcp_calls.append((resource_name, continue_uri))
    return {
        "kind": "mcp",
        "project_id": self.project_id,
        "location": self.location,
        "resource_name": resource_name,
        "continue_uri": continue_uri,
        "header_provider": self.header_provider,
    }

  def get_remote_a2a_agent(
      self,
      resource_name: str,
      *,
      httpx_client: httpx.AsyncClient | None = None,
      continue_uri: str | None = None,
  ) -> dict[str, Any]:
    self.agent_calls.append((resource_name, httpx_client, continue_uri))
    return {
        "kind": "agent",
        "project_id": self.project_id,
        "location": self.location,
        "resource_name": resource_name,
        "httpx_client": httpx_client,
        "continue_uri": continue_uri,
    }


def test_parse_registry_resource_formats() -> None:
  assert parse_registry_resource(
      "crm-mcp",
      default_project="proj-a",
      default_location="us-central1",
      collection="mcpServers",
  ) == (
      "proj-a",
      "us-central1",
      "projects/proj-a/locations/us-central1/mcpServers/crm-mcp",
  )

  assert parse_registry_resource(
      "mcpServers/crm-mcp",
      default_project="proj-a",
      default_location="global",
      collection="mcpServers",
  ) == (
      "proj-a",
      "global",
      "projects/proj-a/locations/global/mcpServers/crm-mcp",
  )

  full = "projects/proj-gov/locations/europe-west1/mcpServers/fin-mcp"
  assert parse_registry_resource(
      full,
      default_project="proj-a",
      default_location="us-central1",
      collection="mcpServers",
  ) == ("proj-gov", "europe-west1", full)

  assert parse_registry_resource(
      f"//agentregistry.googleapis.com/{full}",
      default_project="",
      default_location="",
      collection="mcpServers",
  ) == ("proj-gov", "europe-west1", full)


def test_parse_registry_resource_errors() -> None:
  with pytest.raises(ValueError, match="AGENT_REGISTRY_PROJECT"):
    parse_registry_resource(
        "crm-mcp",
        default_project="",
        default_location="global",
        collection="mcpServers",
    )

  for bad in (
      "projects/proj-a/mcpServers/crm-mcp",
      "projects/proj-a/locations/global/agents/wrong-collection",
      "projects/proj-a/locations/global",
  ):
    with pytest.raises(ValueError, match="Invalid Agent Registry"):
      parse_registry_resource(
          bad,
          default_project="proj-a",
          default_location="global",
          collection="mcpServers",
      )


def test_build_registry_resources_noop_when_unset() -> None:
  called = False

  def _fail_factory(**_kwargs: Any) -> Any:
    nonlocal called
    called = True
    raise AssertionError("registry_factory must not be called")

  cfg = AgentConfig.from_env({})
  assert build_registry_resources(cfg, registry_factory=_fail_factory) == ([], [])
  assert called is False


def test_build_registry_resources_cross_project_and_header_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
  custom_name = "projects/proj-gov/locations/us-central1/mcpServers/crm-custom"
  google_name = "projects/proj-gov/locations/global/mcpServers/bq-managed"
  server_urls = {
      custom_name: "https://crm-mcp.example.com/mcp",
      google_name: "https://bigquery.googleapis.com/mcp",
  }
  auth_calls: list[dict[str, Any]] = []

  def _fake_auth(mode: str, url: str, **kwargs: Any) -> dict[str, str]:
    auth_calls.append({"mode": mode, "url": url, **kwargs})
    return {"Authorization": f"Bearer fake-{url}"}

  monkeypatch.setattr(registry_mod, "get_auth_headers", _fake_auth)

  def _factory(**kwargs: Any) -> _FakeRegistry:
    return _FakeRegistry(server_urls=server_urls, **kwargs)

  cfg = AgentConfig.from_env({
      "AGENT_REGISTRY_MCP_SERVERS": f"{custom_name},{google_name}",
      "AGENT_REGISTRY_CONTINUE_URI": "https://ui.example.com/done",
      "MCP_AUTH_MODE": "oidc",
      "OIDC_BIND_ID_TOKEN": "false",
      "EXTRA_HEADERS": "X-Team=platform",
  })

  toolsets, agents = build_registry_resources(cfg, registry_factory=_factory)
  assert agents == []
  assert len(toolsets) == 2

  custom_ts, google_ts = toolsets
  assert custom_ts["project_id"] == "proj-gov"
  assert custom_ts["location"] == "us-central1"
  assert custom_ts["continue_uri"] == "https://ui.example.com/done"
  assert custom_ts["header_provider"](None) == {
      "X-Team": "platform",
      "Authorization": "Bearer fake-https://crm-mcp.example.com/mcp",
  }
  assert auth_calls == [{
      "mode": "oidc",
      "url": "https://crm-mcp.example.com/mcp",
      "audience": "",
      "invoker_sa": "",
      "bearer_token": "",
      "bind_id_token": False,
  }]

  # *.googleapis.com endpoints must NOT get explicit OIDC headers attached.
  assert google_ts["header_provider"](None) == {"X-Team": "platform"}
  assert len(auth_calls) == 1


def test_build_registry_resources_auth_manager_skips_auth_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
  def _fail_auth(*_args: Any, **_kwargs: Any) -> dict[str, str]:
    raise AssertionError("get_auth_headers must not run when Auth Manager is on")

  monkeypatch.setattr(registry_mod, "get_auth_headers", _fail_auth)
  srv = "projects/proj-a/locations/global/mcpServers/crm"

  def _factory(**kwargs: Any) -> _FakeRegistry:
    return _FakeRegistry(
        server_urls={srv: "https://crm.example.com/mcp"}, **kwargs
    )

  cfg = AgentConfig.from_env({
      "AGENT_REGISTRY_MCP_SERVERS": srv,
      "ENABLE_AUTH_MANAGER": "true",
      "MCP_AUTH_MODE": "oidc",
      "EXTRA_HEADERS": "X-Team=sec",
  })
  toolsets, _ = build_registry_resources(cfg, registry_factory=_factory)
  assert toolsets[0]["header_provider"](None) == {"X-Team": "sec"}


def test_build_registry_resources_remote_agents() -> None:
  def _factory(**kwargs: Any) -> _FakeRegistry:
    return _FakeRegistry(**kwargs)

  cfg = AgentConfig.from_env({
      "AGENT_REGISTRY_PROJECT": "proj-gov",
      "AGENT_REGISTRY_LOCATION": "us-central1",
      "AGENT_REGISTRY_AGENTS": "agent-bob",
      "AGENT_REGISTRY_CONTINUE_URI": "https://ui.example.com/cb",
      "EXTRA_HEADERS": "X-Team=net",
  })
  toolsets, agents = build_registry_resources(cfg, registry_factory=_factory)
  assert toolsets == []
  assert len(agents) == 1
  entry = agents[0]
  assert entry["resource_name"] == (
      "projects/proj-gov/locations/us-central1/agents/agent-bob"
  )
  assert entry["continue_uri"] == "https://ui.example.com/cb"
  assert isinstance(entry["httpx_client"], httpx.AsyncClient)
  assert entry["httpx_client"].headers["x-team"] == "net"
  assert entry["httpx_client"].auth is None


def test_build_registry_resources_remote_agents_peer_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
  calls: list[tuple[str, str, bool | None]] = []

  def _fake_auth(mode: str, url: str, **kwargs: Any) -> dict[str, str]:
    calls.append((mode, url, kwargs.get("bind_id_token")))
    return {"Authorization": f"Bearer tok-{url}"}

  monkeypatch.setattr(auth_mod, "get_auth_headers", _fake_auth)

  cfg_oidc = AgentConfig.from_env({
      "AGENT_REGISTRY_PROJECT": "proj-gov",
      "AGENT_REGISTRY_LOCATION": "us-central1",
      "AGENT_REGISTRY_AGENTS": "agent-bob",
      "PEER_AUTH_MODE": "oidc",
      "OIDC_BIND_ID_TOKEN": "false",
  })
  _, agents = build_registry_resources(cfg_oidc, registry_factory=_FakeRegistry)
  auth = agents[0]["httpx_client"].auth
  assert isinstance(auth, DynamicHeaderAuth)

  req_custom = httpx.Request("POST", "https://bob.example.com/a2a")
  next(auth.sync_auth_flow(req_custom))
  assert req_custom.headers["Authorization"] == "Bearer tok-https://bob.example.com/a2a"
  assert calls == [("oidc", "https://bob.example.com/a2a", False)]

  # *.googleapis.com URLs must not receive explicit OIDC headers.
  req_google = httpx.Request("POST", "https://agentregistry.googleapis.com/v1")
  next(auth.sync_auth_flow(req_google))
  assert "Authorization" not in req_google.headers

  # When Auth Manager is enabled, peer_auth must be omitted.
  cfg_am = AgentConfig.from_env({
      "AGENT_REGISTRY_PROJECT": "proj-gov",
      "AGENT_REGISTRY_LOCATION": "us-central1",
      "AGENT_REGISTRY_AGENTS": "agent-bob",
      "PEER_AUTH_MODE": "oidc",
      "ENABLE_AUTH_MANAGER": "true",
  })
  _, agents_am = build_registry_resources(cfg_am, registry_factory=_FakeRegistry)
  assert agents_am[0]["httpx_client"].auth is None
