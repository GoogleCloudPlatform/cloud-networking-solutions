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

"""Story-agnostic diagnostic tools for the shared AGW codelab agent."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from datetime import UTC
import os
import socket
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel

from .auth import build_async_http_client
from .auth import is_metadata_url
from .config import AgentConfig

_MAX_FETCH_SNIPPET = 1000


class WhoAmIResult(BaseModel):
  """Runtime identity and environment metadata returned by whoami."""

  agent: str
  agent_id: str
  role: str
  runtime: str
  project: str
  location: str
  hostname: str
  model: str
  ca_bundle: str


class EchoCheckResult(BaseModel):
  """Deterministic response returned by echo_check."""

  status: str
  echo: str
  tag: str
  agent: str
  runtime: str
  timestamp_utc: str


class FetchUrlResult(BaseModel):
  """Result of an outbound HTTP GET performed by fetch_url."""

  url: str
  status_code: int | None = None
  content_type: str | None = None
  body_snippet: str | None = None
  error: str | None = None
  details: str | None = None


def build_local_tools(config: AgentConfig) -> list[Callable[..., Any]]:
  """Build the local ADK function tools bound to the given AgentConfig."""

  def whoami() -> dict[str, Any]:
    """Return this agent's name, role, hosting runtime, region, host, and model.

    Use this tool when the user asks who you are, which agent or runtime
    handled the request, or what environment and model you are running with.

    Returns:
      A dictionary containing agent identity and runtime metadata.
    """
    return WhoAmIResult(
        agent=config.agent_name,
        agent_id=config.agent_id,
        role=config.agent_role,
        runtime=config.runtime,
        project=config.project,
        location=config.location,
        hostname=socket.gethostname(),
        model=config.gemini_model,
        ca_bundle=os.environ.get("SSL_CERT_FILE", "default"),
    ).model_dump()

  def echo_check(message: str, tag: str = "") -> dict[str, Any]:
    """Run a deterministic local diagnostic echo check.

    Use this tool when the user asks to run an echo check, ping, or verify
    tool execution and streaming without calling any external service.

    Args:
      message: The text payload to echo back.
      tag: Optional correlation label to include in the response.

    Returns:
      A dictionary echoing the message with agent, runtime, and UTC timestamp.
    """
    return EchoCheckResult(
        status="ok",
        echo=message,
        tag=tag,
        agent=config.agent_name,
        runtime=config.runtime,
        timestamp_utc=datetime.now(UTC).isoformat(),
    ).model_dump()

  tools: list[Callable[..., Any]] = [whoami, echo_check]

  if config.enable_http_tool:

    async def fetch_url(url: str) -> dict[str, Any]:
      """Perform an outbound HTTP GET request and return the status and snippet.

      Use this tool when the user asks you to fetch or check an external HTTP
      or HTTPS URL.

      Args:
        url: The http:// or https:// URL to fetch.

      Returns:
        A dictionary with the HTTP status code, content type, and body snippet,
        or error details if the request failed.
      """
      parsed = urlparse(url)
      if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return FetchUrlResult(
            url=url,
            error="ValueError",
            details="URL must start with http:// or https:// and include a host.",
        ).model_dump(exclude_none=True)
      if is_metadata_url(url):
        return FetchUrlResult(
            url=url,
            error="ValueError",
            details="Requests to metadata or link-local addresses are not allowed.",
        ).model_dump(exclude_none=True)

      async with build_async_http_client(
          timeout=config.http_timeout, retries=config.http_retries
      ) as client:
        try:
          resp = await client.get(url, headers=dict(config.extra_headers))
          return FetchUrlResult(
              url=url,
              status_code=resp.status_code,
              content_type=resp.headers.get("content-type", ""),
              body_snippet=resp.text[:_MAX_FETCH_SNIPPET],
          ).model_dump(exclude_none=True)
        except httpx.HTTPError as exc:
          return FetchUrlResult(
              url=url,
              error=type(exc).__name__,
              details=str(exc),
          ).model_dump(exclude_none=True)

    tools.append(fetch_url)

  return tools
