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

"""Non-breaking v1 stability contract tests for agw-common/v1."""

from __future__ import annotations

import ast
import importlib
import json
from pathlib import Path
import re
import sys
import tomllib
import types

import pytest

_AGENT_DIR = Path(__file__).resolve().parents[1]
_V1_DIR = _AGENT_DIR.parent
_PACKS_DIR = _V1_DIR / "mcp-toolbox" / "packs"


def test_v1_agent_config_baseline_defaults() -> None:
  from app.config import AgentConfig

  cfg = AgentConfig.from_env({})
  assert cfg.agent_name == "agent-adk"
  assert cfg.agent_id == "agent_adk"
  assert cfg.agent_role == "general-purpose lab assistant"
  assert cfg.agent_instruction == ""
  assert cfg.location == "global"
  assert cfg.runtime == "local"
  assert cfg.port == 8080
  assert cfg.mcp_endpoints == ()
  assert cfg.mcp_auth_mode == "oidc"
  assert cfg.mcp_audience == ""
  assert cfg.mcp_invoker_sa == ""
  assert cfg.mcp_bearer_token == ""
  assert cfg.mcp_timeout == 30.0
  assert cfg.peer_agents == ()
  assert cfg.peer_auth_mode == "none"
  assert cfg.oidc_bind_id_token is None
  assert cfg.enable_auth_manager is False
  assert cfg.agent_registry_project == ""
  assert cfg.agent_registry_location == "global"
  assert cfg.agent_registry_mcp_servers == ()
  assert cfg.agent_registry_agents == ()
  assert cfg.agent_registry_continue_uri == ""
  assert cfg.enable_diag is False
  assert cfg.enable_a2a is False
  assert cfg.a2a_public_url == ""
  assert cfg.enable_http_tool is False
  assert cfg.extra_headers == {}
  assert cfg.http_retries == 2
  assert cfg.http_timeout == 15.0


def test_v1_runtime_app_registered_operations() -> None:
  from app.runtime_app import AgwRuntimeApp

  ops = AgwRuntimeApp().register_operations()
  assert {
      "query",
      "get_session",
      "list_sessions",
      "create_session",
      "delete_session",
  }.issubset(ops[""])
  assert {
      "async_get_session",
      "async_list_sessions",
      "async_create_session",
      "async_delete_session",
  }.issubset(ops["async"])
  assert "stream_query" in ops["stream"]
  assert "async_stream_query" in ops["async_stream"]


def test_v1_server_declares_required_routes() -> None:
  src = (_AGENT_DIR / "app" / "server.py").read_text(encoding="utf-8")
  routes = set(re.findall(r'Route\(\s*"([^"]+)"', src))
  assert {
      "/health",
      "/query",
      "/v1/agents/{agent_slug}:query",
      "/diag/tls",
      "/diag/mcp",
      "/diag/egress",
      "/diag/headers",
  }.issubset(routes)


def test_v1_mcp_pack_tool_names_preserved() -> None:
  expected = {
      "crm": {
          "list_accounts",
          "get_account",
          "search_accounts",
          "update_account_status",
          "delete_account",
          "get_account_contact",
      },
      "finance": {
          "list_reports",
          "get_report",
          "search_reports",
          "update_report_status",
          "delete_report",
          "get_report_sensitive",
      },
  }
  for pack, names in expected.items():
    data = json.loads(
        (_PACKS_DIR / pack / "toolspec.json").read_text(encoding="utf-8")
    )
    actual = {tool["name"] for tool in data["tools"]}
    assert names.issubset(actual), f"Pack {pack!r} missing {names - actual}"


def test_v1_dependency_parity() -> None:
  req_lines = [
      line.strip()
      for line in (_AGENT_DIR / "requirements.txt")
      .read_text(encoding="utf-8")
      .splitlines()
      if line.strip() and not line.strip().startswith("#")
  ]
  pyproject = tomllib.loads(
      (_AGENT_DIR / "pyproject.toml").read_text(encoding="utf-8")
  )
  assert req_lines == pyproject["project"]["dependencies"]

  deploy_tree = ast.parse(
      (_AGENT_DIR / "deploy_runtime.py").read_text(encoding="utf-8")
  )
  runtime_reqs: set[str] | None = None
  for node in deploy_tree.body:
    if isinstance(node, ast.Assign) and any(
        isinstance(t, ast.Name) and t.id == "RUNTIME_REQUIREMENTS"
        for t in node.targets
    ):
      runtime_reqs = set(ast.literal_eval(node.value))
      break
  assert runtime_reqs is not None
  server_only = {"starlette", "uvicorn"}
  for req in req_lines:
    pkg = re.split(r"[<>=!\[]", req, maxsplit=1)[0].strip().lower()
    if pkg not in server_only:
      assert req in runtime_reqs, f"{req!r} missing from RUNTIME_REQUIREMENTS"


def test_v1_deploy_runtime_config_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
  fake_ap = types.ModuleType("agentplatform")
  monkeypatch.setitem(sys.modules, "agentplatform", fake_ap)
  monkeypatch.syspath_prepend(str(_AGENT_DIR))
  monkeypatch.delitem(sys.modules, "deploy_runtime", raising=False)
  deploy_mod = importlib.import_module("deploy_runtime")

  base_cfg, use_beta = deploy_mod.build_deploy_config(
      {
          "MCP_BEARER_TOKEN": "must-not-forward",
          "REGION": "us-central1",
          "OIDC_BIND_ID_TOKEN": "false",
          "ENABLE_AUTH_MANAGER": "true",
          "AGENT_REGISTRY_MCP_SERVERS": "crm",
          "GOOGLE_API_ENABLE_RUNTIME_BOUND_TOKEN": "false",
      },
      staging_bucket="my-bucket",
      display_name="agent-carol",
      description="desc",
      model="gemini-3.8-flash",
  )
  assert use_beta is False
  assert base_cfg["staging_bucket"] == "gs://my-bucket"
  assert "MCP_BEARER_TOKEN" not in base_cfg["env_vars"]
  assert "MCP_BEARER_TOKEN" not in deploy_mod.FORWARDED_ENV_VARS
  assert base_cfg["env_vars"]["REGION"] == "us-central1"
  assert base_cfg["env_vars"]["OIDC_BIND_ID_TOKEN"] == "false"
  assert base_cfg["env_vars"]["ENABLE_AUTH_MANAGER"] == "true"
  assert base_cfg["env_vars"]["AGENT_REGISTRY_MCP_SERVERS"] == "crm"
  assert base_cfg["env_vars"]["GOOGLE_API_ENABLE_RUNTIME_BOUND_TOKEN"] == "false"

  gw_cfg, use_beta_gw = deploy_mod.build_deploy_config(
      {
          "AGENT_GATEWAY": "projects/p/locations/l/agentGateways/egress",
          "AGENT_INGRESS_GATEWAY": "projects/p/locations/l/agentGateways/ingress",
      },
      staging_bucket="gs://my-bucket",
      display_name="agent-carol",
      description="desc",
      model="gemini-3.8-flash",
  )
  assert use_beta_gw is True
  assert gw_cfg["identity_type"] == "AGENT_IDENTITY"
  assert gw_cfg["agent_gateway_config"] == {
      "agent_to_anywhere_config": {
          "agent_gateway": "projects/p/locations/l/agentGateways/egress"
      },
      "client_to_agent_config": {
          "agent_gateway": "projects/p/locations/l/agentGateways/ingress"
      },
  }
