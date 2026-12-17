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
    get_access_token,
    get_impersonate_sa_default,
    is_unset_gcloud_value,
    member_prefix_for,
    rest_request,
    run_command,
)

PREFIX_PATTERN = re.compile(r"^[a-z0-9]{1,7}$")
ORG_ID_PATTERN = re.compile(r"^\d{1,30}$")
BILLING_ID_PATTERN = re.compile(r"^[A-Z0-9]{6}-[A-Z0-9]{6}-[A-Z0-9]{6}$")
BUCKET_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]$")

REQUIRED_BUCKET_OBJECT_PERMS = (
    "storage.objects.get",
    "storage.objects.create",
    "storage.objects.delete",
)


def _print_remediations(remediations):
    if not remediations:
        return
    print("============================================================")
    print("REMEDIATION COMMANDS (Copy & Paste to Resolve Failures):")
    print("============================================================")
    for r in remediations:
        print(r)
        print()
    print("============================================================\n")


def _normalize_org_id(org_id):
    return str(org_id).replace("organizations/", "").strip()


def _normalize_billing_id(billing_account_id):
    return str(billing_account_id).replace("billingAccounts/", "").strip().upper()


def check_terraform():
    print("Checking Terraform...")
    stdout, err = run_command(["terraform", "version", "-json"])
    if err:
        return False, f"Failed to run terraform: {err}"

    try:
        data = json.loads(stdout)
        version_str = data.get("terraform_version", "")
        print(f"  Found Terraform version: {version_str}")
        match = re.match(r"^(\d+)\.(\d+)\.(\d+)", version_str)
        if match:
            major, minor, _ = map(int, match.groups())
            if (major > 1) or (major == 1 and minor >= 9):
                return True, f"Terraform version {version_str} is >= 1.9"
            return False, f"Terraform version {version_str} is < 1.9. Please upgrade."
        return False, f"Could not parse Terraform version string: {version_str}"
    except Exception as e:
        return False, f"Failed to parse terraform version output: {e}"


def check_gcloud():
    print("Checking gcloud SDK...")
    _, err = run_command(["gcloud", "version", "--format=json"])
    if err:
        return False, f"gcloud SDK not found or failed to run: {err}"
    print("  gcloud SDK is installed.")
    return True, "gcloud SDK is installed"


def _get_token_email(access_token):
    if not access_token:
        return None
    data, err = rest_request(
        "https://www.googleapis.com/oauth2/v3/userinfo",
        token=access_token,
        method="GET",
        timeout=10,
    )
    if err or not isinstance(data, dict):
        return None
    return data.get("email")


def get_gcloud_auth_status():
    print("Checking gcloud authentication...")
    account, err = run_command(["gcloud", "config", "get-value", "account"])
    if err or is_unset_gcloud_value(account):
        return (
            False,
            "No active gcloud account found. Run 'gcloud auth login'.",
            None,
            None,
        )
    account = account.strip()
    print(f"  Active gcloud account: {account}")

    print("Checking Application Default Credentials (ADC)...")
    adc_token, adc_err = run_command(
        ["gcloud", "auth", "application-default", "print-access-token"]
    )
    if adc_err or not adc_token:
        return (
            False,
            f"ADC is not configured or invalid. Run 'gcloud auth application-default login'. Error: {adc_err}",
            account,
            None,
        )
    print("  ADC is configured.")
    return True, f"Authenticated as {account} with ADC configured.", account, adc_token


def check_gcloud_auth():
    ok, msg, _, _ = get_gcloud_auth_status()
    return ok, msg


def check_adc_matches_gcloud(active_account, adc_token):
    if not active_account or not adc_token:
        return True, None
    adc_email = _get_token_email(adc_token)
    if not adc_email:
        return True, None
    if adc_email.strip().lower() != active_account.strip().lower():
        return (
            False,
            f"Active gcloud account '{active_account}' differs from ADC account '{adc_email}' "
            f"(Terraform uses ADC). Run 'gcloud auth application-default login' with '{active_account}' to avoid identity mismatch.",
        )
    print(f"  ADC account matches active gcloud account ({adc_email}).")
    return True, None


def _generate_impersonated_token_via_adc(sa_email, quota_project=None, adc_token=None):
    if not adc_token:
        adc_token, adc_err = run_command(
            ["gcloud", "auth", "application-default", "print-access-token"]
        )
        if adc_err or not adc_token:
            return False, f"Could not read ADC token: {adc_err}"

    encoded_sa = urllib.parse.quote(sa_email, safe="")
    url = (
        f"https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/"
        f"{encoded_sa}:generateAccessToken"
    )
    headers = {}
    if quota_project and not is_unset_gcloud_value(quota_project):
        headers["X-Goog-User-Project"] = quota_project.strip()

    data, err = rest_request(
        url,
        token=adc_token,
        method="POST",
        body={"scope": ["https://www.googleapis.com/auth/cloud-platform"]},
        headers=headers,
        timeout=15,
    )
    if err:
        return False, f"{err} via ADC"
    if isinstance(data, dict) and data.get("accessToken"):
        return True, None
    return False, "IAM Credentials API did not return an accessToken."


