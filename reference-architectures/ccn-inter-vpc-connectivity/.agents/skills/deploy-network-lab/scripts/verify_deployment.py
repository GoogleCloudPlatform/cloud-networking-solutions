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

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import ipaddress
import json
import os
import re
import sys
import time
import uuid

sys.dont_write_bytecode = True
_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from _common import (
    get_impersonate_sa_default,
    get_tf_outputs as _common_get_tf_outputs,
    is_not_found_or_disabled,
    resolve_lab_stage_dirs,
    run_command,
)

FOUNDATION_APIS = (
    "compute.googleapis.com",
    "networksecurity.googleapis.com",
    "dns.googleapis.com",
    "networkconnectivity.googleapis.com",
    "cloudresourcemanager.googleapis.com",
)

SERVICE_PROJECT_APIS = (
    "compute.googleapis.com",
    "networksecurity.googleapis.com",
    "dns.googleapis.com",
    "cloudresourcemanager.googleapis.com",
)

EXPECTED_VPC_KEYS = ("on_prem", "transit", "services", "app1", "app2", "app3")
EXPECTED_APP_KEYS = ("app1", "app2", "app3")
EXPECTED_GFWP_KEYS = (
    "on_prem",
    "prod_transit",
    "prod_services",
    "prod_app1",
    "prod_app2",
    "prod_app3",
)
GFWP_KEY_TO_VPC_KEY = {
    "on_prem": "on_prem",
    "prod_transit": "transit",
    "prod_services": "services",
    "prod_app1": "app1",
    "prod_app2": "app2",
    "prod_app3": "app3",
}
SPOKE_VPC_DEFAULTS = {
    "app1": "vpc-p-svpc-app-01",
    "app2": "vpc-p-svpc-app-02",
    "app3": "vpc-p-svpc-app-03",
}
EXPECTED_HFWP_PRIORITIES = {500, 501, 1000, 2000, 3000, 3100, 3200, 3300, 3400}
EXPECTED_TAG_KEYS = ("quarantine", "workload")
EXPECTED_TAG_VALUES = (
    "quarantine",
    "on-prem-webserver",
    "on-prem-client",
    "app1-webserver",
    "app1-client",
    "app2-webserver",
    "app2-client",
    "app3-webserver",
    "app3-client",
)
NON_PGA_SUBNET_PURPOSES = {
    "REGIONAL_MANAGED_PROXY",
    "GLOBAL_MANAGED_PROXY",
    "PRIVATE_SERVICE_CONNECT",
    "PEER_MIGRATION",
}
SYSTEM_FW_PRIORITY_FLOOR = 2147483640
ROUTING_DROP_CAUSES = {
    "NO_ROUTE",
    "ROUTE_BLACKHOLE",
    "ROUTE_WRONG_NETWORK",
    "ROUTE_NEXT_HOP_IP_ADDRESS_NOT_RESOLVED",
    "ROUTE_NEXT_HOP_RESOURCE_NOT_FOUND",
    "ROUTE_NEXT_HOP_VPN_TUNNEL_NOT_ESTABLISHED",
    "PRIVATE_TRAFFIC_TO_INTERNET",
}
INCONCLUSIVE_ABORT_CAUSES = {
    "PERMISSION_DENIED",
    "INTERNAL_ERROR",
    "INVALID_ARGUMENT",
    "NO_SOURCE_LOCATION",
    "UNSUPPORTED_PROTOCOL",
}
EMPTY_PEERED_VPC_DROP_CAUSES = {
    "PRIVATE_TRAFFIC_TO_INTERNET",
    "TRAFFIC_FROM_HYBRID_ENDPOINT_TO_INTERNET_DISALLOWED",
}
RFC1918_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)


def get_tf_outputs(dir_path, impersonate_sa=None):
    return _common_get_tf_outputs(
        dir_path, impersonate_sa=impersonate_sa, missing_ok=False, runner=run_command
    )


def _normalize_hub_suffix(hub_uri):
    if not hub_uri:
        return ""
    s = str(hub_uri)
    idx = s.find("/locations/")
    return s[idx:] if idx != -1 else s.split("/")[-1]


def _parse_network_uri(uri):
    """Return (project, network_name) from a Compute network URI or self-link."""
    if not uri:
        return None, None
    match = re.search(r"projects/([^/]+)/global/networks/([^/]+)$", str(uri))
    if match:
        return match.group(1), match.group(2)
    return None, str(uri).split("/")[-1]


def _parse_subnet_uri(uri):
    """Return (project, region, subnet_name) from a Compute subnetwork URI or self-link."""
    if not uri:
        return None, None, None
    match = re.search(
        r"projects/([^/]+)/regions/([^/]+)/subnetworks/([^/]+)$", str(uri)
    )
    if match:
        return match.group(1), match.group(2), match.group(3)
    return None, None, None


def _parse_regional_resource_uri(uri, collection):
    if not uri:
        return None, None, None
    match = re.search(
        rf"projects/([^/]+)/regions/([^/]+)/{collection}/([^/]+)$", str(uri)
    )
    if match:
        return match.group(1), match.group(2), match.group(3)
    return None, None, None


def _is_standard_subnet(subnet_obj):
    purpose = (subnet_obj.get("purpose") or "PRIVATE").upper()
    return purpose not in NON_PGA_SUBNET_PURPOSES


def _is_pupi_cidr(cidr):
    try:
        net = ipaddress.ip_network(cidr, strict=False)
        return net.version == 4 and net.is_global
    except ValueError:
        return False


def _standard_cidrs_for(subnet_details, vpc_key):
    if not subnet_details:
        return []
    return sorted(
        {
            s.get("ipCidrRange")
            for s in subnet_details.get(vpc_key, [])
            if _is_standard_subnet(s) and s.get("ipCidrRange")
        }
    )


def _read_expected_mtu_from_tfvars(networking_dir, default_mtu=1500):
    candidates = [os.path.join(networking_dir, "terraform.tfvars")]
    if os.path.isdir(networking_dir):
        for name in sorted(os.listdir(networking_dir)):
            if name.endswith(".auto.tfvars"):
                candidates.append(os.path.join(networking_dir, name))
    mtu = default_mtu
    for path in candidates:
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    stripped = line.split("#", 1)[0].split("//", 1)[0].strip()
                    m = re.match(r"^vpc_mtu\s*=\s*(\d+)\s*$", stripped)
                    if m:
                        mtu = int(m.group(1))
        except OSError:
            continue
    return mtu


def _is_list_policy_restricted(policy_data):
    if not isinstance(policy_data, dict):
        return None
    rules = policy_data.get("spec", {}).get("rules", [])
    if not rules:
        return None
    has_restriction = False
    has_allow_all = False
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        if rule.get("denyAll"):
            has_restriction = True
        values = rule.get("values") or {}
        if values.get("allowedValues") or values.get("deniedValues"):
            has_restriction = True
        if rule.get("allowAll"):
            has_allow_all = True
    if has_restriction:
        return True
    if has_allow_all:
        return False
    return None


def verify_foundation(core_outputs, impersonate_sa=None, project_numbers_out=None):
    print("\nChecking 01-foundation (8 folders, 5 core projects, billing, APIs, Shared VPC hosts)...")
    all_ok = True

    folder_ids = []
    base_folder_id = core_outputs.get("base_folder_id")
    if base_folder_id:
        folder_ids.append(base_folder_id)
    for key in ("level2_folder_ids", "prod_level3_folder_ids", "dev_level3_folder_ids"):
        fmap = core_outputs.get(key) or {}
        if isinstance(fmap, dict):
            folder_ids.extend(fmap.values())

    if len(folder_ids) < 8:
        print(f"  [-] Found {len(folder_ids)} folder ID(s) in 01-foundation outputs (Expected 8)")
        all_ok = False

    def _check_folder(fid):
        clean = str(fid).replace("folders/", "").strip()
        out, err = run_command(
            ["gcloud", "resource-manager", "folders", "describe", clean, "--format=json"],
            impersonate_sa=impersonate_sa,
        )
        if err:
            return False, f"  [-] Folder folders/{clean}: failed to describe ({err})"
        try:
            data = json.loads(out)
            state = data.get("lifecycleState") or data.get("state")
            name = data.get("displayName", clean)
            if state == "ACTIVE":
                return True, f"  [+] Folder {name} (folders/{clean}): ACTIVE"
            return False, f"  [-] Folder {name} (folders/{clean}): {state} (Expected ACTIVE)"
        except Exception as e:
            return False, f"  [-] Folder folders/{clean}: parse error ({e})"

    on_prem = core_outputs.get("on_prem_project_id")
    prod = core_outputs.get("prod_project_ids") or {}
    dev = core_outputs.get("dev_project_ids") or {}
    core_projects = {
        "on_prem": on_prem,
        "prod_host": prod.get("prj-p-net-host") or prod.get("host"),
        "prod_transit": prod.get("prj-p-net-transit") or prod.get("transit"),
        "dev_host": dev.get("prj-d-net-host") or dev.get("host"),
        "dev_transit": dev.get("prj-d-net-transit") or dev.get("transit"),
    }
    svpc_host_keys = {"prod_host", "dev_host"}

    for label, pid in core_projects.items():
        if not pid:
            print(f"  [-] Missing core project output for '{label}'")
            all_ok = False

    def _check_core_project(label, pid):
        msgs = []
        ok = True
        p_out, p_err = run_command(
            ["gcloud", "projects", "describe", pid, "--format=json"],
            impersonate_sa=impersonate_sa,
        )
        if p_err:
            return False, [f"  [-] Project {pid} ({label}): failed to describe ({p_err})"], None
        proj_num = None
        try:
            pdata = json.loads(p_out)
            proj_num = str(pdata.get("projectNumber")) if pdata.get("projectNumber") else None
            state = pdata.get("lifecycleState")
            if state != "ACTIVE":
                msgs.append(f"  [-] Project {pid} ({label}): {state} (Expected ACTIVE)")
                ok = False
        except Exception as e:
            return False, [f"  [-] Project {pid} ({label}): parse error ({e})"], None

        b_out, b_err = run_command(
            ["gcloud", "billing", "projects", "describe", pid, "--format=json"],
            impersonate_sa=impersonate_sa,
        )
        if b_err:
            msgs.append(f"  [!] Project {pid}: could not verify billing link ({b_err})")
        else:
            try:
                bdata = json.loads(b_out)
                if not bdata.get("billingEnabled"):
                    msgs.append(f"  [-] Project {pid}: billing is not enabled")
                    ok = False
            except Exception as e:
                msgs.append(f"  [-] Project {pid}: failed to parse billing status ({e})")
                ok = False

        s_out, s_err = run_command(
            [
                "gcloud",
                "services",
                "list",
                "--enabled",
                "--project",
                pid,
                "--format=value(config.name)",
            ],
            impersonate_sa=impersonate_sa,
        )
        if s_err:
            msgs.append(f"  [-] Project {pid}: failed to list enabled APIs ({s_err})")
            ok = False
        else:
            enabled = {line.strip() for line in (s_out or "").splitlines() if line.strip()}
            missing_apis = [api for api in FOUNDATION_APIS if api not in enabled]
            if missing_apis:
                msgs.append(f"  [-] Project {pid}: missing enabled API(s): {', '.join(missing_apis)}")
                ok = False

        if label in svpc_host_keys:
            c_out, c_err = run_command(
                [
                    "gcloud",
                    "compute",
                    "project-info",
                    "describe",
                    "--project",
                    pid,
                    "--format=json",
                ],
                impersonate_sa=impersonate_sa,
            )
            if c_err:
                msgs.append(f"  [-] Project {pid}: failed to verify Shared VPC host mode ({c_err})")
                ok = False
            else:
                try:
                    cdata = json.loads(c_out)
                    if cdata.get("xpnProjectStatus") != "HOST":
                        msgs.append(
                            f"  [-] Project {pid}: xpnProjectStatus={cdata.get('xpnProjectStatus')} (Expected HOST)"
                        )
                        ok = False
                except Exception as e:
                    msgs.append(f"  [-] Project {pid}: parse error on compute metadata ({e})")
                    ok = False

        if ok:
            role_note = ", Shared VPC HOST" if label in svpc_host_keys else ""
            msgs.insert(0, f"  [+] Project {pid} ({label}): ACTIVE, 5 APIs enabled{role_note}")
        return ok, msgs, proj_num

    with ThreadPoolExecutor(max_workers=12) as executor:
        folder_futs = [executor.submit(_check_folder, fid) for fid in folder_ids]
        proj_futs = {
            label: (pid, executor.submit(_check_core_project, label, pid))
            for label, pid in core_projects.items()
            if pid
        }
        for fut in folder_futs:
            ok, msg = fut.result()
            print(msg)
            if not ok:
                all_ok = False
        for label, (pid, fut) in proj_futs.items():
            ok, msgs, proj_num = fut.result()
            if proj_num and project_numbers_out is not None:
                project_numbers_out[pid] = proj_num
            for m in msgs:
                print(m)
            if not ok:
                all_ok = False

    return all_ok


