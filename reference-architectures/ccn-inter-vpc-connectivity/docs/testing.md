# Testing Guide: `ccn-inter-vpc-connectivity`

This document provides a reusable, end-to-end testing plan for the `ccn-inter-vpc-connectivity` reference architecture — covering both Terraform modules, both example topologies (`ncc` and `vpc-peering`), the `deploy-network-lab` agent skill and helper scripts, documentation/diagrams, and repository hygiene.

All commands below assume you run from the repository root with `LAB_ROOT` set to `reference-architectures/ccn-inter-vpc-connectivity` (set `LAB_ROOT=.` if running from inside this directory).

## 1. Test Strategy & Execution Flow

Layer fast, offline checks (run on every change) with two live Google Cloud sandbox runs driven through [SKILL.md](../.agents/skills/deploy-network-lab/SKILL.md) so the runbook, scripts, and Terraform are exercised together:

- **Run A (`examples/ncc`):** Default regions (`us-east4` / `us-west1`), full lifecycle, Tier 1 and Tier 2 verification, ephemeral tagged-VM data-plane matrix, planted teardown blockers, and `check_teardown.py --clean`.
- **Run B (`examples/vpc-peering`):** Custom regions (`us-central1` / `europe-west1`), `CUSTOM` BGP advertisements, peering public-IP route flags, non-transitivity, compact region short-code naming (`<= 63` characters), and `deletion_protection = true`.

```mermaid
flowchart LR
  P1["Phase 1: Static & Mocked"] --> P2["Phase 2: Docs & Hygiene"]
  P2 --> P3["Phase 3: Run A (NCC) Deploy & Tier 1/2"]
  P3 --> P4["Phase 4: Run A Tagged-VM Data Plane"]
  P4 --> P5["Phase 5: Run A Teardown & --clean"]
  P5 --> P6["Phase 6: Run B (Peering + Custom Regions)"]
  P6 --> P7["Phase 7: Optional Edge Cases"]
  P7 --> EXIT["Exit Criteria"]
```

> [!WARNING]
> **Cost & Cleanup:** Each deployed lab provisions **16 HA VPN tunnels** and **12 Cloud NAT gateways** (plus temporary `e2-micro` VMs during Phase 4). Execute each live run in a single sitting and destroy it immediately after verification.

---

## 2. Shared Paths & Run Configuration

### 2.1 Environment Placeholders

| Field | Value |
| :--- | :--- |
| `LAB_ROOT` | `reference-architectures/ccn-inter-vpc-connectivity` |
| `SKILL_DIR` | `reference-architectures/ccn-inter-vpc-connectivity/.agents/skills/deploy-network-lab` |
| `ORG_ID` | `<NUMERIC_ORG_ID>` *(digits only, without `organizations/`)* |
| `BILLING_ACCOUNT_ID` | `<XXXXXX-XXXXXX-XXXXXX>` *(without `billingAccounts/`)* |
| `SEED_PROJECT` | `<SEED_PROJECT_ID>` *(hosts the GCS state bucket and optional quota project)* |
| `STATE_BUCKET` | `<BARE_BUCKET_NAME>` *(without `gs://` or object prefix)* |
| `SA_EMAIL` | `<TERRAFORM_SA_EMAIL>` *(omit if running as the current user)* |

> [!NOTE]
> If your global Git config rewrites `https://github.com/` to SSH without an active SSH agent key, prefix `terraform init` with `GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0` so public Registry modules download cleanly. If running Run A and Run B concurrently in the same organization, use separate `TF_PLUGIN_CACHE_DIR` directories so concurrent `terraform init` and `apply`/`destroy` calls do not collide (`text file busy`).

### 2.2 Live Test Run Parameters

| Field | Run A (`ncc`) | Run B (`vpc-peering`) |
| :--- | :--- | :--- |
| `topology` | `ncc` | `vpc-peering` |
| `lab_name` | `test-ncc` | `test-peer` |
| `prefix` | `tn1` | `tp1` |
| `primary` region | `us-east4` (`use4`) | `us-central1` (`usc1`) |
| `secondary` region | `us-west1` (`usw1`) | `europe-west1` (`euw1`) |
| `bucket-location` | `us-east4` | `us-central1` |
| `deletion_protection` | `false` | `true` *(in `02-networking`, then flipped to `false`)* |
| `state prefix (01)` | `test-ncc/foundation` | `test-peer/foundation` |
| `state prefix (02)` | `test-ncc/networking` | `test-peer/networking` |