def check_impersonation(sa_email, quota_project=None, adc_token=None):
    if not sa_email:
        return True, "No impersonation requested."

    print(f"Checking impersonation permissions for {sa_email}...")
    _, cli_err = run_command(
        [
            "gcloud",
            "auth",
            "print-access-token",
            f"--impersonate-service-account={sa_email}",
        ]
    )
    if cli_err:
        return (
            False,
            f"Failed to impersonate {sa_email} via gcloud CLI. Ensure you have 'roles/iam.serviceAccountTokenCreator' on the SA. Error: {cli_err}",
        )

    adc_ok, adc_err = _generate_impersonated_token_via_adc(
        sa_email, quota_project=quota_project, adc_token=adc_token
    )
    if not adc_ok:
        lower_err = (adc_err or "").lower()
        if (
            "service_disabled" in lower_err
            or "iamcredentials.googleapis.com" in lower_err
            and "has not been used" in lower_err
        ):
            hint = (
                "Enable 'iamcredentials.googleapis.com' in the quota/seed project "
                "and verify the ADC quota project ('gcloud auth application-default set-quota-project <PROJECT_ID>')."
            )
        elif "permission_denied" in lower_err or "http 403" in lower_err:
            hint = (
                "Verify the ADC identity holds 'roles/iam.serviceAccountTokenCreator' on the SA "
                "(and 'serviceusage.services.use' on the quota project), or re-run 'gcloud auth application-default login' "
                "with the same authorized account."
            )
        else:
            hint = "Check network connectivity and ADC configuration ('gcloud auth application-default login')."
        return (
            False,
            f"gcloud CLI impersonation succeeded, but Application Default Credentials (ADC) failed to impersonate {sa_email} "
            f"(Terraform uses ADC). {hint} Details: {adc_err}",
        )

    print("  Impersonation verified for both gcloud CLI and Terraform ADC.")
    return True, f"Successfully impersonated {sa_email} (CLI + ADC)"


def _is_unsupported_perm_error(err_str):
    if not err_str:
        return False
    lower = err_str.lower()
    return "http 400" in lower and (
        "is not valid" in lower or "invalid_argument" in lower
    )


def test_org_iam_permissions(clean_org_id, permissions, impersonated_sa=None):
    unique_perms = list(dict.fromkeys(p for p in permissions if p))
    if not unique_perms:
        return set(), set(), None

    token, err = get_access_token(impersonate_sa=impersonated_sa, runner=run_command)
    if err or not token:
        return None, set(), f"Could not obtain access token for permission check: {err}"

    url = f"https://cloudresourcemanager.googleapis.com/v1/organizations/{clean_org_id}:testIamPermissions"
    data, req_err = rest_request(
        url,
        token=token,
        method="POST",
        body={"permissions": unique_perms},
        timeout=15,
    )
    if not req_err and isinstance(data, dict):
        return set(data.get("permissions", [])), set(), None

    if _is_unsupported_perm_error(req_err) and len(unique_perms) > 1:
        granted = set()
        unsupported = set()
        last_err = None

        def _probe_single(perm):
            d, e = rest_request(
                url,
                token=token,
                method="POST",
                body={"permissions": [perm]},
                timeout=15,
            )
            return perm, d, e

        with ThreadPoolExecutor(max_workers=min(8, len(unique_perms))) as executor:
            for perm, d, e in executor.map(_probe_single, unique_perms):
                if not e and isinstance(d, dict):
                    granted.update(d.get("permissions", []))
                elif _is_unsupported_perm_error(e):
                    unsupported.add(perm)
                else:
                    unsupported.add(perm)
                    last_err = e

        return granted, unsupported, last_err

    return None, set(), req_err


def get_required_org_roles(topology="ncc"):
    """Return (role_id, role_label, test_perms_tuple, is_conditional) entries."""
    roles = [
        (
            "roles/resourcemanager.folderAdmin",
            "Folder Admin",
            ("resourcemanager.folders.create",),
            False,
        ),
        (
            "roles/resourcemanager.projectCreator",
            "Project Creator",
            ("resourcemanager.projects.create",),
            False,
        ),
        (
            "roles/resourcemanager.projectDeleter",
            "Project Deleter",
            ("resourcemanager.projects.delete",),
            False,
        ),
        (
            "roles/compute.xpnAdmin",
            "Shared VPC Admin",
            ("compute.organizations.enableXpnHost", "compute.subnetworks.setIamPolicy"),
            False,
        ),
        (
            "roles/compute.networkAdmin",
            "Compute Network Admin",
            ("compute.networks.create",),
            False,
        ),
        (
            "roles/compute.orgSecurityPolicyAdmin",
            "Compute Organization Security Policy Admin",
            ("compute.firewallPolicies.create",),
            False,
        ),
        (
            "roles/compute.orgSecurityResourceAdmin",
            "Compute Organization Resource Admin",
            ("compute.organizations.setSecurityPolicy",),
            False,
        ),
        (
            "roles/resourcemanager.tagAdmin",
            "Tag Administrator",
            ("resourcemanager.tagKeys.create",),
            False,
        ),
        (
            "roles/resourcemanager.tagUser",
            "Tag User",
            ("resourcemanager.hierarchyNodes.createTagBinding",),
            False,
        ),
    ]
    if topology == "ncc":
        roles.append(
            (
                "roles/networkconnectivity.admin",
                "Network Connectivity Center Admin",
                ("networkconnectivity.hubs.create",),
                False,
            )
        )
    roles.append(
        (
            "roles/orgpolicy.policyAdmin",
            "Organization Policy Admin",
            ("orgpolicy.policy.set",),
            True,
        )
    )
    return roles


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


