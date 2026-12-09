"""Build the NSFG slice's metadata records from the codebooks, questionnaires and data files.

Usage:
    python build/build_slice.py

Reads build/slice.yaml and the files under data/raw/ it names. Writes
metadata/releases/<release>/<table>/variables.jsonl, metadata/links.jsonl,
metadata/derived/scale_signature.jsonl and build/report.md.

Ten releases, with three kinds of documentation:

- 2022-2023: one codebook per table in NCHS's own layout (parse_codebook below),
  with no question text; the SAS data files. Question text comes from the
  CAPI-lite questionnaires, matched by variable name (build/capilite.py; the
  User's Guide says names match the questionnaire's).
- 2017-2019: section codebooks per table in ICPSR's layout, with question text
  (build/icpsr_codebook.py); fixed-width data with Stata dictionaries (.dct),
  whose variable labels are the records' labels.
- 1982 to 2015-2017 (PublicDataToolkit Task 75): NCHS's SAS setup programs, which give the
  layout, variable labels and value labels but no question text or counts (build/sas_setup.py);
  counts and availability come from the data. A blank the program doesn't label is unresolved in
  the record, and an inferred correction (blank_corrections below) classifies it Inapplicable.

Where each field comes from:
- label, variable type, universe, notes, codes and labels: the codebook
  (2017-2019 labels: the .dct)
- questions: the codebook (2017-2019) or the CAPI-lite questionnaire (2022-2023)
- which codes occur, storage type: the data file
- measure: build/slice.yaml (hand)
- which codes are missing, and why: a rule over the codebook's labels, because
  the NSFG codebook doesn't mark missing codes (rule nsfg_missing_from_labels; for the setup programs' wording, nsfg_missing_from_setup_labels)

Links between consecutive releases (STANDARD.md §5.2): where slice.yaml's `changes`
has an entry for the later release (2022-2023, 2024-2025), the ones NCHS's summary of
questionnaire changes asserts (publisher_links) and links entered by hand (hand_links);
for every pair, the rule
nsfg_identical_documentation (see identical_documentation below).
"""

import collections
import gzip
import json
import re
import subprocess
from pathlib import Path

import pandas as pd
import yaml

import capilite
import icpsr_codebook
import sas_setup

# The scale-signature rule is shared (PublicDataToolkit lib/pdt/derived.py). Use pdt from
# PYTHONPATH; otherwise use a checkout next to this repo, or $PDT.
try:
    from pdt.derived import scale_signatures
except ImportError:
    import os, sys
    sys.path.insert(0, str(Path(os.environ.get("PDT", Path(__file__).resolve().parents[2] / "PublicDataToolkit")) / "lib"))
    from pdt.derived import scale_signatures
from pdt.compare import absent_by_chance, compare_text, total_cases

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
META = ROOT / "metadata"

RULE_VERSION = "0.1"
# The two missing-code rules: 0.2 adds "Missing" (unspecified), "Don't know/refused" (dk, refused) and
# "Don't know, don't remember" (dk), which 0.1 left valid (PublicDataToolkit Task 84).
MISSING_RULE_VERSION = "0.2"
LINK_RULE, LINK_RULE_VERSION = "nsfg_identical_documentation", "0.9"   # 0.7: also across a gap; 0.8: implied decimals;
# 0.9: a change of measure (Task 90)


def text_of(rel_path):
    """The text of a file under data/raw; a PDF is converted with pdftotext -layout once and cached beside it."""
    path = RAW / rel_path
    if path.suffix == ".pdf":
        txt = path.with_suffix(".txt")
        if not txt.exists():
            subprocess.run(["pdftotext", "-layout", str(path), str(txt)], check=True)
        return txt
    return path


# ------------------------------------------------- 2022-2023 codebook (NCHS layout)

NAME_LINE = re.compile(r"^([A-Za-z][A-Za-z0-9_]*)\s*$")
FIELD = re.compile(r"^(LABEL|VARIABLE TYPE|UNIVERSE|NOTES|LENGTH|VARNUM)\s{2,}(.*)$")
DIST_HEADER = re.compile(r"^([A-Za-z][A-Za-z0-9_]*): Distribution\s+Value\s+n\s*$")
# A distribution row: label, then a value (a number, a range, or "."), then a count.
DIST_ROW = re.compile(r"^(.*?)\s{2,}(-?\d+(?:\.\d+)?(?:\s*-\s*-?\d+(?:\.\d+)?)?|\.)\s+(\d+)\s*$")
TOTAL_ROW = re.compile(r"^\s+\d+\s*$")
PAGE_NOISE = re.compile(r"^(Section [A-Z]+|\f.*)$")
# A box in the page margin, which `pdftotext -layout` puts on the same lines as
# the entry: text after 20 or more spaces, starting at column 110 or later. The
# only one in the 2022-2023 codebooks is NCHS's "Corrected universe for MFLASTP".
MARGIN = re.compile(r"(?<=\S) {20,}(?=\S)")


def split_margin(line):
    """Return (main text, margin text or None)."""
    only = re.match(r"^ {100,}(\S.*)$", line)
    if only:
        return "", only.group(1).strip()
    for m in MARGIN.finditer(line):
        if m.end() >= 110:
            return line[:m.start()], line[m.end():].strip()
    return line, None


def parse_codebook(path, wanted):
    """Return {NAME: {fields..., "rows": [(label, value token, n)]}} for the wanted names."""
    wanted_upper = {w.upper() for w in wanted}
    entries, current, field, in_dist = {}, None, None, False
    margin_for = None  # the entry a margin box belongs to
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line, margin = split_margin(raw_line)
        if margin:
            m = re.match(r"^([A-Za-z][A-Za-z0-9_]*)\b", line.strip())
            if m and m.group(1).upper() in wanted_upper:
                margin_for = m.group(1).upper()
            if margin_for:
                entries.setdefault(margin_for, {"rows": []}).setdefault("margin", []).append(margin)
        if PAGE_NOISE.match(line):
            continue
        m = DIST_HEADER.match(line)
        if m:
            current = entries.get(m.group(1).upper())
            in_dist, field = current is not None, None
            continue
        if in_dist:
            if not line.strip() or TOTAL_ROW.match(line):
                if TOTAL_ROW.match(line):
                    in_dist = False
                continue
            row = DIST_ROW.match(line)
            if row:
                current["rows"].append([row.group(1).strip(), row.group(2).replace(" ", ""), int(row.group(3))])
            elif current["rows"]:
                current["rows"][-1][0] += " " + line.strip()  # a label wrapped onto the next line
            continue
        m = NAME_LINE.match(line)
        if m and m.group(1).upper() not in {"LABEL", "NOTES", "UNIVERSE"}:
            name = m.group(1).upper()
            if current is not None and entries.get(name) is current:
                continue  # after a page break the PDF repeats the variable's name as a header
            if name != margin_for:
                margin_for = None  # a margin box ends where the next variable begins
            current = entries.setdefault(name, {"rows": []}) if name in wanted_upper else None
            field = None
            continue
        if current is None:
            continue
        m = FIELD.match(line)
        if m:
            field = m.group(1).lower().replace(" ", "_")
            current[field] = m.group(2).strip()
        elif field and line.startswith(" ") and line.strip():
            current[field] += " " + line.strip()  # continuation of a wrapped field
    return entries


# ------------------------------------------------------------------ rules

# Rule nsfg_missing_from_labels: the NSFG codebook doesn't mark missing codes,
# so a code is missing when its whole label is one of these.
MISSING_LABELS = {
    "refused": ["refused"],
    "don't know": ["dk"],
    "inapplicable": ["inap"],
    "not ascertained": ["no_answer"],
    "don't know/refused": ["dk", "refused"],
    "missing": ["unspecified"],
}

ITEM = re.compile(r"^([A-Z]{1,3}-\d+[a-z]?)\s+")


# Rule nsfg_variable_type: NCHS's VARIABLE TYPE, mapped to the standard's variable_type.
NSFG_TYPES = {"raw": "response", "recode": "recode", "respondent recode": "recode", "pregnancy recode": "recode",
              "computed": "computed", "computed in post-processing": "computed", "intermediate": "computed",
              "imputation flag": "imputation_flag"}


def variable_type(nchs_type, name):
    if not nchs_type:
        return None
    key = nchs_type.strip().lower()
    if key == "weight-related":
        return "weight" if name.upper().startswith("WGT") else "design"
    return NSFG_TYPES.get(key, "other")


def missing_types(label):
    return MISSING_LABELS.get(label.strip().lower())


