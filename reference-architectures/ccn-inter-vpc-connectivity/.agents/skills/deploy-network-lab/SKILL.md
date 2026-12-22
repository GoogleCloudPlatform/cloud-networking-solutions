---
name: deploy-network-lab
description: >-
  Deploys, verifies, tears down, checks prerequisites for, and describes the Google Cloud
  network lab environment (01-foundation and 02-networking) across both Network Connectivity
  Center (NCC) and Hub-and-Spoke VPC Network Peering topologies. Use when the user asks to
  deploy, set up, or spin up a network/NCC/VPC-peering lab; check or validate lab
  prerequisites and IAM permissions; describe the lab architecture or resources; verify
  VPN, BGP, Cloud NAT, NCC spoke, VPC peering, Secure Tag, firewall policy, or reachability
  status; or destroy, tear down, or clean up a deployed lab. Don't use for authoring or
  refactoring Terraform module source code under modules/ or reviewing pull request diffs.
---

# Deploy Network Lab Skill

This skill guides describing the architecture, validating prerequisites, deploying, verifying, and tearing down the two-stage Google Cloud network lab (`01-foundation` and `02-networking`).

> [!IMPORTANT]
> **Global Execution Invariants (Apply to Every Command Below)**
> 1. **Path Placeholders (`<LAB_ROOT>` & `<SKILL_DIR>`)**: Never rely on `cd` or `export` persisting across tool calls, and never assume the workspace root is the standalone lab directory. Resolve `<SKILL_DIR>` to the directory containing this `SKILL.md` (in the `cloud-networking-solutions` monorepo: `reference-architectures/ccn-inter-vpc-connectivity/.agents/skills/deploy-network-lab`) and `<LAB_ROOT>` to the `ccn-inter-vpc-connectivity` directory (`reference-architectures/ccn-inter-vpc-connectivity` from the monorepo root, or `.` when already inside it). Always invoke Terraform with `terraform -chdir="<LAB_ROOT>/examples/{lab_name}/<stage>"` and scripts with `python3 "<SKILL_DIR>/scripts/..."`.
> 2. **Service Account Impersonation Convention**: Throughout this runbook, `[GOOGLE_IMPERSONATE_SERVICE_ACCOUNT={sa_email}]` denotes an inline environment prefix. Include it on **every** `terraform` command (`init`, `plan`, `show`, `apply`, `output`, `destroy`) when impersonating a Service Account, and omit it when running as the current user. Similarly, pass `--impersonate-sa "{sa_email}"` to helper scripts (all three scripts also default to `GOOGLE_IMPERSONATE_SERVICE_ACCOUNT` / `CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT`) and `--impersonate-service-account={sa_email}` to `gcloud` commands.
> 3. **Zero-Touch & Single-Turn Input Collection**: Use any values the user already provided in their prompt directly without re-asking. For missing values, run read-only discovery commands first and ask the user to confirm all missing inputs in **one consolidated turn** (using `ask_question` if available in your harness, or a concise prompt).
> 4. **Safe `{lab_name}` Validation**: Before creating, copying into, or deleting `examples/{lab_name}`, verify `{lab_name}` matches `^[a-z0-9][a-z0-9-]*$`, contains no `/` or `..`, and is **neither** `ncc` **nor** `vpc-peering`.

---

## Describing the Lab Code

When the user asks to "describe this code" or "describe the network lab":
1. Read [references/architecture.md](references/architecture.md) for the complete stage breakdown, firewall/tag rule counts (`55` foundation resources; `296` NCC or `292` VPC Peering networking resources with defaults enabled), routing behavior (including `vpc-peering` non-transitivity and PUPI), IAM matrix, and 7-step lifecycle summary.
2. Consult `<LAB_ROOT>/README.md`, `<LAB_ROOT>/modules/foundation/README.md`, or `<LAB_ROOT>/modules/networking/README.md` if the user asks for specific subnet CIDRs, BGP session IPs, or firewall rule priorities.
3. Present a structured summary covering: (1) Two-Stage Architecture (`01-foundation` & `02-networking`), (2) Deployment Workflow, and (3) Provisioned Resources.