def check_org_policies(org_id, impersonated_sa=None):
    """Probe key org policies that can block HA VPN, Shared VPC, or VPC peering."""
    if not org_id:
        return None, []

    clean_org_id = _normalize_org_id(org_id)
    if not ORG_ID_PATTERN.match(clean_org_id):
        return None, []

    print(f"Probing effective Organization Policies on organizations/{clean_org_id}...")
    constraints = [
        "compute.restrictVpnPeerIPs",
        "compute.restrictSharedVpcHostProjects",
        "compute.restrictVpcPeering",
    ]
    vpn_restricted = None
    warnings = []

    for constraint in constraints:
        cmd = [
            "gcloud",
            "org-policies",
            "describe",
            constraint,
            f"--organization={clean_org_id}",
            "--effective",
            "--format=json",
        ]
        if impersonated_sa:
            cmd.append(f"--impersonate-service-account={impersonated_sa}")
        stdout, err = run_command(cmd)
        if err or not stdout:
            print(f"  [!] Could not inspect effective '{constraint}' (skipping).")
            continue
        try:
            data = json.loads(stdout)
        except Exception:
            print(f"  [!] Could not parse effective '{constraint}' response (skipping).")
            continue

        restricted = _is_list_policy_restricted(data)
        if constraint == "compute.restrictVpnPeerIPs":
            vpn_restricted = restricted
            if restricted is True:
                msg = (
                    "Org policy 'compute.restrictVpnPeerIPs' restricts peer IPs; "
                    "'roles/orgpolicy.policyAdmin' will be required to reset it on the L1 lab folder in Step 4."
                )
                print(f"  [!] {msg}")
                warnings.append(msg)
            elif restricted is False:
                print(f"  [+] '{constraint}': allowAll (no reset required).")
        elif restricted is True:
            msg = (
                f"Org policy '{constraint}' is restricted on organizations/{clean_org_id}; "
                f"it may block Shared VPC or VPC Network Peering unless relaxed on the L1 lab folder."
            )
            print(f"  [!] {msg}")
            warnings.append(msg)
        elif restricted is False:
            print(f"  [+] '{constraint}': allowAll.")

    return vpn_restricted, warnings


