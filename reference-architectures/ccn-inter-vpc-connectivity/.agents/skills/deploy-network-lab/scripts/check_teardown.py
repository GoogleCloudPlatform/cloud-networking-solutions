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
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import sys
import urllib.parse

sys.dont_write_bytecode = True
_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from _common import (
    get_access_token as _common_get_access_token,
    get_impersonate_sa_default,
    get_tf_outputs as _common_get_tf_outputs,
    is_not_found_or_disabled as _is_not_found_or_disabled,
    resolve_lab_stage_dirs,
    rest_request as _rest_request,
    run_command,
)

SPOKE_VPC_DEFAULTS = {
    "app1": "vpc-p-svpc-app-01",
    "app2": "vpc-p-svpc-app-02",
    "app3": "vpc-p-svpc-app-03",
}


def get_access_token(impersonate_sa=None):
    return _common_get_access_token(impersonate_sa=impersonate_sa, runner=run_command)


def get_tf_outputs(dir_path, impersonate_sa=None, missing_ok=False):
    return _common_get_tf_outputs(
        dir_path,
        impersonate_sa=impersonate_sa,
        missing_ok=missing_ok,
        runner=run_command,
    )


def _is_managed_vm(vm):
    """Return True if a VM appears to be owned by a MIG or GKE node pool."""
    labels = vm.get("labels") or {}
    if "goog-gke-node" in labels:
        return True
    metadata = (vm.get("metadata") or {}).get("items") or []
    for item in metadata:
        if item.get("key") == "created-by" and "instanceGroupManagers" in str(
            item.get("value", "")
        ):
            return True
    return False


def _parse_network_self_link(self_link):
    if not self_link:
        return None, None
    m = re.search(r"projects/([^/]+)/global/networks/([^/]+)$", str(self_link))
    if m:
        return m.group(1), m.group(2)
    return None, None


def _vpc_self_link_to_full_resource_name(
    self_link, project_number=None, network_id=None
):
    """Build the numeric full resource name required by Cloud Resource Manager tags."""
    if not self_link or not project_number or not network_id:
        return None
    if not str(project_number).isdigit() or not str(network_id).isdigit():
        return None
    return f"//compute.googleapis.com/projects/{project_number}/global/networks/{network_id}"


def resolve_project_numbers(projects, impersonate_sa=None):
    """Return ({project_id: project_number}, warning_msgs)."""
    numbers = {}
    warnings = []

    def _describe(proj):
        out, err = run_command(
            ["gcloud", "projects", "describe", proj, "--format=json"],
            impersonate_sa=impersonate_sa,
        )
        if err:
            if _is_not_found_or_disabled(err):
                return proj, None, None
            return proj, None, f"  [-] [{proj}] Failed to resolve project number: {err}"
        try:
            data = json.loads(out) if out else {}
            pnum = data.get("projectNumber")
            return proj, (str(pnum) if pnum else None), None
        except Exception as e:
            return proj, None, f"  [-] [{proj}] Failed to parse project describe JSON: {e}"

    with ThreadPoolExecutor(max_workers=min(8, len(projects) or 1)) as executor:
        for proj, pnum, warn in executor.map(_describe, projects):
            if pnum:
                numbers[proj] = pnum
            if warn:
                warnings.append(warn)
    return numbers, warnings


def _list_project_vms_raw(project, impersonate_sa):
    stdout, err = run_command(
        [
            "gcloud",
            "compute",
            "instances",
            "list",
            "--project",
            project,
            "--format",
            "json",
        ],
        impersonate_sa=impersonate_sa,
    )
    if err:
        if _is_not_found_or_disabled(err, allow_service_disabled=True):
            return [], None
        return None, err
    if not stdout:
        return [], None
    try:
        return json.loads(stdout), None
    except Exception as e:
        return None, f"Failed to parse Compute instances JSON: {e}"


def check_project_vms(project, clean, impersonate_sa, prefetched_vms=None):
    if prefetched_vms is not None:
        vms, err = prefetched_vms, None
    else:
        vms, err = _list_project_vms_raw(project, impersonate_sa)
    if err:
        return False, [f"  [-] [{project}] Failed to query Compute instances: {err}"]
    if not vms:
        return True, []

    msgs = []
    ok = True
    for vm in vms:
        name = vm.get("name", "unknown")
        zone = vm.get("zone", "").split("/")[-1]
        if _is_managed_vm(vm):
            msgs.append(
                f"  [!] [{project}] MIG/GKE-managed VM '{name}' ({zone}) cannot be safely deleted directly; delete its MIG or GKE cluster first"
            )
            ok = False
            continue
        if clean and name and zone:
            _, del_err = run_command(
                [
                    "gcloud",
                    "compute",
                    "instances",
                    "delete",
                    name,
                    "--zone",
                    zone,
                    "--project",
                    project,
                    "--quiet",
                ],
                impersonate_sa=impersonate_sa,
            )
            if del_err:
                msgs.append(
                    f"  [-] [{project}] Failed to delete VM {name} ({zone}): {del_err}"
                )
                ok = False
            else:
                msgs.append(f"  [+] [{project}] Deleted blocker VM: {name} ({zone})")
        else:
            msgs.append(
                f"  [!] [{project}] Active VM '{name}' in zone '{zone}' will block subnet/project teardown"
            )
            ok = False
    return ok, msgs


