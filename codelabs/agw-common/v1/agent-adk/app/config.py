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

"""Environment-driven configuration for the shared AGW codelab agent."""

from __future__ import annotations

from collections.abc import Mapping
import os
import re
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import field_validator

# Single default model constant for the entire agw-common package.
# Override at deploy time with the GEMINI_MODEL environment variable.
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"

AuthMode = Literal["none", "oidc", "impersonate", "bearer", "adc"]
_VALID_AUTH_MODES: set[str] = {"none", "oidc", "impersonate", "bearer", "adc"}
_LABEL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")
_NON_IDENT_RE = re.compile(r"[^A-Za-z0-9_]+")
_TRUTHY = {"1", "true", "yes", "on"}
_FALSY = {"0", "false", "no", "off", ""}


def parse_bool(raw: str | None, *, default: bool = False) -> bool:
  """Parse a boolean environment variable strictly."""
  if raw is None:
    return default
  normalized = raw.strip().lower()
  if normalized in _TRUTHY:
    return True
  if normalized in _FALSY:
    return False
  raise ValueError(f"Invalid boolean value: {raw!r} (expected true/false)")


def parse_optional_bool(raw: str | None) -> bool | None:
  """Parse an optional boolean env var, returning None when unset or blank."""
  if raw is None or not raw.strip():
    return None
  return parse_bool(raw)


def parse_csv(raw: str) -> tuple[str, ...]:
  """Parse a comma-separated list into trimmed, non-empty strings."""
  return tuple(item.strip() for item in raw.split(",") if item.strip())


def normalize_agent_id(raw: str) -> str:
  """Convert a display/service name (e.g. 'agent-alice') into a valid ADK ID."""
  cleaned = _NON_IDENT_RE.sub("_", raw.strip()).strip("_")
  if not cleaned:
    return "agent_adk"
  if cleaned[0].isdigit():
    cleaned = f"agent_{cleaned}"
  return cleaned


def detect_runtime(env: Mapping[str, str]) -> str:
  """Detect the hosting runtime from standard environment variables."""
  explicit = env.get("AGW_RUNTIME", "").strip()
  if explicit:
    return explicit
  if env.get("K_SERVICE"):
    return "cloud-run"
  if env.get("KUBERNETES_SERVICE_HOST"):
    return "gke"
  if env.get("GOOGLE_CLOUD_AGENT_ENGINE_ID") or env.get("REASONING_ENGINE_ID"):
    return "agent-runtime"
  return "local"


def parse_kv_headers(raw: str) -> dict[str, str]:
  """Parse comma-separated 'Key=Value' header pairs."""
  headers: dict[str, str] = {}
  for item in raw.split(","):
    entry = item.strip()
    if not entry:
      continue
    if "=" not in entry:
      raise ValueError(
          f"Invalid header entry {entry!r}; expected 'Name=Value' pairs"
      )
    key, value = entry.split("=", 1)
    key = key.strip()
    value = value.strip()
    if not key:
      raise ValueError(f"Empty header name in {entry!r}")
    headers[key] = value
  return headers


def _parse_auth_mode(raw: str | None, *, default: AuthMode, var_name: str) -> AuthMode:
  if raw is None or not raw.strip():
    return default
  value = raw.strip().lower()
  if value not in _VALID_AUTH_MODES:
    allowed = ", ".join(sorted(_VALID_AUTH_MODES))
    raise ValueError(f"Invalid {var_name}={raw!r}; expected one of: {allowed}")
  return value  # type: ignore[return-value]


def _split_named_url(entry: str) -> tuple[str | None, str]:
  """Split 'name=https://...' without breaking URLs that contain '=' in queries."""
  if "=" in entry:
    left, right = entry.split("=", 1)
    left = left.strip()
    right = right.strip()
    if "://" not in left and _LABEL_RE.match(left) and "://" in right:
      return left, right
  return None, entry


class McpEndpoint(BaseModel):
  """A configured remote MCP Streamable HTTP endpoint."""

  model_config = ConfigDict(frozen=True)

  url: str
  name: str | None = None

  @field_validator("url")
  @classmethod
  def _check_url(cls, value: str) -> str:
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
      raise ValueError(f"MCP URL must be http(s)://host/..., got {value!r}")
    return value


class PeerAgent(BaseModel):
  """A configured remote A2A peer agent."""

  model_config = ConfigDict(frozen=True)

  label: str
  name: str
  url: str

  @field_validator("url")
  @classmethod
  def _check_url(cls, value: str) -> str:
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
      raise ValueError(f"Peer URL must be http(s)://host/..., got {value!r}")
    return value


class A2aPublicEndpoint(BaseModel):
  """Parsed public URL advertised in the A2A Agent Card."""

  model_config = ConfigDict(frozen=True)

  protocol: str
  host: str
  port: int
  rpc_path: str = ""