def check_org_iam_roles(
    org_id,
    active_account,
    impersonated_sa,
    topology="ncc",
    require_org_policy_admin=False,
):
    if not org_id:
        return True, "Skipping Organization IAM role checks.", []

    clean_org_id = _normalize_org_id(org_id)
    if not ORG_ID_PATTERN.match(clean_org_id):
        return (
            False,
            f"Invalid organization ID '{clean_org_id}': expected digits only (without 'organizations/').",
            [],
        )

    target_identity = impersonated_sa if impersonated_sa else active_account
    if is_unset_gcloud_value(target_identity):
        return False, "Could not determine target identity for IAM check.", []

    required_roles = get_required_org_roles(topology=topology)
    print(
        f"Checking Organization IAM roles ({topology} topology) on organization {clean_org_id} for {target_identity}..."
    )

    testable_perms = [p for _, _, perms, _ in required_roles for p in perms]
    granted_perms, unsupported_perms, _ = test_org_iam_permissions(
        clean_org_id, testable_perms, impersonated_sa
    )

    cmd = ["gcloud", "organizations", "get-iam-policy", clean_org_id, "--format=json"]
    if impersonated_sa:
        cmd.append(f"--impersonate-service-account={impersonated_sa}")

    stdout, err = run_command(cmd)
    if err and impersonated_sa:
        stdout, err = run_command(
            ["gcloud", "organizations", "get-iam-policy", clean_org_id, "--format=json"]
        )

    role_to_members = defaultdict(list)
    conditional_role_to_members = defaultdict(list)
    if not err and stdout:
        try:
            policy = json.loads(stdout)
            for b in policy.get("bindings", []):
                if not isinstance(b, dict) or not b.get("role"):
                    continue
                if b.get("condition"):
                    conditional_role_to_members[b["role"]].extend(b.get("members", []))
                else:
                    role_to_members[b["role"]].extend(b.get("members", []))
        except Exception as e:
            return None, f"Failed to parse IAM policy: {e}", []
    elif granted_perms is None:
        return (
            None,
            f"Could not retrieve organization IAM policy or test permissions. Error: {err}",
            [],
        )

    user_member = f"user:{target_identity}"
    sa_member = f"serviceAccount:{target_identity}"
    has_broader_role = any(
        user_member in role_to_members.get(r, [])
        or sa_member in role_to_members.get(r, [])
        for r in ("roles/owner",)
    )

    unconfirmed_roles = []
    optional_warnings = []
    missing_role_ids = []
    missing_effective_perms = []

    for role_id, role_label, perms, is_conditional in required_roles:
        is_required = (not is_conditional) or require_org_policy_admin
        members = role_to_members.get(role_id, [])
        cond_members = conditional_role_to_members.get(role_id, [])
        direct_match = (user_member in members) or (sa_member in members)
        cond_match = (user_member in cond_members) or (sa_member in cond_members)

        tested = [
            p for p in perms if granted_perms is not None and p not in unsupported_perms
        ]
        untested = [
            p for p in perms if granted_perms is None or p in unsupported_perms
        ]
        missing_tested = [p for p in tested if p not in granted_perms]

        if missing_tested:
            missing_str = ", ".join(missing_tested)
            extra = ""
            if direct_match:
                extra = " (direct binding exists; an IAM Deny policy may be blocking it)"
            elif cond_match:
                extra = " (only a conditional binding exists and may not apply)"
            if is_required:
                print(
                    f"  [-] {role_label} ({role_id}): MISSING effective permission(s) '{missing_str}'{extra}"
                )
                missing_role_ids.append(role_id)
                missing_effective_perms.append(f"{role_id} ({missing_str})")
            else:
                print(
                    f"  [!] {role_label} ({role_id}): Not granted (only required if 'compute.restrictVpnPeerIPs' is enforced)"
                )
                optional_warnings.append(role_id)
        elif direct_match:
            print(f"  [+] {role_label} ({role_id}): CONFIRMED (direct unconditional binding)")
        elif has_broader_role:
            print(f"  [+] {role_label} ({role_id}): CONFIRMED (via roles/owner)")
        elif tested and not untested:
            print(
                f"  [+] {role_label} ({role_id}): CONFIRMED (effective permission verified)"
            )
        elif cond_match:
            print(
                f"  [!] {role_label} ({role_id}): Conditional IAM binding only (cannot verify condition statically)"
            )
            if is_required:
                unconfirmed_roles.append(role_id)
            else:
                optional_warnings.append(role_id)
        elif tested and untested:
            print(
                f"  [!] {role_label} ({role_id}): Verified {', '.join(tested)}; "
                f"could not test {', '.join(untested)} at org scope (no direct unconditional binding)"
            )
            if is_required:
                unconfirmed_roles.append(role_id)
            else:
                optional_warnings.append(role_id)
        else:
            suffix = (
                " (not testable via org testIamPermissions; may be inherited via a Google Group)"
                if unsupported_perms.intersection(perms)
                else " (may be inherited via a Google Group)"
            )
            print(
                f"  [!] {role_label} ({role_id}): Not directly bound to {target_identity}{suffix}"
            )
            if is_required:
                unconfirmed_roles.append(role_id)
            else:
                optional_warnings.append(role_id)

    if missing_effective_perms:
        return (
            False,
            f"Missing required organization permissions for {target_identity}: {', '.join(missing_effective_perms)}",
            missing_role_ids,
        )
    if unconfirmed_roles:
        return (
            None,
            (
                f"Verified testable organization permissions, but could not directly confirm {', '.join(unconfirmed_roles)} "
                f"for {target_identity} (may be inherited via a Google Group or scoped by a condition)."
            ),
            [],
        )
    if optional_warnings:
        return (
            None,
            (
                f"All required organization roles/permissions confirmed for {target_identity}; "
                f"optional role(s) not confirmed: {', '.join(optional_warnings)} (only needed if org policies restrict VPN peer IPs)."
            ),
            [],
        )
    return (
        True,
        f"Confirmed all required organization roles/permissions for {target_identity}",
        [],
    )


