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

mock_provider "google" {}
mock_provider "google-beta" {}
mock_provider "random" {}
mock_provider "null" {}
mock_provider "time" {}

variables {
  organization_id    = "123456789012"
  billing_account_id = "012345-6789AB-CDEF01"
  prefix             = "lab"
}

override_data {
  target          = data.google_active_folder.fldr_base
  override_during = plan
  values = {
    id   = "folders/100"
    name = "folders/100"
  }
}

override_data {
  target          = data.google_active_folder.fldr_prod
  override_during = plan
  values = {
    id   = "folders/101"
    name = "folders/101"
  }
}

override_data {
  target          = data.google_active_folder.fldr_onprem
  override_during = plan
  values = {
    id   = "folders/102"
    name = "folders/102"
  }
}

override_data {
  target          = data.google_active_folder.fldr_p_application
  override_during = plan
  values = {
    id   = "folders/103"
    name = "folders/103"
  }
}

override_data {
  target          = data.google_active_folder.fldr_p_shared_infra
  override_during = plan
  values = {
    id   = "folders/104"
    name = "folders/104"
  }
}

override_data {
  target          = data.google_projects.prod_host_project
  override_during = plan
  values = {
    projects = [{ project_id = "prj-lab-p-net-host-1111" }]
  }
}

override_data {
  target          = data.google_projects.prod_transit_project
  override_during = plan
  values = {
    projects = [{ project_id = "prj-lab-p-net-transit-2222" }]
  }
}

override_data {
  target          = data.google_projects.on_prem_project
  override_during = plan
  values = {
    projects = [{ project_id = "prj-lab-on-prem-3333" }]
  }
}

run "ncc_defaults" {
  command = plan

  variables {
    enable_ncc = true
  }

  assert {
    condition     = toset(keys(module.prod_service_projects)) == toset(["app1", "app2", "app3"])
    error_message = "Expected 3 service projects keyed by app1, app2, app3."
  }

  assert {
    condition     = length(local.service_project_shared_vpc_subnets["app1"]) == 14 && length(local.service_project_shared_vpc_subnets["app2"]) == 14 && length(local.service_project_shared_vpc_subnets["app3"]) == 2
    error_message = "Expected subnet-scoped Shared VPC bindings to include only standard (non-proxy/non-PSC) subnets."
  }

  assert {
    condition     = tolist(google_network_connectivity_spoke.vpc_spokes["spoke-p-vpc-app1"].linked_vpc_network[0].include_export_ranges) == tolist(["ALL_IPV4_RANGES"])
    error_message = "app1 VPC spoke must export ALL_IPV4_RANGES when PUPI is enabled."
  }

  assert {
    condition     = tolist(google_network_connectivity_spoke.vpc_spokes["spoke-p-vpc-app2"].linked_vpc_network[0].include_export_ranges) == tolist(["ALL_IPV4_RANGES"])
    error_message = "app2 VPC spoke must export ALL_IPV4_RANGES when PUPI is enabled."
  }

  assert {
    condition     = tolist(google_network_connectivity_spoke.vpc_spokes["spoke-p-vpc-transit"].linked_vpc_network[0].include_export_ranges) == tolist(["ALL_PRIVATE_IPV4_RANGES"])
    error_message = "transit VPC spoke should default to ALL_PRIVATE_IPV4_RANGES."
  }

  assert {
    condition     = google_compute_router.routers["transit_primary"].name == "router-vpn-p-transit-use4" && google_compute_router.routers["transit_primary"].bgp[0].advertise_mode == "DEFAULT"
    error_message = "Transit primary router should keep default use4 name and DEFAULT advertise_mode in NCC mode."
  }

  assert {
    condition     = local.nat_routers["on_prem-us-east4"].router_name == "router-nat-vpc-on-prem-us-east4"
    error_message = "NAT router should follow router-nat-<vpc_name>-<region> naming."
  }

  assert {
    condition     = length(google_compute_network_firewall_policy_rule.vpc_rules) == 13
    error_message = "Expected 13 per-VPC firewall policy rules by default."
  }

  assert {
    condition     = length(google_compute_network_firewall_policy_rule.vpc_rules["on_prem-5000"].match[0].src_secure_tags) == 1 && contains(google_compute_network_firewall_policy_rule.vpc_rules["on_prem-5000"].match[0].src_ip_ranges, "10.12.0.0/24")
    error_message = "on_prem rule 5000 should use src_secure_tags only for intra-VPC on-prem-client and src_ip_ranges for app VPCs over HA VPN."
  }

  assert {
    condition     = length(google_compute_network_firewall_policy_rule.vpc_rules["prod_app1-30000"].match[0].src_secure_tags) == 2 && contains(google_compute_network_firewall_policy_rule.vpc_rules["prod_app1-30000"].match[0].src_ip_ranges, "192.168.0.0/24")
    error_message = "prod_app1 rule 30000 should use src_secure_tags for app1/app2 clients and src_ip_ranges for on-prem over HA VPN."
  }

  assert {
    condition     = length(google_compute_network_firewall_policy_rule.vpc_rules["prod_app3-90000"].match[0].src_secure_tags) == 1 && contains(google_compute_network_firewall_policy_rule.vpc_rules["prod_app3-90000"].match[0].src_ip_ranges, "192.168.0.0/24")
    error_message = "prod_app3 rule 90000 should use src_secure_tags only for app3-client and src_ip_ranges for on-prem over HA VPN."
  }
}