def verify_org_policy(base_folder_id, impersonate_sa=None):
    print("\nChecking effective compute.restrictVpnPeerIPs Org Policy on L1 folder...")
    if not base_folder_id:
        print("  [-] Missing base_folder_id; cannot verify org policy.")
        return False
    clean_fid = str(base_folder_id).replace("folders/", "").strip()
    out, err = run_command(
        [
            "gcloud",
            "org-policies",
            "describe",
            "compute.restrictVpnPeerIPs",
            f"--folder={clean_fid}",
            "--effective",
            "--format=json",
        ],
        impersonate_sa=impersonate_sa,
    )
    if err:
        if "permission_denied" in err.lower():
            print(f"  [!] Skipping org policy verification (insufficient read permission: {err})")
            return True
        print(f"  [-] Failed to describe effective compute.restrictVpnPeerIPs: {err}")
        return False
    try:
        data = json.loads(out)
    except Exception as e:
        print(f"  [-] Failed to parse org policy output: {e}")
        return False

    restricted = _is_list_policy_restricted(data)
    if restricted is True:
        print(
            f"  [-] folders/{clean_fid}: compute.restrictVpnPeerIPs still restricts VPN peer IPs (expected allowAll: true)."
        )
        return False
    print(f"  [+] folders/{clean_fid}: compute.restrictVpnPeerIPs allows all peer IPs.")
    return True


def verify_vpcs_and_subnets(
    vpc_self_links,
    subnets_output,
    on_prem_project,
    transit_project,
    host_project,
    expected_mtu=1500,
    impersonate_sa=None,
    vpc_details_out=None,
    subnet_details_out=None,
):
    print("\nChecking 6 VPC Networks and Subnets (routing mode, MTU, enforcement order, PGA)...")
    all_ok = True
    if not isinstance(vpc_self_links, dict) or not vpc_self_links:
        print("  [-] Missing vpc_self_links output from 02-networking.")
        return False
    if not isinstance(subnets_output, dict) or not subnets_output:
        print("  [-] Missing subnets output from 02-networking.")
        return False

    missing_vpc_keys = [k for k in EXPECTED_VPC_KEYS if not vpc_self_links.get(k)]
    if missing_vpc_keys:
        print(f"  [-] Missing VPC key(s) in vpc_self_links: {', '.join(missing_vpc_keys)}")
        all_ok = False

    projects = sorted({p for p in (on_prem_project, transit_project, host_project) if p})

    def _list_project_vpcs(proj):
        out, err = run_command(
            ["gcloud", "compute", "networks", "list", "--project", proj, "--format=json"],
            impersonate_sa=impersonate_sa,
        )
        if err:
            return None, err
        try:
            items = json.loads(out) if out else []
            return {n.get("name"): n for n in items}, None
        except Exception as e:
            return None, str(e)

    def _list_project_subnets(proj):
        out, err = run_command(
            [
                "gcloud",
                "compute",
                "networks",
                "subnets",
                "list",
                "--project",
                proj,
                "--format=json",
            ],
            impersonate_sa=impersonate_sa,
        )
        if err:
            return None, err
        try:
            items = json.loads(out) if out else []
            return {
                (s.get("region", "").split("/")[-1], s.get("name")): s for s in items
            }, None
        except Exception as e:
            return None, str(e)

    vpcs_by_proj = {}
    subnets_by_proj = {}
    with ThreadPoolExecutor(max_workers=6) as executor:
        v_futs = {p: executor.submit(_list_project_vpcs, p) for p in projects}
        s_futs = {p: executor.submit(_list_project_subnets, p) for p in projects}
        for p, fut in v_futs.items():
            vpcs_by_proj[p] = fut.result()
        for p, fut in s_futs.items():
            subnets_by_proj[p] = fut.result()

    for vpc_key in EXPECTED_VPC_KEYS:
        sl = vpc_self_links.get(vpc_key)
        if not sl:
            continue
        proj, vpc_name = _parse_network_uri(sl)
        vmap, verr = vpcs_by_proj.get(proj, (None, "Project not queried"))
        if verr or vmap is None:
            print(f"  [-] VPC {vpc_name} ({proj}): failed to list networks ({verr})")
            all_ok = False
            continue
        vpc = vmap.get(vpc_name)
        if not vpc:
            print(f"  [-] VPC {vpc_name} ({proj}): not found")
            all_ok = False
            continue

        if vpc_details_out is not None:
            vpc_details_out[vpc_key] = vpc

        issues = []
        if vpc.get("autoCreateSubnetworks") is not False:
            issues.append(f"autoCreateSubnetworks={vpc.get('autoCreateSubnetworks')}")
        routing_mode = (vpc.get("routingConfig") or {}).get("routingMode")
        if routing_mode != "GLOBAL":
            issues.append(f"routingMode={routing_mode} (expected GLOBAL)")
        mtu = vpc.get("mtu")
        if expected_mtu is not None and mtu != expected_mtu:
            issues.append(f"mtu={mtu} (expected {expected_mtu})")
        order = vpc.get("networkFirewallPolicyEnforcementOrder")
        if order != "BEFORE_CLASSIC_FIREWALL":
            issues.append(f"enforcementOrder={order} (expected BEFORE_CLASSIC_FIREWALL)")

        if issues:
            print(f"  [-] VPC {vpc_name} ({proj}): {'; '.join(issues)}")
            all_ok = False
        else:
            print(f"  [+] VPC {vpc_name} ({proj}): GLOBAL, mtu={mtu}, custom-mode, BEFORE_CLASSIC_FIREWALL")

        expected_smap = subnets_output.get(vpc_key)
        if not isinstance(expected_smap, dict):
            print(f"  [-] VPC {vpc_name}: missing subnet map in outputs")
            all_ok = False
            continue

        smap, serr = subnets_by_proj.get(proj, (None, "Project not queried"))
        if serr or smap is None:
            print(f"  [-] VPC {vpc_name} ({proj}): failed to list subnets ({serr})")
            all_ok = False
            continue

        vpc_subnets_found = []
        subnet_issues = []
        for s_key, s_uri in sorted(expected_smap.items()):
            s_proj, s_reg, s_name = _parse_subnet_uri(s_uri)
            if not s_reg or not s_name:
                if "/" in s_key:
                    s_reg, s_name = s_key.split("/", 1)
                    s_proj = proj
            sobj = smap.get((s_reg, s_name))
            if not sobj:
                subnet_issues.append(f"missing {s_reg}/{s_name}")
                continue
            _, attached_vpc = _parse_network_uri(sobj.get("network"))
            if attached_vpc != vpc_name:
                subnet_issues.append(f"{s_name} attached to '{attached_vpc}' instead of '{vpc_name}'")
                continue
            if _is_standard_subnet(sobj) and sobj.get("privateIpGoogleAccess") is not True:
                subnet_issues.append(f"{s_reg}/{s_name} has privateIpGoogleAccess disabled")
            vpc_subnets_found.append(sobj)

        if subnet_details_out is not None:
            subnet_details_out[vpc_key] = vpc_subnets_found

        if subnet_issues:
            print(f"  [-] VPC {vpc_name} subnets ({len(expected_smap)} expected): {'; '.join(subnet_issues)}")
            all_ok = False
        else:
            std_count = sum(1 for s in vpc_subnets_found if _is_standard_subnet(s))
            print(
                f"  [+] VPC {vpc_name} subnets: {len(vpc_subnets_found)}/{len(expected_smap)} verified ({std_count} standard with PGA)"
            )

    return all_ok


def verify_service_projects_and_iam(
    host_project,
    prod_service_project_ids,
    subnet_details,
    impersonate_sa=None,
):
    print("\nChecking 3 Service Projects (app1-app3), Shared VPC attachments, and subnet IAM...")
    all_ok = True
    if not isinstance(prod_service_project_ids, dict):
        print("  [-] Missing prod_service_project_ids output from 02-networking.")
        return False

    missing_keys = [k for k in EXPECTED_APP_KEYS if not prod_service_project_ids.get(k)]
    if missing_keys:
        print(f"  [-] Missing service project key(s): {', '.join(missing_keys)}")
        all_ok = False

    assoc_out, assoc_err = run_command(
        [
            "gcloud",
            "compute",
            "shared-vpc",
            "associated-projects",
            "list",
            host_project,
            "--format=json",
        ],
        impersonate_sa=impersonate_sa,
    )
    attached_ids = set()
    if assoc_err:
        print(f"  [-] Failed to list Shared VPC associated projects on {host_project}: {assoc_err}")
        all_ok = False
    else:
        try:
            attached_ids = {item.get("id") for item in (json.loads(assoc_out) if assoc_out else []) if item.get("id")}
        except Exception as e:
            print(f"  [-] Failed to parse Shared VPC associated projects: {e}")
            all_ok = False

    svc_numbers = {}
    for app_key in EXPECTED_APP_KEYS:
        pid = prod_service_project_ids.get(app_key)
        if not pid:
            continue
        if attached_ids is not None and not assoc_err and pid not in attached_ids:
            print(f"  [-] Service project {pid} ({app_key}): NOT attached to Shared VPC host {host_project}")
            all_ok = False

        p_out, p_err = run_command(
            ["gcloud", "projects", "describe", pid, "--format=json"],
            impersonate_sa=impersonate_sa,
        )
        if p_err:
            print(f"  [-] Service project {pid} ({app_key}): failed to describe ({p_err})")
            all_ok = False
            continue
        try:
            pdata = json.loads(p_out)
            if pdata.get("lifecycleState") != "ACTIVE":
                print(
                    f"  [-] Service project {pid} ({app_key}): {pdata.get('lifecycleState')} (Expected ACTIVE)"
                )
                all_ok = False
            if pdata.get("projectNumber"):
                svc_numbers[app_key] = str(pdata["projectNumber"])
        except Exception as e:
            print(f"  [-] Service project {pid} ({app_key}): parse error ({e})")
            all_ok = False
            continue

        s_out, s_err = run_command(
            [
                "gcloud",
                "services",
                "list",
                "--enabled",
                "--project",
                pid,
                "--format=value(config.name)",
            ],
            impersonate_sa=impersonate_sa,
        )
        if s_err:
            print(f"  [-] Service project {pid} ({app_key}): failed to list APIs ({s_err})")
            all_ok = False
        else:
            enabled = {line.strip() for line in (s_out or "").splitlines() if line.strip()}
            missing_apis = [a for a in SERVICE_PROJECT_APIS if a not in enabled]
            if missing_apis:
                print(f"  [-] Service project {pid} ({app_key}): missing API(s): {', '.join(missing_apis)}")
                all_ok = False
            else:
                print(f"  [+] Service project {pid} ({app_key}): ACTIVE, attached, 4 APIs enabled")

    iam_tasks = []
    if subnet_details:
        for app_key in EXPECTED_APP_KEYS:
            pid = prod_service_project_ids.get(app_key)
            if not pid:
                continue
            pnum = svc_numbers.get(app_key)
            for sobj in subnet_details.get(app_key, []):
                if _is_standard_subnet(sobj):
                    s_reg = sobj.get("region", "").split("/")[-1]
                    s_name = sobj.get("name")
                    if s_reg and s_name:
                        iam_tasks.append((app_key, pid, pnum, s_reg, s_name))

    def _check_subnet_iam(task):
        app_key, pid, pnum, s_reg, s_name = task
        out, err = run_command(
            [
                "gcloud",
                "compute",
                "networks",
                "subnets",
                "get-iam-policy",
                s_name,
                "--region",
                s_reg,
                "--project",
                host_project,
                "--format=json",
            ],
            impersonate_sa=impersonate_sa,
        )
        if err:
            return app_key, f"{s_reg}/{s_name}: get-iam-policy failed ({err})"
        try:
            policy = json.loads(out) if out else {}
        except Exception as e:
            return app_key, f"{s_reg}/{s_name}: parse error ({e})"
        members = set()
        for b in policy.get("bindings", []):
            if b.get("role") == "roles/compute.networkUser":
                members.update(b.get("members", []))
        missing = []
        if pnum:
            cloudservices = f"serviceAccount:{pnum}@cloudservices.gserviceaccount.com"
            if cloudservices not in members:
                missing.append(cloudservices)
        if not any(
            m.startswith("serviceAccount:") and m.endswith(f"@{pid}.iam.gserviceaccount.com")
            for m in members
        ):
            missing.append(f"serviceAccount:*@{pid}.iam.gserviceaccount.com")
        if missing:
            return app_key, f"{s_reg}/{s_name}: missing roles/compute.networkUser for {', '.join(missing)}"
        return app_key, None

    if iam_tasks:
        issues_by_app = defaultdict(list)
        counts_by_app = defaultdict(int)
        with ThreadPoolExecutor(max_workers=12) as executor:
            for app_key, issue in executor.map(_check_subnet_iam, iam_tasks):
                counts_by_app[app_key] += 1
                if issue:
                    issues_by_app[app_key].append(issue)
        for app_key in EXPECTED_APP_KEYS:
            if not counts_by_app[app_key]:
                continue
            if issues_by_app[app_key]:
                print(
                    f"  [-] {app_key} subnet IAM ({len(issues_by_app[app_key])}/{counts_by_app[app_key]} failing): "
                    f"{'; '.join(issues_by_app[app_key][:3])}"
                )
                all_ok = False
            else:
                print(
                    f"  [+] {app_key} subnet IAM: roles/compute.networkUser verified on {counts_by_app[app_key]} standard subnet(s)"
                )

    return all_ok