# Rule nsfg_missing_from_setup_labels: the SAS setup programs (1982-2015-2017) don't mark missing codes
# either, and word them differently ("Date refused", "DK, don't remember", "NOT ASCERTAINED"). A code is
# missing when its whole label, in any case and without trailing punctuation, is one of these.
SETUP_MISSING = {
    "refused": ["refused"], "date refused": ["refused"], "data refused": ["refused"], "rf": ["refused"],
    "don't know": ["dk"], "dont know": ["dk"], "dk": ["dk"], "dk, don't remember": ["dk"], "dk/dr": ["dk"],
    "date unknown": ["dk"], "don't know/don't remember": ["dk"], "don't know, don't remember": ["dk"],
    "don't know/refused": ["dk", "refused"], "missing": ["unspecified"],
    "not ascertained": ["no_answer"], "date not ascertained": ["no_answer"], "na": ["no_answer"],
    "inapplicable": ["inap"], "not applicable": ["inap"], "inap": ["inap"],
}


def setup_missing_types(label):
    return SETUP_MISSING.get(re.sub(r"[.\s]+$", "", label.strip().lower()))


# ---------------------------------------------------------------- data files

DCT_LINE = re.compile(r"_column\((\d+)\)\s+\S+\s+(\w+)\s+%(\d+)(?:\.\d+)?[a-z]\s+\"(.*)\"")


def read_dct(path):
    """Return [(name, start, width, label)] from a Stata dictionary."""
    return [(m.group(2), int(m.group(1)), int(m.group(3)), m.group(4))
            for line in path.read_text(encoding="latin-1").splitlines() if (m := DCT_LINE.search(line))]


def read_data(t, names):
    """Return (frame, {NAME: dictionary label}) for one table; columns keep the file's spelling."""
    data = t["data"]
    if t.get("_setup"):
        frame = sas_setup.read(RAW / data["path"], [RAW / cb["path"] for cb in t["codebook"]], names, t.get("layout_fixes"))
        layout = t["_setup"]
        return frame.apply(lambda c: pd.to_numeric(c, errors="coerce")), {n.upper(): layout[n.upper()].get("label") for n in names}
    if "dictionary" not in data:
        return pd.read_sas(RAW / data["path"], format="sas7bdat", encoding="latin-1"), {}
    wanted = {n.upper() for n in names}
    cols = [c for c in read_dct(RAW / data["dictionary"]["path"]) if c[0].upper() in wanted]
    path = RAW / data["path"]
    with (gzip.open(path, "rt", encoding="latin-1") if path.suffix == ".gz" else open(path, encoding="latin-1")) as f:
        frame = pd.read_fwf(f, colspecs=[(s - 1, s - 1 + w) for _, s, w, _ in cols],
                            names=[n for n, _, _, _ in cols], header=None, dtype=str)
    frame = frame.apply(pd.to_numeric, errors="coerce")
    return frame, {n.upper(): label for n, _, _, label in cols}


# ---------------------------------------------------------------- build


def load_slice():
    """Return (spec, {release: {table: [names]}}, measure by upper-case name)."""
    spec = yaml.safe_load((ROOT / "build" / "slice.yaml").read_text())
    names = {}
    for rel, r in spec["releases"].items():
        names[rel] = {}
        for table, t in r["tables"].items():
            ns = [n for group in t["variables"].values() for n in group]
            assert len(ns) == len(set(ns)), f"duplicate names in {rel}/{table}"
            names[rel][table] = ns
    measure = {n.upper(): m for m, ns in spec["measure"].items() for n in ns}
    return spec, names, measure