run "ncc_pupi_disabled" {
  command = plan

  variables {
    enable_ncc            = true
    enable_prod_app1_pupi = false
  }

  assert {
    condition     = tolist(google_network_connectivity_spoke.vpc_spokes["spoke-p-vpc-app1"].linked_vpc_network[0].include_export_ranges) == tolist(["ALL_PRIVATE_IPV4_RANGES"])
    error_message = "app1 VPC spoke should export ALL_PRIVATE_IPV4_RANGES when enable_prod_app1_pupi is false."
  }
}

run "vpc_peering_mode" {
  command = plan

  variables {
    enable_vpc_peering = true
  }

  assert {
    condition     = output.ncc_hub_id == null
    error_message = "ncc_hub_id must be null in VPC peering mode."
  }

  assert {
    condition     = google_compute_network_peering.transit_to_spoke["app1"].import_subnet_routes_with_public_ip && google_compute_network_peering.transit_to_spoke["app1"].export_subnet_routes_with_public_ip
    error_message = "transit_to_spoke peering must explicitly export and import PUPI subnet routes."
  }

  assert {
    condition     = google_compute_network_peering.spoke_to_transit["app1"].import_subnet_routes_with_public_ip && google_compute_network_peering.spoke_to_transit["app1"].export_subnet_routes_with_public_ip
    error_message = "spoke_to_transit peering must explicitly export and import PUPI subnet routes."
  }

  assert {
    condition     = google_compute_router.routers["transit_primary"].bgp[0].advertise_mode == "CUSTOM" && toset(google_compute_router.routers["transit_primary"].bgp[0].advertised_groups) == toset(["ALL_SUBNETS"])
    error_message = "Transit routers must use CUSTOM advertise_mode with ALL_SUBNETS in VPC peering mode."
  }

  assert {
    condition     = length(local.peered_spoke_advertised_subnets) == 30 && google_compute_router.routers["on_prem_primary"].bgp[0].advertise_mode == "DEFAULT"
    error_message = "Expected 30 advertised peered spoke subnets on transit routers and DEFAULT mode on on-prem routers."
  }
}

run "custom_regions" {
  command = plan

  variables {
    enable_ncc = true
    regions = {
      primary   = "us-central1"
      secondary = "europe-west1"
    }
  }

  assert {
    condition     = google_compute_router.routers["transit_primary"].region == "us-central1" && google_compute_router.routers["transit_primary"].name == "router-vpn-p-transit-usc1"
    error_message = "Transit primary router region and name must follow var.regions."
  }

  assert {
    condition     = contains(keys(local.nat_routers), "on_prem-us-central1") && contains(keys(local.nat_routers), "on_prem-europe-west1") && !contains(keys(local.nat_routers), "on_prem-us-east4")
    error_message = "Default subnets and Cloud NAT routers must follow var.regions."
  }

  assert {
    condition     = local.vpn_links["onprem_secondary"].spoke_name == "spoke-p-hybrid-vpn-onprem-euw1"
    error_message = "NCC hybrid spoke name must follow var.regions."
  }
}