def verify_vpn_gateways(
    vpn_gateways_output, on_prem_project, transit_project, host_project, impersonate_sa=None
):
    print("\nChecking 8 HA VPN Gateways...")
    all_ok = True
    expected = set()
    if isinstance(vpn_gateways_output, dict):
        for entry in vpn_gateways_output.values():
            if not isinstance(entry, dict):
                continue
            for field in ("transit_self_link", "peer_self_link"):
                parsed = _parse_regional_resource_uri(entry.get(field), "vpnGateways")
                if all(parsed):
                    expected.add(parsed)

    if len(expected) < 8:
        print(f"  [-] Found {len(expected)} HA VPN gateway self-link(s) in vpn_gateways output (Expected 8)")
        all_ok = False

    projects = sorted({p for p in (on_prem_project, transit_project, host_project) if p})
    found = {}
    for proj in projects:
        out, err = run_command(
            ["gcloud", "compute", "vpn-gateways", "list", "--project", proj, "--format=json"],
            impersonate_sa=impersonate_sa,
        )
        if err:
            print(f"  [-] Failed to list HA VPN gateways in {proj}: {err}")
            all_ok = False
            continue
        try:
            for gw in json.loads(out) if out else []:
                reg = gw.get("region", "").split("/")[-1]
                name = gw.get("name")
                if reg and name:
                    found[(proj, reg, name)] = gw
        except Exception as e:
            print(f"  [-] Failed to parse HA VPN gateways in {proj}: {e}")
            all_ok = False

    for proj, reg, name in sorted(expected):
        gw = found.get((proj, reg, name))
        if not gw:
            print(f"  [-] HA VPN Gateway {name} ({proj}/{reg}): not found")
            all_ok = False
            continue
        ifaces = gw.get("vpnInterfaces", [])
        if len(ifaces) < 2:
            print(f"  [-] HA VPN Gateway {name} ({proj}/{reg}): {len(ifaces)} interface(s) (Expected 2)")
            all_ok = False
        else:
            print(f"  [+] HA VPN Gateway {name} ({proj}/{reg}): {len(ifaces)} interfaces")

    return all_ok


def _extract_expected_tunnel_names(vpn_tunnels_output):
    """Extract {project: {(region, name), ...}} without logging sensitive output blobs."""
    by_proj = defaultdict(set)
    if not isinstance(vpn_tunnels_output, dict):
        return by_proj
    for link_val in vpn_tunnels_output.values():
        if not isinstance(link_val, dict):
            continue
        for side in ("transit", "peer"):
            side_map = link_val.get(side)
            if isinstance(side_map, dict):
                for self_link in side_map.values():
                    proj, reg, name = _parse_regional_resource_uri(self_link, "vpnTunnels")
                    if proj and reg and name:
                        by_proj[proj].add((reg, name))
    return by_proj


def _check_project_tunnels(project, expected_count, impersonate_sa, expected_names=None):
    cmd = [
        "gcloud",
        "compute",
        "vpn-tunnels",
        "list",
        "--project",
        project,
        "--format",
        "json",
    ]
    stdout, err = run_command(cmd, impersonate_sa=impersonate_sa)
    if err:
        return False, [f"  [-] Failed to list VPN tunnels in project {project}: {err}"]
    try:
        tunnels = json.loads(stdout)
    except Exception as e:
        return False, [f"  [-] Failed to parse VPN tunnels list for {project}: {e}"]

    msgs = []
    project_ok = True
    if len(tunnels) < expected_count:
        msgs.append(
            f"  [-] Found {len(tunnels)} VPN tunnel(s) in {project} (Expected {expected_count})"
        )
        project_ok = False
    elif expected_names and len(tunnels) > len(expected_names):
        actual_keys = {
            (t.get("region", "").split("/")[-1], t.get("name", "")) for t in tunnels
        }
        extras = sorted(actual_keys - expected_names)
        if extras:
            msgs.append(
                f"  [-] Found {len(extras)} unexpected VPN tunnel(s) in {project}: {', '.join(f'{r}/{n}' for r, n in extras)}"
            )
            project_ok = False

    if expected_names:
        actual_keys = {
            (t.get("region", "").split("/")[-1], t.get("name", "")) for t in tunnels
        }
        missing = sorted(expected_names - actual_keys)
        for reg, name in missing:
            msgs.append(f"  [-] Tunnel {name} ({reg}): missing")
            project_ok = False

    gw_counts = defaultdict(int)
    for t in sorted(tunnels, key=lambda x: (x.get("region", ""), x.get("name", ""))):
        name = t.get("name", "unknown")
        region = t.get("region", "").split("/")[-1] or "unknown-region"
        status = t.get("status")
        ike_ver = t.get("ikeVersion")
        gw = t.get("vpnGateway")
        if gw:
            gw_counts[gw.split("/")[-1]] += 1

        if ike_ver is not None and ike_ver != 2:
            msgs.append(f"  [-] Tunnel {name} ({region}): ikeVersion={ike_ver} (Expected 2)")
            project_ok = False
        elif status == "ESTABLISHED":
            msgs.append(f"  [+] Tunnel {name} ({region}): {status} (IKEv{ike_ver or 2})")
        elif status == "FIRST_HANDSHAKE_RECEIVED":
            msgs.append(
                f"  [!] Tunnel {name} ({region}): {status} (IKE negotiating - expected ESTABLISHED)"
            )
            project_ok = False
        else:
            msgs.append(
                f"  [-] Tunnel {name} ({region}): {status} (Expected ESTABLISHED)"
            )
            project_ok = False

    for gw_name, count in sorted(gw_counts.items()):
        if count != 2:
            msgs.append(
                f"  [-] Gateway {gw_name}: {count} tunnel(s) attached (Expected 2 for HA redundancy)"
            )
            project_ok = False

    return project_ok, msgs


def verify_all_vpn_tunnels(
    project_tunnel_expectations, impersonate_sa=None, expected_tunnels_output=None
):
    expected_by_proj = _extract_expected_tunnel_names(expected_tunnels_output)
    results = {}
    with ThreadPoolExecutor(
        max_workers=len(project_tunnel_expectations) or 1
    ) as executor:
        future_map = {
            executor.submit(
                _check_project_tunnels,
                proj,
                exp_count,
                impersonate_sa,
                expected_by_proj.get(proj),
            ): proj
            for proj, exp_count in project_tunnel_expectations
        }
        for future, proj in future_map.items():
            results[proj] = future.result()

    all_ok = True
    for proj, exp_count in project_tunnel_expectations:
        print(f"\nChecking VPN Tunnels in project {proj} (expected: {exp_count})...")
        ok, msgs = results[proj]
        for m in msgs:
            print(m)
        if not ok:
            all_ok = False
    return all_ok


def _list_vpn_routers_in_project(project, expected_count, impersonate_sa):
    cmd = [
        "gcloud",
        "compute",
        "routers",
        "list",
        "--project",
        project,
        "--filter",
        "name~^router-vpn-",
        "--format",
        "json",
    ]
    stdout, err = run_command(cmd, impersonate_sa=impersonate_sa)
    if err:
        return False, [], {}, f"  [-] Failed to list VPN routers in project {project}: {err}"
    try:
        routers = json.loads(stdout)
    except Exception as e:
        return (
            False,
            [],
            {},
            f"  [-] Failed to parse routers list in project {project}: {e}",
        )

    discovered = []
    meta_by_key = {}
    for r in sorted(routers, key=lambda x: (x.get("region", ""), x.get("name", ""))):
        name = r.get("name")
        region = r.get("region", "").split("/")[-1]
        if name and region:
            discovered.append((project, region, name))
            meta_by_key[(project, region, name)] = r

    if len(discovered) < expected_count:
        return (
            False,
            discovered,
            meta_by_key,
            f"  [-] Found {len(discovered)} VPN router(s) in {project} (Expected {expected_count})",
        )
    return True, discovered, meta_by_key, None


def _check_single_router(
    project, region, router, impersonate_sa, expected_peer_count=None
):
    cmd = [
        "gcloud",
        "compute",
        "routers",
        "get-status",
        router,
        "--region",
        region,
        "--project",
        project,
        "--format",
        "json",
    ]
    stdout, err = run_command(cmd, impersonate_sa=impersonate_sa)
    if err:
        return (
            False,
            [f"  [-] Failed to get status for router {router} ({region}): {err}"],
            set(),
        )
    try:
        data = json.loads(stdout)
        result = data.get("result", data)
        peers = result.get("bgpPeerStatus", [])
        if not peers:
            return (
                False,
                [f"  [-] Router {router} ({region}): No BGP peers configured or status not available."],
                set(),
            )

        learned_prefixes = set()
        for route_list_key in ("bestRoutes", "bestRoutesForRouter"):
            for route in result.get(route_list_key, []) or []:
                dest = route.get("destRange")
                if dest:
                    learned_prefixes.add(dest)

        router_ok = True
        msgs = []
        if expected_peer_count is not None and len(peers) != expected_peer_count:
            msgs.append(
                f"  [-] Router {router} ({region}): found {len(peers)} BGP peer(s) (Expected {expected_peer_count})"
            )
            router_ok = False

        for peer in peers:
            peer_name = peer.get("name")
            peer_status = peer.get("state")
            learned_routes = peer.get("numLearnedRoutes", 0)
            if peer_status == "Established" and learned_routes > 0:
                msgs.append(
                    f"  [+] Router {router} ({region}) -> Peer {peer_name}: {peer_status} (learned routes: {learned_routes})"
                )
            elif peer_status == "Established":
                msgs.append(
                    f"  [!] Router {router} ({region}) -> Peer {peer_name}: {peer_status} (learned routes: 0 - waiting for BGP route exchange)"
                )
                router_ok = False
            else:
                msgs.append(
                    f"  [-] Router {router} ({region}) -> Peer {peer_name}: {peer_status} (Expected Established)"
                )
                router_ok = False
        return router_ok, msgs, learned_prefixes
    except Exception as e:
        return (
            False,
            [f"  [-] Failed to parse output for router {router} ({region}): {e}"],
            set(),
        )


def verify_all_routers(
    project_router_expectations,
    impersonate_sa=None,
    expected_routers_output=None,
    is_vpc_peering=False,
    transit_project=None,
    expected_advertised_cidrs=None,
    learned_routes_out=None,
):
    all_ok = True
    all_routers = []
    router_meta = {}
    list_errors = {}

    expected_meta = {}
    expected_by_proj = defaultdict(set)
    if isinstance(expected_routers_output, dict):
        for rkey, info in expected_routers_output.items():
            if not isinstance(info, dict):
                continue
            proj = info.get("project_id")
            reg = info.get("region")
            name = info.get("name")
            if proj and reg and name:
                expected_meta[(proj, reg, name)] = (rkey, info)
                expected_by_proj[proj].add((reg, name))

    with ThreadPoolExecutor(
        max_workers=len(project_router_expectations) or 1
    ) as executor:
        future_map = {
            executor.submit(
                _list_vpn_routers_in_project, proj, exp_count, impersonate_sa
            ): (proj, exp_count)
            for proj, exp_count in project_router_expectations
        }
        for future, (proj, _) in future_map.items():
            ok, discovered, meta_map, err_msg = future.result()
            if not ok:
                all_ok = False
            list_errors[proj] = err_msg
            all_routers.extend(discovered)
            router_meta.update(meta_map)

    status_results = {}
    if all_routers:
        with ThreadPoolExecutor(max_workers=len(all_routers) or 1) as executor:
            future_map = {}
            for proj, reg, rtr in all_routers:
                exp_peers = 4 if (transit_project and proj == transit_project) else (
                    2 if transit_project else None
                )
                future_map[
                    executor.submit(
                        _check_single_router, proj, reg, rtr, impersonate_sa, exp_peers
                    )
                ] = (proj, reg, rtr)
            for future, key in future_map.items():
                status_results[key] = future.result()

    adv_cidrs_set = set(expected_advertised_cidrs or [])

    for proj, exp_count in project_router_expectations:
        print(
            f"\nChecking BGP sessions on VPN Routers in project {proj} (expected routers: {exp_count})..."
        )
        if list_errors.get(proj):
            print(list_errors[proj])

        proj_routers = [item for item in all_routers if item[0] == proj]
        actual_keys = {(reg, rtr) for _, reg, rtr in proj_routers}
        for reg, name in sorted(expected_by_proj.get(proj, set()) - actual_keys):
            print(f"  [-] Router {name} ({reg}): missing")
            all_ok = False

        for proj_id, reg, rtr in proj_routers:
            meta = router_meta.get((proj_id, reg, rtr), {})
            bgp = meta.get("bgp") or {}
            rkey_info = expected_meta.get((proj_id, reg, rtr))
            if rkey_info:
                rkey, info = rkey_info
                exp_asn = info.get("asn")
                if exp_asn is not None and bgp.get("asn") != exp_asn:
                    print(f"  [-] Router {rtr} ({reg}): ASN={bgp.get('asn')} (Expected {exp_asn})")
                    all_ok = False
                is_transit_rtr = rkey.startswith("transit_")
            else:
                is_transit_rtr = bool(transit_project and proj_id == transit_project)

            if is_vpc_peering and is_transit_rtr and adv_cidrs_set:
                mode = bgp.get("advertiseMode")
                groups = set(bgp.get("advertisedGroups") or [])
                ranges = {
                    item.get("range")
                    for item in (bgp.get("advertisedIpRanges") or [])
                    if item.get("range")
                }
                if mode != "CUSTOM":
                    print(f"  [-] Router {rtr} ({reg}): advertiseMode={mode} (Expected CUSTOM in vpc-peering mode)")
                    all_ok = False
                if "ALL_SUBNETS" not in groups:
                    print(f"  [-] Router {rtr} ({reg}): advertisedGroups missing ALL_SUBNETS")
                    all_ok = False
                missing_ranges = sorted(adv_cidrs_set - ranges)
                if missing_ranges:
                    print(
                        f"  [-] Router {rtr} ({reg}): missing {len(missing_ranges)} custom advertised CIDR(s): {', '.join(missing_ranges[:5])}"
                    )
                    all_ok = False
                elif mode == "CUSTOM" and "ALL_SUBNETS" in groups:
                    print(
                        f"  [+] Router {rtr} ({reg}): CUSTOM mode, ALL_SUBNETS + {len(adv_cidrs_set)} peered CIDR(s) advertised"
                    )

            ok, msgs, learned = status_results[(proj_id, reg, rtr)]
            if learned_routes_out is not None:
                learned_routes_out.setdefault(proj_id, set()).update(learned)
            for m in msgs:
                print(m)
            if not ok:
                all_ok = False
    return all_ok