### 2.3 Additional Permissions for Optional Phases

| Phase | Extra Requirement |
| :--- | :--- |
| Tier 2 (`--connectivity-tests`) | `networkmanagement.googleapis.com` enabled on the test project (defaults to `prod-transit`) + `roles/networkmanagement.admin` |
| Phase 4 (Ephemeral VMs) | `roles/compute.instanceAdmin.v1` on target projects *(plus `roles/iam.serviceAccountUser` only if attaching a service account)* |
| Phase 4 (IAP SSH) | `roles/iap.tunnelResourceAccessor` + `roles/compute.osLogin` (or instance SSH key access) |
| Phase 4 (Deny Log Check) | `roles/logging.viewer` and `logging.googleapis.com` enabled on `prod-host` |

---

## 3. Phase 1 — Static Analysis, Formatting & Unit Tests (Offline)

| ID | Target | Command | Expected Result |
| :--- | :--- | :--- | :--- |
| **T1.1** | Terraform formatting | `terraform fmt -check -recursive -diff "$LAB_ROOT"` | Exit `0`, empty diff |
| **T1.2** | Terraform `init` + `validate` (all 6 roots) | Run `terraform init -backend=false` and `terraform validate` in `modules/{foundation,networking}` and `examples/{ncc,vpc-peering}/{01-foundation,02-networking}` | 6/6 valid (`google`/`google-beta` `>= 6.0, < 9.0` for `foundation`, `>= 7.8, < 9.0` for `networking`, `vpn_ha` `~> 7.1`) |
| **T1.3** | Foundation mocked unit tests | `terraform -chdir="$LAB_ROOT/modules/foundation" test` | All tests pass ([foundation.tftest.hcl](../modules/foundation/tests/foundation.tftest.hcl)) |
| **T1.4** | Networking mocked unit tests | `terraform -chdir="$LAB_ROOT/modules/networking" test` | All tests pass ([networking.tftest.hcl](../modules/networking/tests/networking.tftest.hcl)) — covers custom-region 63-char VPN names, `include_export_ranges`, `CUSTOM` BGP, `src_ip_ranges`, peering flags, mutual exclusivity, and CIDR/MTU validations |
| **T1.5** | Skill Python unit tests | `python3 -B -m unittest discover -s "$SKILL_DIR/tests" -v` | All tests pass ([test_scripts.py](../.agents/skills/deploy-network-lab/tests/test_scripts.py)) |
| **T1.6** | `find_vars.py` on both examples | `python3 "$SKILL_DIR/scripts/find_vars.py" "$LAB_ROOT"/examples/{ncc,vpc-peering}/{01-foundation,02-networking}/variables.tf` | Prints only `organization_id` and `billing_account_id` for all 4 files |
| **T1.7** | CLI `--help`, `stdin`, & arg bounds | Run `--help` on `check_prereqs.py`, `verify_deployment.py`, `check_teardown.py`, `summarize_plan.py`; test `summarize_plan.py --fail-on-destructive -`; test `verify_deployment.py --retry-delay -1` | All `--help` exit `0`; `stdin` exits `0` on create / `2` on delete or replace; negative `--retry-delay` exits `2` |
| **T1.8** | Scoped `pre-commit` (`tflint`, `codespell`) | `SKIP=markdown-link-check,hadolint pre-commit run --files $(git ls-files "$LAB_ROOT")` | All hooks pass (also runs automatically in the repository's `lint-and-precommit` CI job) |

---

## 4. Phase 2 — Documentation, Images & Hygiene

| ID | Check | Command / Action | Expected Result |
| :--- | :--- | :--- | :--- |
| **T2.1** | Secret scan | `git secrets --scan $(git ls-files --cached --others --exclude-standard "$LAB_ROOT")` | Exit `0`, zero findings |
| **T2.2** | Bytecode, whitespace & license headers | Confirm `find "$SKILL_DIR" -name '__pycache__'` is empty; verify Apache 2.0 `Copyright 2026 Google LLC` headers on all `.py`/`.tf` files, LF endings, EOF newlines, no trailing whitespace, and valid relative Markdown links | Zero issues |
| **T2.3** | Static diagrams spot-check | Inspect `images/network_topology.png`, `images/network_topology_ncc.png`, `images/network_topology_vpc_peering.png`, and `images/resource_hierarchy.png` | Visually align with 8 folders, 3 app service projects (`app1`–`app3`), and `vpc-peering` non-transitivity |
| **T2.4** | `.gitignore` & scope check | Inspect [.gitignore](../.gitignore) and [GEMINI.md](../.gemini/GEMINI.md); run `git status -s` | `examples/test-*`, `**/tfplan*`, and `**/plan.json` are ignored; no unrelated directories modified |

---

## 5. Phase 3 — Run A: `examples/ncc` Deploy & Tier 1/2 Verification

Follow [SKILL.md](../.agents/skills/deploy-network-lab/SKILL.md) verbatim from the repository root so the runbook instructions and helper scripts are verified alongside Terraform.

| ID | Step | Command / Action | Expected Result |
| :--- | :--- | :--- | :--- |
| **T3.1** | Org auto-discovery | Run Step 1 of `SKILL.md` (`gcloud organizations list --format="table[no-heading](name.basename(),displayName)"`) | Prints all accessible organizations |
| **T3.2** | `check_prereqs.py` negative inputs | Run with `--prefix bad-prefix`, `--state-bucket gs://<STATE_BUCKET>/sub`, and `--org-id abc` | Each fails cleanly with a descriptive error and non-zero exit |
| **T3.3** | `check_prereqs.py` live pass | `python3 "$SKILL_DIR/scripts/check_prereqs.py" --topology ncc --project <SEED_PROJECT> --org-id <ORG_ID> --billing-account <BILLING_ACCOUNT_ID> --bucket-location us-east4 --prefix tn1 --state-bucket <STATE_BUCKET> [--impersonate-sa <SA_EMAIL>]` | Exit `0`; verifies CLI + ADC impersonation, `hierarchyNodes.createTagBinding`, `subnetworks.setIamPolicy`, org policy probes, folder + TagKey collisions, `billing.resourceAssociations.create`, and GCS object `get/create/delete` |
| **T3.4** | Workspace init & bucket guard | Copy `examples/ncc` to `examples/test-ncc`; configure `backend.tf` and `terraform.tfvars` per Section 2.2; verify bucket exists without masking non-404 errors | `git status` ignores `examples/test-ncc/`; `examples/ncc/` stays untouched |
| **T3.5** | Stage 1 plan & stdin gate | `terraform -chdir="$LAB_ROOT/examples/test-ncc/01-foundation" init && plan -out=tfplan`, then pipe `show -json tfplan \| python3 "$SKILL_DIR/scripts/summarize_plan.py" --fail-on-destructive -` | Exit `0`, `55` creates, `0` deletes/replaces, no `plan.json` created |
| **T3.6** | Stage 1 apply & cleanup | Apply `tfplan` with `trap 'rm -f .../tfplan' EXIT`; capture `base_folder_id` | Succeeds; `tfplan` deleted; `prod_project_ids` uses `host`/`transit` keys (no duplicate `prj-p-net-*` aliases) |
| **T3.7** | Smart Resume & `--resume` | Re-run `check_prereqs.py --prefix tn1 --resume ...` and `terraform -chdir=.../01-foundation plan -detailed-exitcode` | `--resume` skips collision warning; `plan -detailed-exitcode` exits `0` |
| **T3.8** | Org policy reset | `gcloud org-policies describe compute.restrictVpnPeerIPs --folder=<FID> --effective --format=json`; if restricted, run `gcloud org-policies reset` and re-describe | Effective policy shows `allowAll: true` |
| **T3.9** | Stage 2 plan & stdin gate | Init, `plan -out=tfplan`, and pipe `show -json tfplan \| summarize_plan.py --fail-on-destructive -` in `02-networking` | Exit `0`, `296` creates (with defaults), `0` deletes/replaces, zero `plan.json` on disk |
| **T3.10** | Stage 2 apply & secret hygiene | Apply `tfplan` with `trap` cleanup; check `find "$LAB_ROOT/examples/test-ncc" -name 'tfplan*' -o -name 'plan.json'` | Succeeds; zero leftover plan files |
| **T3.11** | Tier 1 verification | `python3 "$SKILL_DIR/scripts/verify_deployment.py" --lab-dir "$LAB_ROOT/examples/test-ncc" --retries 3 --retry-delay 30 [--impersonate-sa <SA_EMAIL>]` | Exit `0`. Confirms 8 folders, 5 core projects (billing + 5 APIs + 2 Shared VPC hosts), org policy, 6 VPCs (`GLOBAL`, MTU `1500`, custom mode, `BEFORE_CLASSIC_FIREWALL`), 52 subnets (46 standard with PGA), 3 service projects + attachments + 4 APIs + 30 subnet-scoped `roles/compute.networkUser`, 8 HA VPN gateways, 16 exact IKEv2 tunnels (2/gw), 6 BGP routers (ASNs `65001`/`65002`/`65003`, 4 transit / 2 peer sessions), learned BGP prefix matrix (including PUPI), 12 Cloud NATs (`minExtraNatIpsNeeded == 0`), NCC hub (`MESH`, `exportPsc=true`, `default` group `autoAccept`), 4 VPC spokes (`ALL_IPV4_RANGES` on `app1`/`app2`), 4 hybrid spokes (`siteToSiteDataTransfer=true`, `ALL_IPV4_RANGES`), hub route table, 2 `GCE_FIREWALL` TagKeys + 9 TagValues, HFWP (9 rules), 6 GFWPs (exact `attachmentTarget`, 13 rules, `srcIpRanges` on `5000`/`30000`/`70000`/`90000`), and `get-effective-firewalls`. On retry, confirm already-passed checks are skipped. |
| **T3.12** | Tier 2 Connectivity Tests | Enable `networkmanagement.googleapis.com` on `prod-transit`; re-run `verify_deployment.py --connectivity-tests` | Exit `0`: allowed routing flows (`on-prem` ↔ `app1`–`app3`, `app1` → `app2`, `app1` → `services`, `on-prem` → `services`, `on-prem` PUPI → `app1` PUPI) pass; `app3` → `app1`/`app2` drop with `FIREWALL_RULE`. Confirm `gcloud network-management connectivity-tests list --project=<PROD_TRANSIT>` is empty. |

---

## 6. Phase 4 — Run A: Ephemeral Tagged-VM Data-Plane & Security Tests

### 6.1 Ephemeral VM Set (No External IPs, `e2-micro`)

Create all VMs with `--no-address --no-service-account --no-scopes --shielded-secure-boot --machine-type=e2-micro --zone=us-east4-a` (and `us-west1-a` for the optional cross-region VM) plus a startup script serving HTTP on port 80 (`python3 -m http.server 80 &`). Bind `{prefix}-workload` either at creation via `--resource-manager-tags=tagKeys/<KEY_ID>=tagValues/<VAL_ID>` or afterward via `gcloud resource-manager tags bindings create --tag-value=<tagValues/ID> --parent=//compute.googleapis.com/projects/<PROJECT_NUMBER>/zones/<ZONE>/instances/<INSTANCE_ID> --location=<ZONE>` (each VM can hold only one value per TagKey). If your org enforces `compute.requireOsLogin`, grant temporary `roles/compute.osAdminLogin` (plus `roles/logging.viewer` for `T4.11`) to your SSH identity on the ephemeral `fldr-{prefix}-network-lab` folder only.

| VM Name | Launched From Project | Subnet | Workload Tag Value | Tier |
| :--- | :--- | :--- | :--- | :--- |
| `vm-op-client` | `on-prem` | `snet-onprem-p-use4-client` (`192.168.0.0/24`) | `on-prem-client` | **Core (5 VMs)** |
| `vm-app1-client` | `svc-app-01` | `snet-app1-p-use4-client` (`10.12.0.0/24`) | `app1-client` | **Core (5 VMs)** |
| `vm-app1-web` | `svc-app-01` | `snet-app1-p-use4-web` (`10.12.1.0/24`) | `app1-webserver` | **Core (5 VMs)** |
| `vm-app2-web` | `svc-app-02` | `snet-app2-p-use4-web` (`10.13.1.0/24`) | `app2-webserver` | **Core (5 VMs)** |
| `vm-app3-client` | `svc-app-03` | `snet-app3-p-use4-std` (`10.14.0.0/24`) | `app3-client` | **Core (5 VMs)** |
| `vm-op-web` | `on-prem` | `snet-onprem-p-use4-web` (`192.168.1.0/24`) | `on-prem-webserver` | Optional (+4) |
| `vm-op-pupi` / `vm-app1-pupi` | `on-prem` / `svc-app-01` | `snet-onprem-p-use4-pupi-client` (`1.2.0.0/24`) / `snet-app1-p-use4-pupi-web` (`1.2.5.0/24`) | `on-prem-client` / `app1-webserver` | Optional (+4) |
| `vm-svcs-web` | `prod-host` | `snet-services-p-use4-std` (`10.11.0.0/24`) | *(none; add 1 temp classic allow rule)* | Optional (+4) |
| `vm-app2-web-usw1` | `svc-app-02` | `snet-app2-p-usw1-web` (`10.13.4.0/24`, `us-west1-a`) | `app2-webserver` | Optional (cross-region) |

### 6.2 Shared VPC IAM, IAP, Data-Plane & Isolation Matrix

| ID | Test Case | Expected (`ncc`) | What It Proves |
| :--- | :--- | :---: | :--- |
| **T4.1** | Launch `vm-app1-web` from `svc-app-01` into `snet-app1-p-use4-web`; verify `svc-app-01`'s project SA does **not** hold `roles/compute.networkUser` on `snet-app2-p-use4-web` or `snet-app2-p-use4-r-proxy` *(verify via `svc-app-01`'s SA or `subnets get-iam-policy`, since an org `compute.networkAdmin` caller bypasses subnet scoping)* | Create succeeds; no cross-app grant | Subnet-scoped Shared VPC IAM |
| **T4.2** | `gcloud compute ssh vm-op-client --zone=us-east4-a --project=<ON_PREM> --tunnel-through-iap` (repeat for `vm-app1-client`, `vm-app3-client`) | **PASS** | HFWP `3000` (IAP TCP `22`) |
| **T4.3** | `vm-op-client` → `http://<vm-app1-web>:80` and `http://<vm-app2-web>:80` | **PASS** (HTTP 200) | Cross-VPN `src_ip_ranges` on GFWP `30000` / `70000` + `target_secure_tags` + HA VPN |
| **T4.4** | `vm-app1-client` → `http://<vm-app2-web>:80` | **PASS** (HTTP 200) | Cross-NCC `src_secure_tags` (`app1-client` → `app2-webserver`) on GFWP `70000` |
| **T4.5** | `vm-app1-client` → `http://<vm-op-web>:80` *(optional VM)* | **PASS** (HTTP 200) | Cross-VPN `src_ip_ranges` on GFWP `5000` |
| **T4.6** | `vm-op-pupi` → `http://<vm-app1-pupi>:80` *(optional VMs)* | **PASS** (HTTP 200) | Live PUPI (`1.2.x.x/24`) forwarding over HA VPN + NCC `ALL_IPV4_RANGES` |
| **T4.7** | `vm-op-client` → `http://<vm-svcs-web>:80` *(optional VM + temp classic allow rule `tmp-allow-svcs` on `vpc-p-services`)* | **PASS** (HTTP 200) | NCC hybrid spoke `site_to_site_data_transfer` (also plants a blocker for T5.1) |
| **T4.8** | `vm-op-client` → `http://<vm-app2-web-usw1>:80` *(optional VM)* | **PASS** (HTTP 200) | `GLOBAL` dynamic routing across regions (`use4` → `usw1`) |
| **T4.9** | `vm-app3-client` → `http://<vm-app1-web>:80` and `http://<vm-app2-web>:80` | **FAIL** (timeout) | `app3` egress isolation (GFWP `92000`) |
| **T4.10** | `vm-app1-client` → `http://<vm-app3-client>:80` | **FAIL** (timeout) | `app3` ingress isolation (GFWP `90000` / `2000000000`) |
| **T4.11** | Temporarily detach `app1-webserver` tag from `vm-app1-web`, re-test `vm-op-client` → `vm-app1-web:80`, inspect Cloud Logging on `<PROD_HOST>` (`logName:"firewall"`, enabling `logging.googleapis.com` first since it is not enabled by default), then re-attach tag | **FAIL** + deny log referencing `2000000000` (recovers after re-attach) | `target_secure_tags` enforcement + explicit deny logging |
| **T4.12** | From `vm-app1-client`: `curl -sI https://storage.googleapis.com` and `curl -s https://ifconfig.me` | **PASS** | Private Google Access & Cloud NAT egress (no external IP) |
| **T4.13** | Bind `{prefix}-quarantine=quarantine` to `vm-app1-client`, wait ~15–30s, test egress + IAP SSH | **FAIL** (all ingress/egress/IAP blocked) | HFWP `500` / `501` quarantine enforcement |
| **T4.14** | *(Optional)* Inspect `gcloud compute routers get-status` for dual active ECMP paths per link | Both interfaces `Established` | HA VPN dual-tunnel redundancy |