def check_project_migs_and_gke(project, impersonate_sa):
    msgs = []
    ok = True

    mig_out, mig_err = run_command(
        [
            "gcloud",
            "compute",
            "instance-groups",
            "managed",
            "list",
            "--project",
            project,
            "--format=json",
        ],
        impersonate_sa=impersonate_sa,
    )
    if mig_err:
        if not _is_not_found_or_disabled(mig_err, allow_service_disabled=True):
            msgs.append(f"  [-] [{project}] Failed to query MIGs: {mig_err}")
            ok = False
    elif mig_out:
        try:
            for mig in json.loads(mig_out):
                loc = (mig.get("zone") or mig.get("region") or "").split("/")[-1]
                msgs.append(
                    f"  [!] [{project}] Managed Instance Group '{mig.get('name')}' ({loc}) will recreate deleted VMs and block teardown"
                )
                ok = False
        except Exception as e:
            msgs.append(f"  [-] [{project}] Failed to parse MIGs JSON: {e}")
            ok = False

    gke_out, gke_err = run_command(
        [
            "gcloud",
            "container",
            "clusters",
            "list",
            "--project",
            project,
            "--format=json",
        ],
        impersonate_sa=impersonate_sa,
    )
    if gke_err:
        if not _is_not_found_or_disabled(gke_err, allow_service_disabled=True):
            msgs.append(f"  [-] [{project}] Failed to query GKE clusters: {gke_err}")
            ok = False
    elif gke_out:
        try:
            for cluster in json.loads(gke_out):
                msgs.append(
                    f"  [!] [{project}] GKE cluster '{cluster.get('name')}' ({cluster.get('location')}) must be deleted before teardown"
                )
                ok = False
        except Exception as e:
            msgs.append(f"  [-] [{project}] Failed to parse GKE clusters JSON: {e}")
            ok = False

    return ok, msgs


def check_project_firewalls(project, clean, impersonate_sa):
    stdout, err = run_command(
        [
            "gcloud",
            "compute",
            "firewall-rules",
            "list",
            "--project",
            project,
            "--format",
            "json",
        ],
        impersonate_sa=impersonate_sa,
    )
    if err:
        if _is_not_found_or_disabled(err, allow_service_disabled=True):
            return True, []
        return False, [
            f"  [-] [{project}] Failed to query classic firewall rules: {err}"
        ]
    if not stdout:
        return True, []
    try:
        rules = json.loads(stdout)
    except Exception as e:
        return False, [f"  [-] [{project}] Failed to parse firewall rules JSON: {e}"]

    if not rules:
        return True, []

    msgs = []
    ok = True
    for rule in rules:
        name = rule.get("name", "unknown")
        network = rule.get("network", "").split("/")[-1]
        if clean and name:
            _, del_err = run_command(
                [
                    "gcloud",
                    "compute",
                    "firewall-rules",
                    "delete",
                    name,
                    "--project",
                    project,
                    "--quiet",
                ],
                impersonate_sa=impersonate_sa,
            )
            if del_err:
                msgs.append(
                    f"  [-] [{project}] Failed to delete firewall rule {name} ({network}): {del_err}"
                )
                ok = False
            else:
                msgs.append(
                    f"  [+] [{project}] Deleted manual firewall rule: {name} (VPC: {network})"
                )
        else:
            msgs.append(
                f"  [!] [{project}] Manual firewall rule '{name}' on VPC '{network}' will block VPC deletion"
            )
            ok = False
    return ok, msgs


def check_project_forwarding_rules(project, clean, impersonate_sa):
    stdout, err = run_command(
        [
            "gcloud",
            "compute",
            "forwarding-rules",
            "list",
            "--project",
            project,
            "--format",
            "json",
        ],
        impersonate_sa=impersonate_sa,
    )
    if err:
        if _is_not_found_or_disabled(err, allow_service_disabled=True):
            return True, []
        return False, [f"  [-] [{project}] Failed to query forwarding rules: {err}"]
    if not stdout:
        return True, []
    try:
        fwd_rules = json.loads(stdout)
    except Exception as e:
        return False, [f"  [-] [{project}] Failed to parse forwarding rules JSON: {e}"]

    if not fwd_rules:
        return True, []

    msgs = []
    ok = True
    for fwd in fwd_rules:
        name = fwd.get("name", "unknown")
        region = fwd.get("region", "").split("/")[-1]
        if clean and name:
            del_cmd = [
                "gcloud",
                "compute",
                "forwarding-rules",
                "delete",
                name,
                "--project",
                project,
                "--quiet",
            ]
            if region:
                del_cmd.extend(["--region", region])
            else:
                del_cmd.append("--global")
            _, del_err = run_command(del_cmd, impersonate_sa=impersonate_sa)
            if del_err:
                msgs.append(
                    f"  [-] [{project}] Failed to delete forwarding rule {name}: {del_err}"
                )
                ok = False
            else:
                msgs.append(
                    f"  [+] [{project}] Deleted forwarding rule: {name} ({region or 'global'})"
                )
        else:
            msgs.append(
                f"  [!] [{project}] Forwarding rule / PSC endpoint '{name}' ({region or 'global'}) will block subnet/VPC deletion"
            )
            ok = False
    return ok, msgs