def check_prefix_collisions(prefix, org_id, impersonated_sa=None, allow_existing=False):
    if not prefix:
        return True, "Skipping prefix validation.", []

    clean_prefix = prefix.strip()
    if not PREFIX_PATTERN.match(clean_prefix):
        return (
            False,
            f"Invalid prefix '{clean_prefix}': must be 1 to 7 lowercase alphanumeric characters (^[a-z0-9]{{1,7}}$) with no hyphens.",
            [
                "# Choose a 1-7 character lowercase alphanumeric prefix (e.g., 'ncc', 'peer', 'lab01')."
            ],
        )

    if not org_id or allow_existing:
        return True, f"Prefix '{clean_prefix}' format is valid.", []

    clean_org_id = _normalize_org_id(org_id)
    print(
        f"Checking for existing lab collisions with prefix '{clean_prefix}' in organization {clean_org_id}..."
    )
    collisions = []
    check_warnings = []

    folder_name = f"fldr-{clean_prefix}-network-lab"
    folder_cmd = [
        "gcloud",
        "resource-manager",
        "folders",
        "list",
        f"--organization={clean_org_id}",
        f"--filter=displayName={folder_name}",
        "--format=json",
    ]
    if impersonated_sa:
        folder_cmd.append(f"--impersonate-service-account={impersonated_sa}")

    stdout, err = run_command(folder_cmd)
    if err:
        check_warnings.append(f"could not query folders ({err})")
    elif stdout:
        try:
            folders = json.loads(stdout)
            if not isinstance(folders, list):
                check_warnings.append("unexpected folder list response format")
            elif folders:
                fid = folders[0].get("name", "unknown")
                collisions.append(f"Folder '{folder_name}' ({fid})")
        except Exception as e:
            check_warnings.append(f"could not parse folder list ({e})")

    expected_tag_keys = {f"{clean_prefix}-quarantine", f"{clean_prefix}-workload"}
    tag_cmd = [
        "gcloud",
        "resource-manager",
        "tags",
        "keys",
        "list",
        f"--parent=organizations/{clean_org_id}",
        "--format=json",
    ]
    if impersonated_sa:
        tag_cmd.append(f"--impersonate-service-account={impersonated_sa}")

    tag_out, tag_err = run_command(tag_cmd)
    if tag_err:
        check_warnings.append(f"could not query org TagKeys ({tag_err})")
    elif tag_out:
        try:
            tag_keys = json.loads(tag_out)
            if not isinstance(tag_keys, list):
                check_warnings.append("unexpected TagKey list response format")
            else:
                for tk in tag_keys:
                    short_name = tk.get("shortName")
                    if short_name in expected_tag_keys:
                        collisions.append(
                            f"TagKey '{short_name}' ({tk.get('name', 'unknown')})"
                        )
        except Exception as e:
            check_warnings.append(f"could not parse TagKey list ({e})")

    if collisions:
        details = "; ".join(collisions)
        return (
            None,
            f"Prefix '{clean_prefix}' collision(s) already exist under organizations/{clean_org_id}: {details}. "
            f"Use a distinct prefix (<=7 chars) if deploying a new lab side-by-side, or reuse the existing lab directory with --resume.",
            [],
        )
    if check_warnings:
        return (
            None,
            f"Prefix '{clean_prefix}' format is valid, but collision check was incomplete: {'; '.join(check_warnings)}.",
            [],
        )

    print(
        f"  [+] Prefix '{clean_prefix}' is valid with no top-level folder or TagKey collisions."
    )
    return True, f"Prefix '{clean_prefix}' is valid and available", []


def check_billing_account(
    billing_account_id, target_identity, member_prefix, impersonated_sa
):
    if not billing_account_id:
        return True, "Skipping Billing Account check.", []

    clean_id = _normalize_billing_id(billing_account_id)
    if not BILLING_ID_PATTERN.match(clean_id):
        return (
            False,
            f"Invalid billing account ID '{clean_id}': expected format XXXXXX-XXXXXX-XXXXXX.",
            [],
        )

    remedy = (
        f"# Grant Billing Account User role on {clean_id} to {target_identity}:\n"
        f"gcloud billing accounts add-iam-policy-binding {clean_id} \\\n"
        f'  --member="{member_prefix}:{target_identity}" \\\n'
        f'  --role="roles/billing.user"'
    )

    print(f"Checking Billing Account {clean_id} for {target_identity}...")
    cmd = ["gcloud", "billing", "accounts", "describe", clean_id, "--format=json"]
    if impersonated_sa:
        cmd.append(f"--impersonate-service-account={impersonated_sa}")

    # Do NOT fall back to the active user when impersonating: the execution identity itself
    # must hold roles/billing.user to link newly created lab projects in 01-foundation and 02-networking.
    stdout, err = run_command(cmd)
    if err:
        return (
            False,
            f"Execution identity '{target_identity}' cannot access billing account {clean_id} (ensure roles/billing.user is granted). Error: {err}",
            [remedy],
        )

    try:
        data = json.loads(stdout)
        is_open = data.get("open", False)
        display_name = data.get("displayName", clean_id)
    except Exception as e:
        return None, f"Failed to parse billing account output: {e}", []

    if not is_open:
        return (
            False,
            f"Billing account '{display_name}' ({clean_id}) is CLOSED.",
            [
                f"# Reopen billing account {clean_id} in Google Cloud Console or select an open billing account:\n"
                f"# https://console.cloud.google.com/billing/{clean_id}"
            ],
        )

    token, tok_err = get_access_token(
        impersonate_sa=impersonated_sa, runner=run_command
    )
    if tok_err or not token:
        return (
            None,
            f"Billing account '{display_name}' ({clean_id}) is OPEN, but could not verify 'billing.resourceAssociations.create' (token error: {tok_err}).",
            [],
        )

    perm_url = f"https://cloudbilling.googleapis.com/v1/billingAccounts/{clean_id}:testIamPermissions"
    perm_data, perm_err = rest_request(
        perm_url,
        token=token,
        method="POST",
        body={"permissions": ["billing.resourceAssociations.create"]},
        timeout=15,
    )
    if perm_err or not isinstance(perm_data, dict):
        return (
            None,
            f"Billing account '{display_name}' ({clean_id}) is OPEN, but could not verify 'billing.resourceAssociations.create': {perm_err}",
            [],
        )

    granted = set(perm_data.get("permissions", []))
    if "billing.resourceAssociations.create" not in granted:
        return (
            False,
            f"Billing account '{display_name}' ({clean_id}) is OPEN, but '{target_identity}' lacks 'billing.resourceAssociations.create' (read-only access is insufficient; grant roles/billing.user).",
            [remedy],
        )

    print(
        f"  [+] Billing Account '{display_name}' ({clean_id}) is OPEN and '{target_identity}' can link projects."
    )
    return True, f"Billing account {clean_id} is open and linkable", []


