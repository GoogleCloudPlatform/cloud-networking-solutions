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

"""Unit tests for app.config."""

from __future__ import annotations

import pytest

from app.config import AgentConfig
from app.config import DEFAULT_GEMINI_MODEL
from app.config import detect_runtime
from app.config import normalize_agent_id
from app.config import parse_bool
from app.config import parse_csv
from app.config import parse_kv_headers
from app.config import parse_mcp_endpoints
from app.config import parse_optional_bool
from app.config import parse_peer_agents


def test_defaults_are_all_optional_features_off() -> None:
  cfg = AgentConfig.from_env({})
  assert cfg.agent_name == "agent-adk"
  assert cfg.agent_id == "agent_adk"
  assert cfg.gemini_model == DEFAULT_GEMINI_MODEL
  assert cfg.runtime == "local"
  assert cfg.enable_diag is False
  assert cfg.enable_a2a is False
  assert cfg.enable_http_tool is False
  assert cfg.mcp_endpoints == ()
  assert cfg.peer_agents == ()
  assert cfg.oidc_bind_id_token is None
  assert cfg.enable_auth_manager is False
  assert cfg.agent_registry_mcp_servers == ()
  assert cfg.agent_registry_agents == ()
  assert cfg.agent_registry_continue_uri == ""
  assert cfg.extra_headers == {}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("agent-alice", "agent_alice"),
        ("123-bot", "agent_123_bot"),
        ("  My.Agent  ", "My_Agent"),
        ("---", "agent_adk"),
    ],
)
def test_normalize_agent_id(raw: str, expected: str) -> None:
  assert normalize_agent_id(raw) == expected


def test_detect_runtime_precedence() -> None:
  assert detect_runtime({}) == "local"
  assert detect_runtime({"K_SERVICE": "agent-alice"}) == "cloud-run"
  assert detect_runtime({"KUBERNETES_SERVICE_HOST": "10.0.0.1"}) == "gke"
  assert (
      detect_runtime({"GOOGLE_CLOUD_AGENT_ENGINE_ID": "123"}) == "agent-runtime"
  )
  assert (
      detect_runtime({"AGW_RUNTIME": "custom", "K_SERVICE": "svc"}) == "custom"
  )


def test_parse_bool() -> None:
  assert parse_bool(None, default=False) is False
  assert parse_bool("true") is True
  assert parse_bool("YES") is True
  assert parse_bool("0") is False
  with pytest.raises(ValueError):
    parse_bool("maybe")


def test_parse_optional_bool_and_csv() -> None:
  assert parse_optional_bool(None) is None
  assert parse_optional_bool("") is None
  assert parse_optional_bool("   ") is None
  assert parse_optional_bool("true") is True
  assert parse_optional_bool("FALSE") is False
  with pytest.raises(ValueError):
    parse_optional_bool("maybe")

  assert parse_csv("") == ()
  assert parse_csv(" , ") == ()
  assert parse_csv("srv-a, srv-b , ,srv-c") == ("srv-a", "srv-b", "srv-c")


def test_agent_registry_location_precedence_and_continue_uri() -> None:
  assert AgentConfig.from_env({}).agent_registry_location == "global"
  assert (
      AgentConfig.from_env(
          {"GOOGLE_CLOUD_LOCATION": "us-east1"}
      ).agent_registry_location
      == "us-east1"
  )
  assert (
      AgentConfig.from_env({
          "REGION": "us-central1",
          "GOOGLE_CLOUD_LOCATION": "us-east1",
      }).agent_registry_location
      == "us-central1"
  )
  assert (
      AgentConfig.from_env({
          "AGENT_REGISTRY_LOCATION": "europe-west1",
          "REGION": "us-central1",
          "GOOGLE_CLOUD_LOCATION": "us-east1",
      }).agent_registry_location
      == "europe-west1"
  )

  cfg = AgentConfig.from_env({
      "GOOGLE_CLOUD_PROJECT": "proj-default",
      "AGENT_REGISTRY_CONTINUE_URI": "https://app.example.com/callback",
  })
  assert cfg.agent_registry_project == "proj-default"
  assert cfg.agent_registry_continue_uri == "https://app.example.com/callback"

  with pytest.raises(ValueError, match="AGENT_REGISTRY_CONTINUE_URI"):
    AgentConfig.from_env({"AGENT_REGISTRY_CONTINUE_URI": "ftp://bad.example.com"})
  with pytest.raises(ValueError, match="AGENT_REGISTRY_CONTINUE_URI"):
    AgentConfig.from_env({"AGENT_REGISTRY_CONTINUE_URI": "not-a-url"})