def verify_cloud_nat(cloud_nat_routers_output, impersonate_sa=None):
    print("\nChecking Cloud NAT Gateways and router-nat-* Cloud Routers...")
    if not isinstance(cloud_nat_routers_output, dict) or not cloud_nat_routers_output:
        print("  [-] Missing cloud_nat_routers output from 02-networking.")
        return False

    all_ok = True
    projects = sorted(
        {
            info.get("project_id")
            for info in cloud_nat_routers_output.values()
            if isinstance(info, dict) and info.get("project_id")
        }
    )
    nat_routers_by_key = {}

    for proj in projects:
        out, err = run_command(
            [
                "gcloud",
                "compute",
                "routers",
                "list",
                "--project",
                proj,
                "--filter",
                "name~^router-nat-",
                "--format=json",
            ],
            impersonate_sa=impersonate_sa,
        )
        if err:
            print(f"  [-] Failed to list NAT routers in {proj}: {err}")
            all_ok = False
            continue
        try:
            for r in json.loads(out) if out else []:
                reg = r.get("region", "").split("/")[-1]
                name = r.get("name")
                if reg and name:
                    nat_routers_by_key[(proj, reg, name)] = r
        except Exception as e:
            print(f"  [-] Failed to parse NAT routers in {proj}: {e}")
            all_ok = False

    def _check_nat_status(info):
        proj = info["project_id"]
        reg = info["region"]
        rtr = info["router_name"]
        nat_name = info["nat_name"]
        r_obj = nat_routers_by_key.get((proj, reg, rtr))
        if not r_obj:
            return False, f"  [-] NAT router {rtr} ({proj}/{reg}): not found"
        nats = {n.get("name") for n in (r_obj.get("nats") or [])}
        if nat_name not in nats:
            return False, f"  [-] Cloud NAT {nat_name} on {rtr} ({reg}): not configured"

        out, err = run_command(
            [
                "gcloud",
                "compute",
                "routers",
                "get-status",
                rtr,
                "--region",
                reg,
                "--project",
                proj,
                "--format=json",
            ],
            impersonate_sa=impersonate_sa,
        )
        if err:
            return False, f"  [-] Cloud NAT {nat_name} ({reg}): get-status failed ({err})"
        try:
            data = json.loads(out) if out else {}
            nat_statuses = (data.get("result", data)).get("natStatus", [])
            status_by_name = {ns.get("name"): ns for ns in nat_statuses}
            ns = status_by_name.get(nat_name)
            if not ns:
                return False, f"  [-] Cloud NAT {nat_name} ({reg}): missing from router natStatus"
            extra_needed = int(ns.get("minExtraNatIpsNeeded") or 0)
            auto_ips = len(ns.get("autoAllocatedNatIps") or [])
            if extra_needed > 0:
                return (
                    False,
                    f"  [-] Cloud NAT {nat_name} ({reg}): minExtraNatIpsNeeded={extra_needed} (auto IPs: {auto_ips})",
                )
            return True, f"  [+] Cloud NAT {nat_name} ({reg}): OK (auto IPs: {auto_ips}, extra needed: 0)"
        except Exception as e:
            return False, f"  [-] Cloud NAT {nat_name} ({reg}): parse error ({e})"

    valid_entries = [
        info
        for _, info in sorted(cloud_nat_routers_output.items())
        if isinstance(info, dict)
        and all(info.get(f) for f in ("project_id", "region", "router_name", "nat_name"))
    ]
    with ThreadPoolExecutor(max_workers=min(12, len(valid_entries) or 1)) as executor:
        for ok, msg in executor.map(_check_nat_status, valid_entries):
            print(msg)
            if not ok:
                all_ok = False

    return all_ok


def get_ncc_hub_uri(hub_project, hub_name, impersonate_sa=None):
    hub_cmd = [
        "gcloud",
        "network-connectivity",
        "hubs",
        "describe",
        hub_name,
        "--project",
        hub_project,
        "--format",
        "json",
    ]
    stdout, err = run_command(hub_cmd, impersonate_sa=impersonate_sa)
    if err:
        print(f"  [-] Failed to describe hub {hub_name} in project {hub_project}: {err}")
        return None
    try:
        hub_data = json.loads(stdout)
        return hub_data.get("name")
    except Exception as e:
        print(f"  [-] Failed to parse hub description: {e}")
        return None


def verify_ncc_spokes(
    spoke_project,
    hub_project,
    hub_name,
    expected_vpc_spokes,
    expected_hybrid_spoke_count=0,
    impersonate_sa=None,
    hub_uri=None,
):
    print(
        f"\nChecking NCC Spokes in project {spoke_project} for Hub {hub_name} (in {hub_project})..."
    )
    if not hub_uri:
        hub_uri = get_ncc_hub_uri(
            hub_project, hub_name, impersonate_sa=impersonate_sa
        )
        if not hub_uri:
            return False

    expected_suffix = _normalize_hub_suffix(hub_uri)
    cmd = [
        "gcloud",
        "network-connectivity",
        "spokes",
        "list",
        "--project",
        spoke_project,
        "--format",
        "json",
    ]
    stdout, err = run_command(cmd, impersonate_sa=impersonate_sa)
    if err:
        print(f"  [-] Failed to list spokes: {err}")
        return False

    try:
        spokes = json.loads(stdout)
        hub_spokes = [
            s
            for s in spokes
            if s.get("hub") == hub_uri
            or (expected_suffix and _normalize_hub_suffix(s.get("hub")) == expected_suffix)
        ]
        spoke_by_name = {
            s.get("name", "").split("/")[-1]: s for s in hub_spokes if s.get("name")
        }

        all_ok = True
        for expected in expected_vpc_spokes:
            if expected not in spoke_by_name:
                print(f"  [-] VPC Spoke {expected}: Not found on hub {hub_name}")
                all_ok = False
                continue

            state = spoke_by_name[expected].get("state")
            if state == "ACTIVE":
                print(f"  [+] VPC Spoke {expected}: {state}")
            else:
                print(f"  [-] VPC Spoke {expected}: {state} (Expected ACTIVE)")
                all_ok = False

        if expected_hybrid_spoke_count > 0:
            hybrid_spokes = sorted(
                [
                    (sname, s)
                    for sname, s in spoke_by_name.items()
                    if s.get("linkedVpnTunnels") or sname.startswith("spoke-p-hybrid-")
                ],
                key=lambda x: x[0],
            )
            if len(hybrid_spokes) < expected_hybrid_spoke_count:
                print(
                    f"  [-] Found {len(hybrid_spokes)} Hybrid VPN spoke(s) in {spoke_project} (Expected at least {expected_hybrid_spoke_count})"
                )
                all_ok = False
            for sname, spoke in hybrid_spokes:
                state = spoke.get("state")
                if state == "ACTIVE":
                    print(f"  [+] Hybrid Spoke {sname}: {state}")
                else:
                    print(f"  [-] Hybrid Spoke {sname}: {state} (Expected ACTIVE)")
                    all_ok = False

        return all_ok
    except Exception as e:
        print(f"  [-] Failed to parse spokes list: {e}")
        return False


def verify_ncc_deployment(
    transit_project,
    host_project,
    hub_name,
    ncc_vpc_spokes_output=None,
    ncc_hybrid_spokes_output=None,
    subnet_details=None,
    regions=None,
    project_numbers=None,
    impersonate_sa=None,
):
    print(f"\nChecking NCC Hub '{hub_name}', default group, spokes, and route table...")
    all_ok = True

    hub_out, hub_err = run_command(
        [
            "gcloud",
            "network-connectivity",
            "hubs",
            "describe",
            hub_name,
            "--project",
            transit_project,
            "--format=json",
        ],
        impersonate_sa=impersonate_sa,
    )
    if hub_err:
        print(f"  [-] Failed to describe NCC hub {hub_name}: {hub_err}")
        return False
    try:
        hub_data = json.loads(hub_out)
    except Exception as e:
        print(f"  [-] Failed to parse NCC hub description: {e}")
        return False

    preset = hub_data.get("presetTopology")
    export_psc = hub_data.get("exportPsc")
    if preset != "MESH":
        print(f"  [-] Hub {hub_name}: presetTopology={preset} (Expected MESH)")
        all_ok = False
    if export_psc is not True:
        print(f"  [-] Hub {hub_name}: exportPsc={export_psc} (Expected true)")
        all_ok = False
    if preset == "MESH" and export_psc is True:
        print(f"  [+] Hub {hub_name}: presetTopology=MESH, exportPsc=true")

    grp_out, grp_err = run_command(
        [
            "gcloud",
            "network-connectivity",
            "hubs",
            "groups",
            "describe",
            "default",
            f"--hub={hub_name}",
            "--project",
            transit_project,
            "--format=json",
        ],
        impersonate_sa=impersonate_sa,
    )
    if grp_err:
        print(f"  [-] Failed to describe NCC default group: {grp_err}")
        all_ok = False
    else:
        try:
            grp_data = json.loads(grp_out)
            auto_accept = set(
                (grp_data.get("autoAccept") or {}).get("autoAcceptProjects") or []
            )
            pnums = project_numbers or {}
            for req_proj in (host_project, transit_project):
                accepted_tokens = {req_proj}
                if req_proj in pnums:
                    accepted_tokens.add(pnums[req_proj])
                if not (auto_accept & accepted_tokens):
                    print(
                        f"  [-] NCC default group autoAcceptProjects missing '{req_proj}'"
                    )
                    all_ok = False
            if all_ok:
                print(
                    f"  [+] NCC default group autoAcceptProjects covers {host_project} and {transit_project}"
                )
        except Exception as e:
            print(f"  [-] Failed to parse NCC default group: {e}")
            all_ok = False

    # Collect spoke locations from regions + ncc_hybrid_spokes IDs so --view=detailed works.
    locations = {"global"}
    for r in regions or []:
        if r:
            locations.add(r)
    expected_hybrid_names = set()
    if isinstance(ncc_hybrid_spokes_output, dict):
        for sname, sid in ncc_hybrid_spokes_output.items():
            if sname:
                expected_hybrid_names.add(sname)
            if isinstance(sid, str):
                m = re.search(r"/locations/([^/]+)/spokes/", sid)
                if m:
                    locations.add(m.group(1))
    expected_vpc_names = (
        set(ncc_vpc_spokes_output.keys())
        if isinstance(ncc_vpc_spokes_output, dict) and ncc_vpc_spokes_output
        else {
            "spoke-p-vpc-transit",
            "spoke-p-vpc-app1",
            "spoke-p-vpc-app2",
            "spoke-p-vpc-app3",
        }
    )

    spoke_by_name = {}
    for loc in sorted(locations):
        out, err = run_command(
            [
                "gcloud",
                "network-connectivity",
                "hubs",
                "list-spokes",
                hub_name,
                "--project",
                transit_project,
                f"--spoke-locations={loc}",
                "--view=detailed",
                "--format=json",
            ],
            impersonate_sa=impersonate_sa,
        )
        if err:
            print(f"  [-] Failed to list hub spokes in {loc}: {err}")
            all_ok = False
            continue
        try:
            for s in json.loads(out) if out else []:
                sname = s.get("name", "").split("/")[-1]
                if sname:
                    spoke_by_name[sname] = s
        except Exception as e:
            print(f"  [-] Failed to parse hub spokes in {loc}: {e}")
            all_ok = False

    spoke_to_vpc_key = {
        "spoke-p-vpc-transit": "transit",
        "spoke-p-vpc-app1": "app1",
        "spoke-p-vpc-app2": "app2",
        "spoke-p-vpc-app3": "app3",
    }
    for sname in sorted(expected_vpc_names):
        s = spoke_by_name.get(sname)
        if not s:
            print(f"  [-] VPC Spoke {sname}: not found on hub {hub_name}")
            all_ok = False
            continue
        state = s.get("state")
        if state != "ACTIVE":
            print(f"  [-] VPC Spoke {sname}: {state} (Expected ACTIVE)")
            all_ok = False
            continue
        linked_vpc = s.get("linkedVpcNetwork") or {}
        export_ranges = set(linked_vpc.get("includeExportRanges") or [])
        vkey = spoke_to_vpc_key.get(sname)
        has_pupi = bool(
            vkey in ("app1", "app2")
            and any(_is_pupi_cidr(c) for c in _standard_cidrs_for(subnet_details, vkey))
        )
        expected_export = "ALL_IPV4_RANGES" if has_pupi else "ALL_PRIVATE_IPV4_RANGES"
        if export_ranges and expected_export not in export_ranges:
            print(
                f"  [-] VPC Spoke {sname}: includeExportRanges={sorted(export_ranges)} (Expected {expected_export})"
            )
            all_ok = False
        elif has_pupi and "ALL_IPV4_RANGES" not in export_ranges:
            print(
                f"  [-] VPC Spoke {sname}: missing ALL_IPV4_RANGES export for PUPI subnets"
            )
            all_ok = False
        else:
            print(
                f"  [+] VPC Spoke {sname}: ACTIVE (includeExportRanges={sorted(export_ranges) or [expected_export]})"
            )

    if len(expected_hybrid_names) < 4:
        print(
            f"  [-] Found {len(expected_hybrid_names)} hybrid spoke(s) in ncc_hybrid_spokes output (Expected 4)"
        )
        all_ok = False
    for sname in sorted(expected_hybrid_names):
        s = spoke_by_name.get(sname)
        if not s:
            print(f"  [-] Hybrid Spoke {sname}: not found on hub {hub_name}")
            all_ok = False
            continue
        state = s.get("state")
        if state != "ACTIVE":
            print(f"  [-] Hybrid Spoke {sname}: {state} (Expected ACTIVE)")
            all_ok = False
            continue
        linked_vpn = s.get("linkedVpnTunnels") or {}
        issues = []
        if linked_vpn.get("siteToSiteDataTransfer") is not True:
            issues.append("siteToSiteDataTransfer!=true")
        import_ranges = set(linked_vpn.get("includeImportRanges") or [])
        if "ALL_IPV4_RANGES" not in import_ranges:
            issues.append(f"includeImportRanges={sorted(import_ranges)} (expected ALL_IPV4_RANGES)")
        if issues:
            print(f"  [-] Hybrid Spoke {sname}: ACTIVE, but {'; '.join(issues)}")
            all_ok = False
        else:
            print(f"  [+] Hybrid Spoke {sname}: ACTIVE (site-to-site=true, import=ALL_IPV4_RANGES)")

    # Verify NCC hub default route table exports expected VPC spoke subnets (including PUPI).
    route_tables = hub_data.get("routeTables") or ["default-route-table"]
    rt_name = str(route_tables[0]).split("/")[-1]
    primary_region = sorted(r for r in (regions or []) if r)[0] if regions else None
    rt_cmd = [
        "gcloud",
        "network-connectivity",
        "hubs",
        "route-tables",
        "routes",
        "list",
        f"--hub={hub_name}",
        f"--route_table={rt_name}",
        "--project",
        transit_project,
        "--format=json",
    ]
    if primary_region:
        rt_cmd.append(f"--effective-location={primary_region}")
    rt_out, rt_err = run_command(rt_cmd, impersonate_sa=impersonate_sa)
    if rt_err:
        print(f"  [-] Failed to list NCC hub route table '{rt_name}': {rt_err}")
        all_ok = False
    else:
        try:
            routes = json.loads(rt_out) if rt_out else []
            hub_cidrs = {r.get("ipCidrRange") for r in routes if r.get("ipCidrRange")}
            expected_hub_cidrs = set()
            for vkey in ("transit", "app1", "app2", "app3"):
                expected_hub_cidrs.update(_standard_cidrs_for(subnet_details, vkey))
            missing_hub = sorted(expected_hub_cidrs - hub_cidrs)
            if missing_hub:
                print(
                    f"  [-] NCC route table '{rt_name}': missing {len(missing_hub)} spoke CIDR(s): {', '.join(missing_hub[:5])}"
                )
                all_ok = False
            elif expected_hub_cidrs:
                print(
                    f"  [+] NCC route table '{rt_name}': contains all {len(expected_hub_cidrs)} expected spoke CIDR(s)"
                )
        except Exception as e:
            print(f"  [-] Failed to parse NCC hub route table '{rt_name}': {e}")
            all_ok = False

    return all_ok


