# Network Lab Architecture & Resource Reference

Load this reference when the user asks to **describe the code**, **explain the network lab architecture**, or review the **resource inventory and IAM requirements** in detail. Combine this summary with the authoritative tables in `<LAB_ROOT>/README.md`, `<LAB_ROOT>/modules/foundation/README.md`, and `<LAB_ROOT>/modules/networking/README.md` (where `<LAB_ROOT>` is `reference-architectures/ccn-inter-vpc-connectivity`).

## 1. Two-Stage Architecture Overview

- **`01-foundation`**: Provisions the 3-level Landing Zone folder hierarchy (**8 folders**: `fldr-{prefix}-network-lab` at L1, 3 L2 environment folders, and 4 L3 folders), creates the 5 foundational projects (`on-prem`, `prod-host`, `prod-transit`, `dev-host`, `dev-transit` — each suffixed with a random 4-hex ID), links Cloud Billing, activates 5 required Google Cloud APIs per project, enables Shared VPC host mode on `prod-host` and `dev-host`, and exposes optional `deletion_protection` (default `false`).
- **`02-networking`**: Dynamically discovers `01-foundation` folders and projects via `data` sources (matching `fldr-${var.prefix}-*` and `labels.purpose=network-lab`) and deploys the multi-region topology parameterized by `var.regions` (defaults: `us-east4` / `us-west1`, with optional `primary_short` / `secondary_short` 1–7 char codes for resource naming):
  - **3 Production Service Projects** (`prj-{prefix}-p-svc-app-01`, `prj-{prefix}-p-svc-app-02`, `prj-{prefix}-p-svc-app-03`) attached to the Prod Shared VPC Host project, with subnet-scoped `roles/compute.networkUser` IAM bindings granted on each app VPC's standard subnets (30 standard subnets total by default: 14 in `app1`, 14 in `app2`, 2 in `app3`).
  - **6 VPC Networks** (`vpc-on-prem`, `vpc-p-transit`, `vpc-p-services`, `vpc-p-svpc-app-01`, `vpc-p-svpc-app-02`, `vpc-p-svpc-app-03`) in custom mode, `GLOBAL` dynamic routing, configurable `vpc_mtu` (default `1500`), and `BEFORE_CLASSIC_FIREWALL` policy enforcement order.
  - **52 Subnets** across the two configured regions (28 base, `REGIONAL_MANAGED_PROXY`, and `PRIVATE_SERVICE_CONNECT` subnets + 24 optional CGN `100.64.x.x/24` and PUPI `1.2.x.x/24` subnets enabled by default; Private Google Access enabled on all 46 standard VM subnets, including explicit `purpose = "PRIVATE"`).
  - **Hybrid Connectivity**: 8 HA VPN Gateways, 16 HA VPN Tunnels (IKEv2), and 6 dedicated BGP Cloud Routers (`router-vpn-*`, `ASN 65001` On-Prem ↔ `ASN 65002` Transit ↔ `ASN 65003` Services). In `vpc-peering` mode, `transit` routers switch to `advertise_mode = "CUSTOM"` with `advertised_groups = ["ALL_SUBNETS"]` plus custom `advertised_ip_ranges` for all 30 peered `app1`–`app3` standard subnets.
  - **Outbound Egress**: 12 regional Cloud NAT Gateways on 12 dedicated NAT Cloud Routers named `router-nat-<vpc_name>-<region>` (`ALL_SUBNETWORKS_ALL_IP_RANGES`, `min_ports_per_vm = 4096`, `ERRORS_ONLY` logging).
  - **Mutually Exclusive Inter-VPC Connectivity**:
    - **Option A — NCC Hub & Spokes (`examples/ncc`, `enable_ncc = true`)**: 1 NCC Hub (`ncc-hub-prod`) in `MESH` preset topology (`export_psc = true`, `default` group auto-accepting `prod-host` and `prod-transit` spokes) with **8 Spokes** (4 Hybrid VPN spokes with `site_to_site_data_transfer = true` and `include_import_ranges = ["ALL_IPV4_RANGES"]` + 4 VPC spokes: `transit`, `app1`, `app2`, `app3`). `app1` and `app2` set `include_export_ranges = ["ALL_IPV4_RANGES"]` when their PUPI subnets are enabled (otherwise `["ALL_PRIVATE_IPV4_RANGES"]`).
    - **Option B — Hub-and-Spoke VPC Network Peering (`examples/vpc-peering`, `enable_vpc_peering = true`)**: **6 VPC Network Peerings** (`vpc-p-transit` ↔ `app1`, `app2`, `app3`) with `export_custom_routes = true`, `import_custom_routes = true`, `export_subnet_routes_with_public_ip = true`, and `import_subnet_routes_with_public_ip = true`. Combined with the `transit` router's `CUSTOM` BGP advertisements, `on-prem` and `services` reach `app1`–`app3` bidirectionally. **Non-transitivity limitation**: `on-prem` ↔ `services` and `app1` ↔ `app2` ↔ `app3` are **not** transitively routable in VPC Peering mode — use `examples/ncc` when those paths are required.
  - **Layered Firewall Policies & Secure Tags**:
    - **2 Organization-Scoped `GCE_FIREWALL` Tag Keys** (`{prefix}-quarantine`, `{prefix}-workload`, `purpose_data = { organization = "auto" }`) and **9 Tag Values** (`quarantine`, `on-prem-webserver`, `on-prem-client`, `app1-webserver`, `app1-client`, `app2-webserver`, `app2-client`, `app3-webserver`, `app3-client`).
    - **1 Hierarchical Firewall Policy** (`hfwp-{prefix}-network-lab`) attached to `fldr-{prefix}-network-lab` (**9 rules**: quarantine ingress/egress `500`/`501`, Google LB/NLB proxy & health check ingress `1000`/`2000`, IAP SSH/RDP `3000`, and Geo/Threat-Intel ingress/egress blocks `3100`–`3400`).
    - **6 Global Network Firewall Policies** (`gfwp-<vpc_name>`, one per VPC, **13 rules total** by default: 1 in `on_prem`, 3 in `prod_transit`, 0 in `prod_services`, 2 in `prod_app1`, 3 in `prod_app2`, and 4 in `prod_app3` isolating `app3` inside the mesh). Cross-VPN ingress rules (`5000`, `30000`, `70000`, `90000`) use `src_ip_ranges` (alongside intra-VPC/peered/NCC `src_secure_tags`) because Cloud NGFW `src_secure_tags` do not match across HA VPN tunnels.

