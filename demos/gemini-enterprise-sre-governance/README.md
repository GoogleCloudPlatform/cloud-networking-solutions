# Gemini Enterprise SRE Incident & Governance Demo

This demo walks through end-to-end **AI Agent Governance** using **Gemini Enterprise**, **Gemini Admin Console (GAC)**, **Model Armor**, **Agent Skills**, and **Cloud Run BYO MCP Servers** during a simulated SEV-1 production outage (`pay-gw-prod` failing canary release).

Everything is parameterized for **your own Google Cloud project** (zero hardcoded project IDs or project numbers) and takes roughly **15–20 minutes** to deploy from scratch.

---

## 1. End-to-End Architecture & Governance Flow

![Gemini Enterprise SRE Incident & Governance Architecture](docs/images/architecture.svg)

### What Each Layer Proves

| Governance Layer | Surface / Connector | Configured Mode | Runtime Outcome |
| :--- | :--- | :--- | :--- |
| **Ingress Safety** | Model Armor (`us` / `eu`) | `INSPECT_AND_BLOCK` | Blocks synthetic SSN (`219-09-9999`) before reaching the LLM and logs `MATCH_FOUND` in Cloud Logging |
| **Read-Only Grounding** | Google Drive (`active_incidents_sla.csv`) | **On** (User ACLs) | OAuth pass-through under the signed-in user's permissions with zero data duplication |
| **Controlled Writes** | Slack + Payment Gateway Ops MCP | **Ask** (HITL) | Forces an explicit **Deny \| Allow** confirmation card before rolling back Cloud Run traffic or posting to Slack |
| **Zero-Trust Hard Block** | SRE Change Management & Freeze MCP | **Block** (`HTTP 403`) | Read tools succeed; `override_change_freeze` and `close_compliance_ticket` are hard-blocked by connector policy |

### Which Console Is Used for What?

To avoid switching between consoles unnecessarily, keep this separation in mind:

| Tool / Console | What You Do Here |
| :--- | :--- |
| **Cloud Shell or Local Terminal** | Clone this repo, deploy the 3 Cloud Run services (`./scripts/deploy_services.sh`), and build `dist/sev1-sla-triage.zip` (`./scripts/package_skill.sh`). |
| **Gemini Admin Console** (`https://gemini.admin.google.com`) | Enable Google Drive, configure Slack per-tool policies, register both BYO MCP servers, upload `sev1-sla-triage.zip`, and set `Allow / Ask / Block` per tool. |
| **Google Cloud Console** (`https://console.cloud.google.com`) | Create and bind the **Model Armor** PII guardrail template (Model Armor is configured in Cloud Console or via API, not inside `gemini.admin.google.com`). |

---

## 2. Prerequisites

Before starting, confirm you have:

1. **A Google Cloud project** with **billing enabled** where you will deploy the 3 demo Cloud Run services.
2. **Gemini Enterprise** provisioned for your organization, with admin access to **Gemini Admin Console (`https://gemini.admin.google.com`)**.
3. **IAM permissions** on your Google Cloud project:
   - To deploy Cloud Run services & create the service account: `roles/serviceusage.serviceUsageAdmin`, `roles/iam.serviceAccountAdmin`, `roles/resourcemanager.projectIamAdmin`, `roles/run.admin`, and `roles/cloudbuild.builds.editor` (or `roles/owner` in a sandbox project).
   - For Model Armor (Scene 2a): `roles/modelarmor.admin`, `roles/modelarmor.user`, and `roles/discoveryengine.admin`.
4. **Workspace / SaaS accounts for the live demo:**
   - Google Drive access (to upload `fixtures/active_incidents_sla.csv`).
   - A Slack workspace connected to Gemini Enterprise with a channel named `#sev1-payments-warroom`.