---

## Standalone Prerequisite Check

When the user asks to "check prerequisites", "check prereqs", or validate readiness before deploying:

1. **Auto-Discover Candidate Defaults** *(lists **all** accessible organizations instead of silently picking the first)*:
   ```bash
   ACTIVE_PROJECT=$(gcloud config get-value project 2>/dev/null)
   DISCOVERED_BILLING_ID=$(gcloud billing projects describe "$ACTIVE_PROJECT" --format="value(billingAccountName)" 2>/dev/null | sed 's|billingAccounts/||')
   echo "project=${ACTIVE_PROJECT} billing=${DISCOVERED_BILLING_ID}"
   echo "organizations:"
   gcloud organizations list --format="table[no-heading](name.basename(),displayName)" 2>/dev/null
   ```

2. **Confirm Missing Inputs in One Turn**:
   Ask the user to confirm or provide any unspecified values:
   - **Topology**: `ncc` (default) or `vpc-peering`.
   - **Seed Project ID** (for hosting the GCS state bucket): Suggest `{ACTIVE_PROJECT}`.
   - **Primary / Secondary Regions** *(optional)*: Defaults to `us-east4` / `us-west1` (also sets `--bucket-location` to `{primary_region}`).
   - **Organization ID**: Suggest the matching org ID from the full list above (explicitly ask the user to choose if multiple orgs were returned).
   - **Billing Account ID**: Suggest `{DISCOVERED_BILLING_ID}`.
   - **Naming Prefix** *(optional)*: Must match `^[a-z0-9]{1,7}$` (defaults to `ncc` or `peer`).
   - **Execution Identity**: Current authenticated user, or Service Account email (`{sa_email}`) for impersonation.
   - **GCS State Bucket** *(optional)*: Bare bucket name without object prefix (e.g., `{seed_project}-tfstate`).

3. **Run [check_prereqs.py](scripts/check_prereqs.py)**:
   ```bash
   python3 "<SKILL_DIR>/scripts/check_prereqs.py" \
     --topology "{topology}" \
     --project "{seed_project}" \
     --org-id "{organization_id}" \
     --billing-account "{billing_account_id}" \
     --bucket-location "{primary_region}" \
     [--prefix "{prefix}"] \
     [--impersonate-sa "{sa_email}"] \
     [--state-bucket "{bucket_name}"]
   ```
   The script validates: Terraform `>= 1.9.0`, `gcloud` CLI + ADC (including `gcloud` vs. ADC account mismatch warning when not impersonating), CLI **and** ADC Service Account impersonation (with `X-Goog-User-Project` and error-specific hints, stopping immediately on failure), seed project `ACTIVE` state, ID formats (`org_id`, `billing_account_id`, bare `state_bucket`), effective Org Policies (`compute.restrictVpnPeerIPs`, `compute.restrictSharedVpcHostProjects`, `compute.restrictVpcPeering`), topology-specific Organization IAM roles (ignoring conditional bindings, testing `resourcemanager.hierarchyNodes.createTagBinding` for `tagUser` and `compute.subnetworks.setIamPolicy` for `xpnAdmin`, gracefully handling per-permission `testIamPermissions` probing, and treating `roles/orgpolicy.policyAdmin` as required only when `compute.restrictVpnPeerIPs` is restricted), `prefix` format + folder & org TagKey (`{prefix}-quarantine`, `{prefix}-workload`) collisions, Billing Account `OPEN` status + `billing.resourceAssociations.create`, and GCS bucket read/write/delete (`storage.objects.get/create/delete`) + UBLA/PAP/versioning notes.

4. **Present Readiness Report & Remediations**:
   Summarize `PASS`/`WARNING`/`FAIL` results and include the exact copy-pasteable `gcloud` remediation commands output by `check_prereqs.py` for any failures (including early exits). **Do not** create lab directories or Terraform resources during a standalone prerequisite check.

---

## Deployment Workflow