def build_variable(name, rel, rspec, measure, entry, col, table, codebook_src, data_src,
                   label=None, label_src=None, block=None, questionnaire_src=None, table_names=None, declared=()):
    """One record. entry is the codebook entry; label and label_src override its label (2017-2019's .dct);
    block is the questionnaire block for this name (2022-2023); table_names maps each upper-case name in
    the table's slice to the spelling its record uses (for flag_for); declared is the hand-declared codes
    for it (declared_for), added with the documented ones so availability and valid_range leave them out."""
    table_names = table_names or {}
    report = []
    hand = {"origin": "hand", "author": rspec["author"], "date": rspec["date"]}
    record = {"dataset": "nsfg", "release": rel, "table": table, "name": name}
    label = label or entry.get("label", "")
    item = ITEM.match(label)
    if label:
        record["label"] = label
    numbers = pd.to_numeric(col, errors="coerce")
    present = numbers.dropna()
    if len(present):
        record["storage_type"] = "integer" if (present % 1 == 0).all() else "float"
    if entry.get("is_text"):   # a $ column in the setup program: text, kept as written (2002 CASEID)
        record["storage_type"] = "string"
    if name.upper() in measure:
        record["measure"] = measure[name.upper()]
    if entry.get("universe"):
        record["universe"] = entry["universe"]
    if entry.get("notes"):
        record["notes"] = entry["notes"]
    universe_fix = None
    if entry.get("margin"):
        # NCHS's own correction, printed in a margin box. It's what the publisher says, so the
        # corrected universe goes in `universe`, and the superseded text in `notes` (STANDARD.md §5.3).
        margin = " ".join(entry["margin"])
        m = re.match(r"Corrected universe for \w+:\s*(.*)$", margin)
        if m and "universe" in record:
            superseded = record["universe"]
            record["universe"] = m.group(1)
            note = f"Universe as printed in the entry: {superseded!r}; corrected in a margin box."
            record["notes"] = (record["notes"] + "\n" if "notes" in record else "") + note
            universe_fix = margin
        else:
            record["notes"] = (record["notes"] + "\n" if "notes" in record else "") + "Codebook margin note: " + margin
        report.append(f"`{name}`: margin box in the codebook: {margin[:100]}")

    # Question text: the 2017-2019 codebook gives it; for 2022-2023 it's the questionnaire block.
    item_ref = entry.get("item") or (item.group(1) if item else None)
    questions_prov = None
    # Each wording's `number` is the item number in the document the wording comes from.
    if entry.get("question"):
        question = {"text": re.sub(r"\s+", " ", entry["question"]).strip()}
        if item_ref:
            question["number"] = item_ref
        record["questions"] = [question]
        questions_prov = {"origin": "publisher", "source": codebook_src, "location": f"{name.upper()}, item {item_ref}"}
    elif block:
        record["questions"] = [dict(q, number=block["item"]) for q in block["questions"]]
        questions_prov = {"origin": "rule", "rule": capilite.RULE, "rule_version": capilite.RULE_VERSION,
                          "source": questionnaire_src, "location": f"{block['item']} {name.upper()}, p. {block['page']}",
                          "note": "Matched by variable name. Layout line breaks removed; one wording per IF/ELSE "
                                  "condition in the questionnaire, with the condition in the note; lines in capitals "
                                  "are instructions."}
        if item_ref and item_ref != block["item"]:
            report.append(f"`{name}`: the codebook's label gives item {item_ref}, the questionnaire {block['item']}")

    values, documented, ranges, n_valid = [], set(), [], 0
    setup = entry.get("setup")   # a SAS setup program: value labels, no counts
    for row_label, token, n in entry.get("rows", []):
        if token == ".":
            code = "."
        elif re.search(r"\d-", token):
            lo, hi = re.split(r"(?<=\d)-", token, maxsplit=1)
            # The codebook rounds ranges (1170.96-78770.13), each end to its own number of places
            # ("1340.862-83332.1"); allow half a unit in the last place shown at each end.
            def slack(x):
                return 0.5 * 10 ** -len(x.split(".")[1]) if "." in x else 0
            ranges.append((float(lo) - slack(lo), float(hi) + slack(hi)))
            n_valid += n or 0
            continue
        else:
            number = float(token)
            code = int(number) if number.is_integer() else number
        documented.add(code)
        types = setup_missing_types(row_label) if setup else missing_types(row_label)
        rule = "nsfg_missing_from_setup_labels" if setup else "nsfg_missing_from_labels"
        if types:
            values.append({"code": code, "label": row_label, "kind": "missing", "missing_types": types,
                           **({"n": n} if n is not None else {}),
                           "origin": {"origin": "rule", "rule": rule, "rule_version": MISSING_RULE_VERSION,
                                      "source": entry.get("value_source", codebook_src) if setup else codebook_src,
                                      "note": ("The setup program" if setup else "The codebook")
                                              + " doesn't mark missing codes; kind and type from the label."}})
        else:
            values.append({"code": code, "label": row_label, "kind": "valid", **({"n": n} if n is not None else {})})
            n_valid += n or 0
            if code == "." :
                report.append(f"`{name}`: '.' labeled {row_label!r}, not recognized as missing")
    for d in declared:   # codes the documentation doesn't list (issue #1), before counts and ranges
        if d["code"] not in documented:
            documented.add(d["code"])
            values.insert(0, declared_value(d))
    if ranges:
        # The range spans the range rows and any single valid codes beside them
        # (2017-2019 age_r lists 15 to 48 singly, then "49-50").
        singles = [float(v["code"]) for v in values if v["kind"] == "valid" and v["code"] != "."]
        lows = [float(t.split("-")[0]) for _, t, _ in entry["rows"] if re.search(r"\d-", t)] + singles
        highs = [float(re.split(r"(?<=\d)-", t, maxsplit=1)[1]) for _, t, _ in entry["rows"] if re.search(r"\d-", t)] + singles
        # Labeled ranges ("0-19  Under 20 years") keep their labels in the note, as pdt-fars does.
        labeled = [f"{t}: {lab}" for lab, t, _ in entry["rows"]
                   if re.search(r"\d-", t) and not re.fullmatch(r"[\d.\s-]+", lab)]  # not a label that only repeats the range
        record["valid_range"] = {"min": min(lows), "max": max(highs),
                                 "note": ("; ".join(labeled) + ". " if labeled else "")
                                         + "From the distribution in the codebook, which rounds it."}
        record["valid_range"] = {k: (int(v) if isinstance(v, float) and v.is_integer() else v)
                                 for k, v in record["valid_range"].items()}

    if not entry.get("rows") and len(present):
        report.append(f"`{name}`: the codebook entry gave no codes or ranges, but the data has {len(present)} values")
    # C4: codes in the data that the codebook doesn't list.
    occurring = collections.Counter(present)
    # The codebook's counts should match the data's; a mismatch means a parsing or recognition error.
    for row_label, token, n in entry.get("rows", []):
        if re.search(r"\d-", token) or n is None:
            continue
        got = int(col.isna().sum()) if token == "." else occurring.get(float(token), 0)
        if got != n:
            report.append(f"`{name}` code {token}: the codebook counts {n}, the data {got}")
    n_null = int(col.isna().sum())
    sup_blank = (entry.get("supplement") or {}).get(".")
    if n_null and "." not in documented and setup and sup_blank:
        label, n = sup_blank
        types = setup_missing_types(label)
        values.append({"code": ".", "label": label, "kind": "missing" if types else "unresolved", "n": n,
                       **({"missing_types": types} if types else {}),
                       "origin": {"origin": "rule" if types else "publisher", **({"rule": "nsfg_missing_from_setup_labels",
                                  "rule_version": MISSING_RULE_VERSION} if types else {}), "source": entry["supplement_source"],
                                  "note": "'.' (a blank) and its label from NCHS's codebook for the release; the setup "
                                          "program doesn't label it."}})
        if n != n_null:
            report.append(f"`{name}` code .: the codebook counts {n}, the data {n_null}")
    elif n_null and "." not in documented and setup:
        # A blank field (SAS reads it as ".") that the setup program doesn't label. Unresolved here; the
        # build's inferred corrections classify it (BLANK_CORRECTION below).
        values.append({"code": ".", "label": "", "kind": "unresolved",
                       "origin": {"origin": "data_file", "source": data_src,
                                  "note": f"A blank field in {n_null} records; the setup program doesn't label '.'."}})
    elif n_null and "." not in documented and (values or ranges):
        report.append(f"`{name}`: {n_null} missing values in the data, but no '.' row in the codebook")
    quantity = measure.get(name.upper()) in {"continuous", "weight", "identifier", "count"}
    if setup and quantity and not ranges and not entry.get("is_text"):
        # A setup program labels only a quantity's special codes (1982 CMBIRTH: 9797 "Date refused"); every
        # other value is a value. The range is the data's, without the codes the program labels.
        others = [float(x) for x in present if (int(x) if float(x).is_integer() else x) not in documented]
        if others:
            lo, hi = min(others), max(others)
            ranges.append((lo, hi))
            record["valid_range"] = {"min": int(lo) if lo.is_integer() else lo, "max": int(hi) if hi.is_integer() else hi,
                                     "note": "The setup program labels only the special codes; min and max of the "
                                             "other values in the data."}
    for code, count in sorted(occurring.items()):
        code = int(code) if float(code).is_integer() else code
        in_range = any(lo <= code <= hi for lo, hi in ranges)
        sup = (entry.get("supplement") or {}).get(str(code))
        if code not in documented and sup:
            label, n = sup
            types = setup_missing_types(label)
            v = {"code": code, "label": label, "kind": "missing" if types else "valid", "n": n,
                 "origin": {"origin": "publisher", "source": entry["supplement_source"],
                            "note": "The setup program doesn't label this code; NCHS's codebook for the release does."}}
            if types:
                v["missing_types"] = types
                v["origin"] = {"origin": "rule", "rule": "nsfg_missing_from_setup_labels", "rule_version": MISSING_RULE_VERSION,
                               "source": entry["supplement_source"],
                               "note": "Code and label from NCHS's codebook for the release (the setup program doesn't "
                                       "label it); kind and type from the label."}
            values.append(v)
            documented.add(code)
            if n != count:
                report.append(f"`{name}` code {code}: the codebook counts {n}, the data {count}")
            continue
        if code not in documented and not in_range and (values or ranges):
            values.append({"code": code, "label": "", "kind": "unresolved",
                           "origin": {"origin": "data_file", "source": data_src,
                                      "note": f"Occurs {count} times in the data; not in the codebook."}})
            report.append(f"`{name}` code {code}: occurs {count} times, not in the codebook; marked unresolved")
    if values:
        record["values"] = values
    if "valid_range" not in record and measure.get(name.upper()) in {"continuous", "weight", "identifier", "count"} \
            and len(present) and not values:
        record["valid_range"] = {k: (int(v) if float(v).is_integer() else float(v))
                                 for k, v in {"min": present.min(), "max": present.max()}.items()}

    if setup:   # no counts in the documentation: count the values that aren't missing or unresolved codes
        missing = {v["code"] for v in values if v["kind"] != "valid"}
        n_valid = sum(1 for x in present if (int(x) if float(x).is_integer() else x) not in missing)
    record["availability"] = [{"wave": rel, "n": int(n_valid) if (values or ranges or setup) else int(len(present))}]
    record["source_location"] = {"source": codebook_src, "anchor": name.upper()}

    fields = {
        "values": {"origin": "publisher", "source": codebook_src,
                   "note": "Codes and labels from the codebook's distribution table; which are missing by rule (see each code)."},
        "availability": {"origin": "publisher", "source": codebook_src,
                         "note": "n is the codebook's count of valid answers."},
    }
    if setup:
        fields["values"] = {"origin": "publisher", "source": entry.get("value_source", codebook_src),
                            "note": "Codes and labels from the SAS setup program's PROC FORMAT value labels, for the "
                                    "format its FORMAT statement gives the variable; which are missing by rule (see each code)."}
        fields["availability"] = {"origin": "data_file", "source": data_src,
                                  "note": "n counts the values that aren't missing or unresolved codes (the setup program prints no counts)."}
    if label_src and "label" in record:
        fields["label"] = {"origin": "publisher", "source": label_src, "note": "The variable label in NCHS's Stata dictionary."}
    if setup and "label" in record:
        fields["label"] = {"origin": "publisher", "source": entry.get("label_source", codebook_src),
                           "note": "The setup program's LABEL statement."}
    if questions_prov:
        fields["questions"] = questions_prov
    if "storage_type" in record:
        fields["storage_type"] = {"origin": "rule", "rule": "storage_type_from_values", "rule_version": RULE_VERSION,
                                  "source": data_src, "note": "integer if every value in the data is whole, else float."}
        if entry.get("is_text"):
            fields["storage_type"] = {"origin": "publisher", "source": codebook_src,
                                      "note": "A character ($) column in the setup program's INPUT statement."}
    if "measure" in record:
        fields["measure"] = hand
    if "valid_range" in record and (not ranges or (setup and quantity)):
        fields["valid_range"] = {"origin": "data_file", "source": data_src, "note": "Min and max of the values that occur."}
    if universe_fix:
        fields["universe"] = {"origin": "publisher", "source": codebook_src, "location": f"{name}, margin box",
                              "note": "NCHS's corrected universe, printed beside the entry."}
    vtype = variable_type(entry.get("variable_type"), name)
    if vtype:
        record["variable_type"] = vtype
        fields["variable_type"] = {"origin": "rule", "rule": "nsfg_variable_type", "rule_version": RULE_VERSION,
                                   "source": codebook_src, "note": f"From the codebook's VARIABLE TYPE {entry['variable_type']!r}."}
    # An imputation flag's label names what it flags: "HIEDUC imputation flag", "OUTCOME Imputation Flag".
    flag = re.match(r"^(\w+) imputation flag\b", record.get("label", ""), re.I)
    if flag and flag.group(1).upper() in table_names:
        record["flag_for"] = [table_names[flag.group(1).upper()]]
        fields["flag_for"] = {"origin": "rule", "rule": "nsfg_flag_from_label", "rule_version": RULE_VERSION,
                              "source": label_src or codebook_src,
                              "note": "From the label, \"<NAME> imputation flag\"."}
    record["provenance"] = {"record": {"origin": "publisher", "source": codebook_src}, "fields": fields}
    if item_ref and "questions" not in record:
        report.append(f"`{name}`: item {item_ref}, but no question text, so no place for the number")
    return record, report


