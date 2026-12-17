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
  service_projects = {
    app1 = {
      name    = "prj-${var.prefix}-p-svc-app-01"
      vpc_key = "prod_app1"
    }
    app2 = {
      name    = "prj-${var.prefix}-p-svc-app-02"
      vpc_key = "prod_app2"
    }
    app3 = {
      name    = "prj-${var.prefix}-p-svc-app-03"
      vpc_key = "prod_app3"
    }
  }

  # Plan-time-known standard subnet URIs scoped to each application's Shared VPC so
  # project-factory grants roles/compute.networkUser at subnet scope (via xpnAdmin's
  # compute.subnetworks.setIamPolicy) instead of host-project scope.
  service_project_shared_vpc_subnets = {
    for k, cfg in local.service_projects : k => [
      for s in local.vpcs[cfg.vpc_key].subnets :
      "projects/${local.prod_host_project_id}/regions/${s.subnet_region}/subnetworks/${s.subnet_name}"
      if !contains(local.non_pga_subnet_purposes, coalesce(try(s.purpose, null), "PRIVATE"))
    ]
  }
}

# Production Service Projects
module "prod_service_projects" {
  source               = "terraform-google-modules/project-factory/google"
  version              = "~> 18.1"
  for_each             = local.service_projects
  name                 = each.value.name
  random_project_id    = true
  org_id               = var.organization_id
  folder_id            = local.prod_application_folder_id
  billing_account      = var.billing_account_id
  svpc_host_project_id = local.prod_host_project_id
  shared_vpc_subnets   = local.service_project_shared_vpc_subnets[each.key]
  grant_network_role   = length(local.service_project_shared_vpc_subnets[each.key]) > 0
  deletion_policy      = var.deletion_protection ? "PREVENT" : "DELETE"
  activate_apis = [
    "compute.googleapis.com",
    "networksecurity.googleapis.com",
    "dns.googleapis.com",
    "cloudresourcemanager.googleapis.com"
  ]

  labels = merge(local.labels, { environment = "prod-svc-app" })

  disable_dependent_services  = false
  disable_services_on_destroy = false

  depends_on = [module.subnets]
}
