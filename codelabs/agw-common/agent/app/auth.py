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

"""Outbound authentication, TLS CA-bundle, and trace-header helpers."""

from __future__ import annotations

import base64
from collections.abc import Mapping
import json
import os
from typing import Any
from urllib.parse import urlparse

import httpx

from .config import AuthMode

_CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
_TRACE_HEADER_NAMES = ("traceparent", "tracestate", "x-cloud-trace-context")
_SAFE_JWT_CLAIMS = ("iss", "sub", "aud", "azp", "email", "exp", "iat")


def ca_verify() -> str | bool:
  """Return the custom CA bundle path if configured, else True."""
  return os.environ.get("SSL_CERT_FILE") or True


def build_async_http_client(
    *, timeout: float, retries: int = 2
) -> httpx.AsyncClient:
  """Create an httpx.AsyncClient honoring SSL_CERT_FILE and transport retries.

  Retries default to 2 because the first TLS-inspected connection through
  Secure Web Proxy to a new host can fail while the synthetic leaf cert is
  minted and cached.
  """
  transport = httpx.AsyncHTTPTransport(verify=ca_verify(), retries=retries)
  return httpx.AsyncClient(transport=transport, timeout=timeout)


def default_audience(url: str) -> str:
  """Derive the OIDC audience (scheme://host[:port]) from a target URL."""
  parsed = urlparse(url)
  if not parsed.scheme or not parsed.netloc:
    raise ValueError(f"Cannot derive OIDC audience from URL: {url!r}")
  return f"{parsed.scheme}://{parsed.netloc}"


def get_auth_headers(
    mode: AuthMode,
    target_url: str,
    *,
    audience: str = "",
    invoker_sa: str = "",
    bearer_token: str = "",
) -> dict[str, str]:
  """Build an Authorization header dict for the requested auth mode."""
  if mode == "none":
    return {}

  if mode == "bearer":
    if not bearer_token:
      raise ValueError("bearer auth mode requires MCP_BEARER_TOKEN to be set")
    return {"Authorization": f"Bearer {bearer_token}"}

  if mode == "oidc":
    import google.auth.transport.requests
    import google.oauth2.id_token

    aud = audience or default_audience(target_url)
    req = google.auth.transport.requests.Request()
    token = google.oauth2.id_token.fetch_id_token(req, aud)
    return {"Authorization": f"Bearer {token}"}

  if mode == "impersonate":
    if not invoker_sa:
      raise ValueError(
          "impersonate auth mode requires MCP_INVOKER_SA to be set"
      )
    import google.auth
    import google.auth.impersonated_credentials
    import google.auth.transport.requests

    aud = audience or default_audience(target_url)
    req = google.auth.transport.requests.Request()
    source_creds, _ = google.auth.default(scopes=[_CLOUD_PLATFORM_SCOPE])
    target_creds = google.auth.impersonated_credentials.Credentials(
        source_credentials=source_creds,
        target_principal=invoker_sa,
        target_scopes=[_CLOUD_PLATFORM_SCOPE],
        lifetime=3600,
    )
    id_creds = google.auth.impersonated_credentials.IDTokenCredentials(
        target_credentials=target_creds,
        target_audience=aud,
        include_email=True,
    )
    id_creds.refresh(req)
    return {"Authorization": f"Bearer {id_creds.token}"}

  if mode == "adc":
    import google.auth
    import google.auth.transport.requests

    req = google.auth.transport.requests.Request()
    creds, _ = google.auth.default(scopes=[_CLOUD_PLATFORM_SCOPE])
    creds.refresh(req)
    if not creds.token:
      raise RuntimeError("ADC refresh returned an empty access token")
    return {"Authorization": f"Bearer {creds.token}"}

  raise ValueError(f"Unsupported auth mode: {mode!r}")


def extract_trace_headers(headers: Mapping[str, str]) -> dict[str, str]:
  """Extract standard distributed-tracing headers for outbound propagation."""
  lowered = {k.lower(): v for k, v in headers.items()}
  return {
      name: lowered[name] for name in _TRACE_HEADER_NAMES if name in lowered
  }


def summarize_auth_header(value: str | None) -> dict[str, Any]:
  """Summarize an Authorization header without exposing the raw credential.

  For JWT-shaped bearer tokens, decodes only standard non-secret metadata
  claims (without verifying the signature) to aid lab debugging.
  """
  if not value:
    return {"present": False}
  parts = value.strip().split(" ", 1)
  scheme = parts[0]
  if len(parts) < 2 or not parts[1]:
    return {"present": True, "scheme": scheme, "format": "empty"}

  token = parts[1].strip()
  segments = token.split(".")
  if len(segments) != 3:
    return {"present": True, "scheme": scheme, "format": "opaque"}

  try:
    payload_b64 = segments[1] + "=" * (-len(segments[1]) % 4)
    claims = json.loads(base64.urlsafe_b64decode(payload_b64).decode("utf-8"))
  except (ValueError, UnicodeDecodeError):
    return {"present": True, "scheme": scheme, "format": "opaque"}

  if not isinstance(claims, dict):
    return {"present": True, "scheme": scheme, "format": "opaque"}

  safe = {k: claims[k] for k in _SAFE_JWT_CLAIMS if k in claims}
  return {"present": True, "scheme": scheme, "format": "jwt", "claims": safe}
