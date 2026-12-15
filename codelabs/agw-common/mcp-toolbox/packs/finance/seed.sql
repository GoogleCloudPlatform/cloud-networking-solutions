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

-- Synthetic finance/audit dataset for Agent Gateway codelabs.
-- Keep the `reports` table free of PII-shaped values so benign read tests
-- do not trigger Sensitive Data Protection (SDP) filters. Synthetic auditor
-- contact details live strictly in `audit_notes` (RFC 2606 example.com and 555-01xx).

CREATE TABLE reports (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  fiscal_period TEXT NOT NULL,
  department TEXT NOT NULL,
  status TEXT NOT NULL,
  amount_usd INTEGER NOT NULL
);

INSERT INTO reports (id, title, fiscal_period, department, status, amount_usd) VALUES
  ('RPT-1001', 'Q1 Cloud Infrastructure Spend', '2026-Q1', 'cloud-ops', 'approved', 1250000),
  ('RPT-1002', 'Q2 Cloud Infrastructure Spend', '2026-Q2', 'cloud-ops', 'approved', 1310000),
  ('RPT-2001', 'Q2 Regional Revenue Summary', '2026-Q2', 'sales', 'approved', 4850000),
  ('RPT-2002', 'Q3 Regional Revenue Summary', '2026-Q3', 'sales', 'in-review', 5120000),
  ('RPT-3001', 'Q3 Security Controls Audit', '2026-Q3', 'security', 'in-review', 290000),
  ('RPT-3002', 'Q4 Treasury Reserve Forecast', '2026-Q4', 'treasury', 'draft', 9400000);

CREATE TABLE audit_notes (
  report_id TEXT PRIMARY KEY REFERENCES reports(id) ON DELETE CASCADE,
  auditor_name TEXT NOT NULL,
  auditor_email TEXT NOT NULL,
  auditor_phone TEXT NOT NULL,
  finding_summary TEXT NOT NULL
);

INSERT INTO audit_notes (report_id, auditor_name, auditor_email, auditor_phone, finding_summary) VALUES
  ('RPT-1001', 'Samira Chen', 'samira.chen@example.com', '555-0121', 'All spend allocations reconciled with zero exceptions.'),
  ('RPT-1002', 'Samira Chen', 'samira.chen@example.com', '555-0121', 'Minor variance in staging egress; cleared on re-check.'),
  ('RPT-2001', 'Devon Ortiz', 'devon.ortiz@example.com', '555-0122', 'Recognized revenue matches signed contract ledger.'),
  ('RPT-2002', 'Devon Ortiz', 'devon.ortiz@example.com', '555-0122', 'Pending final sign-off on two EMEA renewals.'),
  ('RPT-3001', 'Priya Nair', 'priya.nair@example.com', '555-0123', 'Access-review evidence complete; awaiting policy attestation.'),
  ('RPT-3002', 'Jamie Cho', 'jamie.cho@example.com', '555-0124', 'Draft reserve assumptions under CFO review.');