def parse_mcp_endpoints(raw: str) -> tuple[McpEndpoint, ...]:
  """Parse MCP_URL (single URL, CSV of URLs, or CSV of 'name=url' pairs)."""
  endpoints: list[McpEndpoint] = []
  for item in raw.split(","):
    entry = item.strip()
    if not entry:
      continue
    name, url = _split_named_url(entry)
    endpoints.append(
        McpEndpoint(name=normalize_agent_id(name) if name else None, url=url)
    )
  return tuple(endpoints)


def parse_peer_agents(raw: str) -> tuple[PeerAgent, ...]:
  """Parse PEER_AGENTS as comma-separated 'name=url' pairs."""
  peers: list[PeerAgent] = []
  seen: set[str] = set()
  for item in raw.split(","):
    entry = item.strip()
    if not entry:
      continue
    label, url = _split_named_url(entry)
    if not label:
      raise ValueError(
          f"Invalid PEER_AGENTS entry {entry!r}; expected 'name=http(s)://...'"
      )
    ident = normalize_agent_id(label)
    if ident in seen:
      raise ValueError(f"Duplicate peer agent name {ident!r} in PEER_AGENTS")
    seen.add(ident)
    peers.append(PeerAgent(label=label, name=ident, url=url))
  return tuple(peers)


