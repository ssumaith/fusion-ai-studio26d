#!/usr/bin/env python3
"""Faithfulness check: every number in Claw's answer must appear in the solver report.

Usage:
    python3 check_faithfulness.py answer.txt report.json [--json]

report.json may be the solver's whole solve output ({"report": ..., "files": {...}}) or just the report; numbers
inside string values (warnings, CSV file text) count as report numbers too.

Matching (answer number vs any report number, compared by absolute value so "a cost of 154.25" matches -154.25):
  - percentages ("37.2%")             : within 0.05 (one decimal place)
  - counts (integers below 1,000 with no separators, decimals or suffix) : exact
  - money / other amounts             : within half of the last digit shown, but at least whole units
                                        ("1,356" matches 1355.62; "USD 1.4M" matches 1,412,000)
Ignored in the answer: ISO dates and ISO weeks, written dates, hexadecimal plan references, numbers glued to letters
(US1, INV-1001, S10, FY2026), "tier N", the scenario name "Budget +20%", and years (1900-2100) of dates that appear in the report.

Exit code 0 = faithful, 1 = numbers not found in the report (listed), 2 = usage or input error.
"""

import json
import re
import sys

MONTHS = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?"
IGNORE_PATTERNS = [
    r"\b\d{4}-\d{2}-\d{2}(?:T[\d:.]+Z?)?\b",                 # ISO dates
    r"\b\d{4}-W\d{2}\b",                                      # ISO weeks
    r"\b\d{1,2}\s+" + MONTHS + r"\s+\d{4}\b",                 # 11 Dec 2026
    r"\b" + MONTHS + r"\s+\d{1,2},?\s+\d{4}\b",               # Dec 11, 2026
    r"\b(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{12,}\b",          # plan / input hashes (need a hex letter)
    r"\b[A-Za-z_][\w]*[-/]?\d[\w\-/]*",                       # US1, INV-1001, S10, FY2026, W50
    r"\b\d+(?!(?:k|K|M|bn|BN)\b)[A-Za-z_][\w\-]*",               # 1st, 2nd, 10th (not 400k, 1.4M)
    r"\btiers?\s+\d(?:\s*(?:,|and|or|/)\s*\d)*",              # tier 1, tiers 1 and 2
    r"(?i)\bbudget\s*\+\s*20\s?%",                             # the scenario name "Budget +20%"
]
NUMBER_RE = re.compile(
    r"(?<![\w.])"
    r"(?P<sign>[-−])?"
    r"(?P<cur>[$€£])?"
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)"
    r"(?:\s?(?P<suffix>k|K|M|bn|BN))?"
    r"(?P<pct>\s?%)?"
    r"(?![\w])"
)
MULTIPLIER = {"k": 1e3, "K": 1e3, "M": 1e6, "bn": 1e9, "BN": 1e9}


def _mask(text, patterns):
    for pat in patterns:
        text = re.sub(pat, lambda m: " " * len(m.group(0)), text)
    return text


def extract_answer_numbers(text):
    """Return [{text, value, kind, tol}] for every number in the answer that must be checked."""
    masked = _mask(text, IGNORE_PATTERNS)
    found = []
    for m in NUMBER_RE.finditer(masked):
        raw = m.group("num")
        digits = raw.replace(",", "")
        value = float(digits)
        decimals = len(digits.split(".")[1]) if "." in digits else 0
        suffix = m.group("suffix")
        mult = MULTIPLIER.get(suffix, 1.0)
        value *= mult
        unit = (10 ** -decimals) * mult
        if m.group("pct"):
            kind, tol = "percent", 0.05
        elif not suffix and decimals == 0 and "," not in raw and value < 1000 and not m.group("cur"):
            kind, tol = "count", 0.0
        else:
            kind, tol = "amount", max(0.5 * unit, 0.5)
        found.append({"text": text[m.start():m.end()].strip(), "value": value, "kind": kind, "tol": tol,
                      "context": text[max(0, m.start() - 30):m.end() + 30].replace("\n", " ").strip()})
    return found


REPORT_NUM_RE = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?(?![\w])")
DATE_RE = re.compile(r"\b(\d{4})-\d{2}-\d{2}\b")


def collect_report_numbers(obj, numbers=None, years=None):
    if numbers is None:
        numbers, years = set(), set()
    if isinstance(obj, bool) or obj is None:
        pass
    elif isinstance(obj, (int, float)):
        numbers.add(abs(float(obj)))
    elif isinstance(obj, str):
        for y in DATE_RE.findall(obj):
            years.add(int(y))
        cleaned = _mask(obj, IGNORE_PATTERNS[:5])
        for tok in REPORT_NUM_RE.findall(cleaned.replace(",", "")):
            numbers.add(abs(float(tok)))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            collect_report_numbers(v, numbers, years)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            collect_report_numbers(v, numbers, years)
    return numbers, years


def check(answer_text, report):
    numbers, years = collect_report_numbers(report)
    flagged = []
    for item in extract_answer_numbers(answer_text):
        v = abs(item["value"])
        if item["text"].isdigit() and len(item["text"]) == 4 and int(v) in years:
            continue                                   # a bare year of a date in the report
        if item["kind"] == "count":
            ok = v in numbers
        else:
            ok = any(abs(v - r) <= item["tol"] + 1e-9 for r in numbers)
        if not ok:
            flagged.append(item)
    return flagged


def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    as_json = "--json" in argv
    if len(args) != 2:
        sys.stderr.write("usage: check_faithfulness.py answer.txt report.json [--json]\n")
        return 2
    try:
        with open(args[0], encoding="utf-8") as fh:
            answer = fh.read()
        with open(args[1], encoding="utf-8") as fh:
            report = json.load(fh)
    except (OSError, ValueError) as exc:
        sys.stderr.write("cannot read input: %s\n" % exc)
        return 2
    flagged = check(answer, report)
    if as_json:
        print(json.dumps({"faithful": not flagged, "flagged": flagged}, indent=2))
    elif flagged:
        print("NOT FAITHFUL: %d number(s) not found in the report" % len(flagged))
        for f in flagged:
            print("  %-14s (%s)  ...%s..." % (f["text"], f["kind"], f["context"]))
    else:
        print("FAITHFUL: every number in the answer appears in the report")
    return 1 if flagged else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
