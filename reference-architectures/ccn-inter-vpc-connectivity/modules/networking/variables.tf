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

variable "prefix" {
  description = "Prefix for folders and projects."
  type        = string
  default     = "lab"
  nullable    = false

  validation {
    condition     = can(regex("^[a-z0-9]{1,7}$", var.prefix))
    error_message = "prefix must be 1 to 7 lowercase alphanumeric characters so generated project IDs stay within the 30-character GCP limit."
  }
}

# Organization ID, required for creating the service projects and org-scoped firewall secure tags
variable "organization_id" {
  description = "The organization ID."
  type        = string
  nullable    = false

  validation {
    condition     = can(regex("^\\d+$", var.organization_id))
    error_message = "organization_id must be a numeric string (e.g., \"123456789012\")."
  }
}

# Billing account ID, required for creating the service projects
variable "billing_account_id" {
  description = "The ID of the billing account to associate projects with."
  type        = string
  nullable    = false

  validation {
    condition     = can(regex("^[0-9A-Fa-f]{6}-[0-9A-Fa-f]{6}-[0-9A-Fa-f]{6}$", var.billing_account_id))
    error_message = "billing_account_id must match the format XXXXXX-XXXXXX-XXXXXX."
  }
}

# CGN and PUPI subnets for on-prem VPC
variable "enable_on_prem_cgn" {
  description = "Enable CGN subnets for on-prem VPC."
  type        = bool
  default     = true
  nullable    = false
}

variable "enable_on_prem_pupi" {
  description = "Enable PUPI subnets for on-prem VPC."
  type        = bool
  default     = true
  nullable    = false
}

# CGN and PUPI subnets for App 1 VPC
variable "enable_prod_app1_cgn" {
  description = "Enable CGN subnets for App 1 VPC."
  type        = bool
  default     = true
  nullable    = false
}

variable "enable_prod_app1_pupi" {
  description = "Enable PUPI subnets for App 1 VPC."
  type        = bool
  default     = true
  nullable    = false
}

# CGN and PUPI subnets for App 2 VPC
variable "enable_prod_app2_cgn" {
  description = "Enable CGN subnets for App 2 VPC."
  type        = bool
  default     = true
  nullable    = false
}

variable "enable_prod_app2_pupi" {
  description = "Enable PUPI subnets for App 2 VPC."
  type        = bool
  default     = true
  nullable    = false
}

# Base subnets for on-prem VPC
variable "on_prem_base_subnets" {
  description = "A list of base subnets for the on-prem VPC. When null, defaults are generated from var.regions (192.168.0.0/24-192.168.3.0/24)."
  type = list(object({
    subnet_name   = string
    subnet_ip     = string
    subnet_region = string
    purpose       = optional(string)
    role          = optional(string)
  }))
  default = null

  validation {
    condition = var.on_prem_base_subnets == null ? true : alltrue([
      for s in var.on_prem_base_subnets : (
        can(cidrnetmask(s.subnet_ip))
        && try(cidrsubnet(s.subnet_ip, 0, 0) == s.subnet_ip, false)
        && try(tonumber(split("/", s.subnet_ip)[1]) >= 4 && tonumber(split("/", s.subnet_ip)[1]) <= 29, false)
      )
    ])
    error_message = "All subnet_ip values in on_prem_base_subnets must be valid canonical IPv4 CIDR blocks with prefix length between /4 and /29."
  }
}

# CGN subnets for on-prem VPC, only created if enable_on_prem_cgn is true
variable "on_prem_cgn_subnets" {
  description = "A list of CGN subnets for the on-prem VPC. When null, defaults are generated from var.regions (100.64.0.0/24-100.64.3.0/24)."
  type = list(object({
    subnet_name   = string
    subnet_ip     = string
    subnet_region = string
    purpose       = optional(string)
    role          = optional(string)
  }))
  default = null

  validation {
    condition = var.on_prem_cgn_subnets == null ? true : alltrue([
      for s in var.on_prem_cgn_subnets : (
        can(cidrnetmask(s.subnet_ip))
        && try(cidrsubnet(s.subnet_ip, 0, 0) == s.subnet_ip, false)
        && try(tonumber(split("/", s.subnet_ip)[1]) >= 4 && tonumber(split("/", s.subnet_ip)[1]) <= 29, false)
      )
    ])
    error_message = "All subnet_ip values in on_prem_cgn_subnets must be valid canonical IPv4 CIDR blocks with prefix length between /4 and /29."
  }
}