# 2002 prints "cmmarrhx (340 - 343)"; 2011-2013 (ICPSR's print) "MARDAT01(4350-4353)"
SUP_HEAD = re.compile(r"^\s*([A-Za-z][A-Za-z0-9_]*) ?\(\d+ ?- ?\d+\)\s*$")
SUP_ROW = re.compile(r"^\s*(-?\d+|\.)\s{2,}(.+?)\s{2,}(\d+)\s*$")
# A label that fills its column leaves one space before the count (2002 pregnancy LBW1: "2      NO, NOT LOW
# BIRTH WEIGHT 8370"); read that only where the two-space form doesn't match.
SUP_ROW_TIGHT = re.compile(r"^\s*(-?\d+|\.)\s{2,}(.+?)\s(\d+)\s*$")


def supplement_rows(path, wanted):
    """{NAME: {code token: (label, n)}} from NCHS's codebook for a release documented by a setup program (2002:
    "cmmarrhx (340 - 343)"; 2011-2013: "MARDAT01(4350-4353)"), then a "Value Label Total" table, for the wanted
    names."""
    rows, current = {}, None
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = SUP_HEAD.match(line)
        if m:
            current = m.group(1).upper() if m.group(1).upper() in wanted and m.group(1).upper() not in rows else None
            if current:
                rows[current] = {}
            continue
        if current:
            r = SUP_ROW.match(line) or SUP_ROW_TIGHT.match(line)
            if r:
                rows[current][r.group(1)] = (r.group(2).strip(), int(r.group(3)))
    return rows


def collapse_runs(rows, at_least=10):
    """Runs of at least `at_least` consecutive whole-number codes with the same label, as one labeled range
    ("1100-1199", "11 years old"). 1988's AGEPREG labels each of its 3,398 values with its year; the range
    says the same thing in one row (Task 87)."""
    out, i = [], 0
    while i < len(rows):
        j = i
        if re.fullmatch(r"\d+", rows[i][1]):
            while (j + 1 < len(rows) and re.fullmatch(r"\d+", rows[j + 1][1]) and rows[j + 1][0] == rows[i][0]
                   and int(rows[j + 1][1]) == int(rows[j][1]) + 1):
                j += 1
        if j - i + 1 >= at_least:
            out.append((rows[i][0], f"{rows[i][1]}-{rows[j][1]}", None))
        else:
            out.extend(rows[i:j + 1])
        i = j + 1
    return out


def codebook_entries(rspec, t, names):
    """Return {NAME: entry}, each with entry["source"], the codebook source it came from."""
    entries = {}
    if rspec["codebook_format"] == "sas_setup":
        layout = sas_setup.parse([RAW / cb["path"] for cb in t["codebook"]])
        layout.pop("__filter__", None)
        t["_setup"] = layout
        def src(word):   # 2002 splits the program: Input, ValueLabel, VarLabel
            return next((cb["source"] for cb in t["codebook"] if word in cb["path"]), t["codebook"][0]["source"])
        out = {n: dict(e, source=src("Input"), setup=True, label_source=src("VarLabel"), value_source=src("ValueLabel"))
               for n, e in layout.items() if n in {x.upper() for x in names}}
        for e in out.values():
            e["rows"] = collapse_runs(e["rows"])
        sup = t.get("codebook_supplement")
        if sup:   # NCHS's codebook for the same release, for codes the setup program doesn't label (2002)
            rows = supplement_rows(text_of(sup["path"].replace(".txt", ".pdf")), out)
            for n, r in rows.items():
                out[n].update(supplement=r, supplement_source=sup["source"])
        for name, fix in (t.get("layout_fixes") or {}).items():
            out[name.upper()]["notes"] = (f"The setup program gives columns {fix['was']}; this repo reads "
                                          f"{fix['start']}-{fix['end']}, where the data holds the variable "
                                          "(build/slice.yaml layout_fixes, checked by hand against the data).")
        return out
    for cb in t["codebook"]:
        path = text_of(cb["path"])
        found = parse_codebook(path, names) if rspec["codebook_format"] == "nchs" else icpsr_codebook.parse([path], names)
        for name, entry in found.items():
            if name not in entries:
                entries[name] = dict(entry, source=cb["source"])
    return entries


def add_data_location(record, rspec, t, name, setup_src):
    """The variable's columns in a fixed-width file (STANDARD.md §4.1 data_location), from the layout the
    data build reads: the SAS setup program (1982 to 2015-2017, with build/slice.yaml's layout_fixes) or
    the Stata dictionary (2017-2019). 2022-2023's SAS files have no columns."""
    fields = record["provenance"]["fields"]
    if t.get("_setup"):
        e = t["_setup"][name.upper()]
        fix = {k.upper(): v for k, v in (t.get("layout_fixes") or {}).items()}.get(name.upper())
        loc = {"source": setup_src, "start": fix["start"] if fix else e["start"], "end": fix["end"] if fix else e["end"]}
        if fix:
            fields["data_location"] = {"origin": "hand", "author": rspec["author"], "date": rspec["date"],
                                       "source": setup_src,
                                       "note": f"The setup program gives columns {fix['was']}; the data hold the "
                                               f"variable in {fix['start']}-{fix['end']} (build/slice.yaml layout_fixes)."}
    elif "dictionary" in t["data"]:
        dct = t["data"]["dictionary"]
        found = [(s, w) for n, s, w, _ in read_dct(RAW / dct["path"]) if n.upper() == name.upper()]
        if not found:
            return
        loc = {"source": dct["source"], "start": found[0][0], "end": found[0][0] + found[0][1] - 1}
        fields["data_location"] = {"origin": "publisher", "source": dct["source"]}
    else:
        return
    out = {}
    for k, v in record.items():
        if k == "provenance":
            out["data_location"] = loc
        out[k] = v
    record.clear()
    record.update(out)


def build_table(spec, rel, table, names, measure):
    """Build one table's records; return (records, notes, summary line)."""
    rspec = spec["releases"][rel]
    t = rspec["tables"][table]
    # A table's own `measure` overrides the slice-wide one for its names (Task 90: men's MAR1DISS is months
    # through 2013-2015 and five categories from 2015-2017)
    own = t.get("measure") or {}
    measure = {**measure, **{n.upper(): m for m, ns in own.items() if m not in ("author", "date", "note") for n in ns}}
    measure_by = {n.upper(): {"origin": "hand", "author": own["author"], "date": str(own["date"]),
                              **({"note": " ".join(own["note"].split())} if own.get("note") else {})}
                  for m, ns in own.items() if m not in ("author", "date", "note") for n in ns}
    codebook = codebook_entries(rspec, t, names)
    frame, dict_labels = read_data(t, names)
    upper = {c.upper(): c for c in frame.columns}
    blocks, q_src = {}, None
    if "questionnaire" in t:
        blocks, q_src = capilite.parse(text_of(t["questionnaire"]["path"])), t["questionnaire"]["source"]
    records, notes = [], []
    table_names = {n.upper(): codebook.get(n.upper(), {}).get("name", n) for n in names}
    for name in names:
        entry = codebook.get(name.upper())
        if entry is None:
            notes.append(f"`{table}/{name}`: not found in the codebook")
            entry = {"rows": [], "source": t["codebook"][0]["source"]}
        if name.upper() not in upper:
            notes.append(f"`{table}/{name}`: not in the data")
            continue
        record_name = entry.get("name", name)  # 2017-2019: the codebook's own spelling
        if rspec["codebook_format"] == "nchs" and name.upper() != name and name.upper() in codebook:
            notes.append(f"`{table}/{name}`: the codebook writes it as {name.upper()}")
        dct = t["data"].get("dictionary", {})
        record, report = build_variable(record_name, rel, rspec, measure, entry, frame[upper[name.upper()]], table,
                                        entry["source"], t["data"]["source"],
                                        label=dict_labels.get(name.upper()), label_src=dct.get("source"),
                                        block=blocks.get(name.upper()), questionnaire_src=q_src,
                                        table_names=table_names,
                                        declared=declared_for(name, rel, table, spec))
        if name.upper() in measure_by:
            record["provenance"]["fields"]["measure"] = measure_by[name.upper()]
        add_data_location(record, rspec, t, name, entry["source"])
        declare_decimals(record, rel, table, spec)
        records.append(standard_name(record))
        notes.extend(f"`{table}/{n[1:]}" if n.startswith("`") else n for n in report)
    if rspec["codebook_format"] == "nchs":
        # Coverage (C3) for the whole file: codebook entries vs data columns.
        all_codebook = parse_codebook(text_of(t["codebook"][0]["path"]), list(upper))
        only_data = sorted(set(upper) - set(all_codebook))
        summary = (f"- `{table}`: {len(records)} variables in the slice; data file has {len(upper)} columns, "
                   f"codebook entries found for {len(all_codebook)}; in the data but not the codebook: {only_data[:10] or 'none'}")
    else:
        summary = (f"- `{table}`: {len(records)} variables in the slice, from {len(t['codebook'])} section codebook(s). "
                   f"Coverage isn't checked: only the sections that hold slice variables are sources.")
    return records, notes, summary


