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

# Stage 1: compile every packs/*/seed.sql into a SQLite data.db alongside
# its tools.yaml. The upstream mcp-toolbox runtime image is distroless
# (no shell or Python), so databases must be compiled at build time.
FROM python:3.12-slim AS builder

WORKDIR /build
COPY seed.py ./
COPY packs ./packs
RUN python3 /build/seed.py --packs-dir /build/packs --out-dir /out/packs

# Stage 2: official MCP Toolbox for Databases (pinned 1.x release).
# Select a different pack at deploy time by overriding --config, e.g.:
#   --config=/app/packs/finance/tools.yaml
FROM us-central1-docker.pkg.dev/database-toolbox/toolbox/toolbox:1.20.0

COPY --from=builder --chown=nonroot:nonroot /out/packs /app/packs

CMD ["--config=/app/packs/crm/tools.yaml", "--address=0.0.0.0", "--port=8080"]
