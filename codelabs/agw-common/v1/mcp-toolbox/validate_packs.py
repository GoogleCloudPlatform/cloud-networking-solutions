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

"""Validate MCP Toolbox packs: SQLite seeding, SQL execution, and toolspec parity."""

from __future__ import annotations

import json
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
from typing import Any

import seed
import yaml

# Sample argument values keyed by parameter name for executing tool SQL.
SAMPLE_ARGS: dict[str, Any] = {
    "account_id": "ACCT-1001",
    "region": "east",
    "status": "suspended",
    "report_id": "RPT-1001",
    "department": "cloud-ops",
}

# Primary (non-sensitive) tables that must stay free of PII-shaped strings.
PII_FREE_TABLES = {"accounts", "reports"}
PII_PATTERN = re.compile(r"@|\b555-\d{4}\b")

TOOLBOX_TO_JSON_TYPE = {
    "string": "string",
    "integer": "integer",
    "float": "number",
    "boolean": "boolean",
}


def _sql_verb(statement: str) -> str:
  for token in statement.strip().split():
    return token.upper()
  return ""


def _sample_value(param: dict[str, Any]) -> Any:
  name = param["name"]
  if name in SAMPLE_ARGS:
    return SAMPLE_ARGS[name]
  ptype = param["type"]
  if ptype == "integer":
    return 1
  if ptype == "float":
    return 1.0
  if ptype == "boolean":
    return True
  return "sample"


