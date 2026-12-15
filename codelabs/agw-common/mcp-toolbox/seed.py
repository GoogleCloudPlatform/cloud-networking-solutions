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

"""Compile MCP Toolbox SQLite data packs from seed.sql files."""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import sqlite3
import sys


def seed_pack(pack_dir: Path, out_pack_dir: Path) -> dict[str, int]:
  """Build data.db for a single pack directory and return table row counts."""
  seed_sql = pack_dir / "seed.sql"
  tools_yaml = pack_dir / "tools.yaml"
  if not seed_sql.is_file():
    raise FileNotFoundError(f"Missing seed.sql in {pack_dir}")
  if not tools_yaml.is_file():
    raise FileNotFoundError(f"Missing tools.yaml in {pack_dir}")

  out_pack_dir.mkdir(parents=True, exist_ok=True)
  db_path = out_pack_dir / "data.db"
  if db_path.exists():
    db_path.unlink()

  sql = seed_sql.read_text(encoding="utf-8")
  con = sqlite3.connect(db_path)
  try:
    con.execute("PRAGMA foreign_keys = ON;")
    con.executescript(sql)
    con.commit()
    tables = [
        row[0]
        for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    ]
    if not tables:
      raise ValueError(f"Pack {pack_dir.name} created no tables")
    counts = {
        table: con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
        for table in tables
    }
  finally:
    con.close()

  if out_pack_dir.resolve() != pack_dir.resolve():
    shutil.copy2(tools_yaml, out_pack_dir / "tools.yaml")

  return counts


def seed_all(packs_dir: Path, out_dir: Path) -> dict[str, dict[str, int]]:
  """Compile every pack subdirectory under packs_dir into out_dir."""
  if not packs_dir.is_dir():
    raise FileNotFoundError(f"Packs directory not found: {packs_dir}")

  pack_dirs = sorted(
      p for p in packs_dir.iterdir() if p.is_dir() and (p / "seed.sql").is_file()
  )
  if not pack_dirs:
    raise ValueError(f"No data packs found under {packs_dir}")

  results: dict[str, dict[str, int]] = {}
  for pack_dir in pack_dirs:
    counts = seed_pack(pack_dir, out_dir / pack_dir.name)
    results[pack_dir.name] = counts
  return results


def main(argv: list[str] | None = None) -> int:
  parser = argparse.ArgumentParser(
      description="Compile MCP Toolbox SQLite packs from seed.sql files."
  )
  parser.add_argument(
      "--packs-dir",
      type=Path,
      default=Path(__file__).resolve().parent / "packs",
      help="Directory containing pack subdirectories (default: ./packs).",
  )
  parser.add_argument(
      "--out-dir",
      type=Path,
      default=None,
      help="Output directory for compiled packs (default: in-place under --packs-dir).",
  )
  args = parser.parse_args(argv)
  out_dir = args.out_dir if args.out_dir is not None else args.packs_dir

  results = seed_all(args.packs_dir, out_dir)
  for pack_name, counts in results.items():
    summary = ", ".join(f"{tbl}={cnt}" for tbl, cnt in counts.items())
    print(f"seeded pack '{pack_name}' -> {out_dir / pack_name / 'data.db'} ({summary})")
  return 0


if __name__ == "__main__":
  sys.exit(main())
