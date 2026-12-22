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
    """Our block cut out; unchanged when its end marker is missing (never guess where it ends)."""
    if BEGIN not in (line.strip() for line in lines):
        return lines
    b = next(i for i, line in enumerate(lines) if line.strip() == BEGIN)
    e = next((i for i in range(b + 1, len(lines)) if lines[i].strip() == END), None)
    return lines if e is None else lines[:b] + lines[e + 1:]


def _rules_line(lines):
    """Index of the top-level rules key; raises on a form we don't edit (flow style, quoted key)."""
    for i, line in enumerate(lines):
        key = line.split("#")[0].rstrip()
        if key in ("rules:", "rules: []"):
            return i
        if key.lstrip("\"'").startswith("rules") and not line[:1].isspace():
            raise ValueError("rules isn't a block list")
    return None


def _first_item(lines, i):
    return next((line for line in lines[i + 1:] if line.strip() and not line.lstrip().startswith("#")), "")


def add(lines, skill):
    i = _rules_line(lines)
    if i is None:
        return ["rules:", *block(skill, 2), *lines]
    after = _first_item(lines, i)
    indent = len(after) - len(after.lstrip()) if after.lstrip().startswith("- ") else 2  # the list's own indent
    return [*lines[:i], "rules:", *block(skill, indent), *lines[i + 1:]]


def remove(lines):
    lines = without_block(lines)
    i = _rules_line(lines)
    if i is not None and lines[i].split("#")[0].rstrip() == "rules:" and not _first_item(lines, i).lstrip().startswith("- "):
        lines[i] = "rules: []"  # we were the only rules
    return lines


def main(argv):
    action, path = argv[1], os.path.realpath(argv[2])  # through a symlink, so a dotfiles link stays a link
    try:
        with open(path) as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        if action == "remove":
            return 0
        lines = []
    if action == "remove" and BEGIN not in (line.strip() for line in lines):
        return 0  # never opted in: leave the file as it is
    try:
        lines = add(without_block(lines), argv[3]) if action == "add" else remove(lines)
    except ValueError:
        print(f"Left {argv[2]} alone: write its rules as a block list to add ours.", file=sys.stderr)
        return 1
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".permissions.")
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines) + "\n")
    try:
        os.chmod(tmp, os.stat(path).st_mode & 0o777)
    except FileNotFoundError:
        os.chmod(tmp, 0o644)
    os.replace(tmp, path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
