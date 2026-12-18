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

"""Lazy Agent Registry helpers for MCP servers and remote A2A agents."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx

from .auth import ca_verify
from .auth import DynamicHeaderAuth
from .auth import get_auth_headers
from .auth import is_googleapis_url
from .config import AgentConfig

_REGISTRY_URI_PREFIX = "//agentregistry.googleapis.com/"


def parse_registry_resource(
    entry: str,
    *,
    default_project: str,
    default_location: str,
    collection: str,
) -> tuple[str, str, str]:
  """Parse a short ID or full resource name into (project, location, name)."""
  cleaned = entry.strip().removeprefix(_REGISTRY_URI_PREFIX)

  if cleaned.startswith("projects/"):
    parts = cleaned.split("/")
    if len(parts) < 6 or parts[2] != "locations" or parts[4] != collection:
      raise ValueError(
          f"Invalid Agent Registry {collection} resource name {entry!r}; "
          f"expected projects/<project>/locations/<location>/{collection}/<id>"
      )
    return parts[1], parts[3], cleaned

  if not default_project:
    raise ValueError(
        f"AGENT_REGISTRY_PROJECT (or GOOGLE_CLOUD_PROJECT) is required to "
        f"resolve short {collection} ID {entry!r}"
    )
  loc = default_location or "global"
  item_id = (
      cleaned[len(collection) + 1 :]
      if cleaned.startswith(f"{collection}/")
      else cleaned
  )
  return (
      default_project,
      loc,
      f"projects/{default_project}/locations/{loc}/{collection}/{item_id}",
  )


_is_googleapis_url = is_googleapis_url


def _extract_interface_url(details: Any) -> str:
  """Extract the first http(s) interface URL from a registry resource dict."""
  if not isinstance(details, dict):
    return ""
  for iface in details.get("interfaces") or ():
    if isinstance(iface, dict):
      url = iface.get("url")
      if isinstance(url, str) and url.startswith(("http://", "https://")):
        return url
  return ""


def _make_sync_mcp_header_provider(
    config: AgentConfig, target_url: str
) -> Callable[[Any], dict[str, str]] | None:
  """Build a synchronous header_provider for ADK's AgentRegistry client.

  ADK's AgentRegistry.get_mcp_toolset automatically sends ADC headers only for
  *.googleapis.com URLs, and uses GcpAuthProviderScheme when an Auth Manager
  binding exists. Attach explicit MCP auth headers here only for non-googleapis
  custom endpoints when Auth Manager is not enabled (so auth_provider_binding
  Authorization headers are never clobbered).
  """
  attach_auth = (
      not config.enable_auth_manager
      and config.mcp_auth_mode != "none"
      and bool(target_url)
      and not _is_googleapis_url(target_url)
  )
  if not attach_auth and not config.extra_headers:
    return None

  def _provider(_readonly_context: Any = None) -> dict[str, str]:
    headers = dict(config.extra_headers)
    if attach_auth:
      headers.update(
          get_auth_headers(
              config.mcp_auth_mode,
              target_url,
              audience=config.mcp_audience,
              invoker_sa=config.mcp_invoker_sa,
              bearer_token=config.mcp_bearer_token,
              bind_id_token=config.oidc_bind_id_token,
          )
      )
    return headers

  return _provider


def build_registry_resources(
    config: AgentConfig,
    *,
    registry_factory: Callable[..., Any] | None = None,
) -> tuple[list[Any], list[Any]]:
  """Resolve configured Agent Registry MCP servers and remote A2A agents.

  Returns:
    A tuple of (mcp_toolsets, remote_a2a_agents). Returns ([], []) without
    importing AgentRegistry when neither env var is configured.
  """
  if not config.agent_registry_mcp_servers and not config.agent_registry_agents:
    return [], []

  if registry_factory is None:
    from google.adk.integrations.agent_registry import AgentRegistry

    registry_factory = AgentRegistry

  continue_uri = config.agent_registry_continue_uri or None
  base_clients: dict[tuple[str, str], Any] = {}

  def _base_client(project: str, location: str) -> Any:
    key = (project, location)
    if key not in base_clients:
      header_provider = (
          (lambda _ctx: dict(config.extra_headers))
          if config.extra_headers
          else None
      )
      base_clients[key] = registry_factory(
          project_id=project,
          location=location,
          header_provider=header_provider,
      )
    return base_clients[key]

  toolsets: list[Any] = []
  for entry in config.agent_registry_mcp_servers:
    project, location, resource_name = parse_registry_resource(
        entry,
        default_project=config.agent_registry_project,
        default_location=config.agent_registry_location,
        collection="mcpServers",
    )
    client = _base_client(project, location)
    if not config.enable_auth_manager and config.mcp_auth_mode != "none":
      target_url = _extract_interface_url(client.get_mcp_server(resource_name))
      header_provider = _make_sync_mcp_header_provider(config, target_url)
      if header_provider is not None:
        client = registry_factory(
            project_id=project,
            location=location,
            header_provider=header_provider,
        )
    toolsets.append(
        client.get_mcp_toolset(resource_name, continue_uri=continue_uri)
    )

  agents: list[Any] = []
  if config.agent_registry_agents:
    peer_auth = (
        DynamicHeaderAuth(
            mode=config.peer_auth_mode,
            invoker_sa=config.mcp_invoker_sa,
            bearer_token=config.mcp_bearer_token,
            bind_id_token=config.oidc_bind_id_token,
            skip_googleapis=True,
        )
        if (not config.enable_auth_manager and config.peer_auth_mode != "none")
        else None
    )
    transport = httpx.AsyncHTTPTransport(
        verify=ca_verify(), retries=config.http_retries
    )
    http_client = httpx.AsyncClient(
        transport=transport,
        timeout=config.http_timeout,
        headers=dict(config.extra_headers) if config.extra_headers else None,
        auth=peer_auth,
    )
    for entry in config.agent_registry_agents:
      project, location, resource_name = parse_registry_resource(
          entry,
          default_project=config.agent_registry_project,
          default_location=config.agent_registry_location,
          collection="agents",
      )
      client = _base_client(project, location)
      agents.append(
          client.get_remote_a2a_agent(
              resource_name,
              httpx_client=http_client,
              continue_uri=continue_uri,
          )
      )

  return toolsets, agents