### 1. Discover Defaults, Confirm Inputs & Validate Prerequisites
1. Run the auto-discovery snippet from **Standalone Prerequisite Check (Step 1)** and inspect required Terraform variables via [find_vars.py](scripts/find_vars.py) for the selected `{topology}`:
   ```bash
   python3 "<SKILL_DIR>/scripts/find_vars.py" \
     "<LAB_ROOT>/examples/{topology}/01-foundation/variables.tf" \
     "<LAB_ROOT>/examples/{topology}/02-networking/variables.tf"
   ```
2. In **a single consolidated turn**, confirm any missing parameters with the user:
   - **`{topology}`**: `ncc` (`examples/ncc`, default) or `vpc-peering` (`examples/vpc-peering`).
   - **`{lab_name}`**: Local workspace folder under `<LAB_ROOT>/examples/` matching `^[a-z0-9][a-z0-9-]*$` (e.g., `nwklab` or `peeringlab`; never `ncc`, `vpc-peering`, or paths containing `/` or `..`).
   - **`{prefix}`**: **1–7 lowercase alphanumeric characters (`^[a-z0-9]{1,7}$`), no hyphens** (defaults to `ncc` for `examples/ncc` and `peer` for `examples/vpc-peering`). Choose a distinct prefix per lab so `fldr-{prefix}-network-lab` and `{prefix}-quarantine` / `{prefix}-workload` TagKeys do not collide.
   - **`{organization_id}`** and **`{billing_account_id}`** (stripped of `organizations/` and `billingAccounts/`).
   - **`{seed_project}`** and **`{bucket_name}`** (bare bucket name without prefix; suggest `{seed_project}-tfstate` or `nwklab-tfstate-{random_suffix}`).
   - **Regions** *(optional)*: `{primary_region}` / `{secondary_region}` (defaults to `us-east4` / `us-west1`).
   - **`deletion_protection`** *(optional)*: `false` (default) or `true` (sets `deletion_policy = "PREVENT"` on lab projects; must be flipped back to `false` and applied before destroy).
   - **Execution Identity**: Current user vs. Service Account impersonation (`{sa_email}`). If impersonation is chosen, `{sa_email}` is mandatory before proceeding.
3. Run [check_prereqs.py](scripts/check_prereqs.py) (omit `--state-bucket` only if the bucket will be created in Step 2, or pass `--resume` if resuming an existing lab):
   ```bash
   python3 "<SKILL_DIR>/scripts/check_prereqs.py" \
     --topology "{topology}" \
     --project "{seed_project}" \
     --org-id "{organization_id}" \
     --billing-account "{billing_account_id}" \
     --bucket-location "{primary_region}" \
     --prefix "{prefix}" \
     [--impersonate-sa "{sa_email}"] \
     [--state-bucket "{bucket_name}"] \
     [--resume]
   ```
   Stop and help the user resolve any critical `FAIL` items (other than a not-yet-created state bucket, which Step 2 creates) before continuing.

### 2. Initialize Lab Directory & Remote State Bucket
1. Ensure the GCS state bucket exists without masking auth/network/collision errors (create **only** when `describe` reports the bucket does not exist, using `--location={primary_region}`, `--uniform-bucket-level-access`, `--public-access-prevention`, and `--versioning`):
   ```bash
   DESCRIBE_ERR=$(gcloud storage buckets describe "gs://{bucket_name}" --project="{seed_project}" 2>&1 >/dev/null) || {
     if echo "$DESCRIBE_ERR" | grep -qiE "not found|not_found|does not exist|404"; then
       gcloud storage buckets create "gs://{bucket_name}" \
         --project="{seed_project}" \
         --location="{primary_region}" \
         --uniform-bucket-level-access \
         --public-access-prevention \
         --versioning
     else
       echo "Bucket describe failed (not a 404): $DESCRIBE_ERR" >&2
       exit 1
     fi
   }
   ```
   If using Service Account impersonation (`{sa_email}`), grant bucket state permissions **only** when `describe` fails with a permission error (not network/404 errors):
   ```bash
   SA_ERR=$(gcloud storage buckets describe "gs://{bucket_name}" --impersonate-service-account="{sa_email}" 2>&1 >/dev/null) || {
     if echo "$SA_ERR" | grep -qiE "permission_denied|403|does not have storage\.buckets\.get"; then
       gcloud storage buckets add-iam-policy-binding "gs://{bucket_name}" --member="serviceAccount:{sa_email}" --role="roles/storage.legacyBucketReader"
       gcloud storage buckets add-iam-policy-binding "gs://{bucket_name}" --member="serviceAccount:{sa_email}" --role="roles/storage.objectAdmin"
     else
       echo "SA bucket describe failed: $SA_ERR" >&2
       exit 1
     fi
   }
   ```