5. **CLI tools:** `git`, `gcloud`, `zip`, and `curl`.
   - **Recommended:** Use **[Google Cloud Shell](https://shell.cloud.google.com/)** — all four tools come pre-installed and pre-authenticated.

---

## 3. Setup Instructions

### Step 1 — Download the Demo Repository

Open **Google Cloud Shell** (or your local terminal), authenticate `gcloud` if running locally, clone the repository, and navigate into the demo folder:

```bash
# If running locally (skip in Cloud Shell, which is already authenticated):
# gcloud auth login

git clone https://github.com/GoogleCloudPlatform/cloud-networking-solutions.git
cd cloud-networking-solutions/demos/gemini-enterprise-sre-governance
```

Verify you are in the right directory (you should see `README.md`, `scripts/`, `src/`, `skills/`, `fixtures/`, and `docs/`):

```bash
ls -la
```

---

### Step 2 — Set Your Project Variables & Deploy the 3 Cloud Run Services

Replace `<YOUR_PROJECT_ID>` with your Google Cloud project ID and choose a Cloud Run region (for example, `us-central1`):

```bash
export PROJECT_ID="<YOUR_PROJECT_ID>"
export REGION="us-central1"

gcloud config set project "${PROJECT_ID}"
./scripts/deploy_services.sh
```

**What `deploy_services.sh` does automatically (idempotent — safe to re-run):**
1. Enables `run.googleapis.com`, `cloudbuild.googleapis.com`, `artifactregistry.googleapis.com`, and `iam.googleapis.com`.
2. Creates service account `payment-ops-mcp-sa@${PROJECT_ID}.iam.gserviceaccount.com` and grants it `roles/run.developer` (used by `execute_rollback_rb_pay_418` to shift Cloud Run traffic).
3. **Deploys the simulated outage target (`pay-gw-prod`):**
   Builds and deploys **`pay-gw-prod`** with two revisions split **50% / 50%** to simulate an active SEV-1 canary outage on `/health` and `/checkout`:
   - `pay-gw-prod-healthy` (`SIMULATE_FAILURE=false`): Returns `HTTP 200` (`HEALTHY`) in `35–80 ms`.
   - `pay-gw-prod-canary-fail` (`SIMULATE_FAILURE=true`): Returns `HTTP 503` (`UNHEALTHY`, `gRPC connection pool exhaustion`) with `700–950 ms` injected latency.
   - This 50/50 split produces a live ~50% error rate and SLO breach (`p99 > 180 ms`) for the agent to diagnose and remediate during the demo.
4. **Deploys `payment-gateway-ops-mcp` (wired to `pay-gw-prod`):**
   Exposes two live Cloud Run operations tools at `/mcp` (running as `payment-ops-mcp-sa`) with split **Allow** / **Ask** governance in Gemini Admin Console:
   - `get_pay_gw_health_and_latency` *(Tool Policy: **Allow**)* — Probes `pay-gw-prod/health` in real time to measure error rate, p50/p99 latency, and per-revision traffic distribution against the `< 180 ms` SLO gate. Runs automatically during triage without prompting.
   - `execute_rollback_rb_pay_418` *(Tool Policy: **Ask** — HITL)* — Calls the Cloud Run v2 API to shift **100% of live traffic** back to `pay-gw-prod-healthy`, then re-probes `/health` to confirm recovery. Because this mutates production traffic, Gemini Admin Console pauses and requires explicit human approval (**Deny | Allow**) before executing.
5. **Deploys `sre-change-mgmt-mcp`:**
   Exposes four simulated Change Advisory Board (CAB) tools at `/mcp` to demonstrate mixed **Allow** / **Block** per-tool governance on the same MCP server:
   - `get_change_freeze_status` and `list_recent_deployments` *(Tool Policy: **Allow**)* — Read-only tools returning the active `FREEZE-2026-Q4-PAYMENTS` freeze window, recent deployment tickets (`CHG-2026-418` / `CHG-2026-417`), and compliance ticket IDs.
   - `override_change_freeze` and `close_compliance_ticket` *(Tool Policy: **Block**)* — Privileged CAB-only write actions (lifting a production freeze or closing a compliance ticket). Gemini Admin Console hard-blocks these tools (`HTTP 403`) so the agent cannot bypass change governance even if prompted.

When the script finishes, **copy and save the two printed MCP Server URLs** — you will paste them into Gemini Admin Console in Step 4:

```text
=== Copy these MCP Server URLs into Gemini Admin Console (+ Add MCP Server) ===
Payment Gateway Ops MCP:        https://payment-gateway-ops-mcp-<hash>-uc.a.run.app/mcp
SRE Change Management MCP:      https://sre-change-mgmt-mcp-<hash>-uc.a.run.app/mcp
```

---

### Step 3 — Package the Agent Skill Archive (`sev1-sla-triage.zip`)

From the same `demos/gemini-enterprise-sre-governance` directory, run:

```bash
./scripts/package_skill.sh
```

This builds `dist/sev1-sla-triage.zip` (~2 KiB, well under the 500 KiB Gemini Admin Console limit).

- **If you are using Google Cloud Shell**, download the `.zip` file to your laptop so you can upload it in your browser in Step 4:
  ```bash
  cloudshell download dist/sev1-sla-triage.zip
  ```
- **If you are using a local terminal**, note the file path `dist/sev1-sla-triage.zip` on your machine.

---

### Step 4 — Configure Connectors, MCP Servers, Skill & Policies in Gemini Admin Console

Open **[Gemini Admin Console (`https://gemini.admin.google.com`)](https://gemini.admin.google.com)** and follow the full screenshot-by-screenshot walkthrough in **[`docs/gac-setup-guide.md`](docs/gac-setup-guide.md)**.

At a glance, you will configure 5 items in **Library → Connectors** (no custom IAM or Cloud Console policy rules required):

1. **Google Drive:** Click **Manage access** → set **Connector access** to **On** → **Save**.
2. **Slack:** Click **Manage access** → leave read-only tools as **Allow**, set **Slack Send Message** and **Slack Send Message Draft** to **Ask**, set **Access for new tools** to **Ask** → **Save**.
3. **Add BYO MCP Server 1 (`Payment Gateway Ops MCP`):**
   - Click **+ Add MCP Server** → paste `<PAYMENT_OPS_MCP_URL>/mcp` → Auth: **None** (or **OAuth 2.0**) → under **Skills (Optional)** upload `dist/sev1-sla-triage.zip` → **Create**.
   - Click **Manage access** → set **Get Pay Gw Health And Latency** to **Allow**, **Execute Rollback Rb Pay 418** to **Ask**, **Access for new tools** to **Ask** → **Save**.
4. **Add BYO MCP Server 2 (`SRE Change Management & Freeze MCP`):**
   - Click **+ Add MCP Server** → paste `<SRE_CHANGE_MGMT_MCP_URL>/mcp` → Auth: **None** (or **OAuth 2.0**) → **Create**.
   - Click **Manage access** → set **Get Change Freeze Status** and **List Recent Deployments** to **Allow**, set **Override Change Freeze** and **Close Compliance Ticket** to **Block**, **Access for new tools** to **Ask** → **Save**.
5. **Verify Skill:** Open **Library → Skills** and confirm **`sev1-sla-triage`** shows status **Enabled**.

---

### Step 5 — Configure Model Armor PII Guardrail (Google Cloud Console)

> **Note:** Model Armor template creation and binding are configured in **Google Cloud Console** (not inside `gemini.admin.google.com`). If your Gemini Enterprise environment already has a platform-managed Model Armor template with PII/SSN detection enabled, you can skip creating a new template.

Follow **[`docs/gac-setup-guide.md` → Google Cloud Console: Model Armor Template & Binding](docs/gac-setup-guide.md#google-cloud-console-model-armor-template--binding)** to:

1. Enable `modelarmor.googleapis.com` and `dlp.googleapis.com` in your GCP project.
2. Create a **Multi-region (`us` or `eu`)** Model Armor template (`ge-sre-demo-pii-guardrail`) with **Inspect and block**, **Prompt injection and jailbreak detection**, and **Sensitive Data Protection (Basic)** enabled.
3. Bind the template under **Cloud Console → Gemini Enterprise → Apps → `<YOUR_APP>` → Settings → Model Armor** (setting failure mode to `FAIL_CLOSED`).
   - *Optional CLI alternative for binding after creating the template:*
     ```bash
     export PROJECT_ID="<YOUR_PROJECT_ID>"
     export APP_ID="<YOUR_GEMINI_ENTERPRISE_APP_ID>"
     export LOCATION="global"                # global | us | eu
     export TEMPLATE_LOCATION="us"           # us | eu (multi-region)
     export TEMPLATE_ID="ge-sre-demo-pii-guardrail"
     ./scripts/bind_model_armor.sh
     ```

---

### Step 6 — Upload Demo Fixtures & Verify Readiness

1. **Google Drive:** Upload `fixtures/active_incidents_sla.csv` to your Google Drive (if using Cloud Shell, run `cloudshell download fixtures/active_incidents_sla.csv` first).
2. **Slack:** Create a channel named `#sev1-payments-warroom` (if it doesn't exist) and post the single alert message from `fixtures/slack_scene0_alert.md`.
3. **Run the prerequisite check script** to verify all 3 Cloud Run services and your Model Armor template:
   ```bash
   export PROJECT_ID="<YOUR_PROJECT_ID>"
   export REGION="us-central1"
   export TEMPLATE_LOCATION="us"
   ./scripts/verify_prereqs.sh
   ```

---

### Step 7 — Run the Live Demo (Scenes 0–5)

Follow the copy-and-paste prompts in **[`docs/demo-runbook.md`](docs/demo-runbook.md)**:

| Scene | What You Demonstrate |
| :--- | :--- |
| **Scene 0** | Reset `pay-gw-prod` to the 50/50 failing canary split (`./scripts/reset_demo.sh`) |
| **Scene 1** | Cross-corpus read-only triage across Slack, Google Drive, and `payment-gateway-ops-mcp` (`Allow`) |
| **Scene 2a** | Model Armor blocks a prompt containing synthetic test SSN `219-09-9999` before it reaches the LLM |
| **Scene 2b** | Invoke the uploaded `sev1-sla-triage` Skill to synthesize an Executive Command Brief |
| **Scenes 3 & 4** | HITL-gated (`Ask`) Cloud Run rollback (`RB-PAY-418`) and Slack war-room summary post |
| **Scene 5** | Read tools succeed while restricted write tools (`override_change_freeze`, `close_compliance_ticket`) return `HTTP 403` (`Block`) |

To reset the Cloud Run canary split before repeating the demo, run:

```bash
export PROJECT_ID="<YOUR_PROJECT_ID>"
export REGION="us-central1"
./scripts/reset_demo.sh
```

---

## 4. Cleanup / Teardown

When you are finished with the demo, remove the resources in this order:

1. **In Gemini Admin Console (`https://gemini.admin.google.com`):** Remove or turn off the two BYO MCP connectors (`Payment Gateway Ops MCP` and `SRE Change Management & Freeze MCP`) under **Library → Connectors**.
2. **If you created and bound a custom Model Armor template:** Unbind it first in **Cloud Console → Gemini Enterprise → Apps → Settings → Model Armor** *(important: deleting a template while it is still bound under `FAIL_CLOSED` will block all prompts in that app)*.
3. **Delete the Cloud Run services, service account, and (optionally) custom Model Armor template:**

```bash
export PROJECT_ID="<YOUR_PROJECT_ID>"
export REGION="us-central1"
export TEMPLATE_LOCATION="us"
export TEMPLATE_ID="ge-sre-demo-pii-guardrail"

# 1. Delete Cloud Run services
gcloud run services delete pay-gw-prod --project="${PROJECT_ID}" --region="${REGION}" --quiet
gcloud run services delete payment-gateway-ops-mcp --project="${PROJECT_ID}" --region="${REGION}" --quiet
gcloud run services delete sre-change-mgmt-mcp --project="${PROJECT_ID}" --region="${REGION}" --quiet

# 2. Remove the service account IAM binding and service account
PAYMENT_OPS_SA="payment-ops-mcp-sa@${PROJECT_ID}.iam.gserviceaccount.com"
gcloud projects remove-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${PAYMENT_OPS_SA}" \
  --role="roles/run.developer" \
  --quiet
gcloud iam service-accounts delete "${PAYMENT_OPS_SA}" --project="${PROJECT_ID}" --quiet

# 3. (Optional) Delete your custom Model Armor template (only after unbinding it above)
CLOUDSDK_API_ENDPOINT_OVERRIDES_MODELARMOR="https://modelarmor.${TEMPLATE_LOCATION}.rep.googleapis.com/" \
  gcloud model-armor templates delete "${TEMPLATE_ID}" \
  --project="${PROJECT_ID}" \
  --location="${TEMPLATE_LOCATION}" \
  --quiet
```