def _check_peering_flags(label, peering_obj, expected_peer_vpc):
    issues = []
    if peering_obj.get("state") != "ACTIVE":
        issues.append(f"state={peering_obj.get('state')} (expected ACTIVE)")
    for flag in (
        "exportCustomRoutes",
        "importCustomRoutes",
        "exportSubnetRoutesWithPublicIp",
        "importSubnetRoutesWithPublicIp",
    ):
        if peering_obj.get(flag) is not True:
            issues.append(f"{flag}={peering_obj.get(flag)} (expected true)")
    _, peer_vpc = _parse_network_uri(peering_obj.get("network"))
    if expected_peer_vpc and peer_vpc and peer_vpc != expected_peer_vpc:
        issues.append(f"peer network='{peer_vpc}' (expected '{expected_peer_vpc}')")
    if issues:
        print(f"  [-] Peering {label}: {'; '.join(issues)}")
        return False
    print(f"  [+] Peering {label}: ACTIVE (custom + public-IP routes exported/imported)")
    return True


def verify_vpc_peerings(
    transit_project,
    host_project,
    expected_peerings,
    impersonate_sa=None,
    vpc_self_links=None,
    subnet_details=None,
    regions=None,
    imported_transit_cidrs_out=None,
):
    print(f"\nChecking VPC Network Peerings in {transit_project} and {host_project}...")
    if not isinstance(expected_peerings, dict) or not expected_peerings:
        print("  [-] Missing or empty vpc_peerings output in VPC peering mode.")
        return False

    all_ok = True
    missing_keys = [k for k in EXPECTED_APP_KEYS if k not in expected_peerings]
    if missing_keys:
        print(f"  [-] Missing peering key(s) in vpc_peerings output: {', '.join(missing_keys)}")
        all_ok = False

    def _list_peerings(project):
        cmd = [
            "gcloud",
            "compute",
            "networks",
            "peerings",
            "list",
            "--project",
            project,
            "--format",
            "json",
        ]
        stdout, err = run_command(cmd, impersonate_sa=impersonate_sa)
        if err:
            print(f"  [-] Failed to list VPC peerings in {project}: {err}")
            return None
        try:
            networks = json.loads(stdout)
            peerings_map = {}
            for net in networks:
                net_name = net.get("name", "")
                for p in net.get("peerings", []):
                    peerings_map[(net_name, p.get("name", ""))] = p
            return peerings_map
        except Exception as e:
            print(f"  [-] Failed to parse VPC peerings in {project}: {e}")
            return None

    transit_peerings = _list_peerings(transit_project)
    host_peerings = _list_peerings(host_project)
    if transit_peerings is None or host_peerings is None:
        return False

    _, transit_vpc = _parse_network_uri((vpc_self_links or {}).get("transit"))
    transit_vpc = transit_vpc or "vpc-p-transit"
    primary_region = sorted(r for r in (regions or []) if r)[0] if regions else None
    on_prem_cidrs = set(_standard_cidrs_for(subnet_details, "on_prem"))
    services_cidrs = set(_standard_cidrs_for(subnet_details, "services"))

    def _list_incoming_routes(proj, vpc_name, peering_name, region):
        out, err = run_command(
            [
                "gcloud",
                "compute",
                "networks",
                "peerings",
                "list-routes",
                peering_name,
                f"--network={vpc_name}",
                f"--region={region}",
                "--direction=INCOMING",
                "--project",
                proj,
                "--format=json",
            ],
            impersonate_sa=impersonate_sa,
        )
        if err:
            return None, err
        try:
            items = json.loads(out) if out else []
            return {
                r.get("destRange")
                for r in items
                if r.get("destRange") and r.get("imported") is not False
            }, None
        except Exception as e:
            return None, str(e)

    for key, pair in sorted(expected_peerings.items()):
        t2s_name = pair.get("transit_to_spoke")
        s2t_name = pair.get("spoke_to_transit")
        _, spoke_vpc = _parse_network_uri((vpc_self_links or {}).get(key))
        spoke_vpc = spoke_vpc or SPOKE_VPC_DEFAULTS.get(key, f"vpc-p-svpc-{key}")

        t2s = transit_peerings.get((transit_vpc, t2s_name))
        if not t2s:
            print(f"  [-] Peering {t2s_name} ({transit_vpc}): Not found")
            all_ok = False
        elif not _check_peering_flags(f"{t2s_name} ({transit_vpc} -> {spoke_vpc})", t2s, spoke_vpc):
            all_ok = False

        s2t = host_peerings.get((spoke_vpc, s2t_name))
        if not s2t:
            print(f"  [-] Peering {s2t_name} ({spoke_vpc}): Not found")
            all_ok = False
        elif not _check_peering_flags(f"{s2t_name} ({spoke_vpc} -> {transit_vpc})", s2t, transit_vpc):
            all_ok = False

        if primary_region and t2s and s2t and subnet_details:
            spoke_cidrs = set(_standard_cidrs_for(subnet_details, key))
            t_in, t_err = _list_incoming_routes(transit_project, transit_vpc, t2s_name, primary_region)
            if t_err:
                print(f"  [-] Failed to list incoming peering routes on {t2s_name}: {t_err}")
                all_ok = False
            else:
                missing = sorted(spoke_cidrs - t_in)
                if missing:
                    print(
                        f"  [-] Peering {t2s_name} ({transit_vpc}): missing {len(missing)} imported spoke CIDR(s): {', '.join(missing[:5])}"
                    )
                    all_ok = False
                elif imported_transit_cidrs_out is not None:
                    imported_transit_cidrs_out[key] = set(t_in)

            s_in, s_err = _list_incoming_routes(host_project, spoke_vpc, s2t_name, primary_region)
            if s_err:
                print(f"  [-] Failed to list incoming peering routes on {s2t_name}: {s_err}")
                all_ok = False
            else:
                expected_in = on_prem_cidrs | services_cidrs
                missing = sorted(expected_in - s_in)
                if missing:
                    print(
                        f"  [-] Peering {s2t_name} ({spoke_vpc}): missing {len(missing)} imported on-prem/services CIDR(s): {', '.join(missing[:5])}"
                    )
                    all_ok = False
                elif t_in is not None and not (spoke_cidrs - t_in):
                    print(
                        f"  [+] Peering routes ({key}, {primary_region}): {len(spoke_cidrs)} spoke CIDR(s) imported into {transit_vpc}, {len(expected_in)} on-prem/services CIDR(s) imported into {spoke_vpc}"
                    )

    return all_ok


def verify_learned_routes(
    on_prem_project,
    transit_project,
    host_project,
    learned_routes_by_proj,
    subnet_details,
    check_ncc=True,
):
    print("\nChecking learned BGP prefixes across on-prem, transit, and services...")
    if not subnet_details:
        print("  [!] Skipping learned prefix matrix (no subnet details available).")
        return True
    all_ok = True

    on_prem_cidrs = set(_standard_cidrs_for(subnet_details, "on_prem"))
    transit_cidrs = set(_standard_cidrs_for(subnet_details, "transit"))
    services_cidrs = set(_standard_cidrs_for(subnet_details, "services"))
    app_cidrs = set()
    for k in EXPECTED_APP_KEYS:
        app_cidrs.update(_standard_cidrs_for(subnet_details, k))

    expectations = [
        (
            "on-prem",
            on_prem_project,
            transit_cidrs | app_cidrs | (services_cidrs if check_ncc else set()),
        ),
        (
            "services",
            host_project,
            transit_cidrs | app_cidrs | (on_prem_cidrs if check_ncc else set()),
        ),
        ("transit", transit_project, on_prem_cidrs | services_cidrs),
    ]
    for label, proj, expected in expectations:
        if not expected:
            continue
        actual = learned_routes_by_proj.get(proj, set())
        missing = sorted(expected - actual)
        if missing:
            print(
                f"  [-] {label} ({proj}) routers missing {len(missing)}/{len(expected)} expected learned CIDR(s): {', '.join(missing[:6])}"
            )
            all_ok = False
        else:
            print(
                f"  [+] {label} ({proj}) routers learned all {len(expected)} expected CIDR(s)"
            )
    return all_ok