def declare_decimals(record, rel, table, spec):
    """implied_decimals from build/slice.yaml, with its origin: NCHS's words where they state the scale,
    else a dated judgment (Task 85 step 8)."""
    for d in spec.get("implied_decimals") or []:
        if d["name"].upper() != record["name"].upper() or d.get("table", table) != table:
            continue
        for ev in d["evidence"]:
            if rel not in ev["releases"]:
                continue
            record["implied_decimals"] = d["places"]
            note = " ".join(ev["note"].split())
            if ev["origin"] == "publisher":
                src = record["provenance"]["fields"].get("values", {}).get("source") \
                    or record["provenance"]["record"].get("source")
                origin = {"origin": "publisher", "source": src, "note": note}
            else:
                origin = {"origin": "hand", "author": ev["author"], "date": ev["date"], "note": note}
            record["provenance"].setdefault("fields", {})["implied_decimals"] = origin


def declared_for(name, rel, table, spec):
    """Codes the documentation doesn't list, from build/slice.yaml declared_codes, that apply to one
    variable (issue #1: 1988's date variables use 0 for no such marriage). build_variable adds them."""
    return [d for d in spec.get("declared_codes") or []
            if name.upper() in {n.upper() for n in d["names"]} and d.get("table", table) == table
            and rel in d["releases"]]


def declared_value(d):
    """A declared code as a missing value with a hand origin."""
    return {"code": d["code"], "label": d["label"], "kind": "missing", "missing_types": d["missing_types"],
            "origin": {"origin": "hand", "author": d["author"], "date": d["date"], "note": " ".join(d["note"].split())}}


DERIVED_AUTHOR, DERIVED_DATE = "Claude (PublicDataToolkit Task 83)", "2026-12-01"


def build_derived(spec, records, corrections):
    """Derived variables' records (slice.yaml `derived`; STANDARD.md §5.7), by (release, table). Each has
    its definition's valid codes plus its input's missing codes as corrected, which pass through."""
    from pdt.search import apply_corrections
    by_key = {(r["release"], r["table"], r["name"]): r for r in records}
    out = {}

    def corrected(rel, tab, name):
        if (rel, tab, name) in by_key:
            return apply_corrections(by_key[(rel, tab, name)], rel, tab, corrections)[0]
        return next(r for r in out.get((rel, tab), []) if r["name"] == name)

    def origin(kind, note, rel, tab, name):
        note = " ".join(note.split())
        if kind == "publisher":
            src = by_key[(rel, tab, name)]["provenance"]["record"].get("source")
            return {"origin": "publisher", "source": src, "note": note}
        return {"origin": "hand", "author": DERIVED_AUTHOR, "date": DERIVED_DATE, "note": note}

    def add(rel, tab, name, label, measure, recipe, codes, orig, note):
        from pdt.derive import inputs
        first = inputs(recipe)[0]
        src = corrected(rel, tab, first)
        keep = [v for v in src.get("values", []) if v.get("kind") != "valid"]
        if recipe["op"] == "recode":
            keep = [v for v in keep if str(v["code"]) not in recipe["map"]]
        valid = [{"code": int(c), "label": lab, "kind": "valid"} for c, lab in (codes or {}).items()]
        if recipe["op"] == "copy" and not codes:
            valid = [v for v in src.get("values", []) if v.get("kind") == "valid"]
        out.setdefault((rel, tab), []).append({
            "dataset": "nsfg", "release": rel, "table": tab, "name": name, "label": label,
            "storage_type": "integer", "measure": measure, "values": valid + keep,
            "derived": {"recipe": recipe, "origin": orig, "note": " ".join(note.split())},
            "role": "derived",
            "provenance": {"record": orig, "fields": {"role": role_origin(
                ROLE_RULE, ROLE_RULE_VERSION, "Defined by this repository (slice.yaml `derived`).")}}})

    for d in spec.get("derived") or []:
        tab = d["table"]
        if d.get("kind") == "decode_month_unknown":
            for rel in d["releases"]:
                for n in d["names"]:
                    base = by_key[(rel, tab, n)]
                    orig = origin(d["origin"], d["note"], rel, tab, n)
                    add(rel, tab, n + "_H", f"{base.get('label')} (month-unknown dates decoded; derived)", "continuous",
                        {"op": "subtract_above", "input": n, "threshold": d["threshold"], "offset": d["threshold"],
                         "below": d["below"]}, None, orig, d["note"])
                    add(rel, tab, n + "_MONTH_UNKNOWN_H", f"Whether {n}'s month is unknown (derived)", "categorical",
                        {"op": "compare", "input": n, "test": ">=", "value": d["threshold"]},
                        {1: "Month unknown: NCHS assigned it", 0: "Month known"}, orig, d["note"])
            continue
        parts = d.get("by_release") or [{"releases": d["releases"], "recipe": d["recipe"], "origin": d["origin"],
                                         "note": d["note"]}]
        for part in parts:
            for rel in part["releases"]:
                from pdt.derive import inputs
                orig = origin(part["origin"], part["note"], rel, tab, inputs(part["recipe"])[0])
                add(rel, tab, d["name"], d["label"], d["measure"], part["recipe"], d.get("codes"), orig, part["note"])
    return out


def standard_name(record):
    """The record under its uppercase name, NCHS's spelling kept in published_name where it differs
    (dataset.yaml naming.standard_case; STANDARD.md §3, rule 2): 2022-2023's CaseID is CASEID,
    2017-2019's age_r is AGE_R, so a variable has one name in every release."""
    name = record["name"]
    if name.upper() == name:
        return record
    out = {}
    for k, v in record.items():
        out[k] = name.upper() if k == "name" else v
        if k == "name":
            out["published_name"] = name
    return out


# ---------------------------------------------------------------- links


def norm(text):
    return re.sub(r"\s+", " ", text or "").strip()


def documentation(record):
    """What rule nsfg_identical_documentation compares: label, universe, item, question texts, coded values.
    The '.' row is left out: the codebook prints it only when some case is system missing."""
    return {"label": record.get("label"), "universe": record.get("universe"),
            "item": next((q["number"] for q in record.get("questions", []) if q.get("number")), None),
            "questions": [norm(q["text"]) for q in record.get("questions", [])],
            "values": [(v["code"], v["label"]) for v in record.get("values", []) if v["code"] != "."]}


COUNT_RULE, COUNT_RULE_VERSION = "nsfg_count_labels_reworded", "0.4"   # 0.2: also across a gap; 0.3: implied decimals; 0.4: measure
SAME_NAME_RULE, SAME_NAME_RULE_VERSION = "nsfg_same_name", "0.4"         # 0.2: also across a gap; 0.3: implied decimals; 0.4: measure


def same_name_relations(a, b, diffs, label_change, codes_changed):
    """Rule nsfg_same_name 0.1: the relations for a pair with the same name whose documentation
    differs (nsfg_identical_documentation's differences), and the quotes for the link's note:
    both versions of each text that differs. Never same_item."""
    da, db = documentation(a), documentation(b)
    ra, rb = a["release"], b["release"]
    relations, quotes = [], []
    if any(d.startswith(("question text", "number of question texts")) for d in diffs):
        relations.append("wording_changed")
        qa, qb = " / ".join(da["questions"]) or "(none)", " / ".join(db["questions"]) or "(none)"
        quotes.append(f"Question in {ra}: {qa!r}; in {rb}: {qb!r}.")
    if "universe differs" in diffs:
        relations.append("universe_changed")
        quotes.append(f"Universe in {ra}: {norm(da['universe'])!r}; in {rb}: {norm(db['universe'])!r}.")
    if codes_changed:
        relations.append("codes_changed")
    value_diffs = [d for d in diffs if d.startswith("value labels differ")]
    if value_diffs or label_change:
        relations.append("labels_changed")
    if label_change:
        quotes.append(f"Label in {ra}: {label_change[0]!r}; in {rb}: {label_change[1]!r}.")
    if value_diffs:
        ca, cb = dict(da["values"]), dict(db["values"])
        changed = sorted((c for c in set(ca) & set(cb) if compare_text(ca[c], cb[c]) == "changed"), key=str)
        quotes.append("Value labels that differ: " + "; ".join(f"{c}: {ca[c]!r} in {ra}, {cb[c]!r} in {rb}"
                                                               for c in changed) + ".")
    return relations or ["labels_changed"], quotes
# A count label: the code itself, maybe with an ordinal suffix and a unit ("15 years", "2 PARTNERS", "1ST BIRTH").
COUNT_LABEL = r"^{code}(?:st|nd|rd|th)?(?:\s+(?:years?|partners?|births?|pregnanc(?:y|ies)))?$"


def is_count_label(code, label):
    return isinstance(code, int) and re.match(COUNT_LABEL.format(code=code), norm(label), re.IGNORECASE) is not None


