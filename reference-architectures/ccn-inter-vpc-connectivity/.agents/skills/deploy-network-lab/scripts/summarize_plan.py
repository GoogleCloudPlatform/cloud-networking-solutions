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

import argparse
from collections import defaultdict
import json
import sys

sys.dont_write_bytecode = True


def _load_plan(json_path):
    if json_path == "-":
        return json.load(sys.stdin)
    with open(json_path, "r", encoding="utf-8") as f:
        return json.load(f)


def summarize_plan(json_path, fail_on_destructive=False):
    """Print a summary of a Terraform plan JSON file (or '-' for stdin).

    Returns True if destructive (delete/replace) changes are present.
    """
    try:
        plan_data = _load_plan(json_path)
    except Exception as e:
        label = "stdin" if json_path == "-" else json_path
        print(f"Error reading or parsing {label}: {e}")
        sys.exit(1)

    if not isinstance(plan_data, dict):
        print("Error: Expected a JSON object in Terraform plan output.")
        sys.exit(1)

    resource_changes = plan_data.get("resource_changes") or []
    if not resource_changes:
        print("No resource changes found in the plan.")
        return False

    summary = defaultdict(lambda: defaultdict(int))
    total_by_action = defaultdict(int)
    destructive_addresses = []
    state_only_notes = []

    for change in resource_changes:
        if not isinstance(change, dict):
            continue
        resource_type = change.get("type") or "unknown"
        address = change.get("address", resource_type)
        prev_address = change.get("previous_address")
        change_obj = change.get("change") or {}
        actions = change_obj.get("actions") or []
        is_importing = bool(change_obj.get("importing"))

        action_type = "no-op"
        if "create" in actions and "delete" in actions:
            action_type = "replace"
            destructive_addresses.append((action_type, address))
        elif "create" in actions:
            action_type = "create"
        elif "update" in actions:
            action_type = "update"
        elif "delete" in actions:
            action_type = "delete"
            destructive_addresses.append((action_type, address))
        elif "forget" in actions:
            action_type = "forget"
            state_only_notes.append(("FORGET", address))
        elif "read" in actions:
            action_type = "read"

        if is_importing:
            state_only_notes.append(("IMPORT", address))
            if action_type == "no-op":
                action_type = "import"
        if prev_address and prev_address != address:
            state_only_notes.append(("MOVE", f"{prev_address} -> {address}"))
            if action_type == "no-op":
                action_type = "move"

        if action_type not in ("no-op", "read"):
            summary[resource_type][action_type] += 1
            total_by_action[action_type] += 1

    print("Resource Change Summary:")
    print("=========================")
    if not summary:
        print("  (no resource changes)")
    else:
        for res_type, actions_dict in sorted(summary.items()):
            actions_str = ", ".join(
                f"{act}: {count}" for act, count in sorted(actions_dict.items())
            )
            print(f"{res_type} -> {actions_str}")

    print("=========================")
    print("Total Changes:")
    for action, count in sorted(total_by_action.items()):
        print(f"  {action.capitalize()}: {count}")
    print(f"  Total planned changes: {sum(total_by_action.values())}")
    if state_only_notes:
        print("=========================")
        print("State Operations (Import / Move / Forget):")
        for act, detail in state_only_notes:
            print(f"  [{act}] {detail}")
    if destructive_addresses:
        print("=========================")
        print("WARNING - Destructive Changes (Delete / Replace):")
        for act, addr in destructive_addresses:
            print(f"  [{act.upper()}] {addr}")
    print("=========================")

    has_destructive = bool(destructive_addresses)
    if fail_on_destructive and has_destructive:
        sys.exit(2)
    return has_destructive


def main():
    parser = argparse.ArgumentParser(
        description="Summarize a Terraform plan JSON file (or pipe via '-' from stdin)."
    )
    parser.add_argument(
        "plan_json",
        help="Path to Terraform plan JSON output, or '-' to read from stdin",
    )
    parser.add_argument(
        "--fail-on-destructive",
        action="store_true",
        help="Exit with code 2 if any resource delete or replace is planned",
    )
    args = parser.parse_args()
    summarize_plan(args.plan_json, fail_on_destructive=args.fail_on_destructive)


if __name__ == "__main__":
    main()