# PUPI subnets for on-prem VPC, only created if enable_on_prem_pupi is true
variable "on_prem_pupi_subnets" {
  description = "A list of PUPI subnets for the on-prem VPC. When null, defaults are generated from var.regions (1.2.0.0/24-1.2.3.0/24)."
  type = list(object({
    subnet_name   = string
    subnet_ip     = string
    subnet_region = string
    purpose       = optional(string)
    role          = optional(string)
  }))
  default = null

  validation {
    condition = var.on_prem_pupi_subnets == null ? true : alltrue([
      for s in var.on_prem_pupi_subnets : (
        can(cidrnetmask(s.subnet_ip))
        && try(cidrsubnet(s.subnet_ip, 0, 0) == s.subnet_ip, false)
        && try(tonumber(split("/", s.subnet_ip)[1]) >= 4 && tonumber(split("/", s.subnet_ip)[1]) <= 29, false)
      )
    ])
    error_message = "All subnet_ip values in on_prem_pupi_subnets must be valid canonical IPv4 CIDR blocks with prefix length between /4 and /29."
  }
}

# Subnets for production transit VPC
variable "prod_transit_vpc_subnets" {
  description = "A list of subnets for the production transit VPC. When null, defaults are generated from var.regions (10.10.0.0/24-10.10.1.0/24 and 172.16.0.0/24-172.16.3.0/24)."
  type = list(object({
    subnet_name   = string
    subnet_ip     = string
    subnet_region = string
    purpose       = optional(string)
    role          = optional(string)
  }))
  default = null

  validation {
    condition = var.prod_transit_vpc_subnets == null ? true : alltrue([
      for s in var.prod_transit_vpc_subnets : (
        can(cidrnetmask(s.subnet_ip))
        && try(cidrsubnet(s.subnet_ip, 0, 0) == s.subnet_ip, false)
        && try(tonumber(split("/", s.subnet_ip)[1]) >= 4 && tonumber(split("/", s.subnet_ip)[1]) <= 29, false)
      )
    ])
    error_message = "All subnet_ip values in prod_transit_vpc_subnets must be valid canonical IPv4 CIDR blocks with prefix length between /4 and /29."
  }
}

# Subnets for production services VPC
variable "prod_services_vpc_subnets" {
  description = "A list of subnets for the production services VPC. When null, defaults are generated from var.regions (10.11.0.0/24-10.11.1.0/24)."
  type = list(object({
    subnet_name   = string
    subnet_ip     = string
    subnet_region = string
    purpose       = optional(string)
    role          = optional(string)
  }))
  default = null

  validation {
    condition = var.prod_services_vpc_subnets == null ? true : alltrue([
      for s in var.prod_services_vpc_subnets : (
        can(cidrnetmask(s.subnet_ip))
        && try(cidrsubnet(s.subnet_ip, 0, 0) == s.subnet_ip, false)
        && try(tonumber(split("/", s.subnet_ip)[1]) >= 4 && tonumber(split("/", s.subnet_ip)[1]) <= 29, false)
      )
    ])
    error_message = "All subnet_ip values in prod_services_vpc_subnets must be valid canonical IPv4 CIDR blocks with prefix length between /4 and /29."
  }
}

# Subnets for production App 1 VPC
variable "prod_app1_base_subnets" {
  description = "A list of base subnets for the production App 1 VPC. When null, defaults are generated from var.regions (10.12.0.0/24-10.12.5.0/24)."
  type = list(object({
    subnet_name   = string
    subnet_ip     = string
    subnet_region = string
    purpose       = optional(string)
    role          = optional(string)
  }))
  default = null

  validation {
    condition = var.prod_app1_base_subnets == null ? true : alltrue([
      for s in var.prod_app1_base_subnets : (
        can(cidrnetmask(s.subnet_ip))
        && try(cidrsubnet(s.subnet_ip, 0, 0) == s.subnet_ip, false)
        && try(tonumber(split("/", s.subnet_ip)[1]) >= 4 && tonumber(split("/", s.subnet_ip)[1]) <= 29, false)
      )
    ])
    error_message = "All subnet_ip values in prod_app1_base_subnets must be valid canonical IPv4 CIDR blocks with prefix length between /4 and /29."
  }
}