def identical_documentation(a, b, omits=(True, True), provides=None):
    """Rule nsfg_identical_documentation 0.6: (differences, allowances, reworded count labels, label change,
    codes changed).

    No differences means a link: same_item, labels_changed when the variable's label
    changed (the fourth value, both labels, which the link's note quotes), and
    codes_changed when codes were added or dropped (the fifth value). Texts are
    compared with pdt.compare: a difference only in case, spacing or dashes (text_only),
    or in questionnaire item references and type markers such as "IC-9", "(Computed in
    FC A-2b)" or "(RECODE)" (reference_only), isn't a change, and each link's note lists
    the ones it allowed. Also allowed, as in 0.3: codes listed by only one codebook, when
    one release's codes are a subset of the other's (the NSFG codebooks list only codes
    that occur in the data). A universe that changed blocks the link: whether the
    population changed is for a person to say.

    Codes on one side only (0.5): allowed when the code is inside the other release's
    valid_range (2017-2019 prints AGE_R 49 and 50 as one range row), or when the other
    release's codebook lists only codes that occur (sources.yaml lists_only_occurring_codes;
    omits) and the code's count makes zero cases there plausible (pdt.compare.absent_by_chance:
    PREGORDR 15, 1 case). Any other one-sided code is a change of codes: the link is
    codes_changed (OUTCOME_I's "multiple regression imputation", 7 cases in 2017-2019, none
    after), instead of no link. 0.4 allowed one-sided codes when one release's codes were a
    subset of the other's, which would have called a recoding "no cases".

    Fields a release's documentation never gives (0.6): NCHS's setup programs for 1982 to
    2015-2017 have no universe and no question text. A field that one release's documentation
    doesn't give for any variable isn't compared, and the link's note says so; under 0.5 its
    absence counted as a difference, so nothing linked 2015-2017 to 2017-2019. `provides`
    maps each release to the fields its documentation gives ({"universe", "questions"}).

    0.4 compares the variable label and the universe, which 0.3 left out. Under 0.3,
    EVRMARRY ("Whether R was ever married" / "Ever married to an opposite-sex spouse")
    linked as same_item. NCHS doesn't assert any of this, and its 2022-2023 FAQ cautions
    against comparing 2022-2023 with earlier cycles because of the multimode design, so
    links from this rule have origin: rule.

    A code inside the other release's valid_range is allowed only when both records have the same measure
    (0.9): men's MAR1DISS codes 1-5 are categories of months from 2015-2017, not months as in 2013-2015's 0-388.

    The third value lists the codes whose labels differ only as count labels ("15 years"
    vs "15"); rule nsfg_count_labels_reworded uses it."""
    da, db = documentation(a), documentation(b)
    diffs, allowed = [], []

    def note_allowed(what, how):
        if how in ("text_only", "reference_only"):
            verb = "differ" if what.endswith("s") else "differs"
            allowed.append(f"{what} {verb} only in " + ("case, spacing or dashes" if how == "text_only"
                                                         else "item references or type markers"))

    provides = provides or {}
    lacking = {f: [r["release"] for r in (a, b) if f not in provides.get(r["release"], {f})]
               for f in ("universe", "questions")}
    for f, rels in lacking.items():
        if rels:
            what = "question text" if f == "questions" else f
            allowed.append(f"{what} isn't in {' or '.join(rels)}'s documentation, so it isn't compared")
    hows = [compare_text(x, y) for x, y in zip(da["questions"], db["questions"])]
    if lacking["questions"]:
        pass
    elif len(da["questions"]) != len(db["questions"]):
        diffs.append("question text in only one release" if not da["questions"] or not db["questions"]
                     else "number of question texts differs")
    elif "changed" in hows:
        diffs.append("question text differs")
    else:
        for how in set(hows):
            note_allowed("question text", how)
    how = None if lacking["universe"] else compare_text(da["universe"], db["universe"])
    if how == "changed":
        diffs.append("universe differs")
    note_allowed("universe", how)
    how = compare_text(da["label"], db["label"])
    label_change = (da["label"], db["label"]) if how == "changed" else None
    note_allowed("label", how)
    ca, cb = dict(da["values"]), dict(db["values"])
    value_hows = {c: compare_text(ca[c], cb[c]) for c in set(ca) & set(cb)}
    changed = sorted((c for c, h in value_hows.items() if h == "changed"), key=str)
    counts = [c for c in changed if is_count_label(c, ca[c]) and is_count_label(c, cb[c])]
    if changed:
        diffs.append(f"value labels differ for codes {changed}")
    for h in sorted({h for h in value_hows.values() if h != "changed"}):
        note_allowed("value labels", h)
    n_of = [{v["code"]: v.get("n") for v in r.get("values", [])} for r in (a, b)]
    totals = (total_cases(a), total_cases(b))
    codes_changed = []
    for side, code in [(0, c) for c in sorted(set(ca) - set(cb), key=str)] + \
                      [(1, c) for c in sorted(set(cb) - set(ca), key=str)]:
        other = (b, a)[side]
        n = n_of[side].get(code)
        vr = other.get("valid_range") or {}
        in_other_range = isinstance(code, (int, float)) and vr.get("min") is not None and vr["min"] <= code <= vr["max"]
        if in_other_range and a.get("measure") != b.get("measure"):
            continue        # a number in one, a category in the other: the measure change (build_pair_links) says so
        if in_other_range:
            allowed.append(f"code {code} is in {other['release']}'s range {vr['min']}-{vr['max']}")
        elif omits[1 - side] and absent_by_chance(n, totals[side], totals[1 - side]):
            allowed.append(f"code {code} isn't in the {other['release']} codebook ({n} case(s) in "
                           f"{(a, b)[side]['release']}, so none there is plausible)")
        else:
            codes_changed.append(f"{code} only in {(a, b)[side]['release']}"
                                 + (f" ({n} case(s))" if n is not None else ""))
    if da["item"] != db["item"]:
        allowed.append(f"item reference {da['item']} in {a['release']}, {db['item']} in {b['release']}")
    return diffs, allowed, (counts if changed and counts == changed else []), label_change, codes_changed


RELEASE_ORDER = ["1982", "1988", "1995", "2002", "2006-2010", "2011-2013", "2013-2015", "2015-2017", "2017-2019", "2022-2023",
                 "2024-2025"]


def build_links(spec, by_key):
    """Links between each pair of consecutive releases; return (links, report lines by pair)."""
    releases = [r for r in RELEASE_ORDER if r in spec["releases"]]
    links, lines = [], []
    for old, new in zip(releases, releases[1:]):
        pair_links, pair_lines = build_pair_links(spec, by_key, old, new)
        links += pair_links
        lines += ["", f"### {old} -> {new}", "", *pair_lines]
    # Across a gap (rule versions 0.7 / 0.2, Task 85 step 8): a name missing from the release before is
    # linked to the most recent earlier release that has it, by the same rules (1982 CMBIRTH -> 2002).
    for i, new in enumerate(releases[1:], 1):
        gaps = {}
        for (rel, t, n) in by_key:
            if rel != new or (releases[i - 1], t, n) in by_key:
                continue
            old = next((r for r in reversed(releases[:i - 1]) if (r, t, n) in by_key), None)
            if old:
                gaps.setdefault(old, set()).add((t, n))
        for old, names in sorted(gaps.items(), key=lambda kv: releases.index(kv[0])):
            between = releases[releases.index(old) + 1:i]
            pair_links, pair_lines = build_pair_links(spec, by_key, old, new, only=names)
            for link in pair_links:
                gap = f"Not in {', '.join(between)}; linked across {'it' if len(between) == 1 else 'them'}."
                link["note"] = (gap + " " + link.get("note", "")).strip()
            links += pair_links
            lines += ["", f"### {old} -> {new}, across {', '.join(between)}", "", *pair_lines]
    return links, lines