run "empty_subnets_and_explicit_private_purpose" {
  command = plan

  variables {
    on_prem_base_subnets   = []
    enable_on_prem_cgn     = false
    enable_on_prem_pupi    = false
    prod_app2_base_subnets = []
    enable_prod_app2_cgn   = false
    enable_prod_app2_pupi  = false
    prod_app3_base_subnets = []
    prod_transit_vpc_subnets = [
      {
        subnet_name   = "snet-transit-p-use4-std"
        subnet_ip     = "10.10.0.0/24"
        subnet_region = "us-east4"
        purpose       = "PRIVATE"
      },
    ]
  }

  assert {
    condition     = !contains(keys(module.subnets), "prod_app2") && !contains(keys(module.subnets), "prod_app3") && length(output.subnets.app3) == 0
    error_message = "Empty VPC subnet lists must not fail output.subnets indexing."
  }

  assert {
    condition     = module.subnets["prod_transit"].subnets["us-east4/snet-transit-p-use4-std"].private_ip_google_access == true
    error_message = "Explicit purpose = \"PRIVATE\" must keep Private Google Access enabled."
  }

  assert {
    condition     = !contains(keys(local.flattened_vpc_fw_rules), "prod_transit-10000") && !contains(keys(local.flattened_vpc_fw_rules), "prod_transit-20000") && !contains(keys(local.flattened_vpc_fw_rules), "prod_app2-60000") && !contains(keys(local.flattened_vpc_fw_rules), "prod_app3-91000")
    error_message = "Firewall rules referencing empty proxy/PSC/on-prem+app3 CIDR lists must be omitted."
  }

  assert {
    condition     = local.flattened_vpc_fw_rules["prod_app1-30000"].src_ip_ranges == null
    error_message = "Cross-VPN src_ip_ranges should be null (not empty list) when on-prem has no standard subnets."
  }
}

run "reject_both_ncc_and_vpc_peering" {
  command = plan

  variables {
    enable_ncc         = true
    enable_vpc_peering = true
  }

  expect_failures = [var.enable_vpc_peering]
}

run "reject_ipv6_subnet_cidr" {
  command = plan

  variables {
    prod_app3_base_subnets = [
      {
        subnet_name   = "snet-ipv6"
        subnet_ip     = "2001:db8::/64"
        subnet_region = "us-east4"
      },
    ]
  }

  expect_failures = [var.prod_app3_base_subnets]
}

run "reject_non_canonical_subnet_cidr" {
  command = plan

  variables {
    prod_app3_base_subnets = [
      {
        subnet_name   = "snet-hostbits"
        subnet_ip     = "10.14.0.1/24"
        subnet_region = "us-east4"
      },
    ]
  }

  expect_failures = [var.prod_app3_base_subnets]
}

run "reject_too_small_subnet_cidr" {
  command = plan

  variables {
    prod_app3_base_subnets = [
      {
        subnet_name   = "snet-slash30"
        subnet_ip     = "10.14.0.0/30"
        subnet_region = "us-east4"
      },
    ]
  }

  expect_failures = [var.prod_app3_base_subnets]
}

run "reject_non_integer_mtu" {
  command = plan

  variables {
    vpc_mtu = 1500.5
  }

  expect_failures = [var.vpc_mtu]
}

run "reject_duplicate_regions" {
  command = plan

  variables {
    regions = {
      primary   = "us-east4"
      secondary = "us-east4"
    }
  }

  expect_failures = [var.regions]
}

run "reject_long_region_short_slug" {
  command = plan

  variables {
    regions = {
      primary       = "us-central1"
      secondary     = "europe-west1"
      primary_short = "uscentral"
    }
  }

  expect_failures = [var.regions]
}

run "reject_missing_foundation_project" {
  command = plan

  override_data {
    target          = data.google_projects.prod_host_project
    override_during = plan
    values = {
      projects = []
    }
  }

  expect_failures = [data.google_projects.prod_host_project]
}

run "reject_duplicate_foundation_project" {
  command = plan

  override_data {
    target          = data.google_projects.prod_host_project
    override_during = plan
    values = {
      projects = [
        { project_id = "prj-lab-p-net-host-1111" },
        { project_id = "prj-lab-p-net-host-9999" },
      ]
    }
  }

  expect_failures = [data.google_projects.prod_host_project]
}