def verify_secure_tags(tag_keys_output, tag_values_output, impersonate_sa=None):
    print("\nChecking GCE_FIREWALL Secure Tags (2 TagKeys, 9 TagValues)...")
    all_ok = True
    if not isinstance(tag_keys_output, dict) or not tag_keys_output:
        print("  [-] Missing firewall_secure_tag_keys output from 02-networking.")
        return False
    if not isinstance(tag_values_output, dict) or not tag_values_output:
        print("  [-] Missing firewall_secure_tags output from 02-networking.")
        return False

    missing_keys = [k for k in EXPECTED_TAG_KEYS if not tag_keys_output.get(k)]
    if missing_keys:
        print(f"  [-] Missing Secure TagKey output(s): {', '.join(missing_keys)}")
        all_ok = False
    missing_vals = [v for v in EXPECTED_TAG_VALUES if not tag_values_output.get(v)]
    if missing_vals:
        print(f"  [-] Missing Secure TagValue output(s): {', '.join(missing_vals)}")
        all_ok = False

    key_resource_names = {}
    for k in EXPECTED_TAG_KEYS:
        tid = tag_keys_output.get(k)
        if not tid:
            continue
        out, err = run_command(
            ["gcloud", "resource-manager", "tags", "keys", "describe", str(tid), "--format=json"],
            impersonate_sa=impersonate_sa,
        )
        if err:
            print(f"  [-] TagKey '{k}' ({tid}): failed to describe ({err})")
            all_ok = False
            continue
        try:
            data = json.loads(out)
            key_resource_names[k] = data.get("name", str(tid))
            purpose = data.get("purpose")
            org_data = (data.get("purposeData") or {}).get("organization")
            parent_str = str(data.get("parent") or "")
            parent_org = (
                parent_str.split("/", 1)[1]
                if parent_str.startswith("organizations/")
                else None
            )
            valid_org = (
                str(org_data) == "auto"
                or (parent_org is not None and str(org_data) == parent_org)
                or (parent_org is None and bool(org_data) and str(org_data).isdigit())
            )
            if purpose != "GCE_FIREWALL" or not valid_org:
                expected_org = parent_org or "auto"
                print(
                    f"  [-] TagKey '{k}' ({data.get('shortName', tid)}): purpose={purpose}, organization={org_data} (Expected GCE_FIREWALL / {expected_org})"
                )
                all_ok = False
            else:
                print(
                    f"  [+] TagKey '{k}' ({data.get('shortName', tid)}): GCE_FIREWALL (organization={org_data})"
                )
        except Exception as e:
            print(f"  [-] TagKey '{k}' ({tid}): parse error ({e})")
            all_ok = False

    def _check_tag_value(vkey):
        vid = tag_values_output.get(vkey)
        if not vid:
            return False, None
        out, err = run_command(
            ["gcloud", "resource-manager", "tags", "values", "describe", str(vid), "--format=json"],
            impersonate_sa=impersonate_sa,
        )
        if err:
            return False, f"  [-] TagValue '{vkey}' ({vid}): failed to describe ({err})"
        try:
            data = json.loads(out)
            expected_parent_key = "quarantine" if vkey == "quarantine" else "workload"
            expected_parent = key_resource_names.get(expected_parent_key)
            if expected_parent and data.get("parent") != expected_parent:
                return (
                    False,
                    f"  [-] TagValue '{vkey}' ({vid}): parent={data.get('parent')} (Expected {expected_parent})",
                )
            return True, None
        except Exception as e:
            return False, f"  [-] TagValue '{vkey}' ({vid}): parse error ({e})"

    verified_vals = 0
    with ThreadPoolExecutor(max_workers=9) as executor:
        for ok, msg in executor.map(_check_tag_value, EXPECTED_TAG_VALUES):
            if ok:
                verified_vals += 1
            elif msg:
                print(msg)
                all_ok = False
    if verified_vals == len(EXPECTED_TAG_VALUES):
        print(f"  [+] All {verified_vals} Secure TagValues verified under their expected TagKeys")

    return all_ok


def _user_rules_by_priority(policy_obj):
    rules = {}
    for r in policy_obj.get("rules") or []:
        prio = r.get("priority")
        if prio is None:
            continue
        prio_int = int(prio)
        if prio_int < SYSTEM_FW_PRIORITY_FLOOR:
            rules[prio_int] = r
    return rules


def _expected_gfwp_priorities(vpc_fw_key, subnet_details):
    if vpc_fw_key == "on_prem":
        return {5000}
    if vpc_fw_key == "prod_services":
        return set()
    if vpc_fw_key == "prod_app1":
        return {30000, 2000000000}
    if vpc_fw_key == "prod_transit":
        prios = {2000000000}
        if not subnet_details:
            prios.update({10000, 20000})
        else:
            purposes = {
                (s.get("purpose") or "").upper()
                for s in subnet_details.get("transit", [])
            }
            if "REGIONAL_MANAGED_PROXY" in purposes:
                prios.add(10000)
            if "PRIVATE_SERVICE_CONNECT" in purposes:
                prios.add(20000)
        return prios
    if vpc_fw_key == "prod_app2":
        prios = {70000, 2000000000}
        if not subnet_details:
            prios.add(60000)
        else:
            purposes = {
                (s.get("purpose") or "").upper()
                for s in subnet_details.get("app2", [])
            }
            if "REGIONAL_MANAGED_PROXY" in purposes:
                prios.add(60000)
        return prios
    if vpc_fw_key == "prod_app3":
        prios = {90000, 92000, 2000000000}
        if not subnet_details or subnet_details.get("app3") or subnet_details.get("on_prem"):
            prios.add(91000)
        return prios
    return set()


def verify_firewall_policies(
    base_folder_id,
    hierarchical_policy_id,
    network_firewall_policies,
    on_prem_project,
    transit_project,
    host_project,
    impersonate_sa=None,
    vpc_self_links=None,
    subnet_details=None,
    project_numbers=None,
    check_effective=False,
):
    print("\nChecking Hierarchical & Global Network Firewall Policies...")
    all_ok = True
    hfwp_names = set()

    if not base_folder_id:
        print("  [-] Missing base_folder_id; cannot verify Hierarchical Firewall Policy attachment.")
        all_ok = False

    if not hierarchical_policy_id:
        print("  [-] Missing hierarchical_firewall_policy_id output.")
        all_ok = False
    else:
        clean_policy_id = str(hierarchical_policy_id).split("/")[-1]
        stdout, err = run_command(
            [
                "gcloud",
                "compute",
                "firewall-policies",
                "describe",
                clean_policy_id,
                "--format",
                "json",
            ],
            impersonate_sa=impersonate_sa,
        )
        if err:
            print(
                f"  [-] Failed to describe Hierarchical Firewall Policy {clean_policy_id}: {err}"
            )
            all_ok = False
        else:
            try:
                hp = json.loads(stdout)
                if isinstance(hp, list):
                    hp = hp[0] if hp else {}
                if not isinstance(hp, dict) or not hp:
                    print(
                        f"  [-] Hierarchical Policy ({clean_policy_id}): Unexpected empty or invalid policy payload"
                    )
                    all_ok = False
                else:
                    assocs = hp.get("associations", [])
                    short_name = (
                        hp.get("shortName")
                        or hp.get("displayName")
                        or clean_policy_id
                    )
                    for candidate in (hp.get("shortName"), hp.get("displayName"), clean_policy_id):
                        if candidate:
                            hfwp_names.add(str(candidate))
                    clean_folder = (
                        f"folders/{str(base_folder_id).replace('folders/', '').strip()}"
                        if base_folder_id
                        else None
                    )
                    attached_targets = {a.get("attachmentTarget") for a in assocs}
                    if not clean_folder or clean_folder not in attached_targets:
                        print(
                            f"  [-] Hierarchical Policy {short_name} ({clean_policy_id}): Not associated with {clean_folder or 'base folder'}"
                        )
                        all_ok = False
                    else:
                        hp_rules = _user_rules_by_priority(hp)
                        missing_prios = sorted(EXPECTED_HFWP_PRIORITIES - set(hp_rules.keys()))
                        if missing_prios:
                            print(
                                f"  [-] Hierarchical Policy {short_name}: missing rule priorities {missing_prios} (found {len(hp_rules)}/9)"
                            )
                            all_ok = False
                        elif len(hp_rules) != len(EXPECTED_HFWP_PRIORITIES):
                            print(
                                f"  [-] Hierarchical Policy {short_name}: found {len(hp_rules)} custom rules (Expected {len(EXPECTED_HFWP_PRIORITIES)})"
                            )
                            all_ok = False
                        else:
                            print(
                                f"  [+] Hierarchical Policy {short_name} ({clean_policy_id}): Associated with {clean_folder}, {len(hp_rules)} rules verified"
                            )
            except Exception as e:
                print(
                    f"  [-] Failed to parse Hierarchical Firewall Policy {clean_policy_id}: {e}"
                )
                all_ok = False

    if not isinstance(network_firewall_policies, dict) or not network_firewall_policies:
        print("  [-] Missing or empty network_firewall_policies output.")
        return False

    missing_gfwp = [k for k in EXPECTED_GFWP_KEYS if not network_firewall_policies.get(k)]
    if missing_gfwp:
        print(f"  [-] Missing Global Network Firewall Policy key(s): {', '.join(missing_gfwp)}")
        all_ok = False

    vpc_key_to_proj = {
        "on_prem": on_prem_project,
        "prod_transit": transit_project,
        "prod_services": host_project,
        "prod_app1": host_project,
        "prod_app2": host_project,
        "prod_app3": host_project,
    }
    projects_to_query = sorted({p for p in vpc_key_to_proj.values() if p})
    policies_by_proj = {}

    def _list_net_fw_policies(proj):
        out, e = run_command(
            [
                "gcloud",
                "compute",
                "network-firewall-policies",
                "list",
                "--project",
                proj,
                "--global",
                "--format",
                "json",
            ],
            impersonate_sa=impersonate_sa,
        )
        if e:
            return None, e
        try:
            items = json.loads(out) if out else []
            return {item.get("name"): item for item in items}, None
        except Exception as ex:
            return None, str(ex)

    with ThreadPoolExecutor(max_workers=len(projects_to_query) or 1) as executor:
        fmap = {
            executor.submit(_list_net_fw_policies, p): p for p in projects_to_query
        }
        for fut, p in fmap.items():
            policies_by_proj[p] = fut.result()

    on_prem_std = set(_standard_cidrs_for(subnet_details, "on_prem"))
    app_std = set()
    for k in EXPECTED_APP_KEYS:
        app_std.update(_standard_cidrs_for(subnet_details, k))

    cross_vpn_rule_expectations = {
        "on_prem": (5000, app_std),
        "prod_app1": (30000, on_prem_std),
        "prod_app2": (70000, on_prem_std),
        "prod_app3": (90000, on_prem_std),
    }
    pnums = project_numbers or {}

    for vpc_fw_key, policy_name in sorted(network_firewall_policies.items()):
        proj = vpc_key_to_proj.get(vpc_fw_key, host_project)
        pmap, perr = policies_by_proj.get(proj, (None, "Not queried"))
        if perr or pmap is None:
            print(
                f"  [-] Global Network Policy {policy_name} ({proj}): Failed to list policies: {perr}"
            )
            all_ok = False
            continue
        pol = pmap.get(policy_name)
        if not pol:
            print(f"  [-] Global Network Policy {policy_name} ({proj}): Not found")
            all_ok = False
            continue

        assocs = pol.get("associations") or []
        if not assocs:
            print(
                f"  [-] Global Network Policy {policy_name} ({proj}): Found, but missing VPC association"
            )
            all_ok = False
            continue

        vpc_out_key = GFWP_KEY_TO_VPC_KEY.get(vpc_fw_key)
        expected_sl = (vpc_self_links or {}).get(vpc_out_key) if vpc_out_key else None
        if expected_sl:
            exp_proj, exp_vpc = _parse_network_uri(expected_sl)
            valid_projs = {exp_proj}
            if exp_proj in pnums:
                valid_projs.add(pnums[exp_proj])
            matched = False
            for a in assocs:
                a_proj, a_vpc = _parse_network_uri(a.get("attachmentTarget"))
                if a_vpc == exp_vpc and (not a_proj or a_proj in valid_projs):
                    matched = True
                    break
            if not matched:
                targets = [a.get("attachmentTarget") for a in assocs]
                print(
                    f"  [-] Global Network Policy {policy_name} ({proj}): attached to {targets}, expected VPC '{exp_vpc}'"
                )
                all_ok = False
                continue

        if "rules" not in pol:
            d_out, d_err = run_command(
                [
                    "gcloud",
                    "compute",
                    "network-firewall-policies",
                    "describe",
                    policy_name,
                    "--project",
                    proj,
                    "--global",
                    "--format=json",
                ],
                impersonate_sa=impersonate_sa,
            )
            if not d_err and d_out:
                try:
                    pol = json.loads(d_out)
                except Exception:
                    pass

        user_rules = _user_rules_by_priority(pol)
        exp_prios = _expected_gfwp_priorities(vpc_fw_key, subnet_details)
        missing_prios = sorted(exp_prios - set(user_rules.keys()))
        if missing_prios:
            print(
                f"  [-] Global Network Policy {policy_name} ({proj}): missing rule priorities {missing_prios}"
            )
            all_ok = False
            continue
        if len(user_rules) != len(exp_prios):
            print(
                f"  [-] Global Network Policy {policy_name} ({proj}): found {len(user_rules)} custom rules (Expected {len(exp_prios)})"
            )
            all_ok = False
            continue

        if vpc_fw_key in cross_vpn_rule_expectations:
            prio, exp_cidrs = cross_vpn_rule_expectations[vpc_fw_key]
            rule = user_rules.get(prio, {})
            src_ranges = set((rule.get("match") or {}).get("srcIpRanges") or [])
            if not src_ranges and (exp_cidrs or not subnet_details):
                print(
                    f"  [-] Global Network Policy {policy_name} rule {prio}: missing srcIpRanges for cross-VPN traffic"
                )
                all_ok = False
                continue
            if exp_cidrs and not exp_cidrs.issubset(src_ranges):
                missing_cidrs = sorted(exp_cidrs - src_ranges)
                print(
                    f"  [-] Global Network Policy {policy_name} rule {prio}: missing {len(missing_cidrs)} cross-VPN srcIpRange(s): {', '.join(missing_cidrs[:5])}"
                )
                all_ok = False
                continue

        print(
            f"  [+] Global Network Policy {policy_name} ({proj}): associated with target VPC, {len(user_rules)} rule(s) verified"
        )

    if check_effective and isinstance(vpc_self_links, dict):
        def _check_eff(vpc_fw_key):
            vpc_out_key = GFWP_KEY_TO_VPC_KEY.get(vpc_fw_key)
            sl = vpc_self_links.get(vpc_out_key)
            pol_name = network_firewall_policies.get(vpc_fw_key)
            if not sl or not pol_name:
                return True, None
            proj, vpc_name = _parse_network_uri(sl)
            out, err = run_command(
                [
                    "gcloud",
                    "compute",
                    "networks",
                    "get-effective-firewalls",
                    vpc_name,
                    "--project",
                    proj,
                    "--format=json",
                ],
                impersonate_sa=impersonate_sa,
            )
            if err:
                return False, f"  [-] Effective firewalls {vpc_name} ({proj}): {err}"
            try:
                data = json.loads(out) if out else {}
            except Exception as e:
                return False, f"  [-] Effective firewalls {vpc_name} ({proj}): parse error ({e})"
            pols = data.get("firewallPolicys") or data.get("firewallPolicies") or []
            seen = set()
            for p in pols:
                for field in ("name", "shortName", "displayName"):
                    if p.get(field):
                        seen.add(str(p[field]).split("/")[-1])
            issues = []
            if pol_name not in seen:
                issues.append(f"GFWP '{pol_name}' not active")
            if hfwp_names and not (seen & hfwp_names):
                issues.append("HFWP not active")
            if issues:
                return False, f"  [-] Effective firewalls {vpc_name}: {'; '.join(issues)}"
            return True, f"  [+] Effective firewalls {vpc_name}: HFWP + {pol_name} active"

        with ThreadPoolExecutor(max_workers=6) as executor:
            for ok, msg in executor.map(_check_eff, EXPECTED_GFWP_KEYS):
                if msg:
                    print(msg)
                if not ok:
                    all_ok = False

    return all_ok