def build_pair_links(spec, by_key, old, new, only=None):
    """Return (links, report lines) for two releases. NCHS's statements and the hand links in slice.yaml
    (`changes`, keyed by the later release) are about that release and the one before it in RELEASE_ORDER, so
    they apply only when `old` is that release, not across a gap."""
    links, lines, done = [], [], set()
    releases = [r for r in RELEASE_ORDER if r in spec["releases"]]
    changes = (spec.get("changes") or {}).get(new) or {}
    stated = changes if releases.index(new) > 0 and releases[releases.index(new) - 1] == old else {}

    def ref(r):
        return {"release": r["release"], "table": r["table"], "name": r["name"]}

    for pl in stated.get("publisher_links") or []:
        for table in pl["tables"]:
            a, b = by_key.get((old, table, pl["from"].upper())), by_key.get((new, table, pl["to"].upper()))
            if not (a and b):
                lines.append(f"- publisher link {table}/{pl['from']} -> {pl['to']}: a record is missing")
                continue
            links.append({"from": ref(a), "to": ref(b), "relations": pl["relations"],
                          "origin": {"origin": "publisher", "source": stated["source"], "location": pl["location"],
                                     "note": f"Quote: {pl['quote']}"},
                          "note": norm(pl["note"])})
            done.add((table, pl["from"].upper()))

    hand = []
    # A hand link with from_release joins that release to this one across a gap (2002 BABYSEX -> 2022-2023);
    # the others are about the release before.
    hand_links = [hl for hl in stated.get("hand_links") or [] if "from_release" not in hl] + \
                 [hl for hl in changes.get("hand_links") or [] if hl.get("from_release") == old]
    for hl in hand_links:
        for table in hl["tables"]:
            a, b = by_key.get((old, table, hl["name"].upper())), by_key.get((new, table, hl["name"].upper()))
            if not (a and b):
                lines.append(f"- hand link {table}/{hl['name']}: a record is missing")
                continue
            links.append({"from": ref(a), "to": ref(b), "relations": hl["relations"],
                          "origin": {"origin": "hand", "author": hl["author"], "date": hl["date"],
                                     "source": b["source_location"]["source"],
                                     "note": "The labels quoted are from both releases' NCHS documentation."},
                          "note": f"Label in {old}: {a.get('label')!r}; in {new}: {b.get('label')!r}. "
                                  + norm(hl.get("note", ""))})
            done.add((table, hl["name"].upper()))
            hand.append(f"`{table}/{hl['name']}`")

    occurring = {s["id"]: s.get("lists_only_occurring_codes")
                 for s in yaml.safe_load((ROOT / "sources.yaml").read_text())["sources"]}
    caveat = changes.get("rule_caveat") if stated else changes.get("rule_caveat_across", changes.get("rule_caveat"))
    caveat = " ".join((caveat or "NCHS doesn't assert this.").split())
    shared = sorted((t, n) for (rel, t, n) in by_key if rel == new and (old, t, n) in by_key
                    and (only is None or (t, n) in only))
    provides = {rel: {f for f in ("universe", "questions")
                      if any(r.get(f) for (rr, _, _), r in by_key.items() if rr == rel)} for rel in (old, new)}
    linked, reworded, unlinked = [], [], []
    for table, name in shared:
        if (table, name) in done:
            continue
        a, b = by_key[(old, table, name)], by_key[(new, table, name)]
        omits = (bool(occurring.get(a["source_location"]["source"])),
                 bool(occurring.get(b["source_location"]["source"])))
        diffs, allowed, counts, label_change, codes_changed = identical_documentation(a, b, omits, provides)
        # Rule versions 0.8 / 0.3 / 0.3 (Task 87): a change in implied decimals changes the value set, so it's
        # codes_changed (STANDARD.md §5.2: "The value set changed"), never same_item. Not range_changed: a
        # stored number doesn't keep its meaning (AGEPREG 2408 is 24.08 years in 2013-2015; 24 is 24 years in
        # 2015-2017).
        dec_a, dec_b = a.get("implied_decimals", 0), b.get("implied_decimals", 0)
        if dec_a != dec_b:
            def places(n):
                return f"{n} implied decimal place{'s' if n != 1 else ''}" if n else "no implied decimals"
            codes_changed.append(f"stored with {places(dec_a)} in {old} and {places(dec_b)} in {new}, so the same "
                                 "stored number means a different value")
        # Rule version 0.9 (Task 90): a change of measure changes what a stored number means (men's MAR1DISS:
        # months through 2013-2015; from 2015-2017, 1-5 are categories of months), so it's codes_changed, and a
        # code inside the other release's range isn't allowed as the same value.
        if a.get("measure") != b.get("measure") and a.get("measure") and b.get("measure"):
            codes_changed.append(f"the measure is {a['measure']} in {old} and {b['measure']} in {new}, so the same "
                                 "stored number means a different value")
        codes_note = (f" Codes changed: {'; '.join(codes_changed)}." if codes_changed else "")
        sources = f"({a['source_location']['source']} and {b['source_location']['source']})"
        label_note = (f" The variable's label changed: {label_change[0]!r} in {old}, {label_change[1]!r} in {new}."
                      if label_change else "")
        allowed_note = (" Allowed by the rule: " + "; ".join(allowed) + ".") if allowed else ""
        if not diffs:
            relations = (["codes_changed"] if codes_changed else []) + (["labels_changed"] if label_change else [])
            relations = relations or ["same_item"]
            link = {"from": ref(a), "to": ref(b), "relations": relations,
                    "origin": {"origin": "rule", "rule": LINK_RULE, "rule_version": LINK_RULE_VERSION,
                               "source": b["source_location"]["source"],
                               "note": "Same name (ignoring case), and the same universe, question text and value labels "
                                       f"where both cycles' NCHS documentation {sources} gives them. {caveat}"}}
            if allowed or label_change or codes_changed:
                link["note"] = (codes_note + label_note + allowed_note).strip()
            links.append(link)
            linked.append(f"`{table}/{name}` ({', '.join(relations)})" + (f": {'; '.join(allowed)}" if allowed else ""))
            continue
        # Rule nsfg_count_labels_reworded: everything else passes nsfg_identical_documentation, and every
        # value label that differs is a count label in both cycles ("15 years" vs "15"): the same count, reworded.
        other = [d for d in diffs if not d.startswith("value labels differ")]
        if counts and not other:
            links.append({"from": ref(a), "to": ref(b),
                          "relations": (["codes_changed"] if codes_changed else []) + ["labels_changed"],
                          "origin": {"origin": "rule", "rule": COUNT_RULE, "rule_version": COUNT_RULE_VERSION,
                                     "source": b["source_location"]["source"],
                                     "note": "The documentation is the same in both cycles' NCHS codebooks "
                                             f"{sources} as rule {LINK_RULE} {LINK_RULE_VERSION} compares it, except "
                                             "that value labels for counts are worded differently: the code alone, or "
                                             f"with an ordinal or a unit ('15' vs '15 years'). {caveat}"},
                          "note": (f"Count labels reworded for codes {counts}." + codes_note + label_note
                                   + allowed_note).strip()})
            reworded.append(f"`{table}/{name}`" + (f" ({'; '.join(allowed)})" if allowed else ""))
            continue
        # Rule nsfg_same_name (STANDARD.md §5.2, links from a shared name): NCHS kept the name, but the
        # documentation differs. Link the pair anyway, listing every difference found and quoting both
        # versions; never same_item.
        relations, quotes = same_name_relations(a, b, diffs, label_change, codes_changed)
        links.append({"from": ref(a), "to": ref(b), "relations": relations,
                      "origin": {"origin": "rule", "rule": SAME_NAME_RULE, "rule_version": SAME_NAME_RULE_VERSION,
                                 "source": b["source_location"]["source"],
                                 "note": f"NCHS uses the same name (ignoring case) in both cycles {sources}, but the "
                                         f"documentation differs as listed. This says what changed, not that the two "
                                         f"can be combined. {caveat}"},
                      "note": (" ".join(quotes) + codes_note + allowed_note).strip()})
        unlinked.append(f"- `{table}/{name}` ({', '.join(relations)}): {'; '.join(diffs)}")
    lines = [f"- From NCHS's summary of questionnaire changes: {len(done) - len(hand)}",
             f"- Entered by hand (slice.yaml hand_links): {len(hand)}: {', '.join(hand) or 'none'}",
             f"- By rule `{LINK_RULE}` {LINK_RULE_VERSION}: {len(linked)}: {', '.join(linked) or 'none'}",
             f"- By rule `{COUNT_RULE}` {COUNT_RULE_VERSION} (labels_changed): {len(reworded)}: "
             f"{', '.join(reworded) or 'none'}",
             f"- By rule `{SAME_NAME_RULE}` {SAME_NAME_RULE_VERSION} (documentation differs): {len(unlinked)}",
             "", *unlinked] + (lines and ["", *lines])
    return links, lines


# ---------------------------------------------------------------- roles (STANDARD §4.1)

ROLE_RULE, ROLE_RULE_VERSION = "nsfg_role", "0.1"
ROLE_NAME_RULE, ROLE_NAME_RULE_VERSION = "nsfg_role_by_name", "0.1"
NCHS_ROLE = {"recode": "recode", "computed": "recode", "response": "answer", "design": "design",
             "weight": "weight", "imputation_flag": "flag"}
# A label that starts with a questionnaire item number ("GA-1 R wants a(nother) baby", "BD3 Baby1's sex"), but
# not the 1995 pregnancy file's variable numbers ("VAR225: Pregnancy outcome").
ITEM_NUMBER = re.compile(r"^(?!VAR\d)[A-Z]{1,2}-?\d+[A-Z]?\b(?!:)")


def role_origin(rule, version, note):
    return {"origin": "rule", "rule": rule, "rule_version": version, "note": note}


