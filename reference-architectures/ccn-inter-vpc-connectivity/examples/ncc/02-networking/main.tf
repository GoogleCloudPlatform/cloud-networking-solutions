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

# See ../../../modules/networking/variables.tf for optional region, subnet, CGN/PUPI, and MTU overrides.
module "networking" {
  source = "../../../modules/networking"

  organization_id     = var.organization_id
  billing_account_id  = var.billing_account_id
  prefix              = var.prefix
  deletion_protection = var.deletion_protection
  enable_ncc          = true
}