def _sample_ip_from_cidr(cidr, host_offset=10):
    net = ipaddress.ip_network(cidr, strict=False)
    hosts = list(net.hosts())
    if not hosts:
        return None
    return str(hosts[min(host_offset, len(hosts) - 1)])


def _network_short_uri(self_link):
    proj, name = _parse_network_uri(self_link)
    if proj and name:
        return f"projects/{proj}/global/networks/{name}"
    return self_link


def _is_rfc1918_cidr(cidr):
    try:
        net = ipaddress.ip_network(cidr, strict=False)
        return net.version == 4 and any(net.subnet_of(base) for base in RFC1918_NETWORKS)
    except ValueError:
        return False


def _trace_arrives_at_vpc(reachability, dst_vpc_name):
    if not dst_vpc_name:
        return False
    suffix = f"/global/networks/{dst_vpc_name}"
    for trace in reachability.get("traces") or []:
        for step in trace.get("steps") or []:
            net_info = step.get("network") or {}
            if (net_info.get("uri") or "").endswith(suffix):
                return True
            route_info = step.get("route") or {}
            if (route_info.get("networkUri") or "").endswith(suffix):
                return True
            abort_info = step.get("abort") or {}
            if (abort_info.get("resourceUri") or "").endswith(suffix):
                return True
    return False


def _trace_drop_causes(reachability):
    causes = []
    for trace in reachability.get("traces") or []:
        for step in trace.get("steps") or []:
            drop = step.get("drop")
            if isinstance(drop, dict) and drop.get("cause"):
                causes.append(drop["cause"])
    return causes


def _trace_abort_causes(reachability):
    causes = []
    for trace in reachability.get("traces") or []:
        for step in trace.get("steps") or []:
            abort = step.get("abort")
            if isinstance(abort, dict) and abort.get("cause"):
                causes.append(abort["cause"])
    return causes


def _vpc_has_running_instances(vpc_name, projects, impersonate_sa=None):
    """Return True if any VM NIC attaches to vpc_name, False if confirmed none, None on query error."""
    if not vpc_name or not projects:
        return None
    suffix = f"/global/networks/{vpc_name}"
    for proj in projects:
        out, err = run_command(
            [
                "gcloud",
                "compute",
                "instances",
                "list",
                "--project",
                proj,
                "--filter=status=RUNNING",
                "--format=json",
            ],
            impersonate_sa=impersonate_sa,
        )
        if err:
            return None
        try:
            vms = json.loads(out) if out else []
        except Exception:
            return None
        for vm in vms:
            for nic in vm.get("networkInterfaces") or []:
                if (nic.get("network") or "").endswith(suffix):
                    return True
    return False


def _trace_dropped_at_default_igw_in_vpc(reachability, vpc_name):
    """Return True when every trace dropped via a default internet-gateway route inside vpc_name."""
    traces = reachability.get("traces") or []
    if not traces or not vpc_name:
        return False
    suffix = f"/global/networks/{vpc_name}"
    for trace in traces:
        steps = trace.get("steps") or []
        saw_igw_in_vpc = any(
            (s.get("route") or {}).get("nextHopType") == "NEXT_HOP_INTERNET_GATEWAY"
            and ((s.get("route") or {}).get("networkUri") or "").endswith(suffix)
            for s in steps
        )
        drop_causes = [
            (s.get("drop") or {}).get("cause")
            for s in steps
            if isinstance(s.get("drop"), dict)
        ]
        if not saw_igw_in_vpc or not any(c in EMPTY_PEERED_VPC_DROP_CAUSES for c in drop_causes):
            return False
    return True


def verify_connectivity_tests(
    test_project,
    vpc_self_links,
    subnet_details,
    on_prem_project,
    transit_project,
    host_project,
    check_ncc=True,
    impersonate_sa=None,
    extra_projects=None,
    imported_transit_peering_cidrs=None,
):
    print(f"\nRunning Tier 2 Network Management Connectivity Tests in project {test_project}...")
    if not subnet_details or not vpc_self_links:
        print("  [-] Cannot run Connectivity Tests without VPC and subnet details.")
        return False

    def _pick_ip_and_cidr(vpc_key, pupi_only=False):
        cidrs = _standard_cidrs_for(subnet_details, vpc_key)
        if not pupi_only:
            # Prefer RFC 1918 subnets over RFC 6598 CGN (100.64.0.0/10) for standard probes.
            cidrs = sorted(cidrs, key=lambda c: (0 if _is_rfc1918_cidr(c) else 1, c))
        for c in cidrs:
            if pupi_only and not _is_pupi_cidr(c):
                continue
            if not pupi_only and _is_pupi_cidr(c):
                continue
            ip = _sample_ip_from_cidr(c)
            if ip:
                return ip, c
        return None, None

    def _pick_proj(vpc_key):
        if vpc_key == "on_prem":
            return on_prem_project
        if vpc_key == "transit":
            return transit_project
        return host_project

    # (label, src_vpc_key, dst_vpc_key, bypass_fw, expected_outcome, pupi_only)
    cases = [
        ("on-prem-to-app1", "on_prem", "app1", True, "routable", False),
        ("on-prem-to-app2", "on_prem", "app2", True, "routable", False),
        ("on-prem-to-app3", "on_prem", "app3", True, "routable", False),
        ("app1-to-on-prem", "app1", "on_prem", True, "routable", False),
        ("app2-to-on-prem", "app2", "on_prem", True, "routable", False),
        ("app3-to-on-prem", "app3", "on_prem", True, "routable", False),
        ("app1-to-services", "app1", "services", True, "routable", False),
        ("on-prem-pupi-to-app1-pupi", "on_prem", "app1", True, "routable", True),
        ("app3-egress-deny-app1", "app3", "app1", False, "blocked_by_firewall", False),
        ("app3-egress-deny-app2", "app3", "app2", False, "blocked_by_firewall", False),
    ]
    if check_ncc:
        cases.extend(
            [
                ("app1-to-app2", "app1", "app2", True, "routable", False),
                ("on-prem-to-services", "on_prem", "services", True, "routable", False),
            ]
        )
    else:
        cases.extend(
            [
                ("app1-to-app2-nontransitive", "app1", "app2", True, "unroutable", False),
                ("on-prem-to-services-nontransitive", "on_prem", "services", True, "unroutable", False),
            ]
        )

    other_projects = sorted(
        {
            p
            for p in (on_prem_project, transit_project, host_project, *(extra_projects or ()))
            if p and p != test_project
        }
    )
    run_id = uuid.uuid4().hex[:8]
    all_ok = True
    api_disabled_reported = False

    _, transit_vpc_name = _parse_network_uri(vpc_self_links.get("transit"))
    spoke_vm_projects = sorted({p for p in (host_project, *(extra_projects or ())) if p})
    vm_presence_cache = {}

    def _run_case(case):
        label, src_key, dst_key, bypass_fw, expected, pupi_only = case
        src_ip, _ = _pick_ip_and_cidr(src_key, pupi_only=pupi_only)
        dst_ip, dst_cidr = _pick_ip_and_cidr(dst_key, pupi_only=pupi_only)
        if not src_ip or not dst_ip:
            return None, f"  [*] Connectivity test {label}: skipped (no matching subnet CIDR)"

        src_net = _network_short_uri(vpc_self_links.get(src_key))
        dst_sl = vpc_self_links.get(dst_key)
        _, dst_vpc_name = _parse_network_uri(dst_sl)
        test_name = f"lab-verify-{run_id}-{label}"[:63].rstrip("-")

        create_cmd = [
            "gcloud",
            "network-management",
            "connectivity-tests",
            "create",
            test_name,
            "--project",
            test_project,
            f"--source-ip-address={src_ip}",
            f"--source-network={src_net}",
            "--source-network-type=gcp-network",
            f"--source-project={_pick_proj(src_key)}",
            f"--destination-ip-address={dst_ip}",
            f"--destination-project={_pick_proj(dst_key)}",
            "--protocol=TCP",
            "--destination-port=80",
            "--quiet",
            "--format=json",
        ]
        if other_projects:
            create_cmd.append(f"--other-projects={','.join(other_projects)}")
        if bypass_fw:
            create_cmd.append("--bypass-firewall-checks")

        try:
            out, err = run_command(create_cmd, impersonate_sa=impersonate_sa)
            if err:
                if is_not_found_or_disabled(err, allow_service_disabled=True):
                    return (
                        "API_DISABLED",
                        f"  [-] Connectivity Tests API unavailable in {test_project}: enable 'networkmanagement.googleapis.com' ({err})",
                    )
                return False, f"  [-] Connectivity test {label}: create failed ({err})"

            data = {}
            try:
                data = json.loads(out) if out else {}
            except Exception:
                data = {}

            if "reachabilityDetails" not in data:
                d_out, d_err = run_command(
                    [
                        "gcloud",
                        "network-management",
                        "connectivity-tests",
                        "describe",
                        test_name,
                        "--project",
                        test_project,
                        "--format=json",
                    ],
                    impersonate_sa=impersonate_sa,
                )
                if d_err:
                    return False, f"  [-] Connectivity test {label}: describe failed ({d_err})"
                data = json.loads(d_out) if d_out else {}

            reach = data.get("reachabilityDetails") or {}
            result = reach.get("result", "RESULT_UNSPECIFIED")
            causes = _trace_drop_causes(reach)
            aborts = _trace_abort_causes(reach)
            arrived = _trace_arrives_at_vpc(reach, dst_vpc_name)
            has_routing_drop = any(c in ROUTING_DROP_CAUSES for c in causes)
            has_inconclusive_abort = any(c in INCONCLUSIVE_ABORT_CAUSES for c in aborts)

            if expected == "routable":
                # Bare unassigned subnet IPs reach the destination VPC and end with either
                # drop UNKNOWN_INTERNAL_ADDRESS or abort UNKNOWN_IP (result UNDETERMINED).
                if (result == "REACHABLE" and not has_routing_drop and (arrived or not pupi_only)) or (
                    arrived
                    and not has_routing_drop
                    and ("UNKNOWN_INTERNAL_ADDRESS" in causes or "UNKNOWN_IP" in aborts)
                ):
                    return True, f"  [+] {label} ({src_ip} -> {dst_ip}): routable ({result}, causes={causes or ['none']}, aborts={aborts or ['none']})"
                # In VPC Peering mode, Connectivity Tests omits PEERING_SUBNET routes for peered
                # destination VPCs that have no running VM endpoints. Accept as inconclusive only
                # when the packet crossed VPN into transit, dropped on transit's default IGW route,
                # Tier 1 confirmed dst_cidr is imported into transit, and dst_vpc truly has 0 VMs.
                imported_set = (imported_transit_peering_cidrs or {}).get(dst_key) or set()
                if (
                    not check_ncc
                    and dst_key in EXPECTED_APP_KEYS
                    and dst_cidr in imported_set
                    and transit_vpc_name
                    and _trace_arrives_at_vpc(reach, transit_vpc_name)
                    and _trace_dropped_at_default_igw_in_vpc(reach, transit_vpc_name)
                ):
                    if dst_vpc_name not in vm_presence_cache:
                        vm_presence_cache[dst_vpc_name] = _vpc_has_running_instances(
                            dst_vpc_name, spoke_vm_projects, impersonate_sa=impersonate_sa
                        )
                    if vm_presence_cache[dst_vpc_name] is False:
                        return (
                            None,
                            f"  [*] {label} ({src_ip} -> {dst_ip}): reached {transit_vpc_name} via BGP/VPN; "
                            f"Connectivity Tests omits PEERING_SUBNET routes for empty peered VPC '{dst_vpc_name}' "
                            f"(Tier 1 verified {dst_cidr} imported into {transit_vpc_name}; deploy a VM in '{dst_vpc_name}' to trace end-to-end)",
                        )
                return False, f"  [-] {label} ({src_ip} -> {dst_ip}): expected routable, got {result} (arrived={arrived}, causes={causes}, aborts={aborts})"

            if expected == "blocked_by_firewall":
                if result == "UNREACHABLE" and "FIREWALL_RULE" in causes:
                    return True, f"  [+] {label} ({src_ip} -> {dst_ip}): blocked by firewall ({causes})"
                return False, f"  [-] {label} ({src_ip} -> {dst_ip}): expected FIREWALL_RULE drop, got {result} (causes={causes}, aborts={aborts})"

            # expected == "unroutable"
            if (result == "UNREACHABLE" and has_routing_drop) or (
                not arrived and not has_inconclusive_abort and (result == "UNREACHABLE" or bool(aborts))
            ):
                return True, f"  [+] {label} ({src_ip} -> {dst_ip}): non-transitive/unroutable ({result}, causes={causes}, aborts={aborts})"
            return False, f"  [-] {label} ({src_ip} -> {dst_ip}): expected unroutable, got {result} (arrived={arrived}, causes={causes}, aborts={aborts})"
        finally:
            run_command(
                [
                    "gcloud",
                    "network-management",
                    "connectivity-tests",
                    "delete",
                    test_name,
                    "--project",
                    test_project,
                    "--quiet",
                ],
                impersonate_sa=impersonate_sa,
            )

    with ThreadPoolExecutor(max_workers=4) as executor:
        for status, msg in executor.map(_run_case, cases):
            if status == "API_DISABLED":
                if not api_disabled_reported:
                    print(msg)
                    api_disabled_reported = True
                all_ok = False
            elif status is None:
                print(msg)
            elif status is True:
                print(msg)
            else:
                print(msg)
                all_ok = False

    return all_ok