def check_project_peerings_and_dns(project, managed_peerings, impersonate_sa):
    msgs = []
    ok = True

    stdout, err = run_command(
        [
            "gcloud",
            "compute",
            "networks",
            "peerings",
            "list",
            "--project",
            project,
            "--format",
            "json",
        ],
        impersonate_sa=impersonate_sa,
    )
    if err:
        if not _is_not_found_or_disabled(err, allow_service_disabled=True):
            msgs.append(f"  [-] [{project}] Failed to query VPC peerings: {err}")
            ok = False
    elif stdout:
        try:
            networks = json.loads(stdout)
            for net in networks:
                net_name = net.get("name", "unknown")
                for peer in net.get("peerings", []):
                    peer_name = peer.get("name", "unknown")
                    if (net_name, peer_name) in managed_peerings:
                        continue
                    state = peer.get("state", "UNKNOWN")
                    msgs.append(
                        f"  [!] [{project}] Unmanaged VPC peering '{peer_name}' (state={state}) on VPC '{net_name}' will block VPC deletion"
                    )
                    ok = False
        except Exception as e:
            msgs.append(f"  [-] [{project}] Failed to parse VPC peerings JSON: {e}")
            ok = False

    dns_out, dns_err = run_command(
        [
            "gcloud",
            "dns",
            "managed-zones",
            "list",
            "--project",
            project,
            "--format",
            "json",
        ],
        impersonate_sa=impersonate_sa,
    )
    if dns_err:
        if not _is_not_found_or_disabled(dns_err, allow_service_disabled=True):
            msgs.append(f"  [-] [{project}] Failed to query Cloud DNS zones: {dns_err}")
            ok = False
    elif dns_out:
        try:
            zones = json.loads(dns_out)
            for z in zones:
                if z.get("visibility") == "private" and z.get(
                    "privateVisibilityConfig", {}
                ).get("networks"):
                    z_name = z.get("name", "unknown")
                    msgs.append(
                        f"  [!] [{project}] Private Cloud DNS zone '{z_name}' bound to VPC will block VPC deletion"
                    )
                    ok = False
        except Exception as e:
            msgs.append(f"  [-] [{project}] Failed to parse Cloud DNS zones JSON: {e}")
            ok = False

    return ok, msgs


def check_project_extra_network_blockers(
    project,
    managed_ncc_spokes,
    managed_gfwp_targets,
    impersonate_sa,
):
    """Report static/policy-based routes, NCC spokes, PSC attachments, static IPs, LB resources, and extra GFWP associations."""
    msgs = []
    ok = True

    def _list_json(cmd, label, allow_disabled=True):
        out, err = run_command(cmd, impersonate_sa=impersonate_sa)
        if err:
            if _is_not_found_or_disabled(err, allow_service_disabled=allow_disabled):
                return []
            msgs.append(f"  [-] [{project}] Failed to query {label}: {err}")
            return None
        if not out:
            return []
        try:
            return json.loads(out)
        except Exception as e:
            msgs.append(f"  [-] [{project}] Failed to parse {label} JSON: {e}")
            return None

    routes = _list_json(
        ["gcloud", "compute", "routes", "list", "--project", project, "--format=json"],
        "routes",
    )
    if routes is None:
        ok = False
    else:
        for r in routes:
            name = r.get("name", "")
            # Skip system-generated local subnet routes, peering routes, NCC hub routes,
            # and default internet gateway routes (unmanaged NCC spokes are checked below).
            if r.get("nextHopNetwork") or r.get("nextHopPeering") or r.get("nextHopHub"):
                continue
            if (
                name.startswith("default-route-")
                and r.get("destRange") in ("0.0.0.0/0", "::/0")
                and str(r.get("nextHopGateway", "")).endswith("default-internet-gateway")
            ):
                continue
            vpc = str(r.get("network", "")).split("/")[-1]
            msgs.append(
                f"  [!] [{project}] Unmanaged static route '{name}' ({r.get('destRange')}) on VPC '{vpc}' may block VPC deletion"
            )
            ok = False

    pbrs = _list_json(
        [
            "gcloud",
            "network-connectivity",
            "policy-based-routes",
            "list",
            "--project",
            project,
            "--format=json",
        ],
        "policy-based routes",
    )
    if pbrs is None:
        ok = False
    else:
        for pbr in pbrs:
            msgs.append(
                f"  [!] [{project}] Policy-based route '{str(pbr.get('name', '')).split('/')[-1]}' will block VPC deletion"
            )
            ok = False

    spokes = _list_json(
        [
            "gcloud",
            "network-connectivity",
            "spokes",
            "list",
            "--project",
            project,
            "--format=json",
        ],
        "NCC spokes",
    )
    if spokes is None:
        ok = False
    else:
        for s in spokes:
            sname = str(s.get("name", "")).split("/")[-1]
            if sname and sname not in managed_ncc_spokes:
                msgs.append(
                    f"  [!] [{project}] Unmanaged NCC spoke '{sname}' will block hub/VPC/VPN deletion"
                )
                ok = False

    for cmd_tail, label in (
        (["compute", "service-attachments", "list"], "PSC service attachments"),
        (["compute", "addresses", "list"], "reserved static IPs"),
        (["compute", "backend-services", "list"], "backend services"),
        (["compute", "network-endpoint-groups", "list"], "network endpoint groups"),
        (["compute", "target-http-proxies", "list"], "target HTTP proxies"),
        (["compute", "target-https-proxies", "list"], "target HTTPS proxies"),
    ):
        items = _list_json(
            ["gcloud", *cmd_tail, "--project", project, "--format=json"],
            label,
        )
        if items is None:
            ok = False
            continue
        for item in items:
            if (
                cmd_tail[1] == "addresses"
                and str(item.get("purpose") or "").upper() == "NAT_AUTO"
            ):
                continue
            name = item.get("name", "unknown")
            msgs.append(
                f"  [!] [{project}] Unmanaged {label[:-1]} '{name}' may block teardown"
            )
            ok = False

    gfwps = _list_json(
        [
            "gcloud",
            "compute",
            "network-firewall-policies",
            "list",
            "--project",
            project,
            "--global",
            "--format=json",
        ],
        "global network firewall policies",
    )
    if gfwps is None:
        ok = False
    else:
        for pol in gfwps:
            pname = pol.get("name", "")
            if pname not in managed_gfwp_targets:
                msgs.append(
                    f"  [!] [{project}] Unmanaged Global Network Firewall Policy '{pname}' may block VPC deletion"
                )
                ok = False
                continue
            expected_vpc = managed_gfwp_targets[pname]
            for assoc in pol.get("associations") or []:
                _, target_vpc = _parse_network_self_link(assoc.get("attachmentTarget"))
                if target_vpc and expected_vpc and target_vpc != expected_vpc:
                    msgs.append(
                        f"  [!] [{project}] Firewall policy '{pname}' has extra association to VPC '{target_vpc}'"
                    )
                    ok = False

    return ok, msgs