# CGN subnets for production App 1 VPC, only created if enable_prod_app1_cgn is true
variable "prod_app1_cgn_subnets" {
  description = "A list of CGN subnets for the production App 1 VPC. When null, defaults are generated from var.regions (100.64.4.0/24-100.64.7.0/24)."
  type = list(object({
    subnet_name   = string
    subnet_ip     = string
    subnet_region = string
    purpose       = optional(string)
    role          = optional(string)
  }))
  default = null

  validation {
    condition = var.prod_app1_cgn_subnets == null ? true : alltrue([
      for s in var.prod_app1_cgn_subnets : (
        can(cidrnetmask(s.subnet_ip))
        && try(cidrsubnet(s.subnet_ip, 0, 0) == s.subnet_ip, false)
        && try(tonumber(split("/", s.subnet_ip)[1]) >= 4 && tonumber(split("/", s.subnet_ip)[1]) <= 29, false)
      )
    ])
    error_message = "All subnet_ip values in prod_app1_cgn_subnets must be valid canonical IPv4 CIDR blocks with prefix length between /4 and /29."
  }
}

# PUPI subnets for production App 1 VPC, only created if enable_prod_app1_pupi is true
variable "prod_app1_pupi_subnets" {
  description = "A list of PUPI subnets for the production App 1 VPC. When null, defaults are generated from var.regions (1.2.4.0/24-1.2.7.0/24)."
  type = list(object({
    subnet_name   = string
    subnet_ip     = string
    subnet_region = string
    purpose       = optional(string)
    role          = optional(string)
  }))
  default = null

  validation {
    condition = var.prod_app1_pupi_subnets == null ? true : alltrue([
      for s in var.prod_app1_pupi_subnets : (
        can(cidrnetmask(s.subnet_ip))
        && try(cidrsubnet(s.subnet_ip, 0, 0) == s.subnet_ip, false)
        && try(tonumber(split("/", s.subnet_ip)[1]) >= 4 && tonumber(split("/", s.subnet_ip)[1]) <= 29, false)
      )
    ])
    error_message = "All subnet_ip values in prod_app1_pupi_subnets must be valid canonical IPv4 CIDR blocks with prefix length between /4 and /29."
  }
}

# Subnets for production App 2 VPC
variable "prod_app2_base_subnets" {
  description = "A list of base subnets for the production App 2 VPC. When null, defaults are generated from var.regions (10.13.0.0/24-10.13.5.0/24 and 172.17.0.0/24-172.17.1.0/24)."
  type = list(object({
    subnet_name   = string
    subnet_ip     = string
    subnet_region = string
    purpose       = optional(string)
    role          = optional(string)
  }))
  default = null

  validation {
    condition = var.prod_app2_base_subnets == null ? true : alltrue([
      for s in var.prod_app2_base_subnets : (
        can(cidrnetmask(s.subnet_ip))
        && try(cidrsubnet(s.subnet_ip, 0, 0) == s.subnet_ip, false)
        && try(tonumber(split("/", s.subnet_ip)[1]) >= 4 && tonumber(split("/", s.subnet_ip)[1]) <= 29, false)
      )
    ])
    error_message = "All subnet_ip values in prod_app2_base_subnets must be valid canonical IPv4 CIDR blocks with prefix length between /4 and /29."
  }
}

# CGN subnets for production App 2 VPC, only created if enable_prod_app2_cgn is true
variable "prod_app2_cgn_subnets" {
  description = "A list of CGN subnets for the production App 2 VPC. When null, defaults are generated from var.regions (100.64.8.0/24-100.64.11.0/24)."
  type = list(object({
    subnet_name   = string
    subnet_ip     = string
    subnet_region = string
    purpose       = optional(string)
    role          = optional(string)
  }))
  default = null

  validation {
    condition = var.prod_app2_cgn_subnets == null ? true : alltrue([
      for s in var.prod_app2_cgn_subnets : (
        can(cidrnetmask(s.subnet_ip))
        && try(cidrsubnet(s.subnet_ip, 0, 0) == s.subnet_ip, false)
        && try(tonumber(split("/", s.subnet_ip)[1]) >= 4 && tonumber(split("/", s.subnet_ip)[1]) <= 29, false)
      )
    ])
    error_message = "All subnet_ip values in prod_app2_cgn_subnets must be valid canonical IPv4 CIDR blocks with prefix length between /4 and /29."
  }
}

