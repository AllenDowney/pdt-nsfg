"""Every record declares its role and where the role came from (PublicDataToolkit Task 82; STANDARD §4.1).

The build sets roles by rule (nsfg_role: keys, design, flags, NCHS's variable type, "(RECODE)" labels,
question text, item numbers; nsfg_role_by_name: NCHS's type for the same name in a later release) and from
slice.yaml `roles` (hand) for the rest.

Run from the repo root: python -m pytest tests
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def records(name="variables.jsonl"):
    out = {}
    for path in sorted((ROOT / "metadata" / "releases").glob(f"*/*/{name}")):
        for line in path.read_text().splitlines():
            r = json.loads(line)
            out[(r["release"], r.get("table"), r["name"])] = r
    return out


def test_every_record_has_a_role_and_its_origin():
    for name in ("variables.jsonl", "derived_variables.jsonl"):
        for key, r in records(name).items():
            assert r.get("role"), key
            assert r["provenance"]["fields"]["role"]["origin"] in ("rule", "hand"), key


def test_derived_variables_are_derived():
    assert {r["role"] for r in records("derived_variables.jsonl").values()} == {"derived"}


def test_roles_from_the_design_and_keys():
    recs = records()
    assert recs[("2024-2025", "female", "CASEID")]["role"] == "identifier"
    assert recs[("2024-2025", "pregnancy", "PREGORDR")]["role"] == "identifier"
    assert recs[("2024-2025", "female", "WGT2024_2025")]["role"] == "weight"
    assert recs[("1982", "female", "PSEUDOST")]["role"] == "design"
    assert recs[("1995", "pregnancy", "OUTCOMEI")]["role"] == "flag"


def test_hand_roles_follow_the_layout():
    recs = records()
    assert recs[("1995", "female", "TIMESMAR")]["role"] == "answer"      # interview items, column 4637
    assert recs[("1995", "female", "HIDEGREE")]["role"] == "recode"      # NCHS's recodes, from AGER (10880)
    assert recs[("1995", "female", "A_DOI")]["role"] == "administrative"
    assert recs[("1982", "pregnancy", "ORDER1")]["role"] == "recode"
    assert recs[("1988", "female", "F19M1MO")]["role"] == "answer"
    assert recs[("1988", "female", "F19M1MO")]["provenance"]["fields"]["role"]["origin"] == "hand"