def run_verification_pass(
    on_prem_project,
    transit_project,
    host_project,
    sa,
    check_ncc=True,
    ncc_hub_id=None,
    expected_peerings=None,
    base_folder_id=None,
    hierarchical_policy_id=None,
    network_firewall_policies=None,
    core_outputs=None,
    base_outputs=None,
    expected_mtu=1500,
    passed_checks=None,
    shared_state=None,
):
    passed = passed_checks if passed_checks is not None else set()
    state = shared_state if shared_state is not None else {}
    project_numbers = state.setdefault("project_numbers", {})
    vpc_details = state.setdefault("vpc_details", {})
    subnet_details = state.setdefault("subnet_details", {})
    learned_routes = {}

    base = base_outputs or {}
    vpc_self_links = base.get("vpc_self_links")
    subnets_output = base.get("subnets")
    regions = sorted(
        {
            s.get("region", "").split("/")[-1]
            for slist in subnet_details.values()
            for s in slist
            if s.get("region")
        }
    )

    success = True

    if core_outputs is not None and "foundation" not in passed:
        if verify_foundation(core_outputs, impersonate_sa=sa, project_numbers_out=project_numbers):
            passed.add("foundation")
        else:
            success = False

    if "org_policy" not in passed:
        if verify_org_policy(base_folder_id, impersonate_sa=sa):
            passed.add("org_policy")
        else:
            success = False

    if vpc_self_links is not None and subnets_output is not None and "vpcs_subnets" not in passed:
        if verify_vpcs_and_subnets(
            vpc_self_links,
            subnets_output,
            on_prem_project,
            transit_project,
            host_project,
            expected_mtu=expected_mtu,
            impersonate_sa=sa,
            vpc_details_out=vpc_details,
            subnet_details_out=subnet_details,
        ):
            passed.add("vpcs_subnets")
        else:
            success = False

    if not regions and subnet_details:
        regions = sorted(
            {
                s.get("region", "").split("/")[-1]
                for slist in subnet_details.values()
                for s in slist
                if s.get("region")
            }
        )
    if not regions and isinstance(base.get("vpn_routers"), dict):
        regions = sorted(
            {r.get("region") for r in base["vpn_routers"].values() if isinstance(r, dict) and r.get("region")}
        )

    if base_outputs is not None and "service_projects" not in passed:
        if verify_service_projects_and_iam(
            host_project,
            base.get("prod_service_project_ids"),
            subnet_details,
            impersonate_sa=sa,
        ):
            passed.add("service_projects")
        else:
            success = False

    if base_outputs is not None and "vpn_gateways" not in passed:
        if verify_vpn_gateways(
            base.get("vpn_gateways"),
            on_prem_project,
            transit_project,
            host_project,
            impersonate_sa=sa,
        ):
            passed.add("vpn_gateways")
        else:
            success = False

    if "vpn_tunnels" not in passed:
        project_tunnel_expectations = [
            (on_prem_project, 4),
            (transit_project, 8),
            (host_project, 4),
        ]
        if verify_all_vpn_tunnels(
            project_tunnel_expectations,
            impersonate_sa=sa,
            expected_tunnels_output=base.get("vpn_tunnels"),
        ):
            passed.add("vpn_tunnels")
        else:
            success = False

    need_routes = "learned_routes" not in passed
    if "bgp_routers" not in passed or need_routes:
        project_router_expectations = [
            (on_prem_project, 2),
            (transit_project, 2),
            (host_project, 2),
        ]
        app_std_cidrs = []
        for k in EXPECTED_APP_KEYS:
            app_std_cidrs.extend(_standard_cidrs_for(subnet_details, k))
        if verify_all_routers(
            project_router_expectations,
            impersonate_sa=sa,
            expected_routers_output=base.get("vpn_routers"),
            is_vpc_peering=(not check_ncc),
            transit_project=transit_project,
            expected_advertised_cidrs=app_std_cidrs,
            learned_routes_out=learned_routes,
        ):
            passed.add("bgp_routers")
        else:
            success = False

        if need_routes:
            if verify_learned_routes(
                on_prem_project,
                transit_project,
                host_project,
                learned_routes,
                subnet_details,
                check_ncc=check_ncc,
            ):
                passed.add("learned_routes")
            else:
                success = False

    if base_outputs is not None and "cloud_nat" not in passed:
        if verify_cloud_nat(base.get("cloud_nat_routers"), impersonate_sa=sa):
            passed.add("cloud_nat")
        else:
            success = False

    if "connectivity" not in passed:
        if check_ncc:
            hub_name = (
                str(ncc_hub_id).split("/")[-1]
                if ncc_hub_id and "/" in str(ncc_hub_id)
                else "ncc-hub-prod"
            )
            if verify_ncc_deployment(
                transit_project,
                host_project,
                hub_name,
                ncc_vpc_spokes_output=base.get("ncc_vpc_spokes"),
                ncc_hybrid_spokes_output=base.get("ncc_hybrid_spokes"),
                subnet_details=subnet_details,
                regions=regions,
                project_numbers=project_numbers,
                impersonate_sa=sa,
            ):
                passed.add("connectivity")
            else:
                success = False
        else:
            print("\nSkipping NCC check (enable_ncc is false in 02-networking).")
            imported_transit_cidrs = {}
            if verify_vpc_peerings(
                transit_project,
                host_project,
                expected_peerings,
                impersonate_sa=sa,
                vpc_self_links=vpc_self_links,
                subnet_details=subnet_details,
                regions=regions,
                imported_transit_cidrs_out=imported_transit_cidrs,
            ):
                state["imported_transit_peering_cidrs"] = imported_transit_cidrs
                passed.add("connectivity")
            else:
                success = False

    if base_outputs is not None and "secure_tags" not in passed:
        if verify_secure_tags(
            base.get("firewall_secure_tag_keys"),
            base.get("firewall_secure_tags"),
            impersonate_sa=sa,
        ):
            passed.add("secure_tags")
        else:
            success = False

    if "firewall_policies" not in passed:
        if verify_firewall_policies(
            base_folder_id=base_folder_id,
            hierarchical_policy_id=hierarchical_policy_id,
            network_firewall_policies=network_firewall_policies,
            on_prem_project=on_prem_project,
            transit_project=transit_project,
            host_project=host_project,
            impersonate_sa=sa,
            vpc_self_links=vpc_self_links,
            subnet_details=subnet_details,
            project_numbers=project_numbers,
            check_effective=bool(vpc_self_links),
        ):
            passed.add("firewall_policies")
        else:
            success = False

    return success


def main():
    parser = argparse.ArgumentParser(description="Verify network lab deployment status.")
    parser.add_argument(
        "--lab-dir",
        default=".",
        help="Path to the lab directory (containing 01-foundation and 02-networking)",
    )
    parser.add_argument(
        "--impersonate-sa",
        default=get_impersonate_sa_default(),
        help="Service Account email to impersonate for Terraform and gcloud commands",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=0,
        help="Number of retries for failed checks if components are still negotiating (default: 0)",
    )
    parser.add_argument(
        "--retry-delay",
        type=int,
        default=30,
        help="Seconds to wait between retries (default: 30)",
    )
    parser.add_argument(
        "--expected-mtu",
        type=int,
        default=None,
        help="Expected VPC MTU (defaults to vpc_mtu from 02-networking tfvars, or 1500)",
    )
    parser.add_argument(
        "--connectivity-tests",
        action="store_true",
        help="Run optional Tier 2 Network Management Connectivity Tests after Tier 1 checks pass (auto-deletes created tests)",
    )
    parser.add_argument(
        "--connectivity-test-project",
        default=None,
        help="Project ID to host temporary Connectivity Tests (defaults to prod transit project)",
    )
    args = parser.parse_args()

    if args.retries < 0:
        parser.error("--retries must be >= 0")
    if args.retry_delay < 0:
        parser.error("--retry-delay must be >= 0")

    core_dir, base_arch_dir = resolve_lab_stage_dirs(args.lab_dir)
    if not os.path.exists(core_dir) or not os.path.exists(base_arch_dir):
        print(f"Error: Could not find 01-foundation or 02-networking in {args.lab_dir}")
        sys.exit(1)

    if args.impersonate_sa:
        print(f"Using Service Account impersonation: {args.impersonate_sa}")

    print("Retrieving Terraform outputs from 01-foundation and 02-networking...")
    core_outputs, err = get_tf_outputs(core_dir, impersonate_sa=args.impersonate_sa)
    if err or not core_outputs:
        print(
            f"Error reading 01-foundation outputs (ensure 01-foundation has been applied): {err or 'No outputs found'}"
        )
        sys.exit(1)

    base_outputs, base_err = get_tf_outputs(
        base_arch_dir, impersonate_sa=args.impersonate_sa
    )
    if base_err or not base_outputs:
        print(
            f"Error reading 02-networking outputs (ensure 02-networking has been applied): {base_err or 'No outputs found'}"
        )
        sys.exit(1)

    on_prem_project = core_outputs.get("on_prem_project_id")
    prod_projects = core_outputs.get("prod_project_ids") or {}
    transit_project = prod_projects.get("prj-p-net-transit") or prod_projects.get(
        "transit"
    )
    host_project = prod_projects.get("prj-p-net-host") or prod_projects.get("host")

    if not on_prem_project or not transit_project or not host_project:
        print("Error: Missing required project IDs in core outputs.")
        print(
            f"Got: on_prem_project={on_prem_project}, transit_project={transit_project}, host_project={host_project}"
        )
        sys.exit(1)

    ncc_hub_id = base_outputs.get("ncc_hub_id")
    expected_peerings = base_outputs.get("vpc_peerings") or {}
    if "ncc_hub_id" in base_outputs:
        check_ncc = ncc_hub_id is not None
    elif expected_peerings or "vpc_peerings" in base_outputs:
        check_ncc = False
    else:
        check_ncc = True

    expected_mtu = (
        args.expected_mtu
        if args.expected_mtu is not None
        else _read_expected_mtu_from_tfvars(base_arch_dir, default_mtu=1500)
    )

    passed_checks = set()
    shared_state = {}
    max_attempts = args.retries + 1
    tier1_ok = False

    for attempt in range(1, max_attempts + 1):
        if max_attempts > 1:
            skipped_note = (
                f" (retrying failed checks only; {len(passed_checks)} already passed)"
                if passed_checks
                else ""
            )
            print(f"\n--- Verification Attempt {attempt}/{max_attempts}{skipped_note} ---")
        tier1_ok = run_verification_pass(
            on_prem_project,
            transit_project,
            host_project,
            args.impersonate_sa,
            check_ncc=check_ncc,
            ncc_hub_id=ncc_hub_id,
            expected_peerings=expected_peerings,
            base_folder_id=core_outputs.get("base_folder_id"),
            hierarchical_policy_id=base_outputs.get("hierarchical_firewall_policy_id"),
            network_firewall_policies=base_outputs.get("network_firewall_policies"),
            core_outputs=core_outputs,
            base_outputs=base_outputs,
            expected_mtu=expected_mtu,
            passed_checks=passed_checks,
            shared_state=shared_state,
        )
        if tier1_ok:
            break
        if attempt < max_attempts:
            print(
                f"\nSome checks did not pass yet. Retrying failed checks in {args.retry_delay}s..."
            )
            time.sleep(args.retry_delay)

    if not tier1_ok:
        print("\n==================================")
        print("VERIFICATION FAILED: One or more control-plane/routing checks failed.")
        sys.exit(1)

    if args.connectivity_tests:
        ct_project = args.connectivity_test_project or transit_project
        ct_ok = verify_connectivity_tests(
            ct_project,
            base_outputs.get("vpc_self_links"),
            shared_state.get("subnet_details"),
            on_prem_project,
            transit_project,
            host_project,
            check_ncc=check_ncc,
            impersonate_sa=args.impersonate_sa,
            extra_projects=list((base_outputs.get("prod_service_project_ids") or {}).values()),
            imported_transit_peering_cidrs=shared_state.get("imported_transit_peering_cidrs"),
        )
        if not ct_ok:
            print("\n==================================")
            print("VERIFICATION FAILED: One or more Connectivity Tests failed.")
            sys.exit(1)

    print("\n==================================")
    print(
        "VERIFICATION SUCCESS: All verified network, routing, and security checks passed."
    )
    sys.exit(0)


if __name__ == "__main__":
    main()
