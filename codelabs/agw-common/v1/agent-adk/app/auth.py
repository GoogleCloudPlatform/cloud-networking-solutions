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

import asyncio
import base64
from collections.abc import AsyncGenerator
from collections.abc import Generator
from collections.abc import Mapping
import ipaddress
import json
import os
import ssl
import threading
from typing import Any
from urllib.parse import urlparse

import httpx

from .config import AuthMode

_CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
_TRACE_HEADER_NAMES = ("traceparent", "tracestate", "x-cloud-trace-context")
_SAFE_JWT_CLAIMS = ("iss", "sub", "aud", "azp", "email", "exp", "iat")
_KNOWN_AUTH_SCHEMES = frozenset({
    "basic",
    "bearer",
    "digest",
    "mtls",
    "negotiate",
    "oauth",
})
_METADATA_HOSTS = frozenset({
    "metadata",
    "metadata.goog",
    "metadata.google.internal",
})
_auth_manager_lock = threading.Lock()
_auth_manager_registered = False


def ensure_auth_manager_registered() -> bool:
  """Register ADK's GcpAuthProvider with CredentialManager once (thread-safe).

  Returns:
    True if this call performed the registration, False if already registered.
  """
  global _auth_manager_registered
  if _auth_manager_registered:
    return False
  with _auth_manager_lock:
    if _auth_manager_registered:
      return False
    from google.adk.auth.credential_manager import CredentialManager
    from google.adk.integrations.agent_identity import GcpAuthProvider

    CredentialManager.register_auth_provider(GcpAuthProvider())
    _auth_manager_registered = True
    return True


def is_googleapis_url(url: str) -> bool:
  """Return True if the URL host is googleapis.com or a subdomain."""
  host = (urlparse(url).hostname or "").lower()
  return host == "googleapis.com" or host.endswith(".googleapis.com")


def is_metadata_url(url: str) -> bool:
  """Return True if the URL targets a cloud metadata or link-local host."""
  host = (urlparse(url).hostname or "").rstrip(".").lower()
  if not host:
    return False
  if host in _METADATA_HOSTS:
    return True
  try:
    addr = ipaddress.ip_address(host.split("%", 1)[0])
  except ValueError:
    return False
  return addr.is_link_local or str(addr) == "fd00:ec2::254"


def ca_verify() -> ssl.SSLContext | bool:
  """Return an SSLContext for SSL_CERT_FILE if configured, else True."""
  ca_file = os.environ.get("SSL_CERT_FILE")
  if ca_file:
    return ssl.create_default_context(cafile=ca_file)
  return True


class DynamicHeaderAuth(httpx.Auth):
  """Attach fresh auth and extra headers to outbound HTTP requests."""

  def __init__(
      self,
      *,
      mode: AuthMode,
      target_url: str | None = None,
      extra_headers: Mapping[str, str] | None = None,
      invoker_sa: str = "",
      bearer_token: str = "",
      bind_id_token: bool | None = None,
      skip_googleapis: bool = False,
  ) -> None:
    self._mode = mode
    self._target_url = target_url
    self._extra_headers = dict(extra_headers) if extra_headers else {}
    self._invoker_sa = invoker_sa
    self._bearer_token = bearer_token
    self._bind_id_token = bind_id_token
    self._skip_googleapis = skip_googleapis

  def _resolve(self, request_url: str) -> dict[str, str]:
    headers = dict(self._extra_headers)
    url = self._target_url or request_url
    if self._skip_googleapis and is_googleapis_url(url):
      return headers
    headers.update(
        get_auth_headers(
            self._mode,
            url,
            invoker_sa=self._invoker_sa,
            bearer_token=self._bearer_token,
            bind_id_token=self._bind_id_token,
        )
    )
    return headers

  def sync_auth_flow(
      self, request: httpx.Request
  ) -> Generator[httpx.Request, httpx.Response, None]:
    for key, value in self._resolve(str(request.url)).items():
      request.headers[key] = value
    yield request

  async def async_auth_flow(
      self, request: httpx.Request
  ) -> AsyncGenerator[httpx.Request, httpx.Response]:
    headers = await asyncio.to_thread(self._resolve, str(request.url))
    for key, value in headers.items():
      request.headers[key] = value
    yield request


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
    bind_id_token: bool | None = None,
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
    if bind_id_token is None:
      token = google.oauth2.id_token.fetch_id_token(req, aud)
    else:
      token = google.oauth2.id_token.fetch_id_token(
          req, aud, bind_id_token=bind_id_token
      )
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
  parts = value.strip().split(None, 1)
  raw_scheme = parts[0] if parts else ""
  scheme = raw_scheme if raw_scheme.lower() in _KNOWN_AUTH_SCHEMES else "unknown"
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