def _is_svpc_host_lien(lien):
    origin = str(lien.get("origin") or "")
    restrictions = set(lien.get("restrictions") or [])
    return (
        origin in ("xpn.googleapis.com", "compute.googleapis.com")
        and "resourcemanager.projects.delete" in restrictions
    )


def check_project_liens(
    project, clean, access_token, is_svpc_host=False, project_number=None
):
    if not access_token:
        return False, [
            f"  [-] [{project}] Cannot check project liens: missing access token."
        ]

    parent_id = project_number if project_number else project
    parent_param = urllib.parse.quote(f"projects/{parent_id}", safe="/")
    list_url = (
        f"https://cloudresourcemanager.googleapis.com/v1/liens?parent={parent_param}"
    )
    data, err = _rest_request(list_url, access_token, method="GET")
    if err:
        if _is_not_found_or_disabled(err):
            return True, []
        return False, [f"  [-] [{project}] Failed to query project liens: {err}"]

    liens = (data or {}).get("liens", [])
    if not liens:
        return True, []

    msgs = []
    ok = True
    for lien in liens:
        raw_name = lien.get("name", "")
        short_name = raw_name.split("/")[-1]
        reason = lien.get("reason", "no reason specified")
        if is_svpc_host and _is_svpc_host_lien(lien):
            continue
        if clean and short_name:
            lien_path = (
                raw_name if raw_name.startswith("liens/") else f"liens/{short_name}"
            )
            del_url = f"https://cloudresourcemanager.googleapis.com/v1/{lien_path}"
            _, del_err = _rest_request(del_url, access_token, method="DELETE")
            if del_err:
                msgs.append(
                    f"  [-] [{project}] Failed to delete project lien {short_name}: {del_err}"
                )
                ok = False
            else:
                msgs.append(
                    f"  [+] [{project}] Deleted project lien: {short_name} ({reason})"
                )
        else:
            msgs.append(
                f"  [!] [{project}] Project lien '{short_name}' (origin={lien.get('origin', 'unknown')}, {reason}) will block project deletion"
            )
            ok = False
    return ok, msgs


def check_resource_tag_bindings(
    parent_full_name, managed_tag_values, clean, impersonate_sa, location=None
):
    if not managed_tag_values:
        return True, []

    list_cmd = [
        "gcloud",
        "resource-manager",
        "tags",
        "bindings",
        "list",
        f"--parent={parent_full_name}",
        "--format=json",
    ]
    if location:
        list_cmd.append(f"--location={location}")

    stdout, err = run_command(list_cmd, impersonate_sa=impersonate_sa)
    if err:
        if _is_not_found_or_disabled(err, allow_service_disabled=True):
            return True, []
        return False, [
            f"  [-] [{parent_full_name}] Failed to query Secure Tag bindings: {err}"
        ]
    if not stdout:
        return True, []

    try:
        bindings = json.loads(stdout)
    except Exception as e:
        return False, [
            f"  [-] [{parent_full_name}] Failed to parse Secure Tag bindings JSON: {e}"
        ]

    msgs = []
    ok = True
    for b in bindings:
        tag_val = b.get("tagValue", "")
        if tag_val not in managed_tag_values:
            continue
        if clean:
            del_cmd = [
                "gcloud",
                "resource-manager",
                "tags",
                "bindings",
                "delete",
                f"--parent={parent_full_name}",
                f"--tag-value={tag_val}",
                "--quiet",
            ]
            if location:
                del_cmd.append(f"--location={location}")
            _, del_err = run_command(del_cmd, impersonate_sa=impersonate_sa)
            if del_err:
                msgs.append(
                    f"  [-] [{parent_full_name}] Failed to delete Secure Tag binding '{tag_val}': {del_err}"
                )
                ok = False
            else:
                msgs.append(
                    f"  [+] [{parent_full_name}] Deleted Secure Tag binding: {tag_val}"
                )
        else:
            msgs.append(
                f"  [!] [{parent_full_name}] Active Secure Tag binding '{tag_val}' will block TagValue deletion"
            )
            ok = False
    return ok, msgs


