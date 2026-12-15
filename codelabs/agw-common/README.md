# Shared Agent Gateway Codelab Assets (`agw-common`)

Reusable, story-agnostic workloads for the Google Cloud Agent Gateway (`agw-*`)
codelab series. Both components are built once per project into Artifact
Registry and configured purely through environment variables and container
arguments—no per-lab code edits required.

> **Note:** This code is intended for codelabs and demonstrations, not
> production use.

## Contents

```text
agw-common/
├── agent/                  # Shared ADK 2.x agent (Cloud Run, GKE, Agent Runtime)
│   ├── app/
│   │   ├── config.py       # Pydantic v2 env-driven configuration
│   │   ├── auth.py         # Outbound auth, CA bundle, and trace-header helpers
│   │   ├── tools.py        # whoami, echo_check, and opt-in fetch_url
│   │   ├── agent.py        # build_agent() + lazy root_agent (MCP & A2A optional)
│   │   ├── server.py       # Starlette HTTP + opt-in /diag/* + opt-in A2A
│   │   └── runtime_app.py  # Agent Runtime AdkApp wrapper (query & stream_query)
│   ├── deploy_runtime.py   # Env-driven Agent Runtime deployer
│   ├── entrypoint.sh       # Optional custom root CA setup (root or non-root)
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── pyproject.toml
│   └── tests/
└── mcp-toolbox/            # Multi-pack MCP Toolbox for Databases (SQLite)
    ├── Dockerfile          # Multi-stage build into pinned toolbox:1.20.0
    ├── seed.py             # Compiles packs/*/seed.sql -> data.db
    ├── validate_packs.py   # Validates SQL execution and toolspec.json parity
    └── packs/
        ├── crm/            # accounts (no PII) + contacts (synthetic PII)
        └── finance/        # reports (no PII) + audit_notes (synthetic PII)
```

## Series Foundation Contract

Labs in the `agw-*` series share a single `SLUG` (default `foo`), `REGION`
(default `us-central1`), role-based project variables, and one Artifact Registry
repository (`repo-${APP_PROJ_NO}`) so labs can coexist in a single project and
scale cleanly into multi-project landing zones.

### Project Roles & Progressive Collapse

Single-project codelabs (`agw-alb-ingress`, `agw-swp-egress`) use `${PROJ_ID}`
and `${PROJ_NO}` directly for readability; multi-project landing-zone labs
(Shared VPC Host Project Governance and Dedicated Governance Project) distribute
the same resources across the role-based project variables below:

| Role variable | Logical project | Owns in this series | 1-project lab | Shared VPC Host Gov | Dedicated Gov |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `MGMT_FOLD_ID` | `folder-boundary` | Cloud Resource Manager `BoundaryConfig`, `Boundary`, `CapabilityConfig` (`AGENT_MANAGEMENT`, `--management-project`) | *(omitted)* | Parent folder (`NET`) | Parent folder (`GOV`) |
| `NET_PROJ_ID` | `project-network` | `vnet-${SLUG}-hub`, `vnet-${SLUG}-spoke`, subnets, Cloud DNS, ALB, SWP, PSC, REPs | `= ${PROJ_ID}` | Shared VPC host | Shared VPC host |
| `GOV_PROJ_ID` | `project-governance` | Agent Registry, Agent Gateway + Connectivity Template, TrustConfig, IAM UAP, Model Armor, lazy `vnet-${SLUG}-gov` | `= ${PROJ_ID}` | `= ${NET_PROJ_ID}` | Standalone non-service |
| `APP_PROJ_ID` | `project-apps` | Cloud Run, GKE, Agent Runtime, MCP servers, `repo-${APP_PROJ_NO}`, `sa-workload-${SLUG}` | `= ${PROJ_ID}` | Shared VPC service | Service / consumer |
| `GE_PROJ_ID` | `project-gemini` | Gemini Enterprise app binding cross-project to `GOV_PROJ_ID`'s single regional Agent Gateway | *(future lab)* | Separate GE project | Separate GE project |

### Addressing Scheme (`10.[m][n].0.0/16`)

Each VPC and region gets a deterministic `[m][n]` octet pair echoed across all
four address blocks (`10.[m][n].0.0/16`, `240.[m][n].0.0/16`,
`172.16.[m][n].0/24`, and `192.168.[m][n].0/24`):