2. Validate `{lab_name}` and copy the chosen template (`examples/ncc` or `examples/vpc-peering`) into `<LAB_ROOT>/examples/{lab_name}`:
   - **New lab**:
     ```bash
     LAB_NAME="{lab_name}"
     if [[ ! "$LAB_NAME" =~ ^[a-z0-9][a-z0-9-]*$ || "$LAB_NAME" == "ncc" || "$LAB_NAME" == "vpc-peering" ]]; then
       echo "Invalid lab_name: $LAB_NAME" >&2; exit 1
     fi
     mkdir -p "<LAB_ROOT>/examples/$LAB_NAME" && cp -r "<LAB_ROOT>/examples/{topology}/." "<LAB_ROOT>/examples/$LAB_NAME/"
     ```
   - **Smart Resume** (if `<LAB_ROOT>/examples/{lab_name}` already exists): Ensure `backend.tf` and `terraform.tfvars` match in both stages, run `[GOOGLE_IMPERSONATE_SERVICE_ACCOUNT={sa_email}] terraform -chdir="<LAB_ROOT>/examples/{lab_name}/01-foundation" init`, and check with `plan -detailed-exitcode`:
     ```bash
     [GOOGLE_IMPERSONATE_SERVICE_ACCOUNT={sa_email}] terraform -chdir="<LAB_ROOT>/examples/{lab_name}/01-foundation" plan -detailed-exitcode
     ```
     Skip Step 3 **only** if exit code is `0` (no drift or partially applied resources). If exit code is `2`, proceed through Step 3 to complete remaining changes; if exit code is `1`, investigate the error.
3. Update `backend.tf` in **both** stages with `{bucket_name}` and lab-namespaced state prefixes:
   - `<LAB_ROOT>/examples/{lab_name}/01-foundation/backend.tf` -> `bucket = "{bucket_name}"`, `prefix = "{lab_name}/foundation"`
   - `<LAB_ROOT>/examples/{lab_name}/02-networking/backend.tf` -> `bucket = "{bucket_name}"`, `prefix = "{lab_name}/networking"`
4. Write matching `terraform.tfvars` files in **both** `<LAB_ROOT>/examples/{lab_name}/01-foundation/` and `<LAB_ROOT>/examples/{lab_name}/02-networking/`:
   > [!WARNING]
   > `prefix` **must be identical** in both stages because `02-networking` discovers `01-foundation` folders via `fldr-${var.prefix}-*`.
   ```hcl
   organization_id     = "{organization_id}"
   billing_account_id  = "{billing_account_id}"
   prefix              = "{prefix}"
   deletion_protection = false # Set true only if you want deletion_policy = "PREVENT"
   ```
   If overriding the default `us-east4` / `us-west1` regions, do **not** put `regions` in `02-networking/terraform.tfvars` (the minimal `examples/{topology}/02-networking/variables.tf` templates do not declare it, so Terraform would ignore it). Instead, add `regions` directly inside the `module "networking"` block in your copied `<LAB_ROOT>/examples/{lab_name}/02-networking/main.tf` (without editing the template under `examples/ncc/` or `examples/vpc-peering/`):
   ```hcl
   regions = {
     primary   = "{primary_region}"
     secondary = "{secondary_region}"
   }
   ```