def rule_role(r, dataset):
    """Rule nsfg_role: (role, why) from what the build knows, or None."""
    from pdt.design import effective_design
    rel = next((x for x in dataset["releases"] if str(x["id"]) == r["release"]), {})
    tdef = next((t for t in rel.get("tables") or [] if t["id"] == r["table"]), {})
    design = effective_design(dataset, rel.get("id"), r["table"]) or {}
    weights = [w if isinstance(w, str) else w["name"] for w in design.get("weights") or []]
    name, vtype, label = r["name"], r.get("variable_type"), r.get("label") or ""
    if name in (tdef.get("key") or []):
        return "identifier", "In the table's key (dataset.yaml)."
    if r.get("measure") == "identifier":
        return "identifier", "An identifier (its measure, slice.yaml)."
    if name in weights:
        return "weight", "The design's weight (dataset.yaml)."
    if name in (design.get("strata"), design.get("psu")):
        return "design", "The design's stratum or PSU (dataset.yaml)."
    if vtype == "design":
        return "design", "NCHS's variable type: design."
    if r.get("flag_for"):
        return "flag", f"An imputation flag for {', '.join(r['flag_for'])}."
    if vtype in NCHS_ROLE:
        return NCHS_ROLE[vtype], f"NCHS's variable type: {vtype}."
    if "(RECODE)" in label.upper():
        return "recode", "NCHS's label marks it (RECODE)."
    if r.get("questions"):
        return "answer", "Has question text."
    if ITEM_NUMBER.match(label):
        return "answer", "NCHS's label starts with the questionnaire item number."
    return None


def set_roles(records, spec):
    """Set each record's role and its origin: rule nsfg_role; else rule nsfg_role_by_name, NCHS's variable
    type for the same name and table in the nearest later release that gives one; else slice.yaml `roles`
    (hand). Every record gets a role. Returns the build report's lines."""
    dataset = yaml.safe_load((ROOT / "dataset.yaml").read_text())
    order = list(reversed(list(spec["releases"])))      # oldest first
    typed = {}
    for r in records:
        if r.get("variable_type") in NCHS_ROLE:
            typed.setdefault((r["table"], r["name"].upper()), []).append(r)
    hand = spec.get("roles") or {}
    by_hand = {}
    for e in hand.get("entries") or []:
        for where, ns in e["names"].items():
            rel, tab = where.split("/")
            for n in ns:
                assert (rel, tab, n) not in by_hand, f"roles: {where}/{n} twice"
                by_hand[(rel, tab, n)] = e
    counts, used = collections.Counter(), set()
    for r in records:
        key = (r["release"], r["table"], r["name"])
        got = rule_role(r, dataset)
        if got:
            role, origin = got[0], role_origin(ROLE_RULE, ROLE_RULE_VERSION, got[1])
        else:
            later = sorted((x for x in typed.get((r["table"], r["name"].upper()), [])
                            if order.index(x["release"]) > order.index(r["release"])),
                           key=lambda x: order.index(x["release"]))
            if later:
                x = later[0]
                role = NCHS_ROLE[x["variable_type"]]
                origin = role_origin(ROLE_NAME_RULE, ROLE_NAME_RULE_VERSION,
                                     f"NCHS gives no variable type here; its type for {x['name']} in {x['release']} "
                                     f"is {x['variable_type']}.")
            elif key in by_hand:
                e = by_hand[key]
                role = e["role"]
                origin = {"origin": "hand", "author": hand["author"], "date": str(hand["date"]),
                          "note": " ".join(e["note"].split())}
                used.add(key)
            else:
                raise SystemExit(f"no role for {'/'.join(key)}: add it to slice.yaml `roles`")
        assert key not in by_hand or key in used, f"roles: {'/'.join(key)} already has a role by rule"
        r["role"] = role
        r["provenance"].setdefault("fields", {})["role"] = origin
        counts[(origin.get("rule") or "hand", role)] += 1
    unused = set(by_hand) - used
    assert not unused, f"roles: no such record {sorted(unused)}"
    return ["## Roles", "", "| By | Role | Records |", "|---|---|---|",
            *[f"| {by} | `{role}` | {n} |" for (by, role), n in sorted(counts.items())], ""]


# ---------------------------------------------------------------- main


def main():
    spec, names, measure = load_slice()
    all_records, sections, tables_out = [], [], []
    for rel in spec["releases"]:
        release_dir = META / "releases" / rel
        notes, summaries = [], []
        for table in spec["releases"][rel]["tables"]:
            records, table_notes, summary = build_table(spec, rel, table, names[rel][table], measure)
            tables_out.append((release_dir / table / "variables.jsonl", records))
            all_records += records
            notes += table_notes
            summaries.append(summary)
        recs = [r for r in all_records if r["release"] == rel]
        types = collections.Counter(t for r in recs for v in r.get("values", []) if v["kind"] == "missing"
                                    for t in v["missing_types"])
        sections += [
            f"## Release {rel}", "",
            *summaries,
            f"- With a questionnaire item number: {sum(any(q.get('number') for q in r.get('questions', [])) for r in recs)} of {len(recs)}",
            f"- With question text: {sum('questions' in r for r in recs)} of {len(recs)}",
            f"- Unresolved codes: {sum(v['kind'] == 'unresolved' for r in recs for v in r.get('values', []))}",
            "", "Missing types assigned, by number of codes:", "",
            "| Type | Codes |", "|---|---|",
            *[f"| `{t}` | {k} |" for t, k in sorted(types.items())],
            "", "Values and labels to look at:", "",
            *([f"- {n}" for n in notes] or ["None."]),
            "",
        ]

    role_lines = set_roles(all_records, spec)
    for path, records in tables_out:
        write_jsonl(path, records)

    signatures = scale_signatures(all_records)
    write_jsonl(META / "derived" / "scale_signature.jsonl", signatures)

    hand = [c for c in map(json.loads, (META / "corrections.jsonl").open()) if not c["id"].startswith(BLANK_PREFIX)] \
        if (META / "corrections.jsonl").exists() else []
    generated = blank_corrections(all_records, spec)
    write_jsonl(META / "corrections.jsonl", hand + generated)

    by_key = {(r["release"], r["table"], r["name"].upper()): r for r in all_records}
    links, link_lines = build_links(spec, by_key)
    for link in links:      # a rule's account of what it compared belongs to its origin, not a note on the data
        if link["origin"].get("origin") == "rule" and link.get("note"):
            link["origin"]["note"] = (link["origin"].get("note", "") + " " + link.pop("note")).strip()
    write_jsonl(META / "links.jsonl", links)
    derived = build_derived(spec, all_records, hand + generated)
    for (rel, table), recs in derived.items():
        write_jsonl(META / "releases" / rel / table / "derived_variables.jsonl", recs)

    lines = [
        "# Build report: NSFG slice",
        "",
        "Generated by `build/build_slice.py`. Do not edit.",
        "",
        f"- Releases: {', '.join(spec['releases'])}; {len(all_records)} records; scale signatures: {len(signatures)}",
        f"- Inferred corrections (a blank is Inapplicable, in setup-documented releases): {len(generated)}",
        "",
        *sections,
        *role_lines,
        "## Links between consecutive releases",
        "",
        *link_lines,
        "",
    ]
    (ROOT / "build" / "report.md").write_text("\n".join(lines))
    print(f"{len(all_records)} records, {len(links)} links; see build/report.md")


BLANK_PREFIX = "blank-inap-"
BLANK_EVIDENCE = [
    {"citation": "NSFG 2002 female respondent file, SAS value labels (2002FemRespValueLabel.sas): '. = \"INAPPLICABLE\"' "
                 "in 82 value-label formats, e.g. line 55"},
    {"citation": "2017-2019 NSFG codebooks (NCHS): the '.' row of a variable's distribution is labeled INAPPLICABLE "
                 "(the 2017-2019 records in this repo)"},
]


def blank_corrections(records, spec):
    """Inferred corrections: in a release documented by a SAS setup program, a blank field ('.') the program
    doesn't label is Inapplicable, as NCHS labels it in 2002's value labels and in the 2017-2019 codebooks."""
    out = []
    for r in records:
        if spec["releases"][r["release"]]["codebook_format"] != "sas_setup":
            continue
        for i, v in enumerate(r.get("values", [])):
            if v["code"] == "." and v["kind"] == "unresolved":
                rspec = spec["releases"][r["release"]]
                out.append({"id": f"{BLANK_PREFIX}{r['release']}-{r['table']}-{r['name'].lower()}",
                            "target": {"name": r["name"], "table": r["table"], "releases": [r["release"]], "field": f"/values/{i}"},
                            "original": v,
                            "corrected": {"code": ".", "label": "Inapplicable", "kind": "missing", "missing_types": ["inap"],
                                          "origin": {"origin": "hand", "author": rspec["author"], "date": rspec["date"],
                                                     "note": "Inferred from NCHS's labels for '.' in other cycles."}},
                            "problem": "A blank field in the data, which the setup program doesn't label. NCHS labels "
                                       "'.' (a blank) INAPPLICABLE in 2002's value labels and the 2017-2019 codebooks.",
                            "evidence": BLANK_EVIDENCE, "confidence": "inferred", "upstream": {"status": "not_filed"},
                            "author": rspec["author"], "date": rspec["date"]})
    return out


def write_jsonl(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