---

## 7. Phase 5 — Run A: Teardown, Blocker Detection & Cleanup

| ID | Step | Command / Action | Expected Result |
| :--- | :--- | :--- | :--- |
| **T5.1** | Teardown dry run with planted blockers | Leave the Phase 4 tagged VMs and `tmp-allow-svcs` classic firewall rule in place (optionally also create 1 reserved static IP or unmanaged static route, then remove manually after). Run `python3 "$SKILL_DIR/scripts/check_teardown.py" --lab-dir "$LAB_ROOT/examples/test-ncc" --stage all [--impersonate-sa <SA_EMAIL>]` | Exit `1`; lists every standalone VM, `tmp-allow-svcs`, and numeric zonal VM Secure Tag bindings (`//compute.googleapis.com/projects/<NUM>/zones/<ZONE>/instances/<ID>`) |
| **T5.2** | Auto-clean standalone blockers | Re-run `check_teardown.py --stage all --clean` (remove any non-cleaned manual static IP/route first) | Detaches zonal VM Secure Tag bindings **before** deleting VMs; deletes VMs and `tmp-allow-svcs`; exits `0` |
| **T5.3** | Stage 2 destroy | `terraform -chdir=.../02-networking plan -destroy -out=tfplan-destroy` → pipe `show -json tfplan-destroy \| summarize_plan.py -` → apply with `trap` removing `tfplan-destroy` | Succeeds cleanly, including `google_tags_tag_value` and `google_tags_tag_key` deletion |
| **T5.4** | Foundation check & Stage 1 destroy | Run `check_teardown.py --lab-dir "$LAB_ROOT/examples/test-ncc" --stage foundation`; then `plan -destroy` → `apply tfplan-destroy` on `01-foundation` | `--stage foundation` exits `0`; all 5 core projects and 8 folders destroy cleanly |
| **T5.5** | State & local cleanup | `gcloud storage rm --recursive "gs://<STATE_BUCKET>/test-ncc/"` and `rm -rf "$LAB_ROOT/examples/test-ncc"` | `git status -s` clean of `test-ncc` and any `tfplan*` files |