def check_extra_svpc_attachments(
    host_project, expected_service_projects, stage, impersonate_sa
):
    stdout, err = run_command(
        [
            "gcloud",
            "compute",
            "shared-vpc",
            "associated-projects",
            "list",
            host_project,
            "--format",
            "json",
        ],
        impersonate_sa=impersonate_sa,
    )
    if err:
        if _is_not_found_or_disabled(err, allow_service_disabled=True):
            return True, []
        return False, [
            f"  [-] [{host_project}] Failed to query Shared VPC associated projects: {err}"
        ]
    if not stdout:
        return True, []
    try:
        attached = json.loads(stdout)
    except Exception as e:
        return False, [
            f"  [-] [{host_project}] Failed to parse Shared VPC associated projects JSON: {e}"
        ]

    msgs = []
    ok = True
    for item in attached:
        svc_proj = item.get("id")
        if not svc_proj:
            continue
        if stage in ("core", "foundation"):
            msgs.append(
                f"  [!] [{host_project}] Shared VPC service project '{svc_proj}' is still attached (destroy 02-networking before 01-foundation)"
            )
            ok = False
        elif svc_proj not in expected_service_projects:
            msgs.append(
                f"  [!] [{host_project}] Unmanaged Shared VPC service project '{svc_proj}' is attached and will block host project teardown"
            )
            ok = False
    return ok, msgs


def check_unmanaged_projects_in_folder(folder_id, managed_projects, impersonate_sa):
    clean_folder = str(folder_id).replace("folders/", "").strip()
    if not clean_folder:
        return True, []
    stdout, err = run_command(
        [
            "gcloud",
            "projects",
            "list",
            "--filter",
            f"parent.id={clean_folder} AND lifecycleState=ACTIVE",
            "--format",
            "json",
        ],
        impersonate_sa=impersonate_sa,
    )
    if err:
        if _is_not_found_or_disabled(err):
            return True, []
        return False, [
            f"  [-] [folders/{clean_folder}] Failed to list projects in folder: {err}"
        ]
    if not stdout:
        return True, []
    try:
        projects = json.loads(stdout)
    except Exception as e:
        return False, [
            f"  [-] [folders/{clean_folder}] Failed to parse projects list JSON: {e}"
        ]

    msgs = []
    ok = True
    for p in projects:
        pid = p.get("projectId")
        if pid and pid not in managed_projects:
            # Confirm with a strongly-consistent projects.describe call because
            # projects.list is backed by an eventually-consistent search index and
            # can briefly report just-deleted Stage 2 service projects as ACTIVE.
            d_out, d_err = run_command(
                [
                    "gcloud",
                    "projects",
                    "describe",
                    pid,
                    "--format=value(lifecycleState)",
                ],
                impersonate_sa=impersonate_sa,
            )
            if d_err and _is_not_found_or_disabled(d_err):
                continue
            if not d_err and (d_out or "").strip() != "ACTIVE":
                continue
            msgs.append(
                f"  [!] [folders/{clean_folder}] Unmanaged ACTIVE project '{pid}' inside lab folder will block folder deletion"
            )
            ok = False
    return ok, msgs


def check_unmanaged_subfolders_in_folder(folder_id, managed_folders, impersonate_sa):
    clean_folder = str(folder_id).replace("folders/", "").strip()
    if not clean_folder:
        return True, []
    stdout, err = run_command(
        [
            "gcloud",
            "resource-manager",
            "folders",
            "list",
            f"--folder={clean_folder}",
            "--format=json",
        ],
        impersonate_sa=impersonate_sa,
    )
    if err:
        if _is_not_found_or_disabled(err):
            return True, []
        return False, [
            f"  [-] [folders/{clean_folder}] Failed to list subfolders: {err}"
        ]
    if not stdout:
        return True, []
    try:
        subfolders = json.loads(stdout)
    except Exception as e:
        return False, [
            f"  [-] [folders/{clean_folder}] Failed to parse subfolders JSON: {e}"
        ]

    msgs = []
    ok = True
    for sf in subfolders:
        state = sf.get("lifecycleState") or sf.get("state") or "ACTIVE"
        if state != "ACTIVE":
            continue
        sf_id = str(sf.get("name", "")).replace("folders/", "").strip()
        if sf_id and sf_id not in managed_folders:
            msgs.append(
                f"  [!] [folders/{clean_folder}] Unmanaged subfolder '{sf.get('displayName', sf_id)}' (folders/{sf_id}) will block folder deletion"
            )
            ok = False
    return ok, msgs


