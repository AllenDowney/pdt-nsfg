"""A link never joins two records whose numbers mean different things as the same values (PublicDataToolkit
Task 90, pdt-nsfg issue #9).

Men's MAR1DISS is months through 2013-2015 and five categories of months from 2015-2017; the date recodes
MARDAT01 and MARDIS01 are century months through 2013-2015 and years from 2015-2017. Every link between
records whose measure differs, and every link across those date recodes' change of unit, lists
codes_changed, so `load` cautions before stacking them and the site shows the change.

Run from the repo root: python -m pytest tests
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def records():
    out = {}
    for path in sorted((ROOT / "metadata" / "releases").glob("*/*/variables.jsonl")):
        for line in path.read_text().splitlines():
            r = json.loads(line)
            out[(r["release"], r.get("table"), r["name"])] = r
    return out


def links():
    return [json.loads(line) for line in (ROOT / "metadata" / "links.jsonl").read_text().splitlines()]


def end(link, side, recs):
    e = link[side]
    return recs[(e["release"], e.get("table"), e["name"])]


def test_a_change_of_measure_is_codes_changed():
    recs = records()
    bad = [(l["from"], l["to"]["name"], l["relations"]) for l in links()
           if end(l, "from", recs).get("measure") != end(l, "to", recs).get("measure")
           and "codes_changed" not in l["relations"]]
    assert not bad, bad


def test_mar1diss_is_categories_from_2015_2017():
    recs = records()
    for rel in ("2015-2017", "2017-2019", "2022-2023", "2024-2025"):
        r = recs[(rel, "male", "MAR1DISS")]
        assert r["measure"] == "ordinal", rel
        assert {v["code"] for v in r["values"] if v["kind"] == "valid"} == {1, 2, 3, 4, 5}, rel
    for rel in ("2006-2010", "2011-2013", "2013-2015"):
        assert recs[(rel, "male", "MAR1DISS")]["measure"] == "continuous", rel


def test_date_recodes_change_unit_at_2015_2017():
    recs = records()
    for table in ("female", "male"):
        for name in ("MARDAT01", "MARDIS01"):
            assert "CM" in recs[("2013-2015", table, name)]["label"]
            assert recs[("2015-2017", table, name)]["label"].startswith("Year")
            link = next(l for l in links() if l["from"]["release"] == "2013-2015" and l["to"]["release"] == "2015-2017"
                        and l["to"].get("table") == table and l["to"]["name"] == name)
            assert "codes_changed" in link["relations"], (table, name)


def test_men_have_mardis01():
    recs = records()
    for rel in ("2002", "2006-2010", "2011-2013", "2013-2015", "2015-2017", "2017-2019", "2022-2023", "2024-2025"):
        assert (rel, "male", "MARDIS01") in recs, rel