---

## 8. Phase 6 — Run B: `examples/vpc-peering` + Custom Regions + `deletion_protection`

Use Run B parameters from Section 2.2 (`topology = vpc-peering`, `lab_name = test-peer`, `prefix = tp1`, `deletion_protection = true` in `02-networking/terraform.tfvars`). Because `examples/vpc-peering/02-networking/variables.tf` intentionally keeps its input list minimal, add `regions = { primary = "us-central1", secondary = "europe-west1" }` directly inside the `module "networking"` block in your copied `examples/test-peer/02-networking/main.tf` (without editing `examples/vpc-peering/`).

| ID | Step | Expected Result |
| :--- | :--- | :--- |
| **T6.1** | `check_prereqs.py --topology vpc-peering --bucket-location us-central1 --prefix tp1` | Exit `0` without requiring `roles/networkconnectivity.admin` |
| **T6.2** | Deploy `01-foundation` → reset `restrictVpnPeerIPs` (if needed) → deploy `02-networking` | `55` foundation + `292` networking creates (with defaults); all 16 HA VPN tunnels create cleanly using compact short codes (`usc1` / `euw1`, max `57` `<= 63` chars) |
| **T6.3** | Tier 1 `verify_deployment.py --retries 3 --retry-delay 30` | Exit `0`: skips NCC, verifies `router-vpn-p-transit-usc1`/`euw1` use `CUSTOM` + `ALL_SUBNETS` + all 30 peered app CIDRs, verifies 6 peerings (`app1`–`app3`) with all 4 custom/public-IP flags `true`, verifies `peerings list-routes` incoming CIDRs, verifies `on-prem` and `services` learn `transit` + `app1`–`app3` (including PUPI) without requiring `on-prem` ↔ `services`, and verifies `router-nat-*-us-central1` / `europe-west1` |
| **T6.4** | Tier 2 `verify_deployment.py --connectivity-tests` | `app1`–`app3` → `on-prem` and `app1` → `services` pass; `on-prem` → `app1`–`app3` (and PUPI) pass when at least one running VM exists in the destination peered VPC, or report `[*]` informational for empty peered VPCs once Tier 1 confirms `peerings list-routes` imported the CIDR; `app1` → `app2` and `on-prem` → `services` pass as **unroutable** (non-transitive); `app3` → `app1`/`app2` drop with `FIREWALL_RULE`; all test resources auto-deleted |
| **T6.5** | Minimal VM spot-check (4 `e2-micro` VMs in `us-central1-a`: `vm-op-client`, `vm-app1-client`, `vm-app1-web`, `vm-app2-web`) | `vm-op-client` → `vm-app1-web` **PASS**; `vm-op-client` → `vm-app2-web` **PASS**; `vm-app1-client` → `vm-app2-web` **FAIL** (non-transitive); IAP SSH **PASS** |
| **T6.6** | `deletion_protection = true` teardown guard | Run `check_teardown.py --stage all`: flags `deletion_protection = true` in `02-networking/terraform.tfvars` plus the 4 tagged VMs. Flip `deletion_protection = false` and run `terraform apply` on `02-networking`. |
| **T6.7** | `--clean` & destroy | Run `check_teardown.py --stage all --clean`, destroy `02-networking` then `01-foundation` via `plan -destroy`, remove `gs://<STATE_BUCKET>/test-peer/` and `examples/test-peer` |