- **VPC index `m`:** `1` = `vnet-${SLUG}-hub` (core / Shared Application VPC in
  `NET_PROJ_ID`), `2` = `vnet-${SLUG}-spoke` (isolated consumer / spoke VPC in
  `NET_PROJ_ID`), `3` = `vnet-${SLUG}-gov` (lazy NCC-mode governance VPC in
  `GOV_PROJ_ID`).
- **Region index `n`:** `0` = `us-central1` (`10.10` / `10.20` / `10.30`), `1` =
  `us-east1` (`10.11` / `10.21` / `10.31`), `2` = `us-west1` (`10.12` / `10.22`
  / `10.32`).

### IP Plan (`us-central1`, `n=0`)

| Project | VPC | Subnet / Range | CIDR | Purpose | Created |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `NET_PROJ_ID` | `vnet-${SLUG}-hub` | `subnet-${SLUG}-${REGION}-gen` | `10.10.0.0/24` | General / test VMs (for example `.88`) | Lazily |
| `NET_PROJ_ID` | `vnet-${SLUG}-hub` | `subnet-${SLUG}-${REGION}-fe` | `10.10.10.0/24` | Frontend VIPs: SWP `.99`, `.98`… (down); ALB/GKE GW `.101`, `.102`… (up) | Shared base |
| `NET_PROJ_ID` | `vnet-${SLUG}-hub` | `subnet-${SLUG}-${REGION}-be` | `10.10.20.0/24` | VM backends | Lazily |
| `NET_PROJ_ID` | `vnet-${SLUG}-hub` | `subnet-${SLUG}-${REGION}-crun` | `10.10.30.0/24` | Cloud Run Direct VPC egress | `agw-swp-egress` |
| `NET_PROJ_ID` | `vnet-${SLUG}-hub` | `subnet-${SLUG}-${REGION}-gke` (primary) | `10.10.40.0/24` | GKE nodes | `agw-swp-egress` |
| `NET_PROJ_ID` | `vnet-${SLUG}-hub` | `gke-pods` (secondary on `gke`) | `240.10.0.0/16` | GKE Pods (Class E; `240.[m][n].0.0/16`) | `agw-swp-egress` |
| `NET_PROJ_ID` | `vnet-${SLUG}-hub` | *(GKE-managed, not a subnet range)* | `34.118.224.0/20` | GKE `ClusterIP` Services (omit `--services-*` flags) | `agw-swp-egress` |
| `NET_PROJ_ID` | `vnet-${SLUG}-hub` | `subnet-${SLUG}-${REGION}-pnat-X` | `10.10.X.0/24` | `PRIVATE_SERVICE_CONNECT` NAT (1 per service attachment, e.g. `101`, `102`, `99`) | Per published LB/SWP |
| `NET_PROJ_ID` | `vnet-${SLUG}-hub` | `subnet-${SLUG}-${REGION}-proxy` | `10.10.254.0/23` | Shared `REGIONAL_MANAGED_PROXY` (ALB, SWP, GKE Gateway) | Shared base |
| `NET_PROJ_ID` | `vnet-${SLUG}-hub` | `subnet-${SLUG}-${REGION}-agw` | `172.16.10.0/24` | PSC network attachment (managed AGW / PSC-I) | Lazily |
| `NET_PROJ_ID` | `vnet-${SLUG}-hub` | `subnet-${SLUG}-${REGION}-rep` | `192.168.10.0/24` | PSC regional endpoints (`.99`, `.98`, `.97`… decrementing) | `agw-swp-egress` |
| `NET_PROJ_ID` | `vnet-${SLUG}-spoke` | `subnet-${SLUG}-${REGION}-client` | `10.20.50.0/24` | Consumer client VMs (`vm-client-${SLUG}-${REGION}`) | `agw-alb-ingress` |
| `NET_PROJ_ID` | `vnet-${SLUG}-spoke` | `subnet-${SLUG}-${REGION}-eps` | `10.20.60.0/24` | Consumer PSC endpoints (`alb` = `10.20.60.101`) | `agw-alb-ingress` |
| `NET_PROJ_ID` | `vnet-${SLUG}-spoke` | `subnet-${SLUG}-${REGION}-spoke-rep` | `192.168.20.0/24` | Consumer PSC regional endpoints (`.99`, `.98`…) | Lazily |
| `GOV_PROJ_ID` | `vnet-${SLUG}-gov` | `subnet-${SLUG}-${REGION}-agw` | `172.16.30.0/24` | NCC-mode PSC network attachment (`m=3`, separate `GOV_PROJ_ID`) | Lazily (NCC mode) |

