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

run "defaults_and_outputs" {
  command = plan

  assert {
    condition     = toset(keys(output.prod_project_ids)) == toset(["host", "transit"])
    error_message = "prod_project_ids must contain only the canonical host and transit keys."
  }

  assert {
    condition     = toset(keys(output.dev_project_ids)) == toset(["host", "transit"])
    error_message = "dev_project_ids must contain only the canonical host and transit keys."
  }

  assert {
    condition     = length(module.projects) == 5
    error_message = "Expected 5 core projects."
  }
}

run "deletion_protection_enabled" {
  command = plan

  variables {
    deletion_protection = true
  }

  assert {
    condition     = local.project_deletion_policy == "PREVENT"
    error_message = "Expected project_deletion_policy to be PREVENT when deletion_protection is true."
  }
}

run "reject_invalid_prefix" {
  command = plan

  variables {
    prefix = "too-long"
  }

  expect_failures = [var.prefix]
}

run "reject_invalid_organization_id" {
  command = plan

  variables {
    organization_id = "organizations/123456789012"
  }

  expect_failures = [var.organization_id]
}

run "reject_invalid_billing_account_id" {
  command = plan

  variables {
    billing_account_id = "invalid-billing-id"
  }

  expect_failures = [var.billing_account_id]
}