### 3. Deploy Stage 1 (`01-foundation`)
1. Initialize, plan, and pipe the JSON plan directly to [summarize_plan.py](scripts/summarize_plan.py) via stdin (`-`) so plaintext plan JSON is never written to disk:
   ```bash
   [GOOGLE_IMPERSONATE_SERVICE_ACCOUNT={sa_email}] terraform -chdir="<LAB_ROOT>/examples/{lab_name}/01-foundation" init
   [GOOGLE_IMPERSONATE_SERVICE_ACCOUNT={sa_email}] terraform -chdir="<LAB_ROOT>/examples/{lab_name}/01-foundation" plan -out=tfplan
   [GOOGLE_IMPERSONATE_SERVICE_ACCOUNT={sa_email}] terraform -chdir="<LAB_ROOT>/examples/{lab_name}/01-foundation" show -json tfplan | \
     python3 "<SKILL_DIR>/scripts/summarize_plan.py" --fail-on-destructive -
   ```
2. **Safety Gate**: Verify `summarize_plan.py` reports expected creations (`55` resources) and exits `0` (exit code `2` indicates planned `DELETE`/`REPLACE` actions — pause and confirm with the user before applying, and delete `tfplan` if aborting).
3. Apply the saved plan (always removing `tfplan` on exit/failure) and capture `{numeric_folder_id}`:
   ```bash
   trap 'rm -f "<LAB_ROOT>/examples/{lab_name}/01-foundation/tfplan"' EXIT
   [GOOGLE_IMPERSONATE_SERVICE_ACCOUNT={sa_email}] terraform -chdir="<LAB_ROOT>/examples/{lab_name}/01-foundation" apply tfplan
   [GOOGLE_IMPERSONATE_SERVICE_ACCOUNT={sa_email}] terraform -chdir="<LAB_ROOT>/examples/{lab_name}/01-foundation" output -raw base_folder_id | sed 's|folders/||'
   ```

### 4. Check & Reset `compute.restrictVpnPeerIPs` Organization Policy
HA VPN tunnels in `02-networking` fail with `412 Precondition Failed` if the organization restricts VPN peer IPs on the lab folder.
1. Inspect the effective policy on `{numeric_folder_id}` (**do not** run the `org_policy_reset_command` Terraform output verbatim when impersonating without appending `--impersonate-service-account={sa_email}`):
   ```bash
   gcloud org-policies describe compute.restrictVpnPeerIPs --folder="{numeric_folder_id}" --effective --format="json" [--impersonate-service-account="{sa_email}"]
   ```
