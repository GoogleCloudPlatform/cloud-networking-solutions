#!/usr/bin/env bash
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

set -euo pipefail

CA_FILE="${AGENT_GATEWAY_CA_FILE:-/etc/swp-ca/ca.pem}"
CA_SRC=""
TMP_CA=""
CLEANUP_TMP=0

if [ -n "${AGENT_GATEWAY_ROOT_CERT:-}" ]; then
	TMP_CA="$(mktemp /tmp/agent-gateway-ca.XXXXXX.crt)"
	printf '%s\n' "${AGENT_GATEWAY_ROOT_CERT}" >"${TMP_CA}"
	CA_SRC="env:AGENT_GATEWAY_ROOT_CERT"
	CLEANUP_TMP=1
elif [ -s "${CA_FILE}" ]; then
	TMP_CA="${CA_FILE}"
	CA_SRC="file:${CA_FILE}"
fi

if [ -n "${CA_SRC}" ]; then
	if [ "$(id -u)" -eq 0 ] && command -v update-ca-certificates >/dev/null 2>&1; then
		cp "${TMP_CA}" /usr/local/share/ca-certificates/agent-gateway.crt
		update-ca-certificates >/dev/null
		BUNDLE="/etc/ssl/certs/ca-certificates.crt"
	else
		# Non-root fallback (e.g. GKE restricted Pod Security Standards).
		BUNDLE="/tmp/agw-ca-bundle.crt"
		{
			cat /etc/ssl/certs/ca-certificates.crt
			printf '\n'
			cat "${TMP_CA}"
		} >"${BUNDLE}"
	fi
	if [ "${CLEANUP_TMP}" -eq 1 ]; then
		rm -f "${TMP_CA}"
	fi
	export SSL_CERT_FILE="${BUNDLE}"
	export REQUESTS_CA_BUNDLE="${BUNDLE}"
	export CURL_CA_BUNDLE="${BUNDLE}"
	export GRPC_DEFAULT_SSL_ROOTS_FILE_PATH="${BUNDLE}"
	echo "[entrypoint] installed custom root CA from ${CA_SRC} -> ${BUNDLE}"
fi

if [ "$#" -gt 0 ]; then
	exec "$@"
fi

exec uvicorn app.server:create_app --factory --host 0.0.0.0 --port "${PORT:-8080}"
