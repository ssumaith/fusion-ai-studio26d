#!/usr/bin/env python3
"""Package a pro-code Claw skill folder into a ZIP for upload.

Usage:
    python3 tools/package_skill.py <skill-dir> [--token-map map.json | --placeholders-ok] [--out dist]
    python3 tools/package_skill.py --fingerprint <WORKFLOW_CODE>      # prints the 3-character suffix

Steps (any failure aborts with exit code 1 and writes no ZIP):
  1. SKILL.md front-matter has exactly `name` and `description`; name == folder name; description 1-1024 chars.
  2. The skill's unit tests (tests/) pass.
  3. Every {{cap:NAME}} in the skill's .md files is replaced with {{<map[NAME]>}} from the token map.
     Unmapped names abort unless --placeholders-ok (then placeholders are left as they are).
  4. dist/<skill>.zip is written with <skill>/SKILL.md, <skill>/scripts/** and <skill>/references/**.
     tests/, __pycache__, *.pyc and dot-files are never included.

Token map: {"get_unpaid_installments": "get_unpaid_installments__Ab3", ...}. Keys starting with "_" are ignored.
The exposed name is <capabilityName>__<fingerprint>; the fingerprint is the first 3 characters of the unpadded
Base64URL SHA-256 of the trimmed, upper-case workflow code (see --fingerprint). Confirm it against the name the
capability editor shows on your pod.
"""

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import zipfile

PLACEHOLDER = re.compile(r"\{\{cap:([A-Za-z0-9_]+)\}\}")
INCLUDE_DIRS = ("scripts", "references")
FIXED_TIME = (2026, 1, 1, 0, 0, 0)   # deterministic ZIP entries


class PackageError(Exception):
    pass


def fingerprint(workflow_code):
    digest = hashlib.sha256(workflow_code.strip().upper().encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")[:3]


def parse_front_matter(text):
    if not text.startswith("---"):
        raise PackageError("SKILL.md must start with YAML front-matter (---)")
    lines = text.splitlines()
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        raise PackageError("SKILL.md front-matter is not closed with ---")
    fields, current = {}, None
    for line in lines[1:end]:
        if not line.strip():
            continue
        m = re.match(r"^([A-Za-z_][\w-]*):\s?(.*)$", line)
        if m and not line.startswith((" ", "\t")):
            current = m.group(1)
            if current in fields:
                raise PackageError("front-matter key repeated: %s" % current)
            fields[current] = m.group(2).strip()
        elif current and line.startswith((" ", "\t")):
            fields[current] = (fields[current] + " " + line.strip()).strip()
        else:
            raise PackageError("cannot parse front-matter line: %r" % line)
    for key in list(fields):
        value = fields[key]
        if value in (">", "|", ">-", "|-"):
            raise PackageError("use a single-line %s (block scalars are not supported here)" % key)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            fields[key] = value[1:-1]
    return fields


def check_front_matter(skill_dir):
    path = os.path.join(skill_dir, "SKILL.md")
    if not os.path.isfile(path):
        raise PackageError("SKILL.md not found in %s" % skill_dir)
    with open(path, encoding="utf-8") as fh:
        fields = parse_front_matter(fh.read())
    if set(fields) != {"name", "description"}:
        raise PackageError("front-matter must contain exactly name and description; found %s" % sorted(fields))
    folder = os.path.basename(os.path.normpath(skill_dir))
    if fields["name"] != folder:
        raise PackageError("front-matter name %r does not equal the folder name %r" % (fields["name"], folder))
    n = len(fields["description"])
    if not 1 <= n <= 1024:
        raise PackageError("description must be 1-1024 characters; it is %d" % n)
    return fields


def run_tests(skill_dir):
    tests = os.path.join(skill_dir, "tests")
    if not os.path.isdir(tests):
        print("  no tests/ folder; skipping tests")
        return
    proc = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=skill_dir,
                          capture_output=True, text=True)
    tail = "\n".join((proc.stderr or proc.stdout).strip().splitlines()[-3:])
    if proc.returncode != 0:
        raise PackageError("unit tests failed:\n%s" % (proc.stderr or proc.stdout))
    print("  tests: %s" % tail.replace("\n", " | "))


