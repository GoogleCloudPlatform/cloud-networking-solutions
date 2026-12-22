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

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True

SCRIPTS_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "scripts")
)


def _load_script(module_name, filename):
    spec = importlib.util.spec_from_file_location(
        module_name, os.path.join(SCRIPTS_DIR, filename)
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


common = _load_script("_common_test", "_common.py")
check_prereqs = _load_script("check_prereqs", "check_prereqs.py")
check_teardown = _load_script("check_teardown", "check_teardown.py")
verify_deployment = _load_script("verify_deployment", "verify_deployment.py")
find_vars = _load_script("find_vars", "find_vars.py")
summarize_plan = _load_script("summarize_plan", "summarize_plan.py")


class CommonHelpersTests(unittest.TestCase):

    def test_run_command_handles_timeout(self):
        with mock.patch.object(
            subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(cmd=["gcloud", "info"], timeout=5),
        ):
            out, err = common.run_command(["gcloud", "info"], timeout=5)
        self.assertIsNone(out)
        self.assertIn("timed out after 5s", err)

    def test_is_not_found_rejects_ambiguous_deleted_errors(self):
        self.assertTrue(common.is_not_found_or_disabled("HTTP 404: NOT_FOUND"))
        self.assertTrue(common.is_not_found_or_disabled("Project is DELETE_REQUESTED"))
        self.assertFalse(
            common.is_not_found_or_disabled("Resource cannot be deleted while in use")
        )
        self.assertFalse(
            common.is_not_found_or_disabled("The service account was deleted")
        )
        self.assertFalse(common.is_not_found_or_disabled("SERVICE_DISABLED"))
        self.assertTrue(
            common.is_not_found_or_disabled("SERVICE_DISABLED", allow_service_disabled=True)
        )

    def test_identity_and_unset_helpers(self):
        self.assertEqual(common.member_prefix_for("bot@proj.iam.gserviceaccount.com"), "serviceAccount")
        self.assertEqual(common.member_prefix_for("alice@example.com"), "user")
        self.assertTrue(common.is_unset_gcloud_value("(unset)"))
        self.assertTrue(common.is_unset_gcloud_value(""))
        self.assertFalse(common.is_unset_gcloud_value("alice@example.com"))


class CheckPrereqsTests(unittest.TestCase):

    def test_check_terraform_versions(self):
        for ver, expected in (("1.9.0", True), ("1.14.1", True), ("2.0.0", True), ("1.8.5", False), ("bad", False)):
            with mock.patch.object(
                check_prereqs,
                "run_command",
                return_value=(json.dumps({"terraform_version": ver}), None),
            ):
                ok, _ = check_prereqs.check_terraform()
            self.assertIs(ok, expected, f"version={ver}")

    def test_required_org_roles_and_permissions(self):
        ncc = {r[0]: r for r in check_prereqs.get_required_org_roles("ncc")}
        peer = {r[0]: r for r in check_prereqs.get_required_org_roles("vpc-peering")}

        self.assertIn("roles/networkconnectivity.admin", ncc)
        self.assertNotIn("roles/networkconnectivity.admin", peer)
        self.assertIn("resourcemanager.hierarchyNodes.createTagBinding", ncc["roles/resourcemanager.tagUser"][2])
        self.assertNotIn("resourcemanager.tagValues.list", ncc["roles/resourcemanager.tagUser"][2])
        self.assertIn("compute.subnetworks.setIamPolicy", ncc["roles/compute.xpnAdmin"][2])
        self.assertTrue(ncc["roles/orgpolicy.policyAdmin"][3])
        self.assertFalse(ncc["roles/compute.networkAdmin"][3])

    def test_org_iam_permissions_falls_back_on_http_400_unsupported(self):
        def fake_rest(url, token=None, method="POST", body=None, **kwargs):
            perms = body["permissions"]
            if len(perms) > 1 or perms == ["compute.networks.create"]:
                return None, "HTTP 400: Permission compute.networks.create is not valid for this resource"
            if perms == ["resourcemanager.folders.create"]:
                return {"permissions": ["resourcemanager.folders.create"]}, None
            return {"permissions": []}, None

        with mock.patch.object(check_prereqs, "get_access_token", return_value=("tok", None)), mock.patch.object(
            check_prereqs, "rest_request", side_effect=fake_rest
        ):
            granted, unsupported, err = check_prereqs.test_org_iam_permissions(
                "12345",
                ["resourcemanager.folders.create", "compute.networks.create", "orgpolicy.policy.set"],
            )
        self.assertIsNone(err)
        self.assertEqual(granted, {"resourcemanager.folders.create"})
        self.assertEqual(unsupported, {"compute.networks.create"})

    def test_check_org_iam_roles_ignores_conditional_and_respects_optional_policy_admin(self):
        all_required_perms = {
            p
            for _, _, perms, is_cond in check_prereqs.get_required_org_roles("vpc-peering")
            if not is_cond
            for p in perms
        }
        policy = {
            "bindings": [
                {
                    "role": "roles/resourcemanager.tagUser",
                    "members": ["user:alice@example.com"],
                    "condition": {"expression": "request.time < timestamp('2099-01-01T00:00:00Z')"},
                }
            ]
        }

        with mock.patch.object(
            check_prereqs,
            "test_org_iam_permissions",
            return_value=(all_required_perms, set(), None),
        ), mock.patch.object(
            check_prereqs, "run_command", return_value=(json.dumps(policy), None)
        ):
            ok_opt, msg_opt, _ = check_prereqs.check_org_iam_roles(
                "12345", "alice@example.com", None, topology="vpc-peering", require_org_policy_admin=False
            )
            ok_req, _, missing_req = check_prereqs.check_org_iam_roles(
                "12345", "alice@example.com", None, topology="vpc-peering", require_org_policy_admin=True
            )
        self.assertIsNone(ok_opt)
        self.assertIn("optional role(s)", msg_opt)
        self.assertIs(ok_req, False)
        self.assertEqual(missing_req, ["roles/orgpolicy.policyAdmin"])

        # Missing tagUser permission fails even when a conditional binding exists.
        without_tag_user = all_required_perms - {"resourcemanager.hierarchyNodes.createTagBinding"}
        with mock.patch.object(
            check_prereqs,
            "test_org_iam_permissions",
            return_value=(without_tag_user, set(), None),
        ), mock.patch.object(
            check_prereqs, "run_command", return_value=(json.dumps(policy), None)
        ):
            ok_tu, _, missing_tu = check_prereqs.check_org_iam_roles(
                "12345", "alice@example.com", None, topology="vpc-peering"
            )
        self.assertIs(ok_tu, False)
        self.assertIn("roles/resourcemanager.tagUser", missing_tu)

    def test_billing_impersonation_no_fallback_and_checks_link_permission(self):
        calls = []

        def fake_run(cmd):
            calls.append(cmd)
            return None, "PERMISSION_DENIED: caller does not have permission"

        with mock.patch.object(check_prereqs, "run_command", side_effect=fake_run):
            ok, msg, remedies = check_prereqs.check_billing_account(
                "012345-6789AB-CDEF01",
                "tf-runner@proj.iam.gserviceaccount.com",
                "serviceAccount",
                "tf-runner@proj.iam.gserviceaccount.com",
            )
        self.assertIs(ok, False)
        self.assertEqual(len(calls), 1)
        self.assertIn("cannot access billing account", msg)
        self.assertTrue(any("roles/billing.user" in r for r in remedies))

        # Open billing account without billing.resourceAssociations.create fails (catches viewer-only).
        with mock.patch.object(
            check_prereqs,
            "run_command",
            side_effect=[(json.dumps({"open": True, "displayName": "Main"}), None), ("tok", None)],
        ), mock.patch.object(
            check_prereqs, "rest_request", return_value=({"permissions": []}, None)
        ):
            ok_ro, msg_ro, _ = check_prereqs.check_billing_account(
                "012345-6789AB-CDEF01", "alice@example.com", "user", None
            )
        self.assertIs(ok_ro, False)
        self.assertIn("billing.resourceAssociations.create", msg_ro)

    def test_impersonation_checks_cli_and_adc_with_specific_hint(self):
        with mock.patch.object(
            check_prereqs, "run_command", return_value=("cli-token", None)
        ), mock.patch.object(
            check_prereqs,
            "_generate_impersonated_token_via_adc",
            return_value=(False, "HTTP 403: SERVICE_DISABLED iamcredentials.googleapis.com has not been used via ADC"),
        ):
            ok, msg = check_prereqs.check_impersonation(
                "tf-runner@proj.iam.gserviceaccount.com", quota_project="seed-proj"
            )
        self.assertFalse(ok)
        self.assertIn("Enable 'iamcredentials.googleapis.com'", msg)
        self.assertNotIn("application-default login", msg)

    def test_adc_mismatch_warning(self):
        with mock.patch.object(check_prereqs, "_get_token_email", return_value="other@example.com"):
            ok, warn = check_prereqs.check_adc_matches_gcloud("alice@example.com", "tok")
        self.assertFalse(ok)
        self.assertIn("differs from ADC account", warn)

    def test_prefix_collision_folder_tagkey_and_error(self):
        ok, msg, _ = check_prereqs.check_prefix_collisions("too-long-prefix", "12345")
        self.assertIs(ok, False)
        self.assertIn("Invalid prefix", msg)

        with mock.patch.object(
            check_prereqs,
            "run_command",
            side_effect=[("[]", None), (json.dumps([{"shortName": "ncc-workload", "name": "tagKeys/1"}]), None)],
        ):
            ok_tk, msg_tk, _ = check_prereqs.check_prefix_collisions("ncc", "12345")
        self.assertIsNone(ok_tk)
        self.assertIn("TagKey 'ncc-workload'", msg_tk)

        # API error must warn (None), never silently pass (True).
        with mock.patch.object(
            check_prereqs,
            "run_command",
            side_effect=[(None, "PERMISSION_DENIED"), ("[]", None)],
        ):
            ok_err, msg_err, _ = check_prereqs.check_prefix_collisions("ncc", "12345")
        self.assertIsNone(ok_err)
        self.assertIn("incomplete", msg_err)

    def test_check_state_bucket_prefix_and_write_perms(self):
        ok_bad, msg_bad, _ = check_prereqs.check_state_bucket("gs://my-bucket/prefix", "p", None)
        self.assertIs(ok_bad, False)
        self.assertIn("without an object prefix", msg_bad)

        with mock.patch.object(
            check_prereqs,
            "run_command",
            side_effect=[(json.dumps({"uniform_bucket_level_access": True, "versioning_enabled": True}), None), ("tok", None)],
        ), mock.patch.object(
            check_prereqs,
            "rest_request",
            return_value=({"permissions": ["storage.objects.get"]}, None),
        ):
            ok_ro, msg_ro, _ = check_prereqs.check_state_bucket("my-bucket", "p", None, target_identity="a@example.com")
        self.assertIs(ok_ro, False)
        self.assertIn("storage.objects.create", msg_ro)

    def test_main_prints_remediations_on_early_exit_and_stops_on_impersonation_fail(self):
        buf = io.StringIO()
        with mock.patch.object(sys, "argv", ["check_prereqs.py"]), mock.patch.object(
            check_prereqs, "check_terraform", return_value=(False, "old")
        ), mock.patch.object(
            check_prereqs, "check_gcloud", return_value=(True, "ok")
        ), mock.patch.object(
            check_prereqs, "get_gcloud_auth_status", return_value=(False, "no auth", None, None)
        ), mock.patch("sys.stdout", buf):
            with self.assertRaises(SystemExit) as ctx:
                check_prereqs.main()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("REMEDIATION COMMANDS", buf.getvalue())
        self.assertIn("gcloud auth login", buf.getvalue())

        buf2 = io.StringIO()
        with mock.patch.object(
            sys, "argv", ["check_prereqs.py", "--org-id", "12345"]
        ), mock.patch.dict(
            os.environ, {"GOOGLE_IMPERSONATE_SERVICE_ACCOUNT": "target@p.iam.gserviceaccount.com"}, clear=False
        ), mock.patch.object(
            check_prereqs, "check_terraform", return_value=(True, "ok")
        ), mock.patch.object(
            check_prereqs, "check_gcloud", return_value=(True, "ok")
        ), mock.patch.object(
            check_prereqs, "get_gcloud_auth_status", return_value=(True, "ok", "caller@p.iam.gserviceaccount.com", "adc-tok")
        ), mock.patch.object(
            check_prereqs, "run_command", return_value=("", None)
        ), mock.patch.object(
            check_prereqs, "check_impersonation", return_value=(False, "denied")
        ), mock.patch.object(
            check_prereqs, "check_org_iam_roles"
        ) as mock_iam, mock.patch("sys.stdout", buf2):
            with self.assertRaises(SystemExit) as ctx2:
                check_prereqs.main()
        self.assertEqual(ctx2.exception.code, 1)
        mock_iam.assert_not_called()
        self.assertIn('--member="serviceAccount:caller@p.iam.gserviceaccount.com"', buf2.getvalue())


class CheckTeardownTests(unittest.TestCase):

    def test_vm_check_surfaces_errors_and_skips_managed_vms(self):
        with mock.patch.object(
            check_teardown,
            "run_command",
            return_value=(None, "ERROR: PERMISSION_DENIED"),
        ):
            ok, msgs = check_teardown.check_project_vms("prj-test", False, None)
        self.assertFalse(ok)
        self.assertTrue(any("Failed to query Compute instances" in m for m in msgs))

        gke_vm = [{"name": "gke-node-1", "zone": "zones/us-east4-a", "labels": {"goog-gke-node": "pool-1"}}]
        with mock.patch.object(check_teardown, "run_command") as mock_run:
            ok2, msgs2 = check_teardown.check_project_vms("prj-test", True, None, prefetched_vms=gke_vm)
        self.assertFalse(ok2)
        mock_run.assert_not_called()
        self.assertTrue(any("MIG/GKE-managed" in m for m in msgs2))

    def test_peerings_tuple_matching_inactive_and_dns_disabled(self):
        payload = json.dumps(
            [
                {
                    "name": "vpc-p-transit",
                    "peerings": [
                        {"name": "peer-a", "state": "ACTIVE"},
                        {"name": "peer-stale", "state": "INACTIVE"},
                    ],
                },
                {
                    "name": "vpc-other",
                    "peerings": [{"name": "peer-a", "state": "ACTIVE"}],
                },
            ]
        )

        def fake_run(cmd, cwd=None, impersonate_sa=None):
            if "peerings" in cmd:
                return payload, None
            return None, "API [dns.googleapis.com] has not been used in project prj-test"

        with mock.patch.object(check_teardown, "run_command", side_effect=fake_run):
            ok, msgs = check_teardown.check_project_peerings_and_dns(
                "prj-test", {("vpc-p-transit", "peer-a")}, None
            )
        self.assertFalse(ok)
        self.assertEqual(len(msgs), 2)
        self.assertTrue(any("peer-stale" in m and "INACTIVE" in m for m in msgs))
        self.assertTrue(any("vpc-other" in m for m in msgs))

    def test_project_liens_uses_numeric_parent_and_origin_check(self):
        liens_payload = {
            "liens": [
                {
                    "name": "liens/p123-svpc",
                    "origin": "compute.googleapis.com",
                    "restrictions": ["resourcemanager.projects.delete"],
                    "reason": "Shared VPC host project",
                },
                {
                    "name": "liens/p123-xpn",
                    "origin": "xpn.googleapis.com",
                    "restrictions": ["resourcemanager.projects.delete"],
                    "reason": "Shared VPC host project lien",
                },
                {
                    "name": "liens/p123-spoofed-reason",
                    "origin": "admin@example.com",
                    "restrictions": ["resourcemanager.projects.delete"],
                    "reason": "Shared VPC host project manual lock",
                },
            ]
        }
        seen_urls = []

        def fake_rest(url, token, method="GET"):
            seen_urls.append(url)
            return liens_payload, None

        with mock.patch.object(check_teardown, "_rest_request", side_effect=fake_rest):
            ok, msgs = check_teardown.check_project_liens(
                "prj-host", False, "tok", is_svpc_host=True, project_number="998877"
            )
        self.assertFalse(ok)
        self.assertIn("parent=projects/998877", seen_urls[0])
        self.assertEqual(len(msgs), 1)
        self.assertIn("p123-spoofed-reason", msgs[0])

    def test_numeric_vpc_parent_and_located_tag_binding(self):
        self.assertIsNone(
            check_teardown._vpc_self_link_to_full_resource_name(
                "https://www.googleapis.com/compute/v1/projects/prj-1/global/networks/vpc-1"
            )
        )
        self.assertEqual(
            check_teardown._vpc_self_link_to_full_resource_name(
                "https://www.googleapis.com/compute/v1/projects/prj-1/global/networks/vpc-1",
                project_number="123",
                network_id="789",
            ),
            "//compute.googleapis.com/projects/123/global/networks/789",
        )

        calls = []

        def fake_run(cmd, cwd=None, impersonate_sa=None):
            calls.append(cmd)
            if "list" in cmd:
                return json.dumps([{"tagValue": "tagValues/111"}]), None
            return "", None

        with mock.patch.object(check_teardown, "run_command", side_effect=fake_run):
            ok, _ = check_teardown.check_resource_tag_bindings(
                "//compute.googleapis.com/projects/123/zones/us-east4-a/instances/555",
                {"tagValues/111"},
                clean=True,
                impersonate_sa=None,
                location="us-east4-a",
            )
        self.assertTrue(ok)
        self.assertIn("--location=us-east4-a", calls[0])
        self.assertIn("--location=us-east4-a", calls[1])

    def test_deletion_protection_and_unmanaged_subfolders(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "terraform.tfvars"), "w", encoding="utf-8") as f:
                f.write("# deletion_protection = true\ndeletion_protection = true\n")
            ok, msgs = check_teardown.check_deletion_protection_in_tfvars([tmp])
        self.assertFalse(ok)
        self.assertEqual(len(msgs), 1)

        with mock.patch.object(
            check_teardown,
            "run_command",
            return_value=(
                json.dumps([{"name": "folders/222", "displayName": "stray", "lifecycleState": "ACTIVE"}]),
                None,
            ),
        ):
            ok_sf, msgs_sf = check_teardown.check_unmanaged_subfolders_in_folder(
                "folders/111", {"111", "333"}, None
            )
        self.assertFalse(ok_sf)
        self.assertIn("stray", msgs_sf[0])

        # Stale projects.list entries that are already DELETE_REQUESTED on describe are skipped.
        def fake_proj_run(cmd, impersonate_sa=None):
            if "list" in cmd:
                return json.dumps([
                    {"projectId": "p-managed"},
                    {"projectId": "p-stale-deleted"},
                    {"projectId": "p-real-stray"},
                ]), None
            if "p-stale-deleted" in cmd:
                return "DELETE_REQUESTED", None
            return "ACTIVE", None

        with mock.patch.object(check_teardown, "run_command", side_effect=fake_proj_run):
            ok_p, msgs_p = check_teardown.check_unmanaged_projects_in_folder(
                "folders/111", {"p-managed"}, None
            )
        self.assertFalse(ok_p)
        self.assertEqual(len(msgs_p), 1)
        self.assertIn("p-real-stray", msgs_p[0])

    def test_main_does_not_swallow_networking_output_error(self):
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "01-foundation"))
            os.makedirs(os.path.join(tmp, "02-networking"))
            with mock.patch.object(
                sys, "argv", ["check_teardown.py", "--lab-dir", tmp]
            ), mock.patch.object(
                check_teardown,
                "get_tf_outputs",
                side_effect=[({"on_prem_project_id": "p-op"}, None), (None, "backend not initialized")],
            ), mock.patch("sys.stdout", buf):
                with self.assertRaises(SystemExit) as ctx:
                    check_teardown.main()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("backend not initialized", buf.getvalue())

    def test_extra_network_blockers_skips_ncc_routes_and_nat_auto_ips(self):
        routes = [
            {"name": "default-route-r-1", "destRange": "10.0.0.0/24", "nextHopNetwork": "nets/v"},
            {"name": "peering-route-1", "destRange": "10.12.0.0/24", "nextHopPeering": "peer-1"},
            {"name": "ncc-subnet-route-1", "destRange": "10.13.0.0/24", "nextHopHub": "projects/p/locations/global/hubs/h"},
            {"name": "default-route-igw", "destRange": "0.0.0.0/0", "nextHopGateway": "global/gateways/default-internet-gateway"},
            {"name": "manual-static", "destRange": "172.31.0.0/16", "network": "projects/p/global/networks/vpc-a", "nextHopIp": "10.0.0.5"},
        ]
        addresses = [
            {"name": "nat-auto-ip-123", "purpose": "NAT_AUTO", "status": "IN_USE"},
            {"name": "manual-ip", "purpose": "GCE_ENDPOINT", "status": "RESERVED"},
        ]

        def fake_run(cmd, impersonate_sa=None):
            if "routes" in cmd:
                return json.dumps(routes), None
            if "addresses" in cmd:
                return json.dumps(addresses), None
            return "[]", None

        with mock.patch.object(check_teardown, "run_command", side_effect=fake_run):
            ok, msgs = check_teardown.check_project_extra_network_blockers("p", set(), {}, None)
        self.assertFalse(ok)
        self.assertEqual(len(msgs), 2)
        self.assertTrue(any("manual-static" in m for m in msgs))
        self.assertTrue(any("manual-ip" in m for m in msgs))
        self.assertFalse(any("ncc-subnet-route-1" in m or "nat-auto-ip-123" in m for m in msgs))

    def test_main_checks_tags_before_deleting_vms(self):
        order = []

        def fake_tag(*args, **kwargs):
            order.append("tag")
            return True, []

        def fake_vm(*args, **kwargs):
            order.append("vm")
            return True, []

        core = {
            "on_prem_project_id": "p-op",
            "prod_project_ids": {"host": "p-host", "transit": "p-tr"},
            "dev_project_ids": {},
            "base_folder_id": "folders/1",
        }
        base = {
            "prod_service_project_ids": {},
            "firewall_secure_tags": {"quarantine": "tagValues/1"},
            "vpc_self_links": {},
        }
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "01-foundation"))
            os.makedirs(os.path.join(tmp, "02-networking"))
            with mock.patch.object(
                sys, "argv", ["check_teardown.py", "--lab-dir", tmp, "--stage", "networking", "--clean"]
            ), mock.patch.object(
                check_teardown, "get_tf_outputs", side_effect=[(core, None), (base, None)]
            ), mock.patch.object(
                check_teardown, "get_access_token", return_value=("tok", None)
            ), mock.patch.object(
                check_teardown, "resolve_project_numbers", return_value=({"p-op": "1", "p-host": "2", "p-tr": "3"}, [])
            ), mock.patch.object(
                check_teardown, "_list_project_vms_raw", return_value=([{"id": "10", "name": "v1", "zone": "zones/us-east4-a"}], None)
            ), mock.patch.object(
                check_teardown, "_collect_numeric_vpc_and_subnet_targets", return_value=([], [])
            ), mock.patch.object(
                check_teardown, "check_resource_tag_bindings", side_effect=fake_tag
            ), mock.patch.object(
                check_teardown, "check_project_vms", side_effect=fake_vm
            ), mock.patch.object(
                check_teardown, "run_command", return_value=("[]", None)
            ), mock.patch.object(
                check_teardown, "_rest_request", return_value=({}, None)
            ):
                with self.assertRaises(SystemExit) as ctx:
                    check_teardown.main()
        self.assertEqual(ctx.exception.code, 0)
        self.assertTrue(order.index("tag") < order.index("vm"))
        self.assertTrue(max(i for i, x in enumerate(order) if x == "tag") < order.index("vm"))