## 2. Resource Counts by Stage & Topology

| Stage / Example | Resource Count *(defaults)* | Key Outputs |
| :--- | :--- | :--- |
| **`01-foundation`** | **55 resources** | `base_folder_id`, `level2_folder_ids`, `prod_level3_folder_ids`, `dev_level3_folder_ids`, `on_prem_project_id`, `prod_project_ids`, `dev_project_ids`, `org_policy_reset_command` |
| **`02-networking` (`examples/ncc`)** | **296 resources** *(1 NCC hub, 1 group, 8 spokes)* | `on_prem_vpc_network_name`, `prod_vpc_names`, `vpc_self_links`, `subnets`, `prod_service_project_ids`, `project_ids`, `vpn_routers`, `vpn_gateways`, `vpn_tunnels` *(sensitive)*, `cloud_nat_routers`, `ncc_hub_id`, `ncc_vpc_spokes`, `ncc_hybrid_spokes`, `vpc_peerings`, `hierarchical_firewall_policy_id`, `network_firewall_policies`, `network_firewall_policy_ids`, `firewall_secure_tag_keys`, `firewall_secure_tags` |
| **`02-networking` (`examples/vpc-peering`)** | **292 resources** *(6 VPC peerings, 0 NCC resources)* | Same outputs as above, with `vpc_peerings` populated, `ncc_hub_id = null`, and `ncc_vpc_spokes` / `ncc_hybrid_spokes` empty |

## 3. Required Organization, Billing & Bucket IAM Roles