class AgentConfig(BaseModel):
  """Validated runtime configuration loaded from environment variables."""

  model_config = ConfigDict(frozen=True)

  agent_name: str = "agent-adk"
  agent_id: str = "agent_adk"
  agent_role: str = "general-purpose lab assistant"
  agent_description: str = "agent-adk: general-purpose lab assistant"
  agent_instruction: str = ""
  gemini_model: str = DEFAULT_GEMINI_MODEL
  project: str = ""
  location: str = "global"
  runtime: str = "local"
  port: int = 8080

  mcp_endpoints: tuple[McpEndpoint, ...] = ()
  mcp_auth_mode: AuthMode = "oidc"
  mcp_audience: str = ""
  mcp_invoker_sa: str = ""
  mcp_bearer_token: str = Field(default="", repr=False)
  mcp_timeout: float = 30.0

  peer_agents: tuple[PeerAgent, ...] = ()
  peer_auth_mode: AuthMode = "none"
  oidc_bind_id_token: bool | None = None
  enable_auth_manager: bool = False

  agent_registry_project: str = ""
  agent_registry_location: str = "global"
  agent_registry_mcp_servers: tuple[str, ...] = ()
  agent_registry_agents: tuple[str, ...] = ()
  agent_registry_continue_uri: str = ""

  enable_diag: bool = False
  enable_a2a: bool = False
  a2a_public_url: str = ""
  enable_http_tool: bool = False

  extra_headers: dict[str, str] = Field(default_factory=dict)
  http_retries: int = 2
  http_timeout: float = 15.0

  @field_validator("agent_name", "agent_role", "agent_instruction")
  @classmethod
  def _reject_braces(cls, value: str) -> str:
    # ADK resolves {var} inside instructions against session state and raises
    # KeyError when absent. Reject braces early so env-var typos fail loudly.
    if "{" in value or "}" in value:
      raise ValueError(
          "Value must not contain '{' or '}' because ADK treats them as "
          "session-state template placeholders."
      )
    return value

  @field_validator("port")
  @classmethod
  def _check_port(cls, value: int) -> int:
    if not 1 <= value <= 65535:
      raise ValueError(f"PORT must be between 1 and 65535, got {value}")
    return value

  @field_validator("http_retries")
  @classmethod
  def _check_retries(cls, value: int) -> int:
    if value < 0:
      raise ValueError(f"HTTP_RETRIES must be >= 0, got {value}")
    return value

  @field_validator("agent_registry_continue_uri")
  @classmethod
  def _check_continue_uri(cls, value: str) -> str:
    if not value:
      return value
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
      raise ValueError(
          f"AGENT_REGISTRY_CONTINUE_URI must be http(s)://host/..., got {value!r}"
      )
    return value

  def build_instruction(self) -> str:
    """Build a domain-neutral system instruction for the ADK agent."""
    lines = [
        f"You are {self.agent_name}, a {self.agent_role}.",
        "Answer concisely and accurately.",
        (
            "Use your available local tools, connected MCP tools, and peer "
            "agents whenever they are relevant to the user's request."
        ),
        (
            "When a tool returns an error or an upstream call is denied, "
            "report the exact status and error details without inventing data."
        ),
    ]
    if self.agent_instruction:
      lines.append(self.agent_instruction)
    return " ".join(lines)

  def a2a_endpoint(self) -> A2aPublicEndpoint:
    """Resolve the public endpoint advertised in the A2A Agent Card."""
    if not self.a2a_public_url:
      return A2aPublicEndpoint(
          protocol="http", host="localhost", port=self.port, rpc_path=""
      )
    parsed = urlparse(self.a2a_public_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
      raise ValueError(
          f"A2A_PUBLIC_URL must be http(s)://host[:port][/path], "
          f"got {self.a2a_public_url!r}"
      )
    default_port = 443 if parsed.scheme == "https" else 80
    return A2aPublicEndpoint(
        protocol=parsed.scheme,
        host=parsed.hostname,
        port=parsed.port or default_port,
        rpc_path=parsed.path.strip("/"),
    )

  def resolve_mcp_url(self, target: str | None = None) -> str:
    """Resolve an MCP endpoint URL by name, explicit URL, or default (first)."""
    if target:
      if target.startswith(("http://", "https://")):
        return target
      for ep in self.mcp_endpoints:
        if ep.name == target or ep.name == normalize_agent_id(target):
          return ep.url
      raise ValueError(f"Unknown MCP target {target!r}")
    if not self.mcp_endpoints:
      raise ValueError("No MCP_URL configured")
    return self.mcp_endpoints[0].url

  @classmethod
  def from_env(cls, env: Mapping[str, str] | None = None) -> AgentConfig:
    """Construct an AgentConfig from environment variables."""
    src = os.environ if env is None else env
    agent_name = (
        src.get("AGENT_NAME", "").strip()
        or src.get("K_SERVICE", "").strip()
        or "agent-adk"
    )
    agent_role = (
        src.get("AGENT_ROLE", "").strip() or "general-purpose lab assistant"
    )
    agent_description = (
        src.get("AGENT_DESCRIPTION", "").strip()
        or f"{agent_name}: {agent_role}"
    )
    return cls(
        agent_name=agent_name,
        agent_id=normalize_agent_id(agent_name),
        agent_role=agent_role,
        agent_description=agent_description,
        agent_instruction=src.get("AGENT_INSTRUCTION", "").strip(),
        gemini_model=(
            src.get("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL
        ),
        project=src.get("GOOGLE_CLOUD_PROJECT", "").strip(),
        location=src.get("GOOGLE_CLOUD_LOCATION", "").strip() or "global",
        runtime=detect_runtime(src),
        port=int(src.get("PORT", "8080")),
        mcp_endpoints=parse_mcp_endpoints(src.get("MCP_URL", "")),
        mcp_auth_mode=_parse_auth_mode(
            src.get("MCP_AUTH_MODE"), default="oidc", var_name="MCP_AUTH_MODE"
        ),
        mcp_audience=src.get("MCP_AUDIENCE", "").strip(),
        mcp_invoker_sa=src.get("MCP_INVOKER_SA", "").strip(),
        mcp_bearer_token=src.get("MCP_BEARER_TOKEN", "").strip(),
        mcp_timeout=float(src.get("MCP_TIMEOUT", "30.0")),
        peer_agents=parse_peer_agents(src.get("PEER_AGENTS", "")),
        peer_auth_mode=_parse_auth_mode(
            src.get("PEER_AUTH_MODE"),
            default="none",
            var_name="PEER_AUTH_MODE",
        ),
        oidc_bind_id_token=parse_optional_bool(src.get("OIDC_BIND_ID_TOKEN")),
        enable_auth_manager=parse_bool(
            src.get("ENABLE_AUTH_MANAGER"), default=False
        ),
        agent_registry_project=(
            src.get("AGENT_REGISTRY_PROJECT", "").strip()
            or src.get("GOOGLE_CLOUD_PROJECT", "").strip()
        ),
        agent_registry_location=(
            src.get("AGENT_REGISTRY_LOCATION", "").strip()
            or src.get("REGION", "").strip()
            or src.get("GOOGLE_CLOUD_LOCATION", "").strip()
            or "global"
        ),
        agent_registry_mcp_servers=parse_csv(
            src.get("AGENT_REGISTRY_MCP_SERVERS", "")
        ),
        agent_registry_agents=parse_csv(src.get("AGENT_REGISTRY_AGENTS", "")),
        agent_registry_continue_uri=src.get(
            "AGENT_REGISTRY_CONTINUE_URI", ""
        ).strip(),
        enable_diag=parse_bool(src.get("ENABLE_DIAG"), default=False),
        enable_a2a=parse_bool(src.get("ENABLE_A2A"), default=False),
        a2a_public_url=src.get("A2A_PUBLIC_URL", "").strip(),
        enable_http_tool=parse_bool(src.get("ENABLE_HTTP_TOOL"), default=False),
        extra_headers=parse_kv_headers(src.get("EXTRA_HEADERS", "")),
        http_retries=int(src.get("HTTP_RETRIES", "2")),
        http_timeout=float(src.get("HTTP_TIMEOUT", "15.0")),
    )