class VerifyDeploymentAndHelpersTests(unittest.TestCase):

    def test_verify_vpn_tunnels_ike_and_gateway_redundancy(self):
        tunnels = [
            {"name": "t1", "region": "regions/us-east4", "status": "ESTABLISHED", "ikeVersion": 2, "vpnGateway": "gws/gw1"},
            {"name": "t2", "region": "regions/us-east4", "status": "ESTABLISHED", "ikeVersion": 2, "vpnGateway": "gws/gw1"},
        ]
        exp_out = {
            "l1": {
                "peer": {
                    "t1": "projects/p/regions/us-east4/vpnTunnels/t1",
                    "t2": "projects/p/regions/us-east4/vpnTunnels/t2",
                }
            }
        }
        with mock.patch.object(verify_deployment, "run_command", return_value=(json.dumps(tunnels), None)):
            self.assertTrue(verify_deployment.verify_all_vpn_tunnels([("p", 2)], expected_tunnels_output=exp_out))

        bad_ike = [dict(tunnels[0], ikeVersion=1), tunnels[1]]
        with mock.patch.object(verify_deployment, "run_command", return_value=(json.dumps(bad_ike), None)):
            self.assertFalse(verify_deployment.verify_all_vpn_tunnels([("p", 2)], expected_tunnels_output=exp_out))

    def test_verify_routers_custom_mode_and_learned_routes(self):
        rtr_list = [
            {
                "name": "router-vpn-p-transit-use4",
                "region": "regions/us-east4",
                "bgp": {
                    "asn": 65002,
                    "advertiseMode": "CUSTOM",
                    "advertisedGroups": ["ALL_SUBNETS"],
                    "advertisedIpRanges": [{"range": "10.12.0.0/24"}],
                },
            }
        ]
        rtr_status = {
            "result": {
                "bgpPeerStatus": [
                    {"name": f"p{i}", "state": "Established", "numLearnedRoutes": 2}
                    for i in range(4)
                ],
                "bestRoutes": [{"destRange": "192.168.0.0/24"}],
            }
        }

        def fake_run(cmd, impersonate_sa=None):
            if "list" in cmd:
                return json.dumps(rtr_list), None
            return json.dumps(rtr_status), None

        learned = {}
        with mock.patch.object(verify_deployment, "run_command", side_effect=fake_run):
            ok = verify_deployment.verify_all_routers(
                [("p-tr", 1)],
                is_vpc_peering=True,
                transit_project="p-tr",
                expected_advertised_cidrs=["10.12.0.0/24"],
                learned_routes_out=learned,
            )
            ok_missing = verify_deployment.verify_all_routers(
                [("p-tr", 1)],
                is_vpc_peering=True,
                transit_project="p-tr",
                expected_advertised_cidrs=["10.12.0.0/24", "1.2.4.0/24"],
            )
        self.assertTrue(ok)
        self.assertFalse(ok_missing)
        self.assertIn("192.168.0.0/24", learned["p-tr"])

    def test_verify_ncc_spokes_normalizes_hub_uri(self):
        hub_uri = "projects/prj-transit/locations/global/hubs/ncc-hub-prod"
        spokes = [
            {
                "name": "projects/prj-host/locations/global/spokes/spoke-p-vpc-app1",
                "hub": "projects/123456789/locations/global/hubs/ncc-hub-prod",
                "state": "ACTIVE",
            }
        ]
        with mock.patch.object(
            verify_deployment, "run_command", return_value=(json.dumps(spokes), None)
        ):
            ok = verify_deployment.verify_ncc_spokes(
                "prj-host", "prj-transit", "ncc-hub-prod", ["spoke-p-vpc-app1"], hub_uri=hub_uri
            )
        self.assertTrue(ok)

    def test_verify_vpc_peerings_flags_and_completeness(self):
        self.assertFalse(verify_deployment.verify_vpc_peerings("p-tr", "p-host", {}))
        peer_ok = {
            "state": "ACTIVE",
            "exportCustomRoutes": True,
            "importCustomRoutes": True,
            "exportSubnetRoutesWithPublicIp": True,
            "importSubnetRoutesWithPublicIp": True,
        }
        peer_no_pupi = dict(peer_ok, exportSubnetRoutesWithPublicIp=False)
        expected = {
            f"app{i}": {"transit_to_spoke": f"t2a{i}", "spoke_to_transit": f"a{i}2t"}
            for i in (1, 2, 3)
        }
        tr_list = [{"name": "vpc-p-transit", "peerings": [dict(peer_no_pupi, name=f"t2a{i}", network=f"projects/p-host/global/networks/vpc-p-svpc-app-0{i}") for i in (1, 2, 3)]}]
        h_list = [{"name": f"vpc-p-svpc-app-0{i}", "peerings": [dict(peer_ok, name=f"a{i}2t", network="projects/p-tr/global/networks/vpc-p-transit")]} for i in (1, 2, 3)]

        def fake_run(cmd, impersonate_sa=None):
            if "p-tr" in cmd:
                return json.dumps(tr_list), None
            return json.dumps(h_list), None

        with mock.patch.object(verify_deployment, "run_command", side_effect=fake_run):
            self.assertFalse(verify_deployment.verify_vpc_peerings("p-tr", "p-host", expected))

    def test_verify_firewall_policies_no_silent_pass_and_cross_vpn_cidrs(self):
        # Empty outputs must fail (not silently pass).
        self.assertFalse(
            verify_deployment.verify_firewall_policies(None, None, {}, "p-op", "p-tr", "p-host")
        )

        hp_rules = [{"priority": p} for p in verify_deployment.EXPECTED_HFWP_PRIORITIES] + [{"priority": 2147483647}]
        hp = {"shortName": "hfwp-ncc", "associations": [{"attachmentTarget": "folders/12345"}], "rules": hp_rules}
        gfwps = {
            "on_prem": "gfwp-vpc-on-prem",
            "prod_transit": "gfwp-vpc-p-transit",
            "prod_services": "gfwp-vpc-p-services",
            "prod_app1": "gfwp-vpc-p-svpc-app-01",
            "prod_app2": "gfwp-vpc-p-svpc-app-02",
            "prod_app3": "gfwp-vpc-p-svpc-app-03",
        }
        vpc_links = {
            "on_prem": "https://www.googleapis.com/compute/v1/projects/p-op/global/networks/vpc-on-prem",
            "transit": "https://www.googleapis.com/compute/v1/projects/p-tr/global/networks/vpc-p-transit",
            "services": "https://www.googleapis.com/compute/v1/projects/p-host/global/networks/vpc-p-services",
            "app1": "https://www.googleapis.com/compute/v1/projects/p-host/global/networks/vpc-p-svpc-app-01",
            "app2": "https://www.googleapis.com/compute/v1/projects/p-host/global/networks/vpc-p-svpc-app-02",
            "app3": "https://www.googleapis.com/compute/v1/projects/p-host/global/networks/vpc-p-svpc-app-03",
        }
        proj_policies = {
            "p-op": [{"name": "gfwp-vpc-on-prem", "associations": [{"attachmentTarget": vpc_links["on_prem"]}], "rules": [{"priority": 5000, "match": {"srcIpRanges": ["10.12.0.0/24"]}}]}],
            "p-tr": [{"name": "gfwp-vpc-p-transit", "associations": [{"attachmentTarget": vpc_links["transit"]}], "rules": [{"priority": 10000}, {"priority": 20000}, {"priority": 2000000000}]}],
            "p-host": [
                {"name": "gfwp-vpc-p-services", "associations": [{"attachmentTarget": vpc_links["services"]}], "rules": []},
                {"name": "gfwp-vpc-p-svpc-app-01", "associations": [{"attachmentTarget": vpc_links["app1"]}], "rules": [{"priority": 30000, "match": {"srcIpRanges": ["192.168.0.0/24"]}}, {"priority": 2000000000}]},
                {"name": "gfwp-vpc-p-svpc-app-02", "associations": [{"attachmentTarget": vpc_links["app2"]}], "rules": [{"priority": 60000}, {"priority": 70000, "match": {"srcIpRanges": ["192.168.0.0/24"]}}, {"priority": 2000000000}]},
                {"name": "gfwp-vpc-p-svpc-app-03", "associations": [{"attachmentTarget": vpc_links["app3"]}], "rules": [{"priority": 90000, "match": {"srcIpRanges": ["192.168.0.0/24"]}}, {"priority": 91000}, {"priority": 92000}, {"priority": 2000000000}]},
            ],
        }

        def fake_run(cmd, impersonate_sa=None):
            if "firewall-policies" in cmd:
                return json.dumps([hp]), None
            if "get-effective-firewalls" in cmd:
                vpc = cmd[4]
                return json.dumps({"firewallPolicys": [{"shortName": "hfwp-ncc"}, {"name": f"gfwp-{vpc}"}]}), None
            proj = cmd[cmd.index("--project") + 1]
            return json.dumps(proj_policies[proj]), None

        with mock.patch.object(verify_deployment, "run_command", side_effect=fake_run):
            self.assertTrue(
                verify_deployment.verify_firewall_policies(
                    "folders/12345", "locations/global/firewallPolicies/99", gfwps, "p-op", "p-tr", "p-host",
                    vpc_self_links=vpc_links, check_effective=True,
                )
            )

        # Wrong attachmentTarget on on_prem must fail.
        proj_policies["p-op"][0]["associations"] = [{"attachmentTarget": vpc_links["transit"]}]
        with mock.patch.object(verify_deployment, "run_command", side_effect=fake_run):
            self.assertFalse(
                verify_deployment.verify_firewall_policies(
                    "folders/12345", "locations/global/firewallPolicies/99", gfwps, "p-op", "p-tr", "p-host",
                    vpc_self_links=vpc_links,
                )
            )

    def test_verify_connectivity_tests_cleans_up_and_checks_outcomes(self):
        deleted = []
        created_names = []

        def fake_run(cmd, impersonate_sa=None):
            if "create" in cmd:
                name = cmd[4]
                created_names.append(name)
                bypass = "--bypass-firewall-checks" in cmd
                if not bypass:
                    resp = {"reachabilityDetails": {"result": "UNREACHABLE", "traces": [{"steps": [{"drop": {"cause": "FIREWALL_RULE"}}]}]}}
                else:
                    dst_ip = next(c.split("=", 1)[1] for c in cmd if c.startswith("--destination-ip-address="))
                    dst_vpc = {
                        "10.12.0.11": "vpc-p-svpc-app-01",
                        "1.2.4.11": "vpc-p-svpc-app-01",
                        "10.13.0.11": "vpc-p-svpc-app-02",
                        "10.14.0.11": "vpc-p-svpc-app-03",
                        "10.11.0.11": "vpc-p-services",
                        "192.168.0.11": "vpc-on-prem",
                    }.get(dst_ip, "vpc-unknown")
                    resp = {"reachabilityDetails": {"result": "UNREACHABLE", "traces": [{"steps": [{"network": {"uri": f"projects/p/global/networks/{dst_vpc}"}}, {"drop": {"cause": "UNKNOWN_INTERNAL_ADDRESS"}}]}]}}
                return json.dumps(resp), None
            if "delete" in cmd:
                deleted.append(cmd[4])
                return "", None
            return "{}", None

        vpc_links = {
            "on_prem": "projects/p-op/global/networks/vpc-on-prem",
            "transit": "projects/p-tr/global/networks/vpc-p-transit",
            "services": "projects/p-host/global/networks/vpc-p-services",
            "app1": "projects/p-host/global/networks/vpc-p-svpc-app-01",
            "app2": "projects/p-host/global/networks/vpc-p-svpc-app-02",
            "app3": "projects/p-host/global/networks/vpc-p-svpc-app-03",
        }
        subnets = {
            "on_prem": [{"ipCidrRange": "192.168.0.0/24"}, {"ipCidrRange": "1.2.0.0/24"}],
            "services": [{"ipCidrRange": "10.11.0.0/24"}],
            "app1": [{"ipCidrRange": "10.12.0.0/24"}, {"ipCidrRange": "1.2.4.0/24"}],
            "app2": [{"ipCidrRange": "10.13.0.0/24"}],
            "app3": [{"ipCidrRange": "10.14.0.0/24"}],
        }
        with mock.patch.object(verify_deployment, "run_command", side_effect=fake_run):
            ok = verify_deployment.verify_connectivity_tests(
                "p-tr", vpc_links, subnets, "p-op", "p-tr", "p-host", check_ncc=True
            )
        self.assertTrue(ok)
        self.assertEqual(set(created_names), set(deleted))
        self.assertGreater(len(created_names), 0)

    def test_verify_foundation_uses_project_info_and_secure_tags_accept_numeric_org(self):
        seen_cmds = []
        core = {
            "base_folder_id": "folders/1",
            "level2_folder_ids": {"a": "folders/2", "b": "folders/3", "c": "folders/4"},
            "prod_level3_folder_ids": {"a": "folders/5", "b": "folders/6"},
            "dev_level3_folder_ids": {"a": "folders/7", "b": "folders/8"},
            "on_prem_project_id": "p-op",
            "prod_project_ids": {"host": "p-ph", "transit": "p-pt"},
            "dev_project_ids": {"host": "p-dh", "transit": "p-dt"},
        }
        apis = "\n".join(verify_deployment.FOUNDATION_APIS)

        def fake_run(cmd, impersonate_sa=None):
            seen_cmds.append(cmd)
            if "folders" in cmd:
                return json.dumps({"lifecycleState": "ACTIVE", "displayName": "f"}), None
            if "billing" in cmd:
                return json.dumps({"billingEnabled": True}), None
            if "services" in cmd:
                return apis, None
            if "project-info" in cmd:
                return json.dumps({"xpnProjectStatus": "HOST"}), None
            if cmd[:3] == ["gcloud", "projects", "describe"]:
                return json.dumps({"lifecycleState": "ACTIVE", "projectNumber": "1001"}), None
            return None, f"unexpected cmd: {cmd}"

        with mock.patch.object(verify_deployment, "run_command", side_effect=fake_run):
            self.assertTrue(verify_deployment.verify_foundation(core))
        self.assertTrue(any(c[:4] == ["gcloud", "compute", "project-info", "describe"] for c in seen_cmds))
        self.assertFalse(any(c[:3] == ["gcloud", "compute", "projects"] for c in seen_cmds))

        # Resolved numeric organization ID in purposeData matches parent org; mismatch fails.
        tk = {"quarantine": "tagKeys/1", "workload": "tagKeys/2"}
        tv = {k: f"tagValues/{i}" for i, k in enumerate(verify_deployment.EXPECTED_TAG_VALUES, start=10)}

        def fake_tag_run(org_val):
            def _inner(cmd, impersonate_sa=None):
                if "keys" in cmd:
                    tid = cmd[5]
                    return json.dumps({"name": tid, "shortName": "k", "parent": "organizations/123456789012", "purpose": "GCE_FIREWALL", "purposeData": {"organization": org_val}}), None
                vid = cmd[5]
                parent = "tagKeys/1" if vid == tv["quarantine"] else "tagKeys/2"
                return json.dumps({"name": vid, "parent": parent}), None
            return _inner

        for ok_val in ("auto", "123456789012"):
            with mock.patch.object(verify_deployment, "run_command", side_effect=fake_tag_run(ok_val)):
                self.assertTrue(verify_deployment.verify_secure_tags(tk, tv))
        with mock.patch.object(verify_deployment, "run_command", side_effect=fake_tag_run("999999999999")):
            self.assertFalse(verify_deployment.verify_secure_tags(tk, tv))

    def test_verify_connectivity_tests_abort_unknown_ip_rfc1918_and_empty_peered_vpc(self):
        vpc_links = {
            "on_prem": "projects/p-op/global/networks/vpc-on-prem",
            "transit": "projects/p-tr/global/networks/vpc-p-transit",
            "services": "projects/p-host/global/networks/vpc-p-services",
            "app1": "projects/p-host/global/networks/vpc-p-svpc-app-01",
            "app2": "projects/p-host/global/networks/vpc-p-svpc-app-02",
            "app3": "projects/p-host/global/networks/vpc-p-svpc-app-03",
        }
        # Include CGN 100.64.0.0/24 on on_prem to verify RFC 1918 (192.168.0.11) is preferred.
        subnets = {
            "on_prem": [{"ipCidrRange": "100.64.0.0/24"}, {"ipCidrRange": "192.168.0.0/24"}, {"ipCidrRange": "1.2.0.0/24"}],
            "services": [{"ipCidrRange": "10.11.0.0/24"}],
            "app1": [{"ipCidrRange": "10.12.0.0/24"}, {"ipCidrRange": "1.2.4.0/24"}],
            "app2": [{"ipCidrRange": "10.13.0.0/24"}],
            "app3": [{"ipCidrRange": "10.14.0.0/24"}],
        }
        seen_cmds = []

        def fake_peer_run(cmd, impersonate_sa=None):
            if "delete" in cmd:
                return "", None
            seen_cmds.append(cmd)
            name = cmd[4]
            bypass = "--bypass-firewall-checks" in cmd
            if not bypass:
                return json.dumps({"reachabilityDetails": {"result": "UNREACHABLE", "traces": [{"steps": [{"drop": {"cause": "FIREWALL_RULE"}}]}]}}), None
            if "nontransitive" in name:
                return json.dumps({"reachabilityDetails": {"result": "UNREACHABLE", "traces": [{"steps": [{"drop": {"cause": "PRIVATE_TRAFFIC_TO_INTERNET"}}]}]}}), None
            if name.endswith("on-prem-to-app3"):
                # Crosses VPN into transit, then drops on transit default IGW (empty peered VPC).
                return json.dumps({"reachabilityDetails": {"result": "UNREACHABLE", "traces": [{"steps": [
                    {"network": {"uri": "projects/p-op/global/networks/vpc-on-prem"}},
                    {"route": {"networkUri": "projects/p-tr/global/networks/vpc-p-transit", "nextHopType": "NEXT_HOP_INTERNET_GATEWAY"}},
                    {"drop": {"cause": "PRIVATE_TRAFFIC_TO_INTERNET"}},
                ]}]}}), None
            dst_ip = next(c.split("=", 1)[1] for c in cmd if c.startswith("--destination-ip-address="))
            dst_vpc = {
                "10.12.0.11": "vpc-p-svpc-app-01",
                "1.2.4.11": "vpc-p-svpc-app-01",
                "10.13.0.11": "vpc-p-svpc-app-02",
                "10.11.0.11": "vpc-p-services",
                "192.168.0.11": "vpc-on-prem",
            }[dst_ip]
            return json.dumps({"reachabilityDetails": {"result": "UNDETERMINED", "traces": [{"steps": [
                {"abort": {"cause": "UNKNOWN_IP", "resourceUri": f"projects/p/global/networks/{dst_vpc}"}},
            ]}]}}), None

        imported = {"app3": {"10.14.0.0/24"}}
        with mock.patch.object(verify_deployment, "run_command", side_effect=fake_peer_run), mock.patch.object(
            verify_deployment, "_vpc_has_running_instances", return_value=False
        ):
            ok = verify_deployment.verify_connectivity_tests(
                "p-tr", vpc_links, subnets, "p-op", "p-tr", "p-host",
                check_ncc=False, extra_projects=["p-svc-1"], imported_transit_peering_cidrs=imported,
            )
        self.assertTrue(ok)
        self.assertTrue(any("--source-ip-address=192.168.0.11" in c for c in seen_cmds))
        self.assertFalse(any("--source-ip-address=100.64.0.11" in c for c in seen_cmds))
        self.assertTrue(
            any(
                arg.startswith("--other-projects=") and "p-svc-1" in arg
                for c in seen_cmds
                for arg in c
            )
        )

        # Must fail closed if the peered destination VPC actually has a running VM or query fails.
        for vm_state in (True, None):
            with mock.patch.object(verify_deployment, "run_command", side_effect=fake_peer_run), mock.patch.object(
                verify_deployment, "_vpc_has_running_instances", return_value=vm_state
            ):
                self.assertFalse(
                    verify_deployment.verify_connectivity_tests(
                        "p-tr", vpc_links, subnets, "p-op", "p-tr", "p-host",
                        check_ncc=False, imported_transit_peering_cidrs=imported,
                    )
                )

        # Must not treat PERMISSION_DENIED abort as unroutable.
        def fake_perm_denied(cmd, impersonate_sa=None):
            if "delete" in cmd:
                return "", None
            return json.dumps({"reachabilityDetails": {"result": "UNDETERMINED", "traces": [{"steps": [{"abort": {"cause": "PERMISSION_DENIED"}}]}]}}), None

        with mock.patch.object(verify_deployment, "run_command", side_effect=fake_perm_denied):
            self.assertFalse(
                verify_deployment.verify_connectivity_tests(
                    "p-tr", vpc_links, subnets, "p-op", "p-tr", "p-host", check_ncc=False
                )
            )

    def test_run_verification_pass_skips_already_passed_checks(self):
        passed = {"org_policy", "vpn_tunnels", "bgp_routers", "learned_routes", "connectivity", "firewall_policies"}
        with mock.patch.object(verify_deployment, "verify_all_vpn_tunnels") as mock_tun:
            ok = verify_deployment.run_verification_pass(
                "p-op", "p-tr", "p-host", None, passed_checks=passed
            )
        self.assertTrue(ok)
        mock_tun.assert_not_called()

    def test_find_vars_heredoc_braces_and_no_space(self):
        hcl = '''
        # variable "commented_out" {}
        variable "org_id"{
          description = "Use } inside string and \\"quotes\\""
          type        = object({ default = string })
        }
        variable "with_heredoc" {
          description = <<-EOF
            default = "not-a-default"
            } variable "fake" {
          EOF
          type = string
        }
        variable "prefix" {
          type    = string
          default = "ncc"
        }
        '''
        with tempfile.NamedTemporaryFile("w", suffix=".tf", delete=False) as tf_file:
            tf_file.write(hcl)
            tf_path = tf_file.name
        try:
            req = find_vars.find_variables_without_defaults(tf_path)
            self.assertEqual(req, ["org_id", "with_heredoc"])
        finally:
            os.remove(tf_path)

    def test_summarize_plan_stdin_null_state_ops_and_fail_flag(self):
        buf_null = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(json.dumps({"resource_changes": None}))), mock.patch("sys.stdout", buf_null):
            has_dest = summarize_plan.summarize_plan("-", fail_on_destructive=True)
        self.assertFalse(has_dest)
        self.assertIn("No resource changes", buf_null.getvalue())

        plan = {
            "resource_changes": [
                {"type": "google_project", "address": "google_project.p1", "change": {"actions": ["create"], "importing": {"id": "p1"}}},
                {"type": "google_project", "address": "google_project.p2", "previous_address": "google_project.old", "change": {"actions": ["no-op"]}},
                {"type": "google_project", "address": "google_project.p3", "change": {"actions": ["forget"]}},
                {"type": "google_compute_subnetwork", "address": "google_compute_subnetwork.s1", "change": {"actions": ["delete", "create"]}},
            ]
        }
        buf = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(json.dumps(plan))), mock.patch("sys.stdout", buf):
            with self.assertRaises(SystemExit) as ctx:
                summarize_plan.summarize_plan("-", fail_on_destructive=True)
        self.assertEqual(ctx.exception.code, 2)
        out = buf.getvalue()
        self.assertIn("Create: 1", out)
        self.assertIn("Replace: 1", out)
        self.assertIn("[IMPORT]", out)
        self.assertIn("[MOVE]", out)
        self.assertIn("[FORGET]", out)
        self.assertIn("[REPLACE] google_compute_subnetwork.s1", out)


if __name__ == "__main__":
    unittest.main()
