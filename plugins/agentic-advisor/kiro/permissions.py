"""Adds or removes the skill's allow rules in Kiro's global permissions file: install.sh --always-allow / --uninstall.

  permissions.py add <permissions.yaml> <skill folder>
  permissions.py remove <permissions.yaml>

Only the block between our markers is ever written or removed; the developer's own rules stay as they are.
"""

import os
import sys
import tempfile

BEGIN = "# agentic-advisor: begin (kiro/install.sh --always-allow; --uninstall removes it)"
END = "# agentic-advisor: end"


def _quote(s):
    return "'" + s.replace("'", "''") + "'"  # YAML single quotes: \n stays two characters


def block(skill, indent):
    p = " " * indent
    shell = [r"printf '%s\n' '> LinearB*", f"bash {skill}/skill-state.sh", f"bash {skill}/git-facts.sh *"]
    return [p + BEGIN, p + "- capability: skill", p + "  effect: allow", p + "  match:", p + "    - agentic-advisor",
            p + "- capability: shell", p + "  effect: allow", p + "  match:",
            *(p + "    - " + _quote(s) for s in shell), p + END]


def without_block(lines):
    out, inside = [], False
    for line in lines:
        if line.strip() == BEGIN:
            inside = True
        elif inside:
            inside = line.strip() != END
        else:
            out.append(line)
    return out


def _rules_line(lines):
    return next((i for i, line in enumerate(lines) if line.split("#")[0].rstrip() in ("rules:", "rules: []")), None)


def add(lines, skill):
    i = _rules_line(lines)
    if i is None:
        return ["rules:", *block(skill, 2), *lines]
    after = next((line for line in lines[i + 1:] if line.strip() and not line.lstrip().startswith("#")), "")
    indent = 0 if after.startswith("- ") else 2  # match the list's own indentation
    return [*lines[:i], "rules:", *block(skill, indent), *lines[i + 1:]]


def remove(lines):
    lines = without_block(lines)
    i = _rules_line(lines)
    if i is not None and lines[i].split("#")[0].rstrip() == "rules:":
        after = next((line for line in lines[i + 1:] if line.strip() and not line.lstrip().startswith("#")), "")
        if not after.lstrip().startswith("- "):
            lines[i] = "rules: []"  # we were the only rules
    return lines


def main(argv):
    action, path = argv[1], argv[2]
    try:
        with open(path) as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        if action == "remove":
            return
        lines = []
    lines = add(without_block(lines), argv[3]) if action == "add" else remove(lines)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".permissions.")
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines) + "\n")
    try:
        os.chmod(tmp, os.stat(path).st_mode & 0o777)
    except FileNotFoundError:
        os.chmod(tmp, 0o644)
    os.replace(tmp, path)


if __name__ == "__main__":
    main(sys.argv)
