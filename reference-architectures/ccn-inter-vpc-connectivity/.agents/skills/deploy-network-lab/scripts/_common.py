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

"""Shared helpers for deploy-network-lab helper scripts."""

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

sys.dont_write_bytecode = True

DEFAULT_COMMAND_TIMEOUT = 120
DEFAULT_HTTP_TIMEOUT = 15

_NOT_FOUND_MARKERS = (
    "not found",
    "not_found",
    "http 404",
    "code: 404",
    "project invalid",
    "delete_requested",
    "pending deletion",
    "does not exist",
    "requested entity was not found",
)

_DISABLED_MARKERS = (
    "service_disabled",
    "has not been used in project",
    "api has not been enabled",
    "is disabled",
)


def run_command(cmd, cwd=None, impersonate_sa=None, timeout=DEFAULT_COMMAND_TIMEOUT):
    """Execute a subprocess command with an enforced timeout."""
    env = os.environ.copy()
    if impersonate_sa:
        env["GOOGLE_IMPERSONATE_SERVICE_ACCOUNT"] = impersonate_sa
        env["CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT"] = impersonate_sa
    try:
        result = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=True,
            cwd=cwd,
            env=env,
            timeout=timeout,
        )
        return result.stdout.strip(), None
    except subprocess.TimeoutExpired:
        label = " ".join(str(part) for part in cmd[:4])
        return None, f"Command timed out after {timeout}s: {label}"
    except subprocess.CalledProcessError as e:
        return None, (e.stderr or "").strip()
    except FileNotFoundError:
        return None, f"Command not found: {cmd[0]}"


def rest_request(
    url,
    token=None,
    method="GET",
    body=None,
    headers=None,
    timeout=DEFAULT_HTTP_TIMEOUT,
):
    """Send a JSON HTTP request and return (parsed_body, error_string)."""
    req_headers = {"Content-Type": "application/json"}
    if token:
        req_headers["Authorization"] = f"Bearer {token}"
    if headers:
        req_headers.update(headers)

    data = None
    if body is not None:
        data = body if isinstance(body, (bytes, bytearray)) else json.dumps(body).encode("utf-8")

    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return (json.loads(raw) if raw else {}), None
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        return None, f"HTTP {e.code}: {err_body}"
    except Exception as e:
        return None, str(e)


def get_impersonate_sa_default():
    """Return the configured Service Account impersonation email from env, if any."""
    return (
        os.environ.get("GOOGLE_IMPERSONATE_SERVICE_ACCOUNT")
        or os.environ.get("CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT")
        or None
    )


def get_access_token(impersonate_sa=None, runner=None):
    """Obtain an OAuth2 access token via gcloud for the active or impersonated identity."""
    exec_fn = runner or run_command
    cmd = ["gcloud", "auth", "print-access-token"]
    if impersonate_sa:
        cmd.append(f"--impersonate-service-account={impersonate_sa}")
    return exec_fn(cmd)


def get_tf_outputs(dir_path, impersonate_sa=None, missing_ok=False, runner=None):
    """Read and unwrap `terraform -chdir=<dir> output -json` values."""
    if missing_ok and not os.path.exists(dir_path):
        return {}, None
    exec_fn = runner or run_command
    stdout, err = exec_fn(
        ["terraform", f"-chdir={dir_path}", "output", "-json"],
        impersonate_sa=impersonate_sa,
    )
    if err:
        return None, f"Failed to get TF outputs in {dir_path}: {err}"
    if not stdout:
        return {}, None
    try:
        outputs = json.loads(stdout)
        if not isinstance(outputs, dict):
            return None, f"Unexpected TF outputs payload in {dir_path}: expected JSON object"
        return {
            k: (v.get("value") if isinstance(v, dict) else None)
            for k, v in outputs.items()
        }, None
    except Exception as e:
        return None, f"Failed to parse TF outputs in {dir_path}: {e}"


def resolve_lab_stage_dirs(lab_dir):
    """Return (foundation_dir, networking_dir), supporting legacy stage directory names."""
    core_dir = os.path.join(lab_dir, "01-foundation")
    if not os.path.exists(core_dir):
        core_dir = os.path.join(lab_dir, "01-core")
    networking_dir = os.path.join(lab_dir, "02-networking")
    if not os.path.exists(networking_dir):
        networking_dir = os.path.join(lab_dir, "02-base-arch")
    return core_dir, networking_dir


def is_not_found_or_disabled(err_str, allow_service_disabled=False):
    """Return True only when an error clearly indicates a missing resource or disabled API."""
    if not err_str:
        return False
    lower = err_str.lower()
    if any(marker in lower for marker in _NOT_FOUND_MARKERS):
        return True
    if allow_service_disabled and any(marker in lower for marker in _DISABLED_MARKERS):
        return True
    return False


def is_unset_gcloud_value(value):
    """Return True if a gcloud config value is empty or '(unset)'."""
    return not value or str(value).strip() in ("(unset)", "None", "null")


def is_service_account_email(identity):
    """Return True if an identity email looks like a Google Cloud Service Account."""
    return bool(identity and str(identity).strip().endswith(".gserviceaccount.com"))


def member_prefix_for(identity):
    """Return 'serviceAccount' for SA emails, otherwise 'user'."""
    return "serviceAccount" if is_service_account_email(identity) else "user"