def check_project(project_id, impersonated_sa):
    if not project_id or is_unset_gcloud_value(project_id):
        return True, "Skipping Project existence check.", []

    clean_proj = project_id.strip()
    target_desc = impersonated_sa if impersonated_sa else "current user"
    print(f"Checking seed Google Cloud Project '{clean_proj}'...")
    cmd = ["gcloud", "projects", "describe", clean_proj, "--format=json"]
    if impersonated_sa:
        cmd.append(f"--impersonate-service-account={impersonated_sa}")

    stdout, err = run_command(cmd)
    checked_via_user_fallback = False
    if err and impersonated_sa:
        user_stdout, user_err = run_command(
            ["gcloud", "projects", "describe", clean_proj, "--format=json"]
        )
        if not user_err and user_stdout:
            stdout, err = user_stdout, None
            checked_via_user_fallback = True

    if err:
        remedies = [
            f"# Verify the seed project ID is spelled correctly or create the project:\n"
            f"gcloud projects create {clean_proj}"
        ]
        return (
            False,
            f"Project '{clean_proj}' does not exist or cannot be accessed by {target_desc}. Error: {err}",
            remedies,
        )

    try:
        data = json.loads(stdout)
        lifecycle = data.get("lifecycleState", "UNKNOWN")
        name = data.get("name", clean_proj)
        if lifecycle == "ACTIVE":
            if checked_via_user_fallback:
                print(
                    f"  [+] Project '{name}' ({clean_proj}) is ACTIVE (verified via active user; SA lacks project-level describe, ensure bucket-level access)."
                )
            else:
                print(
                    f"  [+] Project '{name}' ({clean_proj}) is ACTIVE and accessible by {target_desc}."
                )
            return True, f"Project '{clean_proj}' is active", []

        remedies = [
            f"# Project '{clean_proj}' is in lifecycle state '{lifecycle}'. Restore it or use an ACTIVE project:\n"
            f"gcloud projects undelete {clean_proj}"
        ]
        return (
            False,
            f"Project '{clean_proj}' is in state '{lifecycle}' (Expected ACTIVE).",
            remedies,
        )
    except Exception as e:
        return None, f"Failed to parse project describe output: {e}", []


def check_state_bucket(
    bucket_name,
    target_project,
    impersonated_sa,
    location="us-east4",
    target_identity=None,
):
    if not bucket_name:
        return True, "Skipping GCS State Bucket check.", []

    clean_bucket = bucket_name.strip()
    if clean_bucket.startswith("gs://"):
        clean_bucket = clean_bucket[len("gs://") :]
    clean_bucket = clean_bucket.rstrip("/")

    if "/" in clean_bucket or not BUCKET_NAME_PATTERN.match(clean_bucket):
        return (
            False,
            f"Invalid GCS bucket name '{bucket_name}': provide a bare bucket name without an object prefix (e.g., 'my-tfstate').",
            [],
        )

    target_desc = impersonated_sa if impersonated_sa else (target_identity or "current user")
    identity_for_iam = impersonated_sa or target_identity
    iam_prefix = member_prefix_for(identity_for_iam) if identity_for_iam else "user"

    print(f"Checking GCS State Bucket gs://{clean_bucket} access for {target_desc}...")
    cmd = [
        "gcloud",
        "storage",
        "buckets",
        "describe",
        f"gs://{clean_bucket}",
        "--format=json",
    ]
    if impersonated_sa:
        cmd.append(f"--impersonate-service-account={impersonated_sa}")

    stdout, err = run_command(cmd)
    proj = target_project or "<PROJECT_ID>"
    grant_remedy = None
    if identity_for_iam:
        grant_remedy = (
            f"# Grant Storage Legacy Bucket Reader & Storage Object Admin roles on gs://{clean_bucket}:\n"
            f"gcloud storage buckets add-iam-policy-binding gs://{clean_bucket} "
            f'--member="{iam_prefix}:{identity_for_iam}" --role="roles/storage.legacyBucketReader"\n'
            f"gcloud storage buckets add-iam-policy-binding gs://{clean_bucket} "
            f'--member="{iam_prefix}:{identity_for_iam}" --role="roles/storage.objectAdmin"'
        )

    if err:
        remedies = [
            f"# Create GCS state bucket (if it does not exist) with uniform bucket-level access, public access prevention, and versioning:\n"
            f"gcloud storage buckets create gs://{clean_bucket} --project={proj} --location={location} "
            f"--uniform-bucket-level-access --public-access-prevention --versioning"
        ]
        if grant_remedy:
            remedies.append(grant_remedy)
        return (
            False,
            f"Cannot access bucket gs://{clean_bucket} as {target_desc}. Error: {err}",
            remedies,
        )

    posture_notes = []
    if stdout:
        try:
            meta = json.loads(stdout)
            if isinstance(meta, dict):
                ubla = meta.get("uniform_bucket_level_access")
                if ubla is None:
                    ubla = (
                        meta.get("iamConfiguration", {})
                        .get("uniformBucketLevelAccess", {})
                        .get("enabled")
                    )
                if ubla is False:
                    posture_notes.append("uniform bucket-level access disabled")

                pap = meta.get("public_access_prevention") or meta.get(
                    "iamConfiguration", {}
                ).get("publicAccessPrevention")
                if pap and str(pap).lower() != "enforced":
                    posture_notes.append(f"public access prevention is '{pap}'")

                versioning = meta.get("versioning_enabled")
                if versioning is None and isinstance(meta.get("versioning"), dict):
                    versioning = meta["versioning"].get("enabled")
                if versioning is not True:
                    posture_notes.append("object versioning disabled")
        except Exception:
            pass

    for note in posture_notes:
        print(f"  [!] Bucket gs://{clean_bucket}: {note}.")

    token, tok_err = get_access_token(
        impersonate_sa=impersonated_sa, runner=run_command
    )
    if tok_err or not token:
        return (
            None,
            f"Bucket gs://{clean_bucket} metadata is accessible, but object write/delete permissions could not be verified ({tok_err}).",
            [],
        )

    encoded_bucket = urllib.parse.quote(clean_bucket, safe="")
    query = urllib.parse.urlencode(
        [("permissions", p) for p in REQUIRED_BUCKET_OBJECT_PERMS]
    )
    perm_url = f"https://storage.googleapis.com/storage/v1/b/{encoded_bucket}/iam/testPermissions?{query}"
    perm_data, perm_err = rest_request(perm_url, token=token, method="GET", timeout=15)
    if perm_err or not isinstance(perm_data, dict):
        return (
            None,
            f"Bucket gs://{clean_bucket} metadata is accessible, but object write/delete permissions could not be verified ({perm_err}).",
            [],
        )

    granted = set(perm_data.get("permissions", []))
    missing = [p for p in REQUIRED_BUCKET_OBJECT_PERMS if p not in granted]
    if missing:
        remedies = [grant_remedy] if grant_remedy else []
        return (
            False,
            f"Bucket gs://{clean_bucket} is readable, but {target_desc} is missing {', '.join(missing)}.",
            remedies,
        )

    suffix = f" (notes: {'; '.join(posture_notes)})" if posture_notes else ""
    print(f"  [+] Bucket gs://{clean_bucket} is accessible with object read/write/delete for {target_desc}.")
    return True, f"Bucket gs://{clean_bucket} is accessible and writable{suffix}", []


