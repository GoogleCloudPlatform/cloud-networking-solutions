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

"""Factory for the shared, story-agnostic ADK 2.x agent."""

from __future__ import annotations

import asyncio
from typing import Any

from google.adk import Agent
from google.adk.models import Gemini
from google.adk.models.base_llm import BaseLlm
from google.genai import types
import httpx

from .auth import ca_verify
from .auth import DynamicHeaderAuth
from .auth import ensure_auth_manager_registered
from .auth import get_auth_headers
from .config import AgentConfig
from .config import McpEndpoint
from .registry import build_registry_resources
from .tools import build_local_tools

_cached_root_agent: Agent | None = None


def _build_model(config: AgentConfig) -> str | Gemini:
  """Return a model identifier or a Gemini wrapper carrying EXTRA_HEADERS."""
  if not config.extra_headers:
    return config.gemini_model
  # ADK merges client_kwargs['http_options'] with its own tracking headers,
  # api_version, base_url, and retry_options (caller fields win).
  return Gemini(
      model=config.gemini_model,
      client_kwargs={
          "http_options": types.HttpOptions(headers=dict(config.extra_headers))
      },
  )


def _make_mcp_header_provider(config: AgentConfig, endpoint: McpEndpoint):
  """Create an async McpToolset header_provider for one MCP endpoint."""
  if config.mcp_auth_mode == "none" and not config.extra_headers:
    return None

  async def _provider(_readonly_context: Any = None) -> dict[str, str]:
    headers = dict(config.extra_headers)
    auth_headers = await asyncio.to_thread(
        get_auth_headers,
        config.mcp_auth_mode,
        endpoint.url,
        audience=config.mcp_audience,
        invoker_sa=config.mcp_invoker_sa,
        bearer_token=config.mcp_bearer_token,
        bind_id_token=config.oidc_bind_id_token,
    )
    headers.update(auth_headers)
    return headers

  return _provider


def _build_mcp_toolsets(config: AgentConfig) -> list[Any]:
  """Lazily construct McpToolset instances when MCP_URL is configured."""
  if not config.mcp_endpoints:
    return []

  from google.adk.tools.mcp_tool import McpToolset
  from google.adk.tools.mcp_tool import StreamableHTTPConnectionParams

  toolsets: list[Any] = []
  for ep in config.mcp_endpoints:
    toolsets.append(
        McpToolset(
            connection_params=StreamableHTTPConnectionParams(
                url=ep.url,
                timeout=config.mcp_timeout,
            ),
            tool_name_prefix=ep.name,
            header_provider=_make_mcp_header_provider(config, ep),
        )
    )
  return toolsets


def _resolve_agent_card_url(url: str, well_known_path: str) -> str:
  """Append the A2A well-known card path unless already present."""
  if "/.well-known/" in url or url.endswith(".json"):
    return url
  return f"{url.rstrip('/')}{well_known_path}"


def _build_peer_agents(config: AgentConfig) -> list[Any]:
  """Lazily construct RemoteA2aAgent sub-agents when PEER_AGENTS is set."""
  if not config.peer_agents:
    return []

  from a2a.client.client import ClientConfig as A2AClientConfig
  from a2a.client.client_factory import ClientFactory as A2AClientFactory
  from google.adk.a2a.agent import RemoteA2aAgent

  try:
    from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH
  except ImportError:
    AGENT_CARD_WELL_KNOWN_PATH = "/.well-known/agent-card.json"

  peers: list[Any] = []
  for peer in config.peer_agents:
    card_url = _resolve_agent_card_url(peer.url, AGENT_CARD_WELL_KNOWN_PATH)
    auth = (
        DynamicHeaderAuth(
            mode=config.peer_auth_mode,
            target_url=peer.url,
            extra_headers=config.extra_headers,
            invoker_sa=config.mcp_invoker_sa,
            bearer_token=config.mcp_bearer_token,
            bind_id_token=config.oidc_bind_id_token,
        )
        if (config.peer_auth_mode != "none" or config.extra_headers)
        else None
    )
    transport = httpx.AsyncHTTPTransport(
        verify=ca_verify(), retries=config.http_retries
    )
    http_client = httpx.AsyncClient(
        transport=transport,
        timeout=config.http_timeout,
        auth=auth,
    )
    factory = A2AClientFactory(
        config=A2AClientConfig(httpx_client=http_client)
    )
    peers.append(
        RemoteA2aAgent(
            name=peer.name,
            agent_card=card_url,
            description=f"Remote A2A peer agent '{peer.label}'.",
            a2a_client_factory=factory,
            timeout=config.http_timeout,
        )
    )
  return peers


def build_agent(
    config: AgentConfig | None = None,
    *,
    model_override: str | BaseLlm | None = None,
) -> Agent:
  """Build an ADK Agent from AgentConfig (or current environment variables).

  Args:
    config: Optional pre-built AgentConfig; defaults to AgentConfig.from_env().
    model_override: Optional model name or BaseLlm instance (for example a
      FakeLlm in hermetic unit tests).

  Returns:
    A configured google.adk.Agent instance.
  """
  cfg = config if config is not None else AgentConfig.from_env()
  if cfg.enable_auth_manager:
    ensure_auth_manager_registered()
  model = model_override if model_override is not None else _build_model(cfg)
  registry_tools, registry_agents = build_registry_resources(cfg)
  tools: list[Any] = [
      *build_local_tools(cfg),
      *_build_mcp_toolsets(cfg),
      *registry_tools,
  ]
  sub_agents = [*_build_peer_agents(cfg), *registry_agents]

  return Agent(
      name=cfg.agent_id,
      model=model,
      description=cfg.agent_description,
      instruction=cfg.build_instruction(),
      tools=tools,
      sub_agents=sub_agents,
  )


def __getattr__(name: str) -> Any:
  """Lazily expose `root_agent` for `adk run app` / `adk web` compatibility."""
  global _cached_root_agent
  if name == "root_agent":
    if _cached_root_agent is None:
      _cached_root_agent = build_agent()
    return _cached_root_agent
  raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
  return sorted({*globals(), "root_agent"})