def check_deletion_protection_in_tfvars(stage_dirs):
    """Warn/block if terraform.tfvars or *.auto.tfvars sets deletion_protection = true."""
    msgs = []
    ok = True
    for stage_dir in stage_dirs:
        if not stage_dir or not os.path.isdir(stage_dir):
            continue
        files = [os.path.join(stage_dir, "terraform.tfvars")]
        for name in sorted(os.listdir(stage_dir)):
            if name.endswith(".auto.tfvars"):
                files.append(os.path.join(stage_dir, name))
        for path in files:
            if not os.path.isfile(path):
                continue
            try:
                with open(path, "r", encoding="utf-8") as f:
                    for line in f:
                        stripped = line.split("#", 1)[0].split("//", 1)[0].strip()
                        if re.match(r"^deletion_protection\s*=\s*true\s*$", stripped):
                            msgs.append(
                                f"  [!] [{os.path.basename(stage_dir)}] deletion_protection = true in {os.path.basename(path)}; set to false and run terraform apply before destroy"
                            )
                            ok = False
                            break
            except OSError:
                continue
    return ok, msgs


def _collect_numeric_vpc_and_subnet_targets(
    vpc_projects, vpc_self_links_map, project_numbers, impersonate_sa
):
    """Return ([(parent_full_name, location), ...], warning_msgs) for VPCs and subnets."""
    targets = []
    warnings = []
    managed_vpcs = {
        _parse_network_self_link(sl)
        for sl in (vpc_self_links_map or {}).values()
        if sl
    }
    managed_vpcs.discard((None, None))

    for proj in vpc_projects:
        pnum = project_numbers.get(proj)
        if not pnum:
            continue
        n_out, n_err = run_command(
            ["gcloud", "compute", "networks", "list", "--project", proj, "--format=json"],
            impersonate_sa=impersonate_sa,
        )
        if n_err:
            if not _is_not_found_or_disabled(n_err, allow_service_disabled=True):
                warnings.append(f"  [-] [{proj}] Failed to list VPCs for tag-binding check: {n_err}")
        elif n_out:
            try:
                for net in json.loads(n_out):
                    n_name = net.get("name")
                    n_id = net.get("id")
                    if (proj, n_name) in managed_vpcs and n_id:
                        full = _vpc_self_link_to_full_resource_name(
                            net.get("selfLink", f"projects/{proj}/global/networks/{n_name}"),
                            project_number=pnum,
                            network_id=n_id,
                        )
                        if full:
                            targets.append((full, None))
            except Exception as e:
                warnings.append(f"  [-] [{proj}] Failed to parse VPC list for tag-binding check: {e}")

        s_out, s_err = run_command(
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
        if s_err:
            if not _is_not_found_or_disabled(s_err, allow_service_disabled=True):
                warnings.append(f"  [-] [{proj}] Failed to list subnets for tag-binding check: {s_err}")
        elif s_out:
            try:
                for sub in json.loads(s_out):
                    s_id = sub.get("id")
                    reg = str(sub.get("region", "")).split("/")[-1]
                    _, net_name = _parse_network_self_link(sub.get("network"))
                    if s_id and reg and (proj, net_name) in managed_vpcs:
                        targets.append(
                            (
                                f"//compute.googleapis.com/projects/{pnum}/regions/{reg}/subnetworks/{s_id}",
                                reg,
                            )
                        )
            except Exception as e:
                warnings.append(f"  [-] [{proj}] Failed to parse subnet list for tag-binding check: {e}")

    return targets, warnings


def main():
    parser = argparse.ArgumentParser(
        description="Check (and optionally clean) teardown blockers across network lab VPCs, tags, projects, and folders."
    )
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
        "--stage",
        choices=["all", "networking", "foundation", "base-arch", "core"],
        default="all",
        help="Stage being torn down: 'all' (default), 'networking', or 'foundation'",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="Automatically delete safe standalone blockers (unmanaged VMs, manual firewall rules, forwarding rules, Secure Tag bindings, and project liens)",
    )
    parser.add_argument(
        "--allow-missing-networking-state",
        action="store_true",
        help="Proceed if 02-networking Terraform outputs cannot be read (e.g. already destroyed without state)",
    )
    args = parser.parse_args()

    core_dir, base_arch_dir = resolve_lab_stage_dirs(args.lab_dir)
    is_foundation_only = args.stage in ("foundation", "core")

    print("Retrieving Terraform outputs for teardown check...")
    core_outputs, core_err = get_tf_outputs(
        core_dir, impersonate_sa=args.impersonate_sa
    )
    if core_err or not core_outputs:
        print(
            f"Error: Could not read 01-foundation outputs from {core_dir}: {core_err or 'No outputs found'}"
        )
        sys.exit(1)

    base_outputs, base_err = get_tf_outputs(
        base_arch_dir,
        impersonate_sa=args.impersonate_sa,
        missing_ok=is_foundation_only,
    )
    if base_err:
        if args.allow_missing_networking_state:
            print(f"Warning: Ignoring 02-networking output error: {base_err}")
            base_outputs = {}
        else:
            print(
                f"Error: Could not read 02-networking outputs from {base_arch_dir}: {base_err}\n"
                "Refusing to continue because service projects, managed peerings, and tag values would be missed. "
                "Initialize 02-networking first, pass --stage foundation if 02-networking is already destroyed, "
                "or pass --allow-missing-networking-state to override."
            )
            sys.exit(1)
    base_outputs = base_outputs or {}

    access_token, token_err = get_access_token(impersonate_sa=args.impersonate_sa)
    if token_err or not access_token:
        print(f"Error: Could not obtain gcloud access token: {token_err}")
        sys.exit(1)

    on_prem_project = core_outputs.get("on_prem_project_id")
    prod_projects = core_outputs.get("prod_project_ids") or {}
    dev_projects = core_outputs.get("dev_project_ids") or {}

    prod_host = prod_projects.get("prj-p-net-host") or prod_projects.get("host")
    prod_transit = prod_projects.get("prj-p-net-transit") or prod_projects.get(
        "transit"
    )
    dev_host = dev_projects.get("prj-d-net-host") or dev_projects.get("host")
    dev_transit = dev_projects.get("prj-d-net-transit") or dev_projects.get("transit")

    svc_projects_map = base_outputs.get("prod_service_project_ids") or {}
    svc_projects = (
        set(svc_projects_map.values()) if isinstance(svc_projects_map, dict) else set()
    )

    vpc_self_links_map = base_outputs.get("vpc_self_links") or {}
    _, transit_vpc = _parse_network_self_link(vpc_self_links_map.get("transit"))
    transit_vpc = transit_vpc or "vpc-p-transit"

    vpc_peerings_map = base_outputs.get("vpc_peerings") or {}
    managed_peerings = set()
    if isinstance(vpc_peerings_map, dict):
        for app_key, pair in vpc_peerings_map.items():
            if not isinstance(pair, dict):
                continue
            _, spoke_vpc = _parse_network_self_link(vpc_self_links_map.get(app_key))
            spoke_vpc = spoke_vpc or SPOKE_VPC_DEFAULTS.get(app_key, f"vpc-p-svpc-{app_key}")
            if pair.get("transit_to_spoke"):
                managed_peerings.add((transit_vpc, pair["transit_to_spoke"]))
            if pair.get("spoke_to_transit"):
                managed_peerings.add((spoke_vpc, pair["spoke_to_transit"]))

    managed_ncc_spokes = set()
    for skey in ("ncc_vpc_spokes", "ncc_hybrid_spokes"):
        smap = base_outputs.get(skey) or {}
        if isinstance(smap, dict):
            managed_ncc_spokes.update(k for k in smap.keys() if k)

    gfwp_key_to_vpc_key = {
        "on_prem": "on_prem",
        "prod_transit": "transit",
        "prod_services": "services",
        "prod_app1": "app1",
        "prod_app2": "app2",
        "prod_app3": "app3",
    }
    managed_gfwp_targets = {}
    gfwp_map = base_outputs.get("network_firewall_policies") or {}
    if isinstance(gfwp_map, dict):
        for fw_key, pol_name in gfwp_map.items():
            if not pol_name:
                continue
            _, vpc_name = _parse_network_self_link(
                vpc_self_links_map.get(gfwp_key_to_vpc_key.get(fw_key))
            )
            managed_gfwp_targets[pol_name] = vpc_name

    fw_tags_map = base_outputs.get("firewall_secure_tags") or {}
    managed_tag_values = (
        {v for v in fw_tags_map.values() if isinstance(v, str) and v}
        if isinstance(fw_tags_map, dict)
        else set()
    )

    core_project_set = {
        p for p in [on_prem_project, prod_host, prod_transit, dev_host, dev_transit] if p
    }
    vpc_projects = [p for p in [on_prem_project, prod_host, prod_transit] if p]
    all_managed_projects = sorted(core_project_set | svc_projects)

    folder_ids = []
    if core_outputs.get("base_folder_id"):
        folder_ids.append(core_outputs["base_folder_id"])
    for fmap_key in (
        "level2_folder_ids",
        "prod_level3_folder_ids",
        "dev_level3_folder_ids",
    ):
        fmap = core_outputs.get(fmap_key) or {}
        if isinstance(fmap, dict):
            folder_ids.extend(fmap.values())
    managed_folder_nums = {
        str(fid).replace("folders/", "").strip() for fid in folder_ids if fid
    }

    all_ok = True
    all_msgs = []

    dp_dirs = [base_arch_dir] if args.stage in ("networking", "base-arch") else (
        [core_dir] if is_foundation_only else [core_dir, base_arch_dir]
    )
    dp_ok, dp_msgs = check_deletion_protection_in_tfvars(dp_dirs)
    if not dp_ok:
        all_ok = False
    all_msgs.extend(dp_msgs)

    project_numbers, pnum_warnings = resolve_project_numbers(
        all_managed_projects, impersonate_sa=args.impersonate_sa
    )
    if pnum_warnings:
        all_ok = False
        all_msgs.extend(pnum_warnings)

    svpc_hosts = {p for p in (prod_host, dev_host) if p}
    target_projects = (
        sorted(svc_projects | set(vpc_projects))
        if args.stage in ("networking", "base-arch")
        else all_managed_projects
    )

    # Pre-fetch VMs so zonal VM Secure Tag bindings are checked/detached BEFORE deleting VMs.
    vms_by_project = {}
    with ThreadPoolExecutor(max_workers=min(8, len(target_projects) or 1)) as executor:
        vm_futs = {
            proj: executor.submit(_list_project_vms_raw, proj, args.impersonate_sa)
            for proj in target_projects
        }
        for proj, fut in vm_futs.items():
            vms_by_project[proj] = fut.result()

    if args.stage in ("all", "networking", "base-arch") and managed_tag_values:
        tag_targets = []
        for fid in folder_ids:
            clean_fid = str(fid).replace("folders/", "").strip()
            if clean_fid:
                tag_targets.append(
                    (f"//cloudresourcemanager.googleapis.com/folders/{clean_fid}", None)
                )
        for proj in all_managed_projects:
            pnum = project_numbers.get(proj)
            if pnum:
                tag_targets.append(
                    (f"//cloudresourcemanager.googleapis.com/projects/{pnum}", None)
                )
        vpc_sub_targets, vs_warnings = _collect_numeric_vpc_and_subnet_targets(
            vpc_projects, vpc_self_links_map, project_numbers, args.impersonate_sa
        )
        if vs_warnings:
            all_ok = False
            all_msgs.extend(vs_warnings)
        tag_targets.extend(vpc_sub_targets)

        for proj, (vms, vm_err) in vms_by_project.items():
            pnum = project_numbers.get(proj)
            if vm_err or not vms or not pnum:
                continue
            for vm in vms:
                vm_id = vm.get("id")
                zone = str(vm.get("zone", "")).split("/")[-1]
                if vm_id and zone:
                    tag_targets.append(
                        (
                            f"//compute.googleapis.com/projects/{pnum}/zones/{zone}/instances/{vm_id}",
                            zone,
                        )
                    )

        with ThreadPoolExecutor(max_workers=16) as executor:
            tag_futs = [
                executor.submit(
                    check_resource_tag_bindings,
                    parent_name,
                    managed_tag_values,
                    args.clean,
                    args.impersonate_sa,
                    location=loc,
                )
                for parent_name, loc in tag_targets
            ]
            for fut in tag_futs:
                ok, msgs = fut.result()
                if not ok:
                    all_ok = False
                all_msgs.extend(msgs)

    with ThreadPoolExecutor(max_workers=16) as executor:
        futures = []

        for proj in target_projects:
            vms, vm_err = vms_by_project[proj]
            if vm_err:
                all_ok = False
                all_msgs.append(
                    f"  [-] [{proj}] Failed to query Compute instances: {vm_err}"
                )
            else:
                futures.append(
                    executor.submit(
                        check_project_vms,
                        proj,
                        args.clean,
                        args.impersonate_sa,
                        prefetched_vms=vms,
                    )
                )
            futures.append(
                executor.submit(check_project_migs_and_gke, proj, args.impersonate_sa)
            )
            futures.append(
                executor.submit(
                    check_project_forwarding_rules,
                    proj,
                    args.clean,
                    args.impersonate_sa,
                )
            )
            futures.append(
                executor.submit(
                    check_project_liens,
                    proj,
                    args.clean,
                    access_token,
                    proj in svpc_hosts,
                    project_number=project_numbers.get(proj),
                )
            )

        if args.stage in ("all", "networking", "base-arch"):
            for proj in vpc_projects:
                futures.append(
                    executor.submit(
                        check_project_firewalls,
                        proj,
                        args.clean,
                        args.impersonate_sa,
                    )
                )
                futures.append(
                    executor.submit(
                        check_project_peerings_and_dns,
                        proj,
                        managed_peerings,
                        args.impersonate_sa,
                    )
                )
                futures.append(
                    executor.submit(
                        check_project_extra_network_blockers,
                        proj,
                        managed_ncc_spokes,
                        managed_gfwp_targets,
                        args.impersonate_sa,
                    )
                )

        for host_proj in [p for p in (prod_host, dev_host) if p]:
            futures.append(
                executor.submit(
                    check_extra_svpc_attachments,
                    host_proj,
                    svc_projects,
                    args.stage,
                    args.impersonate_sa,
                )
            )

        if args.stage in ("all", "foundation", "core"):
            expected_in_folders = (
                core_project_set if is_foundation_only else set(all_managed_projects)
            )
            for fid in folder_ids:
                futures.append(
                    executor.submit(
                        check_unmanaged_projects_in_folder,
                        fid,
                        expected_in_folders,
                        args.impersonate_sa,
                    )
                )
                futures.append(
                    executor.submit(
                        check_unmanaged_subfolders_in_folder,
                        fid,
                        managed_folder_nums,
                        args.impersonate_sa,
                    )
                )

        for future in futures:
            ok, msgs = future.result()
            if not ok:
                all_ok = False
            all_msgs.extend(msgs)

    print("\nPre-Teardown Blocker Report:")
    print("============================")
    if all_msgs:
        for m in all_msgs:
            print(m)
    else:
        print(
            "  [+] No teardown blockers detected across VPCs, tags, projects, or folders."
        )
    print("============================")

    if all_ok:
        print("PRE-TEARDOWN CHECK PASSED: Safe to proceed with terraform destroy.")
        sys.exit(0)
    print(
        "PRE-TEARDOWN CHECK FOUND BLOCKERS OR ERRORS: Run with --clean to auto-delete standalone VMs/firewalls/forwarding-rules/tag-bindings/liens, or resolve remaining issues manually before terraform destroy."
    )
    sys.exit(1)


if __name__ == "__main__":
    main()