def main():
    parser = argparse.ArgumentParser(
        description="Check prerequisites for deploying network lab."
    )
    parser.add_argument(
        "--project",
        help="Target seed Google Cloud project ID (e.g. for hosting the GCS state bucket)",
    )
    parser.add_argument(
        "--impersonate-sa",
        default=get_impersonate_sa_default(),
        help="Service Account email to impersonate (defaults to GOOGLE_IMPERSONATE_SERVICE_ACCOUNT or CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT)",
    )
    parser.add_argument(
        "--org-id",
        help="Organization ID to check required Organization IAM roles",
    )
    parser.add_argument(
        "--billing-account",
        help="Billing Account ID to verify open status and roles/billing.user access",
    )
    parser.add_argument(
        "--state-bucket",
        help="Optional GCS bucket name (without object prefix) to verify Terraform remote state access",
    )
    parser.add_argument(
        "--bucket-location",
        default="us-east4",
        help="GCS bucket location for remediation commands (default: us-east4)",
    )
    parser.add_argument(
        "--topology",
        choices=["ncc", "vpc-peering"],
        default="ncc",
        help="Lab topology being deployed: 'ncc' (default) or 'vpc-peering'",
    )
    parser.add_argument(
        "--prefix",
        help="Optional 1-7 character lowercase alphanumeric naming prefix to validate and check for collisions",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Allow existing lab folders/TagKeys when resuming an existing deployment",
    )
    args = parser.parse_args()

    success = True
    remediations = []

    tf_ok, tf_msg = check_terraform()
    print(f"  Status: {'PASS' if tf_ok else 'FAIL'} - {tf_msg}\n")
    if not tf_ok:
        success = False
        remediations.append(
            "# Install or upgrade Terraform to version >= 1.9.0:\n"
            "# https://developer.hashicorp.com/terraform/install"
        )

    gc_ok, gc_msg = check_gcloud()
    print(f"  Status: {'PASS' if gc_ok else 'FAIL'} - {gc_msg}\n")
    if not gc_ok:
        remediations.append(
            "# Install the Google Cloud SDK (gcloud CLI):\n"
            "# https://cloud.google.com/sdk/docs/install"
        )
        _print_remediations(remediations)
        print("Some prerequisites FAILED. Please install gcloud SDK before continuing.")
        sys.exit(1)

    auth_ok, auth_msg, active_account, adc_token = get_gcloud_auth_status()
    print(f"  Status: {'PASS' if auth_ok else 'FAIL'} - {auth_msg}\n")
    if not auth_ok:
        remediations.append(
            "# Authenticate gcloud CLI and Application Default Credentials:\n"
            "gcloud auth login\n"
            "gcloud auth application-default login"
        )
        _print_remediations(remediations)
        print(
            "Some prerequisites FAILED. Please authenticate gcloud and ADC before continuing."
        )
        sys.exit(1)

    active_project = None
    if not args.project:
        raw_proj, _ = run_command(["gcloud", "config", "get-value", "project"])
        if not is_unset_gcloud_value(raw_proj):
            active_project = raw_proj.strip()

    target_project = args.project.strip() if args.project else active_project
    target_identity = args.impersonate_sa.strip() if args.impersonate_sa else active_account
    impersonate_sa = args.impersonate_sa.strip() if args.impersonate_sa else None
    member_prefix = member_prefix_for(target_identity)

    if not impersonate_sa:
        match_ok, match_warn = check_adc_matches_gcloud(active_account, adc_token)
        if not match_ok and match_warn:
            print(f"  Status: WARNING - {match_warn}\n")

    if impersonate_sa:
        imp_ok, imp_msg = check_impersonation(
            impersonate_sa, quota_project=target_project, adc_token=adc_token
        )
        print(f"  Status: {'PASS' if imp_ok else 'FAIL'} - {imp_msg}\n")
        if not imp_ok:
            if active_account:
                caller_prefix = member_prefix_for(active_account)
                remediations.append(
                    f"# Grant Service Account Token Creator on {impersonate_sa} to {active_account}:\n"
                    f"gcloud iam service-accounts add-iam-policy-binding {impersonate_sa} \\\n"
                    f'  --member="{caller_prefix}:{active_account}" \\\n'
                    f'  --role="roles/iam.serviceAccountTokenCreator"'
                )
            _print_remediations(remediations)
            print(
                "Some prerequisites FAILED. Fix Service Account impersonation before running downstream checks."
            )
            sys.exit(1)

    if target_project:
        proj_ok, proj_msg, proj_remedies = check_project(target_project, impersonate_sa)
        if proj_ok is True:
            print(f"  Status: PASS - {proj_msg}\n")
        elif proj_ok is False:
            print(f"  Status: FAIL - {proj_msg}\n")
            success = False
            remediations.extend(proj_remedies)
        else:
            print(f"  Status: WARNING - {proj_msg}\n")

    vpn_restricted = None
    if args.org_id:
        clean_org_id = _normalize_org_id(args.org_id)
        if not ORG_ID_PATTERN.match(clean_org_id):
            print(
                f"  Status: FAIL - Invalid organization ID '{clean_org_id}': expected digits only.\n"
            )
            success = False
        else:
            vpn_restricted, _ = check_org_policies(clean_org_id, impersonate_sa)
            print()
            op_ok, op_msg, missing_roles = check_org_iam_roles(
                clean_org_id,
                active_account,
                impersonate_sa,
                topology=args.topology,
                require_org_policy_admin=(vpn_restricted is True),
            )
            if op_ok is True:
                print(f"  Status: PASS - {op_msg}\n")
            elif op_ok is False:
                print(f"  Status: FAIL - {op_msg}\n")
                success = False
                roles_to_grant = missing_roles or [
                    r[0]
                    for r in get_required_org_roles(topology=args.topology)
                    if not r[3] or vpn_restricted is True
                ]
                roles_str = " \\\n  ".join(roles_to_grant)
                remediations.append(
                    f"# Grant missing Organization IAM roles on organization {clean_org_id} to {target_identity}:\n"
                    f"for ROLE in {roles_str}; do\n"
                    f"  gcloud organizations add-iam-policy-binding {clean_org_id} \\\n"
                    f'    --member="{member_prefix}:{target_identity}" \\\n'
                    f'    --role="$ROLE"\n'
                    f"done"
                )
            else:
                print(f"  Status: WARNING - {op_msg}\n")

    if args.prefix:
        pfx_ok, pfx_msg, pfx_remedies = check_prefix_collisions(
            args.prefix,
            args.org_id,
            impersonated_sa=impersonate_sa,
            allow_existing=args.resume,
        )
        if pfx_ok is True:
            print(f"  Status: PASS - {pfx_msg}\n")
        elif pfx_ok is False:
            print(f"  Status: FAIL - {pfx_msg}\n")
            success = False
            remediations.extend(pfx_remedies)
        else:
            print(f"  Status: WARNING - {pfx_msg}\n")

    if args.billing_account:
        ba_ok, ba_msg, ba_remedies = check_billing_account(
            args.billing_account,
            target_identity,
            member_prefix,
            impersonate_sa,
        )
        if ba_ok is True:
            print(f"  Status: PASS - {ba_msg}\n")
        elif ba_ok is False:
            print(f"  Status: FAIL - {ba_msg}\n")
            success = False
            remediations.extend(ba_remedies)
        else:
            print(f"  Status: WARNING - {ba_msg}\n")

    if args.state_bucket:
        sb_ok, sb_msg, sb_remedies = check_state_bucket(
            args.state_bucket,
            target_project,
            impersonate_sa,
            location=args.bucket_location,
            target_identity=target_identity,
        )
        if sb_ok is True:
            print(f"  Status: PASS - {sb_msg}\n")
        elif sb_ok is False:
            print(f"  Status: FAIL - {sb_msg}\n")
            success = False
            remediations.extend(sb_remedies)
        else:
            print(f"  Status: WARNING - {sb_msg}\n")

    _print_remediations(remediations)

    if success:
        print("All critical prerequisites PASSED.")
        sys.exit(0)
    print(
        "Some prerequisites FAILED. Please resolve them using the commands above before deploying."
    )
    sys.exit(1)


if __name__ == "__main__":
    main()