def validate_pack(pack_dir: Path, db_path: Path) -> list[str]:
  """Validate one compiled pack and return a list of error messages."""
  errors: list[str] = []
  pack_name = pack_dir.name
  tools_yaml_path = pack_dir / "tools.yaml"
  toolspec_path = pack_dir / "toolspec.json"

  if not toolspec_path.is_file():
    return [f"[{pack_name}] missing toolspec.json"]

  docs = [
      d
      for d in yaml.safe_load_all(tools_yaml_path.read_text(encoding="utf-8"))
      if d is not None
  ]
  sources = [d for d in docs if d.get("kind") == "source"]
  tools = [d for d in docs if d.get("kind") == "tool"]

  if len(sources) != 1:
    errors.append(f"[{pack_name}] expected 1 source in tools.yaml, found {len(sources)}")
  else:
    src = sources[0]
    expected_db = f"/app/packs/{pack_name}/data.db"
    if src.get("type") != "sqlite":
      errors.append(f"[{pack_name}] source type must be 'sqlite', got {src.get('type')!r}")
    if src.get("database") != expected_db:
      errors.append(
          f"[{pack_name}] source database must be {expected_db!r}, got {src.get('database')!r}"
      )

  source_names = {s.get("name") for s in sources}
  yaml_tools: dict[str, dict[str, Any]] = {}
  for tool in tools:
    tname = tool.get("name")
    if not tname:
      errors.append(f"[{pack_name}] tool missing 'name'")
      continue
    if tname in yaml_tools:
      errors.append(f"[{pack_name}] duplicate tool {tname!r} in tools.yaml")
    if tool.get("type") != "sqlite-sql":
      errors.append(f"[{pack_name}] tool {tname!r} type must be 'sqlite-sql'")
    if tool.get("source") not in source_names:
      errors.append(f"[{pack_name}] tool {tname!r} references unknown source {tool.get('source')!r}")
    if not tool.get("description"):
      errors.append(f"[{pack_name}] tool {tname!r} missing description")
    if not tool.get("statement"):
      errors.append(f"[{pack_name}] tool {tname!r} missing statement")
    yaml_tools[tname] = tool

  spec = json.loads(toolspec_path.read_text(encoding="utf-8"))
  spec_tools_list = spec.get("tools", [])
  spec_tools = {t["name"]: t for t in spec_tools_list}

  if set(yaml_tools) != set(spec_tools):
    missing_in_spec = sorted(set(yaml_tools) - set(spec_tools))
    extra_in_spec = sorted(set(spec_tools) - set(yaml_tools))
    if missing_in_spec:
      errors.append(f"[{pack_name}] tools missing from toolspec.json: {missing_in_spec}")
    if extra_in_spec:
      errors.append(f"[{pack_name}] extra tools in toolspec.json: {extra_in_spec}")

  con = sqlite3.connect(db_path)
  try:
    con.execute("PRAGMA foreign_keys = ON;")

    # Verify PII isolation on default non-sensitive tables.
    existing_tables = {
        row[0]
        for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    for tbl in sorted(PII_FREE_TABLES & existing_tables):
      for row in con.execute(f'SELECT * FROM "{tbl}"').fetchall():
        for cell in row:
          if isinstance(cell, str) and PII_PATTERN.search(cell):
            errors.append(
                f"[{pack_name}] PII-shaped value {cell!r} found in non-sensitive table {tbl!r}"
            )

    for tname, ytool in yaml_tools.items():
      params = ytool.get("parameters") or []
      stmt = ytool.get("statement", "")
      placeholder_count = stmt.count("?")
      if placeholder_count != len(params):
        errors.append(
            f"[{pack_name}] tool {tname!r}: {placeholder_count} '?' placeholders "
            f"!= {len(params)} declared parameters"
        )

      stool = spec_tools.get(tname)
      if stool is not None:
        if ytool.get("description") != stool.get("description"):
          errors.append(f"[{pack_name}] tool {tname!r}: description mismatch with toolspec.json")
        schema = stool.get("inputSchema", {})
        props = schema.get("properties", {})
        required = set(schema.get("required", []))
        expected_props = {
            p["name"]: TOOLBOX_TO_JSON_TYPE.get(p["type"], p["type"]) for p in params
        }
        actual_props = {k: v.get("type") for k, v in props.items()}
        if expected_props != actual_props:
          errors.append(
              f"[{pack_name}] tool {tname!r}: param schema mismatch "
              f"yaml={expected_props} vs spec={actual_props}"
          )
        expected_required = {p["name"] for p in params if p.get("required", True)}
        if expected_required != required:
          errors.append(
              f"[{pack_name}] tool {tname!r}: required mismatch "
              f"yaml={sorted(expected_required)} vs spec={sorted(required)}"
          )

        ann = stool.get("annotations", {})
        ro = ann.get("readOnlyHint")
        dest = ann.get("destructiveHint")
        if not isinstance(ro, bool) or not isinstance(dest, bool):
          errors.append(
              f"[{pack_name}] tool {tname!r}: annotations must define boolean "
              "readOnlyHint and destructiveHint"
          )
        else:
          verb = _sql_verb(stmt)
          if verb == "SELECT" and (ro is not True or dest is not False):
            errors.append(
                f"[{pack_name}] tool {tname!r}: SELECT must have readOnlyHint=true, destructiveHint=false"
            )
          elif verb == "DELETE" and (ro is not False or dest is not True):
            errors.append(
                f"[{pack_name}] tool {tname!r}: DELETE must have readOnlyHint=false, destructiveHint=true"
            )
          elif verb in {"INSERT", "UPDATE"} and (ro is not False or dest is not False):
            errors.append(
                f"[{pack_name}] tool {tname!r}: {verb} must have readOnlyHint=false, destructiveHint=false"
            )

      # Execute statement inside a savepoint so writes never leak across checks.
      if placeholder_count == len(params) and stmt:
        args = [_sample_value(p) for p in params]
        try:
          con.execute("SAVEPOINT check_tool;")
          cur = con.execute(stmt, args)
          verb = _sql_verb(stmt)
          if verb == "SELECT":
            rows = cur.fetchall()
            if not rows:
              errors.append(
                  f"[{pack_name}] tool {tname!r}: SELECT returned 0 rows for sample args {args!r}"
              )
          elif verb in {"UPDATE", "DELETE"} and cur.rowcount < 1:
            errors.append(
                f"[{pack_name}] tool {tname!r}: {verb} affected 0 rows for sample args {args!r}"
            )
        except sqlite3.Error as exc:
          errors.append(f"[{pack_name}] tool {tname!r}: SQL error: {exc}")
        finally:
          con.execute("ROLLBACK TO SAVEPOINT check_tool;")
          con.execute("RELEASE SAVEPOINT check_tool;")
  finally:
    con.close()

  return errors


def main() -> int:
  base_dir = Path(__file__).resolve().parent
  packs_dir = base_dir / "packs"
  all_errors: list[str] = []

  with tempfile.TemporaryDirectory(prefix="agw-mcp-packs-") as tmp:
    out_dir = Path(tmp)
    results = seed.seed_all(packs_dir, out_dir)
    for pack_name, counts in results.items():
      pack_errors = validate_pack(
          packs_dir / pack_name, out_dir / pack_name / "data.db"
      )
      if pack_errors:
        all_errors.extend(pack_errors)
      else:
        summary = ", ".join(f"{t}={c}" for t, c in counts.items())
        print(f"OK   {pack_name} ({summary})")

  if all_errors:
    for err in all_errors:
      print(f"FAIL {err}", file=sys.stderr)
    return 1
  print("All MCP Toolbox packs validated successfully.")
  return 0


if __name__ == "__main__":
  sys.exit(main())