def load_token_map(path):
    if not path:
        return {}
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise PackageError("token map must be a JSON object")
    result = {}
    for k, v in data.items():
        if k.startswith("_"):
            continue
        if not isinstance(v, str) or not re.match(r"^[A-Za-z0-9_]+__[A-Za-z0-9_-]+$", v):
            raise PackageError("token map value for %s must look like <name>__<fingerprint>, got %r" % (k, v))
        result[k] = v
    return result


def collect_files(skill_dir):
    files = ["SKILL.md"]
    for sub in INCLUDE_DIRS:
        root = os.path.join(skill_dir, sub)
        if not os.path.isdir(root):
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d != "__pycache__" and not d.startswith("."))
            for name in sorted(filenames):
                if name.startswith(".") or name.endswith((".pyc", ".pyo")):
                    continue
                files.append(os.path.relpath(os.path.join(dirpath, name), skill_dir))
    return files


def substitute(text, token_map, placeholders_ok, unmapped):
    def repl(m):
        name = m.group(1)
        if name in token_map:
            return "{{%s}}" % token_map[name]
        unmapped.add(name)
        return m.group(0)
    out = PLACEHOLDER.sub(repl, text)
    return out


def package(skill_dir, token_map_path=None, placeholders_ok=False, out_dir="dist"):
    skill_dir = os.path.normpath(skill_dir)
    skill = os.path.basename(skill_dir)
    print("Packaging %s" % skill)
    check_front_matter(skill_dir)
    print("  front-matter: ok")
    run_tests(skill_dir)
    token_map = load_token_map(token_map_path)
    files = collect_files(skill_dir)
    contents, unmapped = {}, set()
    for rel in files:
        with open(os.path.join(skill_dir, rel), "rb") as fh:
            data = fh.read()
        if rel.endswith(".md"):
            data = substitute(data.decode("utf-8"), token_map, placeholders_ok, unmapped).encode("utf-8")
        contents[rel] = data
    if unmapped and not placeholders_ok:
        raise PackageError("no token-map entry for: %s (pass --token-map or --placeholders-ok)"
                           % ", ".join(sorted(unmapped)))
    if unmapped:
        print("  WARNING: placeholders left unreplaced: %s" % ", ".join(sorted(unmapped)))
    os.makedirs(out_dir, exist_ok=True)
    zip_path = os.path.join(out_dir, "%s.zip" % skill)
    tmp_path = zip_path + ".tmp"
    with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel in files:
            info = zipfile.ZipInfo("%s/%s" % (skill, rel.replace(os.sep, "/")), date_time=FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, contents[rel])
    os.replace(tmp_path, zip_path)
    print("  wrote %s (%d files)" % (zip_path, len(files)))
    return zip_path


def main(argv):
    parser = argparse.ArgumentParser(description="Package a pro-code Claw skill into a ZIP.")
    parser.add_argument("skill_dir", nargs="?")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--token-map", help="per-tenant JSON map of capability name -> exposed name")
    group.add_argument("--placeholders-ok", action="store_true", help="allow unreplaced {{cap:NAME}} placeholders")
    parser.add_argument("--out", default="dist", help="output folder (default: dist)")
    parser.add_argument("--fingerprint", metavar="WORKFLOW_CODE", help="print the capability fingerprint and exit")
    args = parser.parse_args(argv)
    if args.fingerprint:
        print(fingerprint(args.fingerprint))
        return 0
    if not args.skill_dir:
        parser.error("skill_dir is required")
    if not args.token_map and not args.placeholders_ok:
        parser.error("pass --token-map map.json, or --placeholders-ok for a test build")
    try:
        package(args.skill_dir, args.token_map, args.placeholders_ok, args.out)
    except (PackageError, OSError, ValueError) as exc:
        sys.stderr.write("ERROR: %s\n" % exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