| Scope | Role | Required For |
| :--- | :--- | :--- |
| Organization | `roles/resourcemanager.folderAdmin` | Creating L1–L3 folders |
| Organization | `roles/resourcemanager.projectCreator` | Provisioning foundational and service projects |
| Organization | `roles/resourcemanager.projectDeleter` | Destroying lab projects during teardown |
| Organization | `roles/compute.xpnAdmin` | Enabling Shared VPC host projects, attaching service projects, and granting subnet-scoped `roles/compute.networkUser` |
| Organization | `roles/compute.networkAdmin` | Managing VPCs, subnets, HA VPNs, Cloud Routers/NATs, peerings, and Global Network Firewall Policies |
| Organization | `roles/compute.orgSecurityPolicyAdmin` | Creating Hierarchical Firewall Policy and rules |
| Organization | `roles/compute.orgSecurityResourceAdmin` | Associating Hierarchical Firewall Policy with L1 folder |
| Organization | `roles/resourcemanager.tagAdmin` | Creating org-scoped `GCE_FIREWALL` TagKeys and TagValues |
| Organization | `roles/resourcemanager.tagUser` | Binding/referencing `GCE_FIREWALL` Secure Tags across policies and workloads |
| Organization | `roles/networkconnectivity.admin` | Creating NCC Hub, Groups, and Spokes *(required only when `enable_ncc = true`)* |
| Organization | `roles/orgpolicy.policyAdmin` | Resetting `compute.restrictVpnPeerIPs` on the L1 lab folder *(required only when enforced by org)* |
| Billing Account | `roles/billing.user` | Linking newly created lab projects to Cloud Billing (`billing.resourceAssociations.create`) |
| GCS State Bucket | `roles/storage.objectAdmin` (+ `roles/storage.legacyBucketReader` when scoped to bucket) | Reading/writing/deleting Terraform remote state files |
| Test Project *(optional)* | `roles/networkmanagement.admin` | Running opt-in Tier 2 `--connectivity-tests` in `verify_deployment.py` *(also requires `networkmanagement.googleapis.com` enabled)* |

## 4. End-to-End Lifecycle Summary (For User Explanations)

1. **Discover & Validate Prerequisites**: List all accessible orgs plus active project/billing IDs; run `check_prereqs.py` to verify Terraform `>= 1.9.0`, `gcloud`, ADC (and `gcloud` vs. ADC identity parity), optional SA impersonation (CLI + ADC with `X-Goog-User-Project`), effective org policies, unconditional org IAM roles/permissions, billing link permission, bucket object read/write/delete + posture, and `prefix` uniqueness across folders and org TagKeys.
2. **Initialize Lab Workspace & Remote State**: Validate `{lab_name}`, copy `examples/ncc` or `examples/vpc-peering` to `<LAB_ROOT>/examples/{lab_name}`, create the GCS bucket only on 404 (`--location={primary_region} --uniform-bucket-level-access --public-access-prevention --versioning`), configure `backend.tf` and matching `terraform.tfvars` (including optional `deletion_protection`), and add optional `regions` overrides directly inside `module "networking"` in the copied `02-networking/main.tf` (since the minimal example wrappers omit `var.regions`).
3. **Apply `01-foundation`**: Plan, pipe `terraform show -json tfplan` to `summarize_plan.py --fail-on-destructive -` (never writing plaintext `plan.json`), apply Stage 1, and clean up `tfplan` on exit.
4. **Reset Org Policy (If Enforced)**: Check effective `compute.restrictVpnPeerIPs` on the L1 folder; if restricted, reset it to the Google-managed default (`allowAll: true`) and allow time for propagation (typically 30–60s, up to 15 minutes).
5. **Apply `02-networking`**: Plan, summarize via stdin (`-`), apply Stage 2, and clean up `tfplan` on exit.
6. **Verify Connectivity & Security**: Run `verify_deployment.py` for Tier 1 deep control-plane and routing-table verification (retrying only failed checks), and optionally pass `--connectivity-tests` for Tier 2 Network Management Connectivity Tests (auto-cleaned after execution).
7. **Teardown**: Run `check_teardown.py` (checking `deletion_protection = true` and blockers across folders, projects, VPCs, subnets, VMs, numeric Secure Tag bindings, liens, routes, NCC spokes, PSC/LB resources, and MIGs/GKE); flip `deletion_protection = false` and apply if set; optionally run `--clean` for safe standalone blockers; preview destroy plans for `02-networking` then `01-foundation` before destroying; optionally delete remote state and `<LAB_ROOT>/examples/{lab_name}`.
