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

"""Deploy the shared AGW codelab agent to Agent Runtime."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from datetime import datetime
from datetime import UTC
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

import agentplatform
import google.auth
from google.oauth2.credentials import Credentials

from app.config import DEFAULT_GEMINI_MODEL
from app.runtime_app import AgwRuntimeApp

# Keep these aligned with requirements.txt and pyproject.toml.
RUNTIME_REQUIREMENTS = [
    "google-adk[mcp,a2a,agent-identity]==2.17.1",
    "google-cloud-agentplatform[agent_engines]==2.13.0",
    "cloudpickle>=3.0,<4.0",
    "google-auth>=2.62,<3",
    "google-genai>=2.34,<4",
    "httpx>=0.27,<1",
    "pydantic>=2.12,<3",
]

# Optional configuration env vars forwarded to the deployed Agent Runtime.
# MCP_BEARER_TOKEN is intentionally omitted; pass secrets via Secret Manager.
FORWARDED_ENV_VARS = (
    "AGENT_NAME",
    "AGENT_ROLE",
    "AGENT_DESCRIPTION",
    "AGENT_INSTRUCTION",
    "GEMINI_MODEL",
    "REGION",
    "MCP_URL",
    "MCP_AUTH_MODE",
    "MCP_AUDIENCE",
    "MCP_INVOKER_SA",
    "MCP_TIMEOUT",
    "PEER_AGENTS",
    "PEER_AUTH_MODE",
    "OIDC_BIND_ID_TOKEN",
    "ENABLE_AUTH_MANAGER",
    "AGENT_REGISTRY_PROJECT",
    "AGENT_REGISTRY_LOCATION",
    "AGENT_REGISTRY_MCP_SERVERS",
    "AGENT_REGISTRY_AGENTS",
    "AGENT_REGISTRY_CONTINUE_URI",
    "ENABLE_HTTP_TOOL",
    "EXTRA_HEADERS",
    "HTTP_RETRIES",
    "HTTP_TIMEOUT",
    "GOOGLE_API_ENABLE_RUNTIME_BOUND_TOKEN",
    "GOOGLE_API_PREVENT_AGENT_TOKEN_SHARING_FOR_GCP_SERVICES",
)


def _require_env(name: str) -> str:
  value = os.environ.get(name, "").strip()
  if not value:
    raise SystemExit(f"Missing required environment variable: {name}")
  return value


def build_deploy_config(
    env: Mapping[str, str],
    *,
    staging_bucket: str,
    display_name: str,
    description: str,
    model: str,
    identity_type_resolver: Any = None,
) -> tuple[dict[str, Any], bool]:
  """Build client.runtimes.create config dict and whether v1beta1 is needed."""
  genai_location = env.get("GOOGLE_CLOUD_LOCATION", "").strip() or "global"
  env_vars: dict[str, str] = {
      "GOOGLE_GENAI_USE_ENTERPRISE": "TRUE",
      "GOOGLE_CLOUD_LOCATION": genai_location,
      "GOOGLE_CLOUD_AGENT_ENGINE_ENABLE_TELEMETRY": "true",
      "AGW_RUNTIME": "agent-runtime",
      "AGENT_NAME": display_name,
      "GEMINI_MODEL": model,
  }
  for key in FORWARDED_ENV_VARS:
    val = env.get(key, "").strip()
    if val and key not in env_vars:
      env_vars[key] = val

  deploy_config: dict[str, Any] = {
      "staging_bucket": (
          staging_bucket
          if staging_bucket.startswith("gs://")
          else f"gs://{staging_bucket}"
      ),
      "display_name": display_name,
      "description": description,
      "requirements": list(RUNTIME_REQUIREMENTS),
      "extra_packages": ["./app"],
      "env_vars": env_vars,
  }
  service_account = env.get("AGENT_RUNTIME_SA", "").strip()
  if service_account:
    deploy_config["service_account"] = service_account

  egress_gateway = env.get("AGENT_GATEWAY", "").strip()
  ingress_gateway = env.get("AGENT_INGRESS_GATEWAY", "").strip()
  gw_config: dict[str, Any] = {}
  if egress_gateway:
    gw_config["agent_to_anywhere_config"] = {"agent_gateway": egress_gateway}
  if ingress_gateway:
    gw_config["client_to_agent_config"] = {"agent_gateway": ingress_gateway}
  if gw_config:
    deploy_config["agent_gateway_config"] = gw_config

  identity_type = env.get("AGENT_IDENTITY_TYPE", "").strip().upper()
  if gw_config and not identity_type:
    # Backend enforces AGENT_IDENTITY whenever agent_gateway_config is set.
    identity_type = "AGENT_IDENTITY"
  if identity_type:
    deploy_config["identity_type"] = (
        identity_type_resolver(identity_type)
        if identity_type_resolver is not None
        else identity_type
    )

  use_v1beta1 = bool(gw_config or identity_type)
  return deploy_config, use_v1beta1


def _load_credentials(project_id: str, *, use_gcloud_token: bool) -> Any:
  if use_gcloud_token:
    token = subprocess.check_output(
        ["gcloud", "auth", "print-access-token"], text=True
    ).strip()
    return Credentials(token=token, quota_project_id=project_id)
  creds, _ = google.auth.default(
      scopes=["https://www.googleapis.com/auth/cloud-platform"],
      quota_project_id=project_id,
  )
  return creds


def main(argv: list[str] | None = None) -> int:
  parser = argparse.ArgumentParser(
      description="Deploy agw-common agent to Agent Runtime."
  )
  parser.add_argument(
      "--use-gcloud-token",
      action="store_true",
      help="Authenticate via `gcloud auth print-access-token` instead of ADC.",
  )
  parser.add_argument(
      "--metadata-file",
      type=Path,
      default=None,
      help="Optional path to write deployment_metadata.json.",
  )
  args = parser.parse_args(argv)

  proj_id = (
      os.environ.get("PROJ_ID", "").strip()
      or os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip()
  )
  if not proj_id:
    raise SystemExit("Missing required env var: PROJ_ID or GOOGLE_CLOUD_PROJECT")

  region = _require_env("REGION")
  staging_bucket = _require_env("STAGING_BUCKET")
  display_name = (
      os.environ.get("ARUN_AGENT_NAME", "").strip()
      or os.environ.get("AGENT_NAME", "").strip()
      or "agent-carol"
  )
  agent_role = os.environ.get("AGENT_ROLE", "").strip() or None
  model = os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL
  description = (
      os.environ.get("AGENT_DESCRIPTION", "").strip()
      or f"Shared AGW codelab ADK agent ({display_name})"
  )

  def _resolve_identity_type(name: str) -> Any:
    id_enum = getattr(getattr(agentplatform, "types", None), "IdentityType", None)
    return getattr(id_enum, name, name) if id_enum is not None else name

  deploy_config, use_v1beta1 = build_deploy_config(
      os.environ,
      staging_bucket=staging_bucket,
      display_name=display_name,
      description=description,
      model=model,
      identity_type_resolver=_resolve_identity_type,
  )

  creds = _load_credentials(proj_id, use_gcloud_token=args.use_gcloud_token)
  client_kwargs: dict[str, Any] = {
      "project": proj_id,
      "location": region,
      "credentials": creds,
  }
  if use_v1beta1:
    client_kwargs["http_options"] = {"api_version": "v1beta1"}
  client = agentplatform.Client(**client_kwargs)

  remote = client.runtimes.create(
      agent=AgwRuntimeApp(
          agent_name=display_name, model=model, agent_role=agent_role
      ),
      config=deploy_config,
  )
  resource_name = remote.api_resource.name
  engine_id = resource_name.rsplit("/", 1)[-1]
  spec = getattr(remote.api_resource, "spec", None)
  effective_identity = getattr(spec, "effective_identity", None) or None
  print(f"RESOURCE_NAME={resource_name}")
  print(f"ENGINE_ID={engine_id}")
  if effective_identity:
    print(f"EFFECTIVE_IDENTITY={effective_identity}")

  if args.metadata_file is not None:
    metadata: dict[str, Any] = {
        "remote_agent_runtime_id": resource_name,
        "deployment_target": "agent_runtime",
        "display_name": display_name,
        "is_a2a": False,
        "deployment_timestamp": datetime.now(UTC).isoformat(),
    }
    if effective_identity:
      metadata["effective_identity"] = effective_identity
    args.metadata_file.write_text(
        json.dumps(metadata, indent=2) + "\n", encoding="utf-8"
    )
    print(f"METADATA_FILE={args.metadata_file}")

  return 0


if __name__ == "__main__":
  sys.exit(main())
