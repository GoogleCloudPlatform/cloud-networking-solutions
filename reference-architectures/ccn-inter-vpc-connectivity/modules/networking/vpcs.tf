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

locals {
  region_area_codes = {
    africa       = "af"
    asia         = "as"
    australia    = "au"
    europe       = "eu"
    me           = "me"
    northamerica = "na"
    southamerica = "sa"
    us           = "us"
  }

  region_dir_codes = {
    central   = "c"
    east      = "e"
    north     = "n"
    northeast = "ne"
    northwest = "nw"
    south     = "s"
    southeast = "se"
    southwest = "sw"
    west      = "w"
  }

  region_short = {
    primary = coalesce(
      var.regions.primary_short,
      try(
        "${local.region_area_codes[regex("^([a-z]+)-([a-z]+)(\\d+)$", var.regions.primary)[0]]}${local.region_dir_codes[regex("^([a-z]+)-([a-z]+)(\\d+)$", var.regions.primary)[1]]}${regex("^([a-z]+)-([a-z]+)(\\d+)$", var.regions.primary)[2]}",
        "reg1",
      ),
    )
    secondary = coalesce(
      var.regions.secondary_short,
      try(
        "${local.region_area_codes[regex("^([a-z]+)-([a-z]+)(\\d+)$", var.regions.secondary)[0]]}${local.region_dir_codes[regex("^([a-z]+)-([a-z]+)(\\d+)$", var.regions.secondary)[1]]}${regex("^([a-z]+)-([a-z]+)(\\d+)$", var.regions.secondary)[2]}",
        "reg2",
      ),
    )
  }

  # Special-purpose subnet types that do not support Private Google Access or VM workloads in GCP.
  non_pga_subnet_purposes = [
    "REGIONAL_MANAGED_PROXY",
    "GLOBAL_MANAGED_PROXY",
    "PRIVATE_SERVICE_CONNECT",
    "PEER_MIGRATION",
  ]

  on_prem_base_subnets = var.on_prem_base_subnets != null ? var.on_prem_base_subnets : [
    {
      subnet_name   = "snet-onprem-p-${local.region_short.primary}-client"
      subnet_ip     = "192.168.0.0/24"
      subnet_region = var.regions.primary
    },
    {
      subnet_name   = "snet-onprem-p-${local.region_short.primary}-web"
      subnet_ip     = "192.168.1.0/24"
      subnet_region = var.regions.primary
    },
    {
      subnet_name   = "snet-onprem-p-${local.region_short.secondary}-client"
      subnet_ip     = "192.168.2.0/24"
      subnet_region = var.regions.secondary
    },
    {
      subnet_name   = "snet-onprem-p-${local.region_short.secondary}-web"
      subnet_ip     = "192.168.3.0/24"
      subnet_region = var.regions.secondary
    },
  ]

  on_prem_cgn_subnets = var.on_prem_cgn_subnets != null ? var.on_prem_cgn_subnets : [
    {
      subnet_name   = "snet-onprem-p-${local.region_short.primary}-cgn-client"
      subnet_ip     = "100.64.0.0/24"
      subnet_region = var.regions.primary
    },
    {
      subnet_name   = "snet-onprem-p-${local.region_short.primary}-cgn-web"
      subnet_ip     = "100.64.1.0/24"
      subnet_region = var.regions.primary
    },
    {
      subnet_name   = "snet-onprem-p-${local.region_short.secondary}-cgn-client"
      subnet_ip     = "100.64.2.0/24"
      subnet_region = var.regions.secondary
    },
    {
      subnet_name   = "snet-onprem-p-${local.region_short.secondary}-cgn-web"
      subnet_ip     = "100.64.3.0/24"
      subnet_region = var.regions.secondary
    },
  ]

  on_prem_pupi_subnets = var.on_prem_pupi_subnets != null ? var.on_prem_pupi_subnets : [
    {
      subnet_name   = "snet-onprem-p-${local.region_short.primary}-pupi-client"
      subnet_ip     = "1.2.0.0/24"
      subnet_region = var.regions.primary
    },
    {
      subnet_name   = "snet-onprem-p-${local.region_short.primary}-pupi-web"
      subnet_ip     = "1.2.1.0/24"
      subnet_region = var.regions.primary
    },
    {
      subnet_name   = "snet-onprem-p-${local.region_short.secondary}-pupi-client"
      subnet_ip     = "1.2.2.0/24"
      subnet_region = var.regions.secondary
    },
    {
      subnet_name   = "snet-onprem-p-${local.region_short.secondary}-pupi-web"
      subnet_ip     = "1.2.3.0/24"
      subnet_region = var.regions.secondary
    },
  ]

  prod_transit_subnets = var.prod_transit_vpc_subnets != null ? var.prod_transit_vpc_subnets : [
    {
      subnet_name   = "snet-transit-p-${local.region_short.primary}-std"
      subnet_ip     = "10.10.0.0/24"
      subnet_region = var.regions.primary
    },
    {
      subnet_name   = "snet-transit-p-${local.region_short.primary}-r-proxy"
      subnet_ip     = "172.16.0.0/24"
      subnet_region = var.regions.primary
      purpose       = "REGIONAL_MANAGED_PROXY"
      role          = "ACTIVE"
    },
    {
      subnet_name   = "snet-transit-p-${local.region_short.primary}-psc-nat"
      subnet_ip     = "172.16.1.0/24"
      subnet_region = var.regions.primary
      purpose       = "PRIVATE_SERVICE_CONNECT"
    },
    {
      subnet_name   = "snet-transit-p-${local.region_short.secondary}-std"
      subnet_ip     = "10.10.1.0/24"
      subnet_region = var.regions.secondary
    },
    {
      subnet_name   = "snet-transit-p-${local.region_short.secondary}-r-proxy"
      subnet_ip     = "172.16.2.0/24"
      subnet_region = var.regions.secondary
      purpose       = "REGIONAL_MANAGED_PROXY"
      role          = "ACTIVE"
    },
    {
      subnet_name   = "snet-transit-p-${local.region_short.secondary}-psc-nat"
      subnet_ip     = "172.16.3.0/24"
      subnet_region = var.regions.secondary
      purpose       = "PRIVATE_SERVICE_CONNECT"
    },
  ]

  prod_services_subnets = var.prod_services_vpc_subnets != null ? var.prod_services_vpc_subnets : [
    {
      subnet_name   = "snet-services-p-${local.region_short.primary}-std"
      subnet_ip     = "10.11.0.0/24"
      subnet_region = var.regions.primary
    },
    {
      subnet_name   = "snet-services-p-${local.region_short.secondary}-std"
      subnet_ip     = "10.11.1.0/24"
      subnet_region = var.regions.secondary
    },
  ]

  prod_app1_base_subnets = var.prod_app1_base_subnets != null ? var.prod_app1_base_subnets : [
    {
      subnet_name   = "snet-app1-p-${local.region_short.primary}-client"
      subnet_ip     = "10.12.0.0/24"
      subnet_region = var.regions.primary
    },
    {
      subnet_name   = "snet-app1-p-${local.region_short.primary}-web"
      subnet_ip     = "10.12.1.0/24"
      subnet_region = var.regions.primary
    },
    {
      subnet_name   = "snet-app1-p-${local.region_short.primary}-psc-ep"
      subnet_ip     = "10.12.2.0/24"
      subnet_region = var.regions.primary
    },
    {
      subnet_name   = "snet-app1-p-${local.region_short.secondary}-client"
      subnet_ip     = "10.12.3.0/24"
      subnet_region = var.regions.secondary
    },
    {
      subnet_name   = "snet-app1-p-${local.region_short.secondary}-web"
      subnet_ip     = "10.12.4.0/24"
      subnet_region = var.regions.secondary
    },
    {
      subnet_name   = "snet-app1-p-${local.region_short.secondary}-psc-ep"
      subnet_ip     = "10.12.5.0/24"
      subnet_region = var.regions.secondary
    },
  ]

  prod_app1_cgn_subnets = var.prod_app1_cgn_subnets != null ? var.prod_app1_cgn_subnets : [
    {
      subnet_name   = "snet-app1-p-${local.region_short.primary}-cgn-client"
      subnet_ip     = "100.64.4.0/24"
      subnet_region = var.regions.primary
    },
    {
      subnet_name   = "snet-app1-p-${local.region_short.primary}-cgn-web"
      subnet_ip     = "100.64.5.0/24"
      subnet_region = var.regions.primary
    },
    {
      subnet_name   = "snet-app1-p-${local.region_short.secondary}-cgn-client"
      subnet_ip     = "100.64.6.0/24"
      subnet_region = var.regions.secondary
    },
    {
      subnet_name   = "snet-app1-p-${local.region_short.secondary}-cgn-web"
      subnet_ip     = "100.64.7.0/24"
      subnet_region = var.regions.secondary
    },
  ]

  prod_app1_pupi_subnets = var.prod_app1_pupi_subnets != null ? var.prod_app1_pupi_subnets : [
    {
      subnet_name   = "snet-app1-p-${local.region_short.primary}-pupi-client"
      subnet_ip     = "1.2.4.0/24"
      subnet_region = var.regions.primary
    },
    {
      subnet_name   = "snet-app1-p-${local.region_short.primary}-pupi-web"
      subnet_ip     = "1.2.5.0/24"
      subnet_region = var.regions.primary
    },
    {
      subnet_name   = "snet-app1-p-${local.region_short.secondary}-pupi-client"
      subnet_ip     = "1.2.6.0/24"
      subnet_region = var.regions.secondary
    },
    {
      subnet_name   = "snet-app1-p-${local.region_short.secondary}-pupi-web"
      subnet_ip     = "1.2.7.0/24"
      subnet_region = var.regions.secondary
    },
  ]

  prod_app2_base_subnets = var.prod_app2_base_subnets != null ? var.prod_app2_base_subnets : [
    {
      subnet_name   = "snet-app2-p-${local.region_short.primary}-client"
      subnet_ip     = "10.13.0.0/24"
      subnet_region = var.regions.primary
    },
    {
      subnet_name   = "snet-app2-p-${local.region_short.primary}-web"
      subnet_ip     = "10.13.1.0/24"
      subnet_region = var.regions.primary
    },
    {
      subnet_name   = "snet-app2-p-${local.region_short.primary}-psc-ep"
      subnet_ip     = "10.13.2.0/24"
      subnet_region = var.regions.primary
    },
    {
      subnet_name   = "snet-app2-p-${local.region_short.primary}-r-proxy"
      subnet_ip     = "172.17.0.0/24"
      subnet_region = var.regions.primary
      purpose       = "REGIONAL_MANAGED_PROXY"
      role          = "ACTIVE"
    },
    {
      subnet_name   = "snet-app2-p-${local.region_short.secondary}-client"
      subnet_ip     = "10.13.3.0/24"
      subnet_region = var.regions.secondary
    },
    {
      subnet_name   = "snet-app2-p-${local.region_short.secondary}-web"
      subnet_ip     = "10.13.4.0/24"
      subnet_region = var.regions.secondary
    },
    {
      subnet_name   = "snet-app2-p-${local.region_short.secondary}-psc-ep"
      subnet_ip     = "10.13.5.0/24"
      subnet_region = var.regions.secondary
    },
    {
      subnet_name   = "snet-app2-p-${local.region_short.secondary}-r-proxy"
      subnet_ip     = "172.17.1.0/24"
      subnet_region = var.regions.secondary
      purpose       = "REGIONAL_MANAGED_PROXY"
      role          = "ACTIVE"
    },
  ]

  prod_app2_cgn_subnets = var.prod_app2_cgn_subnets != null ? var.prod_app2_cgn_subnets : [
    {
      subnet_name   = "snet-app2-p-${local.region_short.primary}-cgn-client"
      subnet_ip     = "100.64.8.0/24"
      subnet_region = var.regions.primary
    },
    {
      subnet_name   = "snet-app2-p-${local.region_short.primary}-cgn-web"
      subnet_ip     = "100.64.9.0/24"
      subnet_region = var.regions.primary
    },
    {
      subnet_name   = "snet-app2-p-${local.region_short.secondary}-cgn-client"
      subnet_ip     = "100.64.10.0/24"
      subnet_region = var.regions.secondary
    },
    {
      subnet_name   = "snet-app2-p-${local.region_short.secondary}-cgn-web"
      subnet_ip     = "100.64.11.0/24"
      subnet_region = var.regions.secondary
    },
  ]

  prod_app2_pupi_subnets = var.prod_app2_pupi_subnets != null ? var.prod_app2_pupi_subnets : [
    {
      subnet_name   = "snet-app2-p-${local.region_short.primary}-pupi-client"
      subnet_ip     = "1.2.8.0/24"
      subnet_region = var.regions.primary
    },
    {
      subnet_name   = "snet-app2-p-${local.region_short.primary}-pupi-web"
      subnet_ip     = "1.2.9.0/24"
      subnet_region = var.regions.primary
    },
    {
      subnet_name   = "snet-app2-p-${local.region_short.secondary}-pupi-client"
      subnet_ip     = "1.2.10.0/24"
      subnet_region = var.regions.secondary
    },
    {
      subnet_name   = "snet-app2-p-${local.region_short.secondary}-pupi-web"
      subnet_ip     = "1.2.11.0/24"
      subnet_region = var.regions.secondary
    },
  ]

  prod_app3_subnets = var.prod_app3_base_subnets != null ? var.prod_app3_base_subnets : [
    {
      subnet_name   = "snet-app3-p-${local.region_short.primary}-std"
      subnet_ip     = "10.14.0.0/24"
      subnet_region = var.regions.primary
    },
    {
      subnet_name   = "snet-app3-p-${local.region_short.secondary}-std"
      subnet_ip     = "10.14.1.0/24"
      subnet_region = var.regions.secondary
    },
  ]

  on_prem_subnets = concat(
    local.on_prem_base_subnets,
    var.enable_on_prem_cgn ? local.on_prem_cgn_subnets : [],
    var.enable_on_prem_pupi ? local.on_prem_pupi_subnets : [],
  )

  prod_app1_subnets = concat(
    local.prod_app1_base_subnets,
    var.enable_prod_app1_cgn ? local.prod_app1_cgn_subnets : [],
    var.enable_prod_app1_pupi ? local.prod_app1_pupi_subnets : [],
  )

  prod_app2_subnets = concat(
    local.prod_app2_base_subnets,
    var.enable_prod_app2_cgn ? local.prod_app2_cgn_subnets : [],
    var.enable_prod_app2_pupi ? local.prod_app2_pupi_subnets : [],
  )

  vpcs = {
    on_prem = {
      project_id                        = local.on_prem_project_id
      network_name                      = "vpc-on-prem"
      description                       = "On Prem VPC"
      subnets                           = local.on_prem_subnets
      firewall_policy_enforcement_order = "BEFORE_CLASSIC_FIREWALL"
    }
    prod_transit = {
      project_id                        = local.prod_transit_project_id
      network_name                      = "vpc-p-transit"
      description                       = "Prod Transit VPC"
      subnets                           = local.prod_transit_subnets
      firewall_policy_enforcement_order = "BEFORE_CLASSIC_FIREWALL"
    }
    prod_services = {
      project_id                        = local.prod_host_project_id
      network_name                      = "vpc-p-services"
      description                       = "Prod Service VPC"
      subnets                           = local.prod_services_subnets
      firewall_policy_enforcement_order = "BEFORE_CLASSIC_FIREWALL"
    }
    prod_app1 = {
      project_id                        = local.prod_host_project_id
      network_name                      = "vpc-p-svpc-app-01"
      description                       = "Prod App1 VPC"
      subnets                           = local.prod_app1_subnets
      firewall_policy_enforcement_order = "BEFORE_CLASSIC_FIREWALL"
    }
    prod_app2 = {
      project_id                        = local.prod_host_project_id
      network_name                      = "vpc-p-svpc-app-02"
      description                       = "Prod App2 VPC"
      subnets                           = local.prod_app2_subnets
      firewall_policy_enforcement_order = "BEFORE_CLASSIC_FIREWALL"
    }
    prod_app3 = {
      project_id                        = local.prod_host_project_id
      network_name                      = "vpc-p-svpc-app-03"
      description                       = "Prod App3 VPC"
      subnets                           = local.prod_app3_subnets
      firewall_policy_enforcement_order = "BEFORE_CLASSIC_FIREWALL"
    }
  }

  vpc_subnets = {
    for k, v in local.vpcs : k => v
    if length(v.subnets) > 0
  }
}

# ------------------
# VPC Networks
# ------------------

module "vpcs" {
  source   = "terraform-google-modules/network/google//modules/vpc"
  version  = "~> 18.0"
  for_each = local.vpcs

  project_id                                = each.value.project_id
  network_name                              = each.value.network_name
  routing_mode                              = "GLOBAL"
  mtu                                       = var.vpc_mtu
  auto_create_subnetworks                   = false
  description                               = each.value.description
  network_firewall_policy_enforcement_order = each.value.firewall_policy_enforcement_order
}

# ------------------
# Subnets
# ------------------

module "subnets" {
  source   = "terraform-google-modules/network/google//modules/subnets"
  version  = "~> 18.0"
  for_each = local.vpc_subnets

  project_id   = each.value.project_id
  network_name = module.vpcs[each.key].network_name
  subnets = [
    for s in each.value.subnets : merge(s, {
      # Enable Private Google Access on standard subnets (including explicit purpose = "PRIVATE");
      # proxy-only, PSC NAT, and peer-migration subnets do not support PGA in GCP.
      subnet_private_access = contains(local.non_pga_subnet_purposes, coalesce(try(s.purpose, null), "PRIVATE")) ? "false" : "true"
    })
  ]
}