def test_parse_mcp_endpoints_single_named_and_query_string() -> None:
  single = parse_mcp_endpoints("https://mcp.example.com/mcp?foo=bar")
  assert len(single) == 1
  assert single[0].name is None
  assert single[0].url == "https://mcp.example.com/mcp?foo=bar"

  multi = parse_mcp_endpoints(
      "crm=https://crm.example.com/mcp, finance-v2=http://fin:8080/mcp"
  )
  assert [(e.name, e.url) for e in multi] == [
      ("crm", "https://crm.example.com/mcp"),
      ("finance_v2", "http://fin:8080/mcp"),
  ]


def test_parse_peer_agents_and_duplicates() -> None:
  peers = parse_peer_agents(
      "agent-bob=https://bob.example.com, carol=http://carol:8080/a2a"
  )
  assert [(p.label, p.name, p.url) for p in peers] == [
      ("agent-bob", "agent_bob", "https://bob.example.com"),
      ("carol", "carol", "http://carol:8080/a2a"),
  ]
  with pytest.raises(ValueError):
    parse_peer_agents("https://missing-name.example.com")
  with pytest.raises(ValueError):
    parse_peer_agents("bob=https://a.example.com,bob=https://b.example.com")


def test_parse_kv_headers() -> None:
  assert parse_kv_headers("X-Team=platform, X-Cost-Center=eng=1") == {
      "X-Team": "platform",
      "X-Cost-Center": "eng=1",
  }
  with pytest.raises(ValueError):
    parse_kv_headers("bad-entry")


def test_rejects_braces_in_instruction_fields() -> None:
  with pytest.raises(ValueError, match="session-state"):
    AgentConfig.from_env({"AGENT_ROLE": "helper for {tenant}"})
  with pytest.raises(ValueError, match="session-state"):
    AgentConfig.from_env({"AGENT_INSTRUCTION": "Use {missing_key}."})


def test_a2a_endpoint_parsing() -> None:
  cfg_default = AgentConfig.from_env({"PORT": "9090"})
  ep = cfg_default.a2a_endpoint()
  assert (ep.protocol, ep.host, ep.port, ep.rpc_path) == (
      "http",
      "localhost",
      9090,
      "",
  )

  cfg_https = AgentConfig.from_env(
      {"A2A_PUBLIC_URL": "https://agent-alice.example.com/a2a/"}
  )
  ep2 = cfg_https.a2a_endpoint()
  assert (ep2.protocol, ep2.host, ep2.port, ep2.rpc_path) == (
      "https",
      "agent-alice.example.com",
      443,
      "a2a",
  )


def test_bearer_token_hidden_from_repr() -> None:
  cfg = AgentConfig.from_env({"MCP_BEARER_TOKEN": "super-secret-value"})
  assert "super-secret-value" not in repr(cfg)


def test_resolve_mcp_url() -> None:
  cfg = AgentConfig.from_env(
      {"MCP_URL": "crm=https://crm.example.com/mcp,finance=https://fin.example.com/mcp"}
  )
  assert cfg.resolve_mcp_url() == "https://crm.example.com/mcp"
  assert cfg.resolve_mcp_url("finance") == "https://fin.example.com/mcp"
  assert cfg.resolve_mcp_url("https://other.example.com/mcp") == "https://other.example.com/mcp"
  with pytest.raises(ValueError):
    cfg.resolve_mcp_url("unknown")
