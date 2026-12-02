"""When and how the first marriage ended (PublicDataToolkit Task 93; pdt-nsfg issues #11 and #12).

Run from the repo root: python -m pytest tests
"""

import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def records(name="variables.jsonl"):
    out = {}
    for path in sorted((ROOT / "metadata" / "releases").glob(f"*/*/{name}")):
        for line in path.read_text().splitlines():
            r = json.loads(line)
            out[(r["release"], r.get("table"), r["name"])] = r
    return out


def lineage(name, table):
    for line in (ROOT / "metadata" / "lineages.jsonl").read_text().splitlines():
        x = json.loads(line)
        if x["name"] == name and x["table"] == table:
            return [m["release"] for m in x["members"]]


def test_first_marriage_end_date_concept():
    ds = yaml.safe_load((ROOT / "dataset.yaml").read_text())
    c = next(c for c in ds["concepts"] if c["id"] == "first_marriage_end_date")
    names = {m["release"]: m["name"] for m in c["members"]}
    assert names == {"1982": "DISFIRST", "1988": "DISFIRST_H", "1995": "MARDIS01", "2002": "MARDIS01",
                     "2006-2010": "MARDIS01", "2011-2013": "MARDIS01", "2013-2015": "MARDIS01"}
    assert ("1988", "female", "DISFIRST_H") in records("derived_variables.jsonl")


def test_lineages_start_in_1995():
    assert lineage("MARDIS01", "female")[0] == "1995"
    assert lineage("MAR1DISS", "female")[0] == "1995"
    assert lineage("MAR1DISS", "female")[-1] == "2024-2025"
    assert lineage("MAR1DISS", "male")[0] == "2002"


def test_womens_mar1diss_is_categories_from_2015_2017():
    recs = records()
    for rel in ("2015-2017", "2017-2019", "2022-2023", "2024-2025"):
        r = recs[(rel, "female", "MAR1DISS")]
        assert r["measure"] == "ordinal", rel
        assert {v["code"] for v in r["values"] if v["kind"] == "valid"} == {1, 2, 3, 4, 5}, rel


def test_mens_2002_marend01_h_copies_marend1():
    r = records("derived_variables.jsonl")[("2002", "male", "MAREND01_H")]
    assert r["derived"]["recipe"] == {"op": "copy", "input": "MAREND1"}
    codes = {v["code"]: v["label"] for v in records()[("2002", "male", "MAREND1")]["values"] if v["kind"] == "valid"}
    assert codes == {1: "DIVORCED OR ANNULLED", 2: "SEPARATED", 3: "WIDOWED"}