2. **Conditional Reset & Propagation**:
   - **If the effective policy already has `allowAll: true`**: Skip the reset and proceed immediately to Step 5.
   - **If the effective policy restricts peer IPs (`denyAll` or `values` list)**: Reset it to the Google-managed default (`allowAll: true`) on the folder and verify:
     ```bash
     gcloud org-policies reset compute.restrictVpnPeerIPs --folder="{numeric_folder_id}" [--impersonate-service-account="{sa_email}"]
     gcloud org-policies describe compute.restrictVpnPeerIPs --folder="{numeric_folder_id}" --effective --format="json" [--impersonate-service-account="{sa_email}"]
     ```
   - *(Propagation note: Avoid blocking shells with `sleep 45`. Org policy changes typically propagate in 30–60 seconds but can take up to 15 minutes to be fully enforced; use your harness's timer/schedule tool or rely on the Step 5 retry if `apply` hits `412 Precondition Failed`.)*

### 5. Deploy Stage 2 (`02-networking`)
1. Initialize, plan, and summarize via stdin (`-`) so generated VPN `shared_secret` values are **never** written to a plaintext `plan.json` file:
   ```bash
   [GOOGLE_IMPERSONATE_SERVICE_ACCOUNT={sa_email}] terraform -chdir="<LAB_ROOT>/examples/{lab_name}/02-networking" init
   [GOOGLE_IMPERSONATE_SERVICE_ACCOUNT={sa_email}] terraform -chdir="<LAB_ROOT>/examples/{lab_name}/02-networking" plan -out=tfplan
   [GOOGLE_IMPERSONATE_SERVICE_ACCOUNT={sa_email}] terraform -chdir="<LAB_ROOT>/examples/{lab_name}/02-networking" show -json tfplan | \
     python3 "<SKILL_DIR>/scripts/summarize_plan.py" --fail-on-destructive -
   ```
2. **Safety Gate**: Confirm expected creations (`296` resources for `ncc` or `292` resources for `vpc-peering` with default CGN/PUPI enabled, reflecting `app3` and 60 subnet-scoped `roles/compute.networkUser` IAM bindings) and exit code `0` (if exit code `2`, pause for user confirmation; if aborting, delete `tfplan` immediately).
3. Apply `tfplan` while ensuring `tfplan` is removed whether `apply` succeeds or fails:
   ```bash
   trap 'rm -f "<LAB_ROOT>/examples/{lab_name}/02-networking/tfplan"' EXIT
   [GOOGLE_IMPERSONATE_SERVICE_ACCOUNT={sa_email}] terraform -chdir="<LAB_ROOT>/examples/{lab_name}/02-networking" apply tfplan
   ```
   > [!TIP]
   > **Handling Partial-Apply Transient Errors**: If `apply` hits a transient Cloud Router BGP concurrency error (`resourceNotReady`) or delayed Org Policy cache (`restrictVpnPeerIPs`), re-run `plan -out=tfplan` -> `show -json tfplan | summarize_plan.py --fail-on-destructive -` -> `apply tfplan` after a short wait (never re-apply a stale `tfplan`).

---

## Verifying the Deployment

*(If invoked standalone in a new session, list subdirectories under `<LAB_ROOT>/examples/` excluding `ncc` and `vpc-peering` to identify `{lab_name}`, and confirm if SA impersonation is needed.)*

Run [verify_deployment.py](scripts/verify_deployment.py) with `--retries` (retries skip already-passing checks):
```bash
python3 "<SKILL_DIR>/scripts/verify_deployment.py" \
  --lab-dir "<LAB_ROOT>/examples/{lab_name}" \
  --retries 3 \
  --retry-delay 30 \
  [--expected-mtu 1500] \
  [--connectivity-tests] \
  [--connectivity-test-project "{project_id}"] \
  [--impersonate-sa "{sa_email}"]
```

*(Pass `--expected-mtu` explicitly if you overrode `vpc_mtu` directly inside `module "networking"` in `02-networking/main.tf`; without the flag, `verify_deployment.py` reads `vpc_mtu` only from `02-networking/terraform.tfvars` / `*.auto.tfvars`, defaulting to `1500`.)*

### Tier 1 (Default — Control Plane & Routing Table Checks, Zero Extra Cost)
- **`01-foundation`**: 8 `ACTIVE` folders, 5 `ACTIVE` core projects with billing enabled and all 5 required APIs active, `prod-host` and `dev-host` configured as Shared VPC `HOST`.
- **Org Policy**: Effective `compute.restrictVpnPeerIPs` on the L1 folder allows all peer IPs.
- **VPCs & Subnets**: All 6 VPCs (`GLOBAL`, custom-mode, expected MTU, `BEFORE_CLASSIC_FIREWALL`) and all output subnets exist in their expected regions/VPCs with Private Google Access enabled on standard subnets.
- **Service Projects & IAM**: `app1`–`app3` are `ACTIVE`, attached to `prod-host`, have 4 required APIs enabled, and hold subnet-scoped `roles/compute.networkUser` on every standard subnet in their VPC.
- **HA VPN & BGP**: All 8 HA VPN gateways (2 interfaces each); all 16 exact VPN tunnels `ESTABLISHED` with IKEv2 and 2 tunnels/gateway; all 6 exact BGP routers with expected ASNs, peer counts (`4` on transit, `2` on on-prem/services), `CUSTOM` + `ALL_SUBNETS` + peered spoke CIDRs on transit routers in `vpc-peering` mode, and full learned BGP prefix matrix (including PUPI when enabled).
- **Cloud NAT**: All 12 `router-nat-*` routers and NAT gateways configured and reporting `minExtraNatIpsNeeded == 0`.
- **Inter-VPC Connectivity**:
  - **`ncc`**: Hub `presetTopology=MESH` and `exportPsc=true`, `default` group `autoAcceptProjects`, all 4 VPC spokes (`includeExportRanges`) and 4 exact hybrid spokes (`siteToSiteDataTransfer=true`, `includeImportRanges=["ALL_IPV4_RANGES"]`) `ACTIVE` via `hubs list-spokes --view=detailed`, plus hub route table contents.
  - **`vpc-peering`**: All 3 spoke pairs (`app1`–`app3`, 6 peerings) `ACTIVE` with `exportCustomRoutes`, `importCustomRoutes`, `exportSubnetRoutesWithPublicIp`, and `importSubnetRoutesWithPublicIp` enabled, plus incoming peering routes verified via `peerings list-routes`.
- **Secure Tags & Firewalls**: 2 `GCE_FIREWALL` TagKeys (`organization=auto` or the resolved numeric parent organization ID returned by Cloud Resource Manager) + 9 TagValues; L1 HFWP attached with 9 expected rules; all 6 GFWPs attached to their exact target VPCs with expected rule counts (13 default) and cross-VPN `srcIpRanges` on rules `5000`/`30000`/`70000`/`90000`; and `get-effective-firewalls` active on all 6 VPCs.

### Tier 2 (Optional — `--connectivity-tests`)
- Uses Network Management API Connectivity Tests (requires `networkmanagement.googleapis.com` enabled and `roles/networkmanagement.admin` on the test project, defaulting to `prod-transit`).
- Verifies routing with `--bypass-firewall-checks` (since ingress allow rules target `*-webserver` Secure Tags that unassigned IPs lack), including `on-prem` ↔ `app1`–`app3`, `app1` → `services`, `on-prem` PUPI → `app1` PUPI, `app1` → `app2` & `on-prem` → `services` (`routable` in `ncc`, `unroutable` in `vpc-peering`), and verifies `app3` egress isolation (`92000`) **without** bypassing firewalls. In `vpc-peering` mode, Connectivity Tests omits `PEERING_SUBNET` routes for destination peered VPCs with zero running VMs; when a probe crosses HA VPN into `vpc-p-transit` and drops on transit's default internet route, `verify_deployment.py` logs it as informational (`[*]`) only after confirming Tier 1 imported the CIDR into transit via `peerings list-routes` and the destination VPC has zero running VMs (otherwise it fails). All temporary tests are deleted in a `finally` block.
- For packet-level data-plane verification (including `target_secure_tags` ingress rules and `quarantine`), optionally deploy tagged ephemeral test VMs and delete them with `check_teardown.py --clean` before teardown. For the full reusable regression and tagged-VM data-plane test plan, see [docs/testing.md](../../../docs/testing.md).

---

## Tearing Down (Cleanup)

*(If invoked standalone in a new session, identify `<LAB_ROOT>/examples/{lab_name}` and confirm with the user before destroying any infrastructure.)*

1. **Check `deletion_protection` & Scan for Teardown Blockers** with [check_teardown.py](scripts/check_teardown.py) (`--stage` supports `all` [default], `networking`, or `foundation`; pass `--allow-missing-networking-state` only if `02-networking` state is intentionally gone):
   ```bash
   python3 "<SKILL_DIR>/scripts/check_teardown.py" \
     --lab-dir "<LAB_ROOT>/examples/{lab_name}" \
     --stage all \
     [--impersonate-sa "{sa_email}"]
   ```
   The scanner checks: `deletion_protection = true` in `tfvars`, Secure Tag bindings on folders, numeric projects, numeric VPCs, regional subnets, and zonal VMs (**before** deleting VMs), standalone VMs vs. MIG/GKE-managed VMs (and MIGs/GKE clusters), classic firewall rules, forwarding rules / PSC endpoints, unmanaged `ACTIVE` **and** `INACTIVE` VPC/PSA peerings, static & policy-based routes (skipping GCP-managed local, peering, `nextHopHub` NCC, and default internet gateway routes), unmanaged NCC spokes, PSC service attachments, static IPs (skipping `NAT_AUTO` Cloud NAT IPs), LB backend services/NEGs/HTTP(S) proxies, extra GFWP policies/associations, private Cloud DNS zones, project liens (using numeric project numbers and skipping the Shared VPC host lien with `origin in ("xpn.googleapis.com", "compute.googleapis.com")`), extra Shared VPC attachments, and unmanaged active projects & subfolders (confirming unexpected `ACTIVE` projects via strongly-consistent `gcloud projects describe` so stale `DELETE_REQUESTED` search-index entries are ignored).
   - If `deletion_protection = true` is reported, set it to `false` in `terraform.tfvars` and run `terraform apply` on the affected stage(s) before destroying.
   - If standalone blockers are reported, ask the user before running `--clean` (note `--clean` skips MIG/GKE-owned VMs; delete those MIGs/clusters manually first):
     ```bash
     python3 "<SKILL_DIR>/scripts/check_teardown.py" \
       --lab-dir "<LAB_ROOT>/examples/{lab_name}" \
       --stage all \
       --clean \
       [--impersonate-sa "{sa_email}"]
     ```
2. **Plan & Destroy Stages in Reverse Order** (`02-networking` first, then `01-foundation`):
   Preview the destroy plan first, confirm with the user, and then run `destroy`:
   ```bash
   [GOOGLE_IMPERSONATE_SERVICE_ACCOUNT={sa_email}] terraform -chdir="<LAB_ROOT>/examples/{lab_name}/02-networking" plan -destroy -out=tfplan-destroy
   [GOOGLE_IMPERSONATE_SERVICE_ACCOUNT={sa_email}] terraform -chdir="<LAB_ROOT>/examples/{lab_name}/02-networking" show -json tfplan-destroy | \
     python3 "<SKILL_DIR>/scripts/summarize_plan.py" -
   ```
   After user confirmation (and cleaning up `tfplan-destroy` on exit):
   ```bash
   trap 'rm -f "<LAB_ROOT>/examples/{lab_name}/02-networking/tfplan-destroy"' EXIT
   [GOOGLE_IMPERSONATE_SERVICE_ACCOUNT={sa_email}] terraform -chdir="<LAB_ROOT>/examples/{lab_name}/02-networking" apply tfplan-destroy
   ```
   *(If `02-networking` destroy hits a transient Cloud Router `resourceNotReady` error while detaching BGP peers concurrently, regenerate `tfplan-destroy` and re-apply.)*
   Once `02-networking` succeeds, repeat for `01-foundation`:
   ```bash
   [GOOGLE_IMPERSONATE_SERVICE_ACCOUNT={sa_email}] terraform -chdir="<LAB_ROOT>/examples/{lab_name}/01-foundation" plan -destroy -out=tfplan-destroy
   [GOOGLE_IMPERSONATE_SERVICE_ACCOUNT={sa_email}] terraform -chdir="<LAB_ROOT>/examples/{lab_name}/01-foundation" show -json tfplan-destroy | \
     python3 "<SKILL_DIR>/scripts/summarize_plan.py" -
   ```
   After user confirmation:
   ```bash
   trap 'rm -f "<LAB_ROOT>/examples/{lab_name}/01-foundation/tfplan-destroy"' EXIT
   [GOOGLE_IMPERSONATE_SERVICE_ACCOUNT={sa_email}] terraform -chdir="<LAB_ROOT>/examples/{lab_name}/01-foundation" apply tfplan-destroy
   ```
3. **Optional State & Workspace Cleanup** (ask the user first):
   - Remove only this lab's state prefix (safe when sharing a state bucket across labs):
     ```bash
     gcloud storage rm --recursive "gs://{bucket_name}/{lab_name}/" [--impersonate-service-account="{sa_email}"]
     ```
   - Or remove the entire bucket if dedicated solely to this lab:
     ```bash
     gcloud storage rm --recursive "gs://{bucket_name}" [--impersonate-service-account="{sa_email}"]
     ```
   - Remove the local lab directory after re-checking `{lab_name}`:
     ```bash
     LAB_NAME="{lab_name}"
     if [[ "$LAB_NAME" =~ ^[a-z0-9][a-z0-9-]*$ && "$LAB_NAME" != "ncc" && "$LAB_NAME" != "vpc-peering" ]]; then
       rm -rf "<LAB_ROOT>/examples/$LAB_NAME"
     fi
     ```
