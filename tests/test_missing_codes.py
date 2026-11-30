"""Every code whose label says it's missing is typed missing (PublicDataToolkit Task 84).

NCHS's documentation doesn't mark missing codes, so the build types them by their labels
(rules nsfg_missing_from_labels and nsfg_missing_from_setup_labels). Version 0.1 left ten
codes valid: "Missing", "Don't know, don't remember" and "Don't know/refused". This scans
the records for any valid code whose label reads like a missing value. The exceptions are
listed, each with the reason it is a value.

Run from the repo root: python -m pytest tests
"""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOOKS_MISSING = re.compile(r"missing|refus|don.?t know|\bdk\b|not ascertained|inapplicable|unknown|don.?t remember", re.I)

# (release, variable, code or label pattern): why the code is a value, not a missing one.
VALUES = [
    ("1988", "QDICMO", re.compile(r"\(Month unknown\)"),
     "a date whose year is known and month isn't (NCHS's 9xxxx codes); a partial value, not a missing one"),
    (None, "STRLOPER", re.compile(r"other operation or type unknown", re.I), "an answer category"),
]


def records():
    for path in sorted((ROOT / "metadata" / "releases").glob("*/*/variables.jsonl")):
        for line in path.read_text().splitlines():
            yield json.loads(line)


def test_codes_labeled_missing_are_typed_missing():
    wrong = []
    for r in records():
        for v in r.get("values", []):
            label = v.get("label") or ""
            if v["kind"] != "valid" or not LOOKS_MISSING.search(label):
                continue
            if any((rel in (None, r["release"])) and name == r["name"] and pat.search(label)
                   for rel, name, pat, _ in VALUES):
                continue
            wrong.append(f"{r['release']}/{r['table']} {r['name']} {v['code']!r} {label!r}")
    assert not wrong, "valid codes labeled like missing values:\n" + "\n".join(wrong)


def test_the_ten_task_84_codes():
    expected = {
        ("1982", "FMAR1MO", 99898): ["dk"], ("1982", "AGEBABY1", 9999): ["unspecified"],
        ("1988", "QDICMO", 0): ["unspecified"], ("1988", "F15MO", 99898): ["dk"],
        ("1988", "F19M1MO", 99898): ["dk"], ("1988", "A_3", 99898): ["dk"],
        ("1988", "F26M1MO", 99898): ["dk"], ("1988", "F27M1MO", 99898): ["dk"],
        ("2017-2019", "FMARIT", 0): ["dk", "refused"], ("2022-2023", "FMARIT", 0): ["dk", "refused"],
    }
    found = {}
    for r in records():
        for v in r.get("values", []):
            k = (r["release"], r["name"], v["code"])
            if k in expected:
                found[k] = v.get("missing_types") if v["kind"] == "missing" else v["kind"]
    assert found == expected
