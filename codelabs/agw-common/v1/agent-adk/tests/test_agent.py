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

"""Hermetic ADK 2.x unit tests for app.agent using InMemoryRunner + FakeLlm."""

from __future__ import annotations

from collections.abc import AsyncGenerator

from google.adk.models import Gemini
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import InMemoryRunner
from google.adk.tools.mcp_tool import McpToolset
from google.genai import types
from pydantic import PrivateAttr
import pytest

from app import agent as agent_mod
from app import auth as auth_mod
from app.agent import build_agent
from app.config import AgentConfig
from app.config import DEFAULT_GEMINI_MODEL


class FakeLlm(BaseLlm):
  """Deterministic BaseLlm test double for runner/tool-dispatch checks."""

  _responses: list[LlmResponse] = PrivateAttr(default_factory=list)

  def __init__(self, *, responses: list[LlmResponse]) -> None:
    super().__init__(model="fake-model")
    self._responses = list(responses)

  async def generate_content_async(
      self, llm_request, stream: bool = False
  ) -> AsyncGenerator[LlmResponse, None]:
    del llm_request, stream
    yield self._responses.pop(0)


def test_build_agent_defaults() -> None:
  cfg = AgentConfig.from_env({"AGENT_NAME": "agent-alice"})
  adk_agent = build_agent(cfg)
  assert adk_agent.name == "agent_alice"
  assert adk_agent.model == DEFAULT_GEMINI_MODEL
  assert [t.__name__ for t in adk_agent.tools] == ["whoami", "echo_check"]
  assert adk_agent.sub_agents == []


def test_build_agent_extra_headers_wraps_gemini() -> None:
  cfg = AgentConfig.from_env({"EXTRA_HEADERS": "X-Team=platform"})
  adk_agent = build_agent(cfg)
  assert isinstance(adk_agent.model, Gemini)
  assert adk_agent.model.model == DEFAULT_GEMINI_MODEL
  http_opts = adk_agent.model.client_kwargs["http_options"]
  assert http_opts.headers == {"X-Team": "platform"}


def test_build_agent_attaches_mcp_toolsets() -> None:
  cfg = AgentConfig.from_env({
      "MCP_URL": "crm=https://crm.example.com/mcp,https://plain.example.com/mcp",
      "MCP_AUTH_MODE": "none",
  })
  adk_agent = build_agent(cfg)
  mcp_tools = [t for t in adk_agent.tools if isinstance(t, McpToolset)]
  assert len(mcp_tools) == 2
  assert mcp_tools[0].tool_name_prefix == "crm"
  assert mcp_tools[1].tool_name_prefix is None


def test_lazy_root_agent_attribute() -> None:
  assert "root_agent" in dir(agent_mod)
  assert agent_mod.root_agent.name


async def test_runner_dispatches_echo_check(
    request: pytest.FixtureRequest,
) -> None:
  fake = FakeLlm(
      responses=[
          LlmResponse(
              content=types.Content(
                  role="model",
                  parts=[
                      types.Part(
                          function_call=types.FunctionCall(
                              id="call-1",
                              name="echo_check",
                              args={"message": "ping", "tag": "lab1"},
                          )
                      )
                  ],
              )
          ),
          LlmResponse(
              content=types.Content(
                  role="model",
                  parts=[types.Part(text="echoed ping")],
              )
          ),
      ]
  )
  cfg = AgentConfig.from_env({"AGENT_NAME": "agent-carol"})
  adk_agent = build_agent(cfg, model_override=fake)
  app_name = request.node.name
  runner = InMemoryRunner(agent=adk_agent, app_name=app_name)
  session = await runner.session_service.create_session(
      app_name=app_name, user_id="u1"
  )

  msg = types.Content(role="user", parts=[types.Part(text="run echo check")])
  events = [
      ev
      async for ev in runner.run_async(
          user_id="u1", session_id=session.id, new_message=msg
      )
  ]

  fn_responses = [
      fr for ev in events for fr in (ev.get_function_responses() or [])
  ]
  assert len(fn_responses) == 1
  assert fn_responses[0].name == "echo_check"
  assert fn_responses[0].response["echo"] == "ping"
  assert fn_responses[0].response["tag"] == "lab1"
  assert fn_responses[0].response["agent"] == "agent-carol"

  finals = [ev for ev in events if ev.is_final_response()]
  assert finals
  assert finals[-1].content.parts[0].text == "echoed ping"


def test_build_agent_auth_manager_and_registry_hooks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
  reg_calls: list[bool] = []
  monkeypatch.setattr(
      agent_mod, "ensure_auth_manager_registered", lambda: reg_calls.append(True)
  )

  def _stub_tool() -> str:
    return "ok"

  monkeypatch.setattr(
      agent_mod,
      "build_registry_resources",
      lambda cfg: (
          [_stub_tool] if cfg.agent_registry_mcp_servers else [],
          [],
      ),
  )

  cfg_off = AgentConfig.from_env({"AGENT_NAME": "agent-alice"})
  build_agent(cfg_off)
  assert reg_calls == []

  cfg_on = AgentConfig.from_env({
      "AGENT_NAME": "agent-alice",
      "GOOGLE_CLOUD_PROJECT": "proj-a",
      "ENABLE_AUTH_MANAGER": "true",
      "AGENT_REGISTRY_MCP_SERVERS": "crm-mcp",
  })
  adk_agent = build_agent(cfg_on)
  assert reg_calls == [True]
  assert _stub_tool in adk_agent.tools


def test_get_auth_headers_bind_id_token(monkeypatch: pytest.MonkeyPatch) -> None:
  import google.auth.transport.requests
  import google.oauth2.id_token

  calls: list[tuple[str, dict[str, object]]] = []

  def _fake_fetch(_req: object, aud: str, **kwargs: object) -> str:
    calls.append((aud, dict(kwargs)))
    return "tok-123"

  monkeypatch.setattr(google.oauth2.id_token, "fetch_id_token", _fake_fetch)
  monkeypatch.setattr(google.auth.transport.requests, "Request", object)

  auth_mod.get_auth_headers("oidc", "https://mcp.example.com/mcp")
  auth_mod.get_auth_headers(
      "oidc", "https://mcp.example.com/mcp", bind_id_token=False
  )
  auth_mod.get_auth_headers(
      "oidc", "https://mcp.example.com/mcp", bind_id_token=True
  )

  assert calls == [
      ("https://mcp.example.com", {}),
      ("https://mcp.example.com", {"bind_id_token": False}),
      ("https://mcp.example.com", {"bind_id_token": True}),
  ]