# PUPI subnets for production App 2 VPC, only created if enable_prod_app2_pupi is true
variable "prod_app2_pupi_subnets" {
  description = "A list of PUPI subnets for the production App 2 VPC. When null, defaults are generated from var.regions (1.2.8.0/24-1.2.11.0/24)."
  type = list(object({
    subnet_name   = string
    subnet_ip     = string
    subnet_region = string
    purpose       = optional(string)
    role          = optional(string)
  }))
  default = null

  validation {
    condition = var.prod_app2_pupi_subnets == null ? true : alltrue([
      for s in var.prod_app2_pupi_subnets : (
        can(cidrnetmask(s.subnet_ip))
        && try(cidrsubnet(s.subnet_ip, 0, 0) == s.subnet_ip, false)
        && try(tonumber(split("/", s.subnet_ip)[1]) >= 4 && tonumber(split("/", s.subnet_ip)[1]) <= 29, false)
      )
    ])
    error_message = "All subnet_ip values in prod_app2_pupi_subnets must be valid canonical IPv4 CIDR blocks with prefix length between /4 and /29."
  }
}

# Subnets for production App 3 VPC
variable "prod_app3_base_subnets" {
  description = "A list of base subnets for the production App 3 VPC. When null, defaults are generated from var.regions (10.14.0.0/24-10.14.1.0/24)."
  type = list(object({
    subnet_name   = string
    subnet_ip     = string
    subnet_region = string
    purpose       = optional(string)
    role          = optional(string)
  }))
  default = null

  validation {
    condition = var.prod_app3_base_subnets == null ? true : alltrue([
      for s in var.prod_app3_base_subnets : (
        can(cidrnetmask(s.subnet_ip))
        && try(cidrsubnet(s.subnet_ip, 0, 0) == s.subnet_ip, false)
        && try(tonumber(split("/", s.subnet_ip)[1]) >= 4 && tonumber(split("/", s.subnet_ip)[1]) <= 29, false)
      )
    ])
    error_message = "All subnet_ip values in prod_app3_base_subnets must be valid canonical IPv4 CIDR blocks with prefix length between /4 and /29."
  }
}

variable "regions" {
  description = "Primary and secondary regions for lab deployment, with optional short naming slugs (1-7 chars; defaults to standard GCP short codes such as use4, usw1, usc1, euw1, or reg1/reg2 if unrecognized)."
  type = object({
    primary         = string
    secondary       = string
    primary_short   = optional(string)
    secondary_short = optional(string)
  })
  default = {
    primary   = "us-east4"
    secondary = "us-west1"
  }
  nullable = false

  validation {
    condition = (
      try(trimspace(var.regions.primary) != "", false)
      && try(trimspace(var.regions.secondary) != "", false)
      && try(var.regions.primary != var.regions.secondary, false)
      && (var.regions.primary_short == null ? true : can(regex("^[a-z0-9]([a-z0-9-]{0,5}[a-z0-9])?$", var.regions.primary_short)))
      && (var.regions.secondary_short == null ? true : can(regex("^[a-z0-9]([a-z0-9-]{0,5}[a-z0-9])?$", var.regions.secondary_short)))
      && (var.regions.primary_short != null && var.regions.secondary_short != null ? var.regions.primary_short != var.regions.secondary_short : true)
    )
    error_message = "regions.primary and regions.secondary must be distinct non-empty region names, and optional primary_short/secondary_short slugs must be distinct, 1-7 characters long, and use only lowercase letters, digits, and internal hyphens (to keep HA VPN tunnel/BGP peer names within 63 characters)."
  }
}

variable "vpc_mtu" {
  description = "Maximum Transmission Unit (MTU) in bytes for all provisioned VPC networks."
  type        = number
  default     = 1500
  nullable    = false

  validation {
    condition     = var.vpc_mtu >= 1300 && var.vpc_mtu <= 8896 && floor(var.vpc_mtu) == var.vpc_mtu
    error_message = "vpc_mtu must be an integer between 1300 and 8896 bytes."
  }
}

variable "deletion_protection" {
  description = "Whether to enable deletion protection on service projects."
  type        = bool
  default     = false
  nullable    = false
}

variable "enable_ncc" {
  description = "Whether to provision the Network Connectivity Center (NCC) hub and spokes. Cannot be true at the same time as enable_vpc_peering."
  type        = bool
  default     = false
  nullable    = false
}

variable "enable_vpc_peering" {
  description = "Whether to provision VPC Network Peering between the production transit VPC and application VPCs. Cannot be true at the same time as enable_ncc."
  type        = bool
  default     = false
  nullable    = false

  validation {
    condition     = !(var.enable_ncc && var.enable_vpc_peering)
    error_message = "enable_ncc and enable_vpc_peering cannot both be set to true at the same time. Please enable only one connectivity pattern."
  }
}
