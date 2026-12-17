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

output "on_prem_vpc_network_name" {
  description = "The name of the on-prem VPC network."
  value       = module.vpcs["on_prem"].network_name
}

output "prod_vpc_names" {
  description = "The names of the Production VPCs."
  value = {
    transit  = module.vpcs["prod_transit"].network_name
    services = module.vpcs["prod_services"].network_name
    app1     = module.vpcs["prod_app1"].network_name
    app2     = module.vpcs["prod_app2"].network_name
    app3     = module.vpcs["prod_app3"].network_name
  }
}

output "vpc_self_links" {
  description = "Self-links of all provisioned VPC networks."
  value = {
    on_prem  = module.vpcs["on_prem"].network_self_link
    transit  = module.vpcs["prod_transit"].network_self_link
    services = module.vpcs["prod_services"].network_self_link
    app1     = module.vpcs["prod_app1"].network_self_link
    app2     = module.vpcs["prod_app2"].network_self_link
    app3     = module.vpcs["prod_app3"].network_self_link
  }
}

output "subnets" {
  description = "Map of subnet self-links keyed by '<region>/<subnet_name>' per VPC."
  value = {
    on_prem  = contains(keys(local.vpc_subnets), "on_prem") ? { for k, v in module.subnets["on_prem"].subnets : k => v.self_link } : {}
    transit  = contains(keys(local.vpc_subnets), "prod_transit") ? { for k, v in module.subnets["prod_transit"].subnets : k => v.self_link } : {}
    services = contains(keys(local.vpc_subnets), "prod_services") ? { for k, v in module.subnets["prod_services"].subnets : k => v.self_link } : {}
    app1     = contains(keys(local.vpc_subnets), "prod_app1") ? { for k, v in module.subnets["prod_app1"].subnets : k => v.self_link } : {}
    app2     = contains(keys(local.vpc_subnets), "prod_app2") ? { for k, v in module.subnets["prod_app2"].subnets : k => v.self_link } : {}
    app3     = contains(keys(local.vpc_subnets), "prod_app3") ? { for k, v in module.subnets["prod_app3"].subnets : k => v.self_link } : {}
  }
}

output "prod_service_project_ids" {
  description = "Map of production service project keys (app1, app2, app3) to their project IDs."
  value = {
    for key, proj in module.prod_service_projects : key => proj.project_id
  }
}

output "project_ids" {
  description = "Discovered and created project IDs across environments."
  value = {
    on_prem      = local.on_prem_project_id
    prod_host    = local.prod_host_project_id
    prod_transit = local.prod_transit_project_id
    prod_service = {
      for key, proj in module.prod_service_projects : key => proj.project_id
    }
  }
}

output "vpn_routers" {
  description = "Map of HA VPN BGP Cloud Routers keyed by logical router key."
  value = {
    for k, r in google_compute_router.routers : k => {
      name       = r.name
      self_link  = r.self_link
      region     = r.region
      project_id = r.project
      asn        = local.routers[k].asn
    }
  }
}

output "vpn_gateways" {
  description = "Map of HA VPN gateway self-links keyed by logical link key."
  value = {
    for k, link in local.vpn_links : k => {
      region            = link.region
      transit_self_link = module.vpn_transit[k].self_link
      peer_self_link    = google_compute_ha_vpn_gateway.peer[k].self_link
    }
  }
}

output "vpn_tunnels" {
  description = "Map of HA VPN tunnel names and self-links keyed by logical link key (marked sensitive because vpn_ha marks tunnel_self_links sensitive)."
  sensitive   = true
  value = {
    for k in keys(local.vpn_links) : k => {
      transit = module.vpn_transit[k].tunnel_self_links
      peer    = module.vpn_peer[k].tunnel_self_links
    }
  }
}

output "cloud_nat_routers" {
  description = "Map of dedicated Cloud NAT routers and NAT gateway names keyed by '<vpc_key>-<region>'."
  value = {
    for k, mod in module.cloud_router_nat : k => {
      router_name      = mod.router.name
      router_id        = mod.router.id
      router_self_link = mod.router.self_link
      nat_name         = local.nat_routers[k].nat_name
      region           = local.nat_routers[k].region
      project_id       = local.nat_routers[k].project_id
    }
  }
}

output "ncc_hub_id" {
  description = "The ID of the Production NCC Hub (null if enable_ncc is false)."
  value       = var.enable_ncc ? module.ncc[0].ncc_hub.id : null
}

output "ncc_vpc_spokes" {
  description = "Map of NCC VPC spoke names to their IDs (empty if enable_ncc is false)."
  value = {
    for k, s in google_network_connectivity_spoke.vpc_spokes : k => s.id
  }
}

output "ncc_hybrid_spokes" {
  description = "Map of NCC hybrid VPN spoke names to their IDs (empty if enable_ncc is false)."
  value       = var.enable_ncc ? { for k, s in module.ncc[0].hybrid_spokes : k => s.id } : {}
}

output "vpc_peerings" {
  description = "Map of VPC Network Peering names between prod_transit and application VPCs (empty if enable_vpc_peering is false)."
  value = {
    for k, v in local.vpc_peerings : k => {
      transit_to_spoke = google_compute_network_peering.transit_to_spoke[k].name
      spoke_to_transit = google_compute_network_peering.spoke_to_transit[k].name
    }
  }
}

output "hierarchical_firewall_policy_id" {
  description = "The ID of the L1 base folder Hierarchical Firewall Policy."
  value       = google_compute_firewall_policy.hierarchical.id
}

output "network_firewall_policies" {
  description = "Map of Global Network Firewall Policy names keyed by VPC."
  value = {
    for k, policy in google_compute_network_firewall_policy.vpc_policies : k => policy.name
  }
}

output "network_firewall_policy_ids" {
  description = "Map of Global Network Firewall Policy IDs keyed by VPC."
  value = {
    for k, policy in google_compute_network_firewall_policy.vpc_policies : k => policy.id
  }
}

output "firewall_secure_tag_keys" {
  description = "Map of Firewall Secure Tag key IDs (tagKeys/<id>) for quarantine and workload."
  value = {
    quarantine = google_tags_tag_key.fw_quarantine.id
    workload   = google_tags_tag_key.fw_workload.id
  }
}

output "firewall_secure_tags" {
  description = "Map of Firewall Secure Tag value IDs (tagValues/<id>) for quarantine and workloads."
  value = merge(
    {
      quarantine = google_tags_tag_value.fw_quarantine_true.id
    },
    {
      for k, v in google_tags_tag_value.fw_workload : k => v.id
    }
  )
}