Notes:

- **Subnet naming:** Google Cloud subnet names are unique per `(project, region)`,
  not per VPC. Every subnet includes `${SLUG}` (`subnet-${SLUG}-${REGION}-*`) so
  deployments using different slugs never collide in the same project and region.
  Within a slug, `vnet-${SLUG}-spoke` uses distinct purpose suffixes
  (`client`, `eps`, `spoke-rep`) to avoid colliding with `vnet-${SLUG}-hub` in
  `NET_PROJ_ID`, while `vnet-${SLUG}-gov` only exists in a separate `GOV_PROJ_ID`
  so `subnet-${SLUG}-${REGION}-agw` does not collide with the hub.
- **VIP-to-PSC-NAT pairing:** Ingress load balancers start at `.101` and
  increment; egress SWPs start at `.99` and decrement. Match each service
  attachment's `pnat-X` third octet to its VIP's fourth octet (for example
  `10.10.10.101` <-> `10.10.101.0/24`, `10.10.10.102` <-> `10.10.102.0/24`,
  `10.10.10.99` <-> `10.10.99.0/24`). Consumer PSC endpoints echo the VIP's
  fourth octet inside `subnet-${SLUG}-${REGION}-eps` (`10.20.60.101`).
- **GKE Gateway API VIPs:** Internal `gke-l7-rilb` VIPs do not come from
  `34.118.224.0/20`. Reserve a static IPv4 in `subnet-${SLUG}-${REGION}-fe` with
  `--purpose=SHARED_LOADBALANCER_VIP` and reference it via `type: NamedAddress`.
- **Class E & firewall/egress rules:** Include `240.10.0.0/16` (not only
  RFC 1918) in firewall rules allowing Pod-originated traffic, and keep both
  `240.10.0.0/16` and `34.118.224.0/20` in `GCPEgressPolicy.excludeCIDRRanges`.

### Cloud DNS Private & Peering Zones

Use distinct managed-zone resource names per VPC (unique per project) while
sharing `dns_name: agw.${SLUG}.test.` for split-horizon resolution:

| Attached VPC | Zone type | `dns_name` | Example records (`us-central1`) | Created |
| :--- | :--- | :--- | :--- | :--- |
| `vnet-${SLUG}-hub` | Private | `${SLUG}.test.` | `whatever.${SLUG}.test.` -> `10.10.0.88` | Lazily |
| `vnet-${SLUG}-hub` | Private (`agw-${SLUG}-test`) | `agw.${SLUG}.test.` | `swp-${REGION}` -> `10.10.10.99`, `alb-${REGION}` -> `10.10.10.101`, `lb2-${REGION}` -> `10.10.10.102` | Shared base |
| `vnet-${SLUG}-hub` | Private (1 per REP) | `SERVICE.${REGION}.rep.googleapis.com.` | `192.168.10.99`, `.98`, `.97`… | `agw-swp-egress` |
| `vnet-${SLUG}-spoke` | Private (`agw-${SLUG}-spoke-test`) | `agw.${SLUG}.test.` | `alb-${REGION}` -> `10.20.60.101` (PSC endpoint) | `agw-alb-ingress` |
| `vnet-${SLUG}-spoke` | Peering -> `vnet-${SLUG}-hub` | `${SLUG}.test.` | Forwards non-`agw` names (requires L3 reachability) | Lazily |
| `vnet-${SLUG}-spoke` | Private (1 per REP) | `SERVICE.${REGION}.rep.googleapis.com.` | `192.168.20.99` (consumer's own REP, never `192.168.10.99`) | Lazily |

### Shared Persona Cast

All agents come from the standard Alice and Bob cast and run the same
`agent-adk` image (with distinct live Cloud Run service names between inbound
and outbound labs because Cloud Run `--identity-type` is immutable):

| Agent | Runtime | Default role | First lab |
| :--- | :--- | :--- | :--- |
| `agent-dave` | Cloud Run (private ingress) | Authorized | `agw-alb-ingress` |
| `agent-carol` | Agent Runtime | Authorized | `agw-alb-ingress` |
| `agent-alice` | Cloud Run (ambient egress) | Authorized | `agw-swp-egress` |
| `agent-bob` | GKE (ambient egress) | Authorized | `agw-swp-egress` |
| `agent-eve` | Cloud Run (ambient egress) | Denied | `agw-swp-egress` |
| `agent-sybil` | GKE (ambient egress) | Denied | `agw-swp-egress` |

## Agent Environment Variables

All optional capabilities default to **off**.

| Variable | Default | Description |
| :--- | :--- | :--- |
| `AGENT_NAME` | `K_SERVICE` or `agent-adk` | Display/label name; normalized to underscores for ADK's identifier. |
| `AGENT_ROLE` | `general-purpose lab assistant` | Short persona role (must not contain `{` or `}`). |
| `AGENT_DESCRIPTION` | `<name>: <role>` | Agent description (also used in the A2A Agent Card). |
| `AGENT_INSTRUCTION` | *(empty)* | Optional instruction suffix (must not contain `{` or `}`). |
| `GEMINI_MODEL` | `gemini-3.8-flash` | Gemini model ID passed to ADK. |
| `GOOGLE_GENAI_USE_ENTERPRISE` | *(set to `TRUE`)* | Enables Vertex AI / Agent Platform backend (replaces deprecated `GOOGLE_GENAI_USE_VERTEXAI`). |
| `GOOGLE_CLOUD_PROJECT` | *(empty)* | Google Cloud project ID. |
| `GOOGLE_CLOUD_LOCATION` | `global` | Gemini endpoint location. |
| `PORT` | `8080` | HTTP listen port. |
| `MCP_URL` | *(empty)* | Single URL, CSV of URLs, or CSV of `name=url` pairs (named entries set `tool_name_prefix`). |
| `MCP_AUTH_MODE` | `oidc` | `none`, `oidc`, `impersonate`, `bearer`, or `adc`. |
| `MCP_AUDIENCE` | *(derived)* | Optional OIDC audience override (defaults to `scheme://host[:port]`). |
| `MCP_INVOKER_SA` | *(empty)* | Target service account when `MCP_AUTH_MODE=impersonate`. |
| `MCP_BEARER_TOKEN` | *(empty)* | Token when `MCP_AUTH_MODE=bearer` (prefer Secret Manager in deployed environments). |
| `MCP_TIMEOUT` | `30.0` | MCP connection timeout in seconds. |
| `PEER_AGENTS` | *(empty)* | CSV of `name=http(s)://...` remote A2A peer agents. |
| `PEER_AUTH_MODE` | `none` | Auth mode for outbound A2A calls (`none`, `oidc`, `impersonate`, `bearer`, `adc`). |
| `ENABLE_DIAG` | `false` | Mounts `/diag/tls`, `/diag/mcp`, `/diag/egress`, and `/diag/headers`. |
| `ENABLE_A2A` | `false` | Exposes A2A JSON-RPC and `/.well-known/agent-card.json` via ADK `to_a2a()`. |
| `A2A_PUBLIC_URL` | `http://localhost:${PORT}` | Public URL advertised in the A2A Agent Card (path sets `rpc_path`). |
| `ENABLE_HTTP_TOOL` | `false` | Registers the `fetch_url` outbound GET tool on the ADK agent. |
| `EXTRA_HEADERS` | *(empty)* | CSV of `Name=Value` headers attached to outbound LLM, MCP, A2A, and probe calls. |
| `HTTP_RETRIES` | `2` | Transport-level retries for `httpx` (absorbs first-hit SWP TLS handshake errors). |
| `HTTP_TIMEOUT` | `15.0` | Default outbound HTTP timeout in seconds. |
| `AGENT_GATEWAY_ROOT_CERT` | *(empty)* | PEM root CA installed by `entrypoint.sh` (Cloud Run). |
| `AGENT_GATEWAY_CA_FILE` | `/etc/swp-ca/ca.pem` | PEM root CA file path read by `entrypoint.sh` (GKE ConfigMap). |

## HTTP Endpoints (`agent/app/server.py`)

| Method & Path | Gate | Purpose |
| :--- | :--- | :--- |
| `GET /health` | Always | Liveness + active feature flags and CA bundle path. |
| `POST /query` | Always | Runs ADK agent; accepts `{"prompt": "..."}`, Gemini `contents[]`, or OpenAI `messages[]`. |
| `POST /v1/agents/{name}:query` | Always | Same handler for ALB path-based routing. |
| `GET /diag/tls?host=...&port=443` | `ENABLE_DIAG=true` | TLS handshake probe returning version, issuer, and subject (1 retry on `SSLError`). |
| `POST /diag/mcp` | `ENABLE_DIAG=true` | Sends raw JSON-RPC (or `{"target": "crm", "payload": {...}}`) with real auth headers. |
| `POST /diag/egress` | `ENABLE_DIAG=true` | Sends an arbitrary HTTP request (`url`, `method`, `headers`, `body`, `auth`, `audience`). |
| `GET/POST /diag/headers` | `ENABLE_DIAG=true` | Echoes allowlisted inbound headers and redacted JWT claim summaries. |
| `GET /.well-known/agent-card.json` + RPC | `ENABLE_A2A=true` | A2A discovery and JSON-RPC (prefixed by `A2A_PUBLIC_URL` path if set). |

## Build & Deploy

### Build both shared images

```bash
export AR_REPO="repo-${APP_PROJ_NO}"
export AGENT_IMAGE="${REGION}-docker.pkg.dev/${APP_PROJ_ID}/${AR_REPO}/agent-adk:latest"
export MCP_IMAGE="${REGION}-docker.pkg.dev/${APP_PROJ_ID}/${AR_REPO}/mcp-toolbox:latest"

gcloud builds submit agent \
  --project="${APP_PROJ_ID}" \
  --region="${REGION}" \
  --tag="${AGENT_IMAGE}"

gcloud builds submit mcp-toolbox \
  --project="${APP_PROJ_ID}" \
  --region="${REGION}" \
  --tag="${MCP_IMAGE}"
```

### Select an MCP data pack at deploy time

The single `mcp-toolbox` image bundles every pack under `/app/packs/<name>/` and
defaults to `crm`. Override `--config` to serve a different pack without
rebuilding:

- **CRM (default):** `--config=/app/packs/crm/tools.yaml`
- **Finance:** `--config=/app/packs/finance/tools.yaml`

Pass `--allowed-hosts=...` in deploy-time `args` to match the Cloud Run, ALB,
or GKE Service `Host` header. Register a pack in Agent Registry using its
matching `mcp-toolbox/packs/<name>/toolspec.json`.

### Deploy the agent to Agent Runtime

```bash
export PROJ_ID="${APP_PROJ_ID}"
export REGION="us-central1"
export STAGING_BUCKET="staging-${APP_PROJ_NO}-${REGION}"
export ARUN_AGENT_NAME="agent-carol"
export GEMINI_MODEL="gemini-3.8-flash"

uv --directory agent run --extra runtime python3 deploy_runtime.py
```

## Local Validation

```bash
# Validate all MCP Toolbox packs (SQLite seeding, SQL execution, toolspec parity)
python3 mcp-toolbox/validate_packs.py

# Run hermetic ADK + Starlette unit tests (requires Python 3.11+ and uv)
uv --directory agent run --extra dev pytest -m "not integration"
```

## Adding a New MCP Data Pack

1. Create `mcp-toolbox/packs/<name>/` with `seed.sql`, `tools.yaml`, and
   `toolspec.json`.
2. Follow the shared verb pattern: `list_<things>`, `get_<thing>`,
   `search_<things>`, `update_<thing>_status`, `delete_<thing>`, and an optional
   isolated `get_<thing>_sensitive` (or `_contact`) for synthetic PII.
3. Keep primary tables free of PII-shaped values (`@`, `555-xxxx`) so benign
   tests do not trip Sensitive Data Protection filters.
4. Set `database: /app/packs/<name>/data.db` in `tools.yaml`, and ensure
   `parameters` order matches positional `?` placeholders in `statement`.
5. Run `python3 mcp-toolbox/validate_packs.py` (add sample parameter values to
   `SAMPLE_ARGS` in `validate_packs.py` if you introduce new parameter names).
