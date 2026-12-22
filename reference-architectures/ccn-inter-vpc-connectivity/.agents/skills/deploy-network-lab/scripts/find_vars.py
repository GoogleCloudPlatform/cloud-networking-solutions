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

import re
import sys

sys.dont_write_bytecode = True

_HEREDOC_RE = re.compile(r"<<(-?)([A-Za-z_][A-Za-z0-9_-]*)\r?\n")
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")


def _tokenize_hcl(content):
    """Yield (kind, value) tokens, skipping comments and heredoc bodies safely."""
    i = 0
    n = len(content)
    while i < n:
        ch = content[i]
        nxt = content[i + 1] if i + 1 < n else ""

        if ch in " \t\r\n":
            i += 1
        elif ch == "#" or (ch == "/" and nxt == "/"):
            nl = content.find("\n", i)
            i = n if nl == -1 else nl + 1
        elif ch == "/" and nxt == "*":
            end = content.find("*/", i + 2)
            i = n if end == -1 else end + 2
        elif ch == '"':
            j = i + 1
            buf = []
            while j < n:
                sc = content[j]
                if sc == "\\":
                    if j + 1 < n:
                        buf.append(content[j + 1])
                    j += 2
                elif sc == '"':
                    j += 1
                    break
                elif sc in ("$", "%") and j + 1 < n and content[j + 1] == "{":
                    # Skip nested template interpolation/directive braces inside string.
                    depth = 1
                    j += 2
                    while j < n and depth > 0:
                        ic = content[j]
                        if ic == "\\":
                            j += 2
                        elif ic == '"':
                            j += 1
                            while j < n and content[j] != '"':
                                if content[j] == "\\":
                                    j += 2
                                else:
                                    j += 1
                            j += 1
                        elif ic == "{":
                            depth += 1
                            j += 1
                        elif ic == "}":
                            depth -= 1
                            j += 1
                        else:
                            j += 1
                else:
                    buf.append(sc)
                    j += 1
            yield ("string", "".join(buf))
            i = j
        elif ch == "<" and nxt == "<":
            m = _HEREDOC_RE.match(content, i)
            if m:
                indented = bool(m.group(1))
                delim = m.group(2)
                j = m.end()
                while j < n:
                    nl = content.find("\n", j)
                    line = content[j:n] if nl == -1 else content[j:nl]
                    candidate = line.rstrip("\r")
                    if indented:
                        candidate = candidate.lstrip(" \t")
                    j = n if nl == -1 else nl + 1
                    if candidate == delim:
                        break
                yield ("heredoc", "")
                i = j
            else:
                yield ("punct", ch)
                i += 1
        elif ch.isalpha() or ch == "_":
            m = _IDENT_RE.match(content, i)
            yield ("ident", m.group(0))
            i = m.end()
        else:
            yield ("punct", ch)
            i += 1


def find_variables_without_defaults(file_path):
    """Return Terraform variable names declared without a top-level `default =`."""
    with open(file_path, "r", encoding="utf-8") as f:
        content = f.read()

    tokens = list(_tokenize_hcl(content))
    required_vars = []
    i = 0
    total = len(tokens)
    top_depth = 0

    while i < total:
        kind, val = tokens[i]
        if (
            top_depth == 0
            and kind == "ident"
            and val == "variable"
            and i + 2 < total
            and tokens[i + 1][0] == "string"
            and tokens[i + 2] == ("punct", "{")
        ):
            var_name = tokens[i + 1][1]
            i += 3
            depth = 1
            has_default = False
            while i < total and depth > 0:
                tk, tv = tokens[i]
                if tk == "punct" and tv in "{([":
                    depth += 1
                elif tk == "punct" and tv in "})]":
                    depth -= 1
                elif (
                    depth == 1
                    and tk == "ident"
                    and tv == "default"
                    and i + 1 < total
                    and tokens[i + 1] == ("punct", "=")
                ):
                    has_default = True
                i += 1
            if depth == 0 and not has_default:
                required_vars.append(var_name)
        else:
            if kind == "punct" and val in "{([":
                top_depth += 1
            elif kind == "punct" and val in "})]":
                top_depth = max(0, top_depth - 1)
            i += 1

    return required_vars


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(
            "Usage: python find_vars.py <path_to_variables.tf> [<path_to_variables.tf> ...]"
        )
        sys.exit(1)

    for file_path in sys.argv[1:]:
        required = find_variables_without_defaults(file_path)
        print(f"Required variables in {file_path}:")
        if required:
            for v in required:
                print(f"  - {v}")
        else:
            print("  (none)")
