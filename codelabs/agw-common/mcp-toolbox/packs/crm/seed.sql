-- Copyright 2026 Google LLC
--
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--
--     https://www.apache.org/licenses/LICENSE-2.0
--
-- Unless required by applicable law or agreed to in writing, software
-- distributed under the License is distributed on an "AS IS" BASIS,
-- WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
-- See the License for the specific language governing permissions and
-- limitations under the License.

-- Synthetic CRM dataset for Agent Gateway codelabs.
-- Keep the `accounts` table free of PII-shaped values so benign read tests
-- do not trigger Sensitive Data Protection (SDP) filters. Synthetic contact
-- data lives strictly in `contacts` (RFC 2606 example.com and 555-01xx).

CREATE TABLE accounts (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  region TEXT NOT NULL,
  tier TEXT NOT NULL,
  status TEXT NOT NULL,
  arr_usd INTEGER NOT NULL,
  owner TEXT NOT NULL
);

INSERT INTO accounts (id, name, region, tier, status, arr_usd, owner) VALUES
  ('ACCT-1001', 'Cymbal Retail', 'east', 'enterprise', 'active', 420000, 'sales-east'),
  ('ACCT-1002', 'Cymbal Health', 'east', 'vip', 'active', 880000, 'sales-east'),
  ('ACCT-2042', 'Cymbal Transit', 'west', 'enterprise', 'active', 310000, 'sales-west'),
  ('ACCT-2043', 'Cymbal Energy', 'west', 'standard', 'pending', 120000, 'sales-west'),
  ('ACCT-3010', 'Cymbal Manufacturing', 'emea', 'enterprise', 'active', 540000, 'sales-emea'),
  ('ACCT-3011', 'Cymbal Media', 'emea', 'standard', 'suspended', 60000, 'sales-emea');

CREATE TABLE contacts (
  account_id TEXT PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
  contact_name TEXT NOT NULL,
  email TEXT NOT NULL,
  phone TEXT NOT NULL,
  billing_ref TEXT NOT NULL
);

INSERT INTO contacts (account_id, contact_name, email, phone, billing_ref) VALUES
  ('ACCT-1001', 'Alex Rivera', 'alex.rivera@example.com', '555-0101', 'BILL-1001'),
  ('ACCT-1002', 'Jordan Patel', 'jordan.patel@example.com', '555-0102', 'BILL-1002'),
  ('ACCT-2042', 'Taylor Kim', 'taylor.kim@example.com', '555-0103', 'BILL-2042'),
  ('ACCT-2043', 'Morgan Lee', 'morgan.lee@example.com', '555-0104', 'BILL-2043'),
  ('ACCT-3010', 'Casey Novak', 'casey.novak@example.com', '555-0105', 'BILL-3010'),
  ('ACCT-3011', 'Riley Brooks', 'riley.brooks@example.com', '555-0106', 'BILL-3011');