---

## 9. Phase 7 — Optional Edge-Case & Feature-Toggle Checks

| ID | Scenario | Expected Result |
| :--- | :--- | :--- |
| **T7.1** | Disable CGN & PUPI (`enable_*_cgn = false`, `enable_*_pupi = false`) | 28 subnets provisioned; NCC `app1`/`app2` `include_export_ranges = ["ALL_PRIVATE_IPV4_RANGES"]`; `verify_deployment.py` passes |
| **T7.2** | Custom `vpc_mtu = 8896` | Pass `vpc_mtu = 8896` inside `module "networking"` in `02-networking/main.tf` and verify with `verify_deployment.py --expected-mtu 8896` (and confirm `--expected-mtu 1500` fails); if using a wrapper declaring `variable "vpc_mtu"`, `verify_deployment.py` also auto-reads `vpc_mtu` from `02-networking/terraform.tfvars` |
| **T7.3** | Prefix collision guard | While `tn1` is deployed, run `check_prereqs.py --prefix tn1` **without** `--resume` — warns on both `fldr-tn1-network-lab` and TagKeys `tn1-quarantine` / `tn1-workload` |
| **T7.4** | `check_teardown.py` uninitialized state guard | Run `check_teardown.py --stage all` when `02-networking` is uninitialized — exits `1` loudly instead of silently returning empty outputs |
| **T7.5** | Standalone directory invocation | Run `SKILL.md` commands with `LAB_ROOT=.` from inside `ccn-inter-vpc-connectivity/` — all paths resolve cleanly |

---

## 10. Exit Criteria Checklist

- [ ] Phase 1 & 2 offline checks pass (including `pre-commit` on the PR).
- [ ] Run A (`ncc`): Tier 1, Tier 2, core 5-VM matrix (`T4.1`–`T4.4`, `T4.9`–`T4.13`), and `--clean` + full destroy pass with zero orphaned resources.
- [ ] Run B (`vpc-peering` + custom regions): Tier 1, Tier 2 (including non-transitivity), 4-VM spot-check, `deletion_protection` guard, and full destroy pass.
- [ ] Observed live resource counts match [SKILL.md](../.agents/skills/deploy-network-lab/SKILL.md) and [architecture.md](../.agents/skills/deploy-network-lab/references/architecture.md).
- [ ] `git status -s` shows zero `examples/test-*`, zero `tfplan*`/`plan.json`, zero `__pycache__/`, and no modifications outside `reference-architectures/ccn-inter-vpc-connectivity/`.
