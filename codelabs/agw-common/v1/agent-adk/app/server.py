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

"""Starlette HTTP (and optional A2A) server for Cloud Run and GKE."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import ssl
import time
from typing import Any
from urllib.parse import urlparse
import uuid

from google.adk import Agent
from google.adk.runners import InMemoryRunner
from google.genai import types
from pydantic import BaseModel
from pydantic import Field
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .agent import build_agent
from .auth import build_async_http_client
from .auth import extract_trace_headers
from .auth import get_auth_headers
from .auth import is_metadata_url
from .auth import summarize_auth_header
from .config import AgentConfig
from .config import AuthMode

_MAX_MCP_BODY = 4000
_MAX_EGRESS_SNIPPET = 2000
_ALLOWED_HEADER_EXACT = {
    "accept",
    "content-type",
    "forwarded",
    "host",
    "traceparent",
    "tracestate",
    "user-agent",
    "via",
    "x-cloud-trace-context",
    "x-cost-center",
    "x-request-id",
    "x-team",
}
_ALLOWED_HEADER_PREFIXES = ("x-forwarded-", "x-goog-")
_REDACTED_HEADERS = {
    "authorization",
    "cookie",
    "proxy-authorization",
    "x-api-key",
    "x-goog-api-key",
    "x-goog-iap-jwt-assertion",
}
_SAFE_RESPONSE_HEADERS = (
    "content-type",
    "server",
    "via",
    "x-cloud-trace-context",
    "x-request-id",
)

_cached_app: Starlette | None = None


class UsageSummary(BaseModel):
  """Aggregated LLM token usage across all events in a single agent turn."""

  llm_calls: int = 0
  prompt_token_count: int = 0
  candidates_token_count: int = 0
  total_token_count: int = 0
  cached_content_token_count: int = 0
  thoughts_token_count: int = 0

  def add(self, usage: Any) -> None:
    if usage is None:
      return
    self.llm_calls += 1
    self.prompt_token_count += int(getattr(usage, "prompt_token_count", 0) or 0)
    self.candidates_token_count += int(
        getattr(usage, "candidates_token_count", 0) or 0
    )
    self.total_token_count += int(getattr(usage, "total_token_count", 0) or 0)
    self.cached_content_token_count += int(
        getattr(usage, "cached_content_token_count", 0) or 0
    )
    self.thoughts_token_count += int(
        getattr(usage, "thoughts_token_count", 0) or 0
    )


class EgressProbeRequest(BaseModel):
  """Request body for POST /diag/egress."""

  url: str = "https://example.com"
  method: str = "GET"
  headers: dict[str, str] = Field(default_factory=dict)
  body: Any = None
  auth: AuthMode = "none"
  audience: str = ""
  timeout: float | None = None


def extract_prompt(body: dict[str, Any]) -> str:
  """Extract the latest user prompt from simple, Gemini, or OpenAI payloads."""
  prompt = body.get("prompt")
  if isinstance(prompt, str) and prompt.strip():
    return prompt

  for content in reversed(body.get("contents") or []):
    if isinstance(content, dict) and content.get("role", "user") == "user":
      parts = [
          p["text"]
          for p in (content.get("parts") or [])
          if isinstance(p, dict) and isinstance(p.get("text"), str) and p["text"]
      ]
      if parts:
        return " ".join(parts)

  for msg in reversed(body.get("messages") or []):
    if isinstance(msg, dict) and msg.get("role") == "user":
      raw = msg.get("content")
      if isinstance(raw, str) and raw:
        return raw
      if isinstance(raw, list):
        texts = [
            item["text"]
            for item in raw
            if isinstance(item, dict)
            and item.get("type") == "text"
            and isinstance(item.get("text"), str)
        ]
        if texts:
          return " ".join(texts)

  return ""


async def _read_json_object(request: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
  raw = await request.body()
  if not raw:
    return {}, None
  try:
    parsed = json.loads(raw.decode("utf-8"))
  except (UnicodeDecodeError, json.JSONDecodeError) as exc:
    return None, JSONResponse(
        {"error": "invalid JSON body", "details": str(exc)}, status_code=400
    )
  if not isinstance(parsed, dict):
    return None, JSONResponse(
        {"error": "JSON body must be an object"}, status_code=400
    )
  return parsed, None


def _probe_tls_sync(host: str, port: int, cafile: str | None) -> dict[str, Any]:
  """Perform a TLS handshake with one retry for SWP first-hit cert minting."""
  ctx = ssl.create_default_context(cafile=cafile)
  last_exc: Exception | None = None
  for attempt in range(2):
    try:
      with (
          socket.create_connection((host, port), timeout=10.0) as sock,
          ctx.wrap_socket(sock, server_hostname=host) as ssock,
      ):
          cert = ssock.getpeercert() or {}
          return {
              "destination": f"{host}:{port}",
              "tls_version": ssock.version(),
              "issuer": dict(x[0] for x in cert.get("issuer", [])),
              "subject": dict(x[0] for x in cert.get("subject", [])),
          }
    except ssl.SSLError as exc:
      last_exc = exc
      if attempt == 0:
        time.sleep(1.0)
    except OSError as exc:
      last_exc = exc
      break
  assert last_exc is not None
  raise last_exc


def _filter_inbound_headers(request: Request) -> dict[str, str]:
  """Return only allowlisted, non-secret inbound headers."""
  visible: dict[str, str] = {}
  for key, value in request.headers.items():
    lk = key.lower()
    if lk in _REDACTED_HEADERS:
      continue
    if lk in _ALLOWED_HEADER_EXACT or lk.startswith(_ALLOWED_HEADER_PREFIXES):
      visible[lk] = value
  return visible


def create_app(
    config: AgentConfig | None = None,
    *,
    agent: Agent | None = None,
) -> Starlette:
  """Create the Starlette ASGI app (optionally composed with ADK A2A routes)."""
  cfg = config if config is not None else AgentConfig.from_env()
  adk_agent = agent if agent is not None else build_agent(cfg)
  runner = InMemoryRunner(agent=adk_agent, app_name=cfg.agent_id)

  async def health(_request: Request) -> JSONResponse:
    return JSONResponse({
        "status": "ok",
        "agent": cfg.agent_name,
        "agent_id": cfg.agent_id,
        "runtime": cfg.runtime,
        "model": cfg.gemini_model,
        "ca_bundle": os.environ.get("SSL_CERT_FILE", "default"),
        "features": {
            "diag": cfg.enable_diag,
            "a2a": cfg.enable_a2a,
            "http_tool": cfg.enable_http_tool,
            "auth_manager": cfg.enable_auth_manager,
            "mcp_endpoints": len(cfg.mcp_endpoints),
            "peer_agents": len(cfg.peer_agents),
            "registry_mcp_servers": len(cfg.agent_registry_mcp_servers),
            "registry_agents": len(cfg.agent_registry_agents),
        },
    })

  async def handle_query(request: Request) -> JSONResponse:
    body, err = await _read_json_object(request)
    if err is not None:
      return err
    assert body is not None

    prompt = extract_prompt(body)
    if not prompt:
      return JSONResponse(
          {"error": "missing user prompt in prompt, contents[], or messages[]"},
          status_code=400,
      )

    user_id = str(body.get("user_id") or "lab-user")
    requested_session_id = body.get("session_id")
    if requested_session_id:
      session_id = str(requested_session_id)
      existing = await runner.session_service.get_session(
          app_name=cfg.agent_id, user_id=user_id, session_id=session_id
      )
      if existing is None:
        await runner.session_service.create_session(
            app_name=cfg.agent_id, user_id=user_id, session_id=session_id
        )
    else:
      session_id = str(uuid.uuid4())
      await runner.session_service.create_session(
          app_name=cfg.agent_id, user_id=user_id, session_id=session_id
      )

    chunks: list[str] = []
    usage = UsageSummary()
    message = types.Content(role="user", parts=[types.Part(text=prompt)])

    try:
      async for event in runner.run_async(
          user_id=user_id, session_id=session_id, new_message=message
      ):
        usage.add(getattr(event, "usage_metadata", None))
        if event.content and event.content.parts:
          for part in event.content.parts:
            if part.text and not getattr(part, "thought", False):
              chunks.append(part.text)
    except Exception as exc:  # noqa: BLE001 - surface upstream gateway/LLM errors cleanly
      return JSONResponse(
          {
              "agent": cfg.agent_name,
              "runtime": cfg.runtime,
              "model": cfg.gemini_model,
              "error": type(exc).__name__,
              "details": str(exc),
              "usage_metadata": usage.model_dump(),
          },
          status_code=502,
      )

    reply = "".join(chunks)
    return JSONResponse({
        # Gemini-compatible envelope so Model Armor can inspect responses inline.
        "candidates": [
            {"content": {"role": "model", "parts": [{"text": reply}]}}
        ],
        "agent": cfg.agent_name,
        "runtime": cfg.runtime,
        "model": cfg.gemini_model,
        "response": reply,
        "output": {"response": reply, "agent": cfg.agent_name},
        "usage_metadata": usage.model_dump(),
    })

  routes: list[Route] = [
      Route("/health", health, methods=["GET"]),
      Route("/query", handle_query, methods=["POST"]),
      Route("/v1/agents/{agent_slug}:query", handle_query, methods=["POST"]),
  ]

  if cfg.enable_diag:

    async def diag_tls(request: Request) -> JSONResponse:
      host = request.query_params.get("host", "example.com").strip()
      if not host:
        return JSONResponse({"error": "host must not be empty"}, status_code=400)
      try:
        port = int(request.query_params.get("port", "443"))
      except ValueError:
        return JSONResponse({"error": "port must be an integer"}, status_code=400)
      if not 1 <= port <= 65535:
        return JSONResponse(
            {"error": "port must be between 1 and 65535"}, status_code=400
        )
      try:
        result = await asyncio.to_thread(
            _probe_tls_sync, host, port, os.environ.get("SSL_CERT_FILE")
        )
        return JSONResponse({"agent": cfg.agent_name, **result})
      except Exception as exc:  # noqa: BLE001 - return exact probe error
        return JSONResponse(
            {
                "agent": cfg.agent_name,
                "destination": f"{host}:{port}",
                "error": type(exc).__name__,
                "details": str(exc),
            },
            status_code=502,
        )

    async def diag_mcp(request: Request) -> JSONResponse:
      body, err = await _read_json_object(request)
      if err is not None:
        return err
      assert body is not None

      # Accept either a raw JSON-RPC body or {"target": "...", "payload": {...}}.
      if "payload" in body and "jsonrpc" not in body:
        target = body.get("target")
        payload = body["payload"]
      else:
        target = request.query_params.get("target")
        payload = body

      try:
        mcp_url = cfg.resolve_mcp_url(target)
      except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
      if mcp_url not in {ep.url for ep in cfg.mcp_endpoints}:
        return JSONResponse(
            {
                "error": (
                    "target must match a configured MCP_URL endpoint; "
                    "use /diag/egress for ad-hoc URLs"
                )
            },
            status_code=400,
        )

      try:
        auth_headers = await asyncio.to_thread(
            get_auth_headers,
            cfg.mcp_auth_mode,
            mcp_url,
            audience=cfg.mcp_audience,
            invoker_sa=cfg.mcp_invoker_sa,
            bearer_token=cfg.mcp_bearer_token,
            bind_id_token=cfg.oidc_bind_id_token,
        )
      except Exception as exc:  # noqa: BLE001 - return exact auth error
        return JSONResponse(
            {
                "agent": cfg.agent_name,
                "target": mcp_url,
                "error": type(exc).__name__,
                "details": str(exc),
            },
            status_code=502,
        )

      headers = {
          "Content-Type": "application/json",
          "Accept": "application/json, text/event-stream",
          **cfg.extra_headers,
          **extract_trace_headers(request.headers),
          **auth_headers,
      }
      async with build_async_http_client(
          timeout=cfg.mcp_timeout, retries=cfg.http_retries
      ) as client:
        try:
          resp = await client.post(mcp_url, headers=headers, json=payload)
          return JSONResponse({
              "agent": cfg.agent_name,
              "target": mcp_url,
              "status_code": resp.status_code,
              "body": resp.text[:_MAX_MCP_BODY],
          })
        except Exception as exc:  # noqa: BLE001 - return exact transport error
          return JSONResponse(
              {
                  "agent": cfg.agent_name,
                  "target": mcp_url,
                  "error": type(exc).__name__,
                  "details": str(exc),
              },
              status_code=502,
          )

    async def diag_egress(request: Request) -> JSONResponse:
      body, err = await _read_json_object(request)
      if err is not None:
        return err
      assert body is not None

      try:
        probe = EgressProbeRequest.model_validate(body)
      except ValidationError as exc:
        return JSONResponse(
            {"error": "invalid probe request", "details": json.loads(exc.json())},
            status_code=400,
        )

      parsed = urlparse(probe.url)
      if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return JSONResponse(
            {"error": "url must be http(s)://host/..."}, status_code=400
        )
      if is_metadata_url(probe.url):
        return JSONResponse(
            {"error": "requests to metadata or link-local addresses are not allowed"},
            status_code=400,
        )
      if any(k.lower() == "metadata-flavor" for k in probe.headers):
        return JSONResponse(
            {"error": "Metadata-Flavor header is not allowed"}, status_code=400
        )
      if probe.auth != "none" and parsed.scheme != "https":
        return JSONResponse(
            {"error": "authenticated egress probes require https://"},
            status_code=400,
        )

      try:
        auth_headers = await asyncio.to_thread(
            get_auth_headers,
            probe.auth,
            probe.url,
            audience=probe.audience,
            invoker_sa=cfg.mcp_invoker_sa,
            bearer_token=cfg.mcp_bearer_token,
            bind_id_token=cfg.oidc_bind_id_token,
        )
      except Exception as exc:  # noqa: BLE001 - return exact auth error
        return JSONResponse(
            {
                "agent": cfg.agent_name,
                "url": probe.url,
                "error": type(exc).__name__,
                "details": str(exc),
            },
            status_code=502,
        )

      headers = {
          **cfg.extra_headers,
          **extract_trace_headers(request.headers),
          **probe.headers,
          **auth_headers,
      }
      req_kwargs: dict[str, Any] = {"headers": headers}
      if isinstance(probe.body, (dict, list)):
        req_kwargs["json"] = probe.body
      elif isinstance(probe.body, str):
        req_kwargs["content"] = probe.body

      timeout = probe.timeout if probe.timeout is not None else cfg.http_timeout
      async with build_async_http_client(
          timeout=timeout, retries=cfg.http_retries
      ) as client:
        try:
          resp = await client.request(
              probe.method.upper(), probe.url, **req_kwargs
          )
          resp_headers = {
              k: resp.headers[k]
              for k in _SAFE_RESPONSE_HEADERS
              if k in resp.headers
          }
          return JSONResponse({
              "agent": cfg.agent_name,
              "url": probe.url,
              "method": probe.method.upper(),
              "status_code": resp.status_code,
              "headers": resp_headers,
              "snippet": resp.text[:_MAX_EGRESS_SNIPPET],
          })
        except Exception as exc:  # noqa: BLE001 - return exact transport error
          return JSONResponse(
              {
                  "agent": cfg.agent_name,
                  "url": probe.url,
                  "method": probe.method.upper(),
                  "error": type(exc).__name__,
                  "details": str(exc),
              },
              status_code=502,
          )

    async def diag_headers(request: Request) -> JSONResponse:
      return JSONResponse({
          "agent": cfg.agent_name,
          "runtime": cfg.runtime,
          "method": request.method,
          "path": request.url.path,
          "headers": _filter_inbound_headers(request),
          "authorization": summarize_auth_header(
              request.headers.get("authorization")
          ),
          "iap_jwt": summarize_auth_header(
              f"Bearer {request.headers['x-goog-iap-jwt-assertion']}"
              if "x-goog-iap-jwt-assertion" in request.headers
              else None
          ),
      })

    routes.extend([
        Route("/diag/tls", diag_tls, methods=["GET"]),
        Route("/diag/mcp", diag_mcp, methods=["POST"]),
        Route("/diag/egress", diag_egress, methods=["POST"]),
        Route("/diag/headers", diag_headers, methods=["GET", "POST"]),
    ])

  if cfg.enable_a2a:
    # to_a2a() registers its routes inside a Starlette lifespan hook, so build
    # the base app with to_a2a() and prepend our HTTP routes rather than
    # mounting it as a sub-app (whose lifespan Starlette would not invoke).
    from google.adk.a2a.utils.agent_to_a2a import to_a2a

    ep = cfg.a2a_endpoint()
    starlette_app = to_a2a(
        adk_agent,
        host=ep.host,
        port=ep.port,
        protocol=ep.protocol,
        rpc_path=ep.rpc_path,
        runner=runner,
    )
    starlette_app.router.routes[:0] = routes
    return starlette_app

  return Starlette(routes=routes)


def __getattr__(name: str) -> Any:
  """Lazily expose `app` so `uvicorn app.server:app` also works."""
  global _cached_app
  if name == "app":
    if _cached_app is None:
      _cached_app = create_app()
    return _cached_app
  raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
  return sorted({*globals(), "app"})
