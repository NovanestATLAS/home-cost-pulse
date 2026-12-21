#!/usr/bin/env python3
"""Fetch average residential rates by utility for every state from EIA Form 861.

Source: EIA-861 annual "Sales to Ultimate Customers" file, inside
        https://www.eia.gov/electricity/data/eia861/zip/f861{YEAR}.zip  (Sales_Ult_Cust_{YEAR}.xlsx)
Data:   residential revenue (thousand $), sales (MWh) and customers for each utility and state.

Many searches that show the state pages name a utility ("pso kwh rate", "georgia power price per kwh"),
so each state page lists its largest utilities with the average price, usage and bill their
residential customers paid that year. Only full-service ("Bundled") rows are used: those customers buy
both the energy and its delivery from the utility, so revenue / kWh is the all-in price they paid.

Writes data/eia861_utilities.json. EIA data is public domain. Standard library only.

Usage:  python3 scripts/fetch_eia861.py [--year 2024] [--file path/to/f861YEAR.zip]
Exit codes: 0 ok or nothing new, 1 fetch/parse failure (an existing data file is left untouched).
"""
from __future__ import annotations

import argparse
import io
import os
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0, os.path.dirname(__file__))
from common import DATA_DIR, USER_AGENT, gh_warning, load_json, load_states_meta, log, save_json, today, utc_now_iso  # noqa: E402

OUT_FILE = DATA_DIR / "eia861_utilities.json"
URL = "https://www.eia.gov/electricity/data/eia861/zip/f861{year}.zip"
PAGE_URL = "https://www.eia.gov/electricity/data/eia861/"
NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
TOP_N = 8                 # utilities listed per state
MIN_CUSTOMERS = 1000      # skip tiny utilities and odd rows
PRICE_RANGE = (3.0, 90.0)  # cents per kWh that can be real
VERSION = 2               # bump to refetch the same year after a parsing change
# Rooftop-solar companies that sell their panels' output to homes report on EIA-861 as "Behind the Meter".
# They are not utilities, so they stay out of the table. The names are a fallback if the column changes.
NOT_UTILITIES = ("behind the meter",)
SOLAR_SELLERS = ("sunrun", "tesla inc", "sunpower", "sunnova", "vivint", "solarcity", "palmetto")


# ------------------------------------------------------------------ minimal xlsx reader
def col_index(ref: str) -> int:
    letters = re.match(r"[A-Z]+", ref).group(0)
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def read_sheets(data: bytes) -> dict[str, list[list[str]]]:
    """Returns {sheet name: rows}, each row a list of cell strings (empty string for blanks)."""
    z = zipfile.ZipFile(io.BytesIO(data))
    shared: list[str] = []
    if "xl/sharedStrings.xml" in z.namelist():
        root = ET.fromstring(z.read("xl/sharedStrings.xml"))
        for si in root.findall("m:si", NS):
            shared.append("".join(t.text or "" for t in si.iter(f"{{{NS['m']}}}t")))
    wb = ET.fromstring(z.read("xl/workbook.xml"))
    rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
    targets = {r.get("Id"): r.get("Target") for r in rels}
    out = {}
    for sh in wb.find("m:sheets", NS):
        target = targets.get(sh.get(REL_NS), "")
        target = target.lstrip("/")
        path = target if target.startswith("xl/") else "xl/" + target
        if path not in z.namelist():
            continue
        root = ET.fromstring(z.read(path))
        rows = []
        for row in root.iter(f"{{{NS['m']}}}row"):
            cells: dict[int, str] = {}
            for c in row.findall("m:c", NS):
                t = c.get("t")
                if t == "inlineStr":
                    v = "".join(x.text or "" for x in c.iter(f"{{{NS['m']}}}t"))
                else:
                    ve = c.find("m:v", NS)
                    v = ve.text if ve is not None and ve.text is not None else ""
                    if t == "s" and v != "":
                        v = shared[int(v)]
                cells[col_index(c.get("r"))] = v.strip()
            if cells:
                rows.append([cells.get(i, "") for i in range(max(cells) + 1)])
            else:
                rows.append([])
        out[sh.get("name")] = rows
    return out


# ------------------------------------------------------------------ parsing
def num(v: str) -> float | None:
    v = (v or "").replace(",", "").strip()
    if v in ("", ".", "-", "*"):
        return None
    try:
        return float(v)
    except ValueError:
        return None


def find_columns(rows: list[list[str]]):
    """Finds the header row and the residential revenue, sales and customer columns."""
    for r, row in enumerate(rows[:12]):
        low = [c.lower() for c in row]
        if "utility name" not in low or "state" not in low:
            continue
        cols = {"name": low.index("utility name"), "state": low.index("state")}
        for key, label in (("service", "service type"), ("number", "utility number"), ("year", "data year"), ("owner", "ownership")):
            if label in low:
                cols[key] = low.index(label)
        # "RESIDENTIAL" sits above its three columns (merged cell, value in the first one).
        res = None
        for above in rows[max(0, r - 3):r]:
            for i, c in enumerate(above):
                if c.strip().lower() == "residential":
                    res = i
        if res is None:
            raise ValueError("no RESIDENTIAL heading above the header row")
        # Labels ("Revenues", "Sales", "Customers") and units ("Thousand Dollars", "Megawatthours", "Count")
        # may sit on the header row or the row under it.
        below = [c.lower() for c in rows[r + 1]] if r + 1 < len(rows) else []
        names = [" ".join(x[i] if i < len(x) else "" for x in (low, below)) for i in (res, res + 1, res + 2)]
        ok = (("revenue" in names[0] or "dollar" in names[0]) and ("sales" in names[1] or "megawatt" in names[1])
              and ("customer" in names[2] or "count" in names[2]))
        if not ok:
            raise ValueError(f"unexpected residential columns: {names}")
        start = r + 2 if any(("dollar" in c or "megawatt" in c) for c in below) else r + 1
        return start, cols, res
    raise ValueError("no header row with 'Utility Name' and 'State'")


def parse(sheets: dict[str, list[list[str]]], codes: set[str]) -> tuple[dict, int | None]:
    best, why = None, []
    for name, rows in sheets.items():
        try:
            best = (name, rows, *find_columns(rows))
            if name.lower().startswith("state"):
                break
        except ValueError as e:
            why.append(f"{name}: {e}")
            for i, row in enumerate(rows[:4]):
                log(f"  {name} row {i + 1}: {row[:16]}")
            continue
    if not best:
        raise ValueError("no sheet with residential sales by utility (" + "; ".join(why) + ")")
    sheet, rows, hdr, cols, res = best
    log(f"Reading sheet {sheet!r}, data from row {hdr + 1}, residential columns from {res + 1}")
    by_state: dict[str, dict[str, dict]] = {}
    year = None
    for row in rows[hdr:]:
        get = lambda i: row[i] if i < len(row) else ""  # noqa: E731
        st, name = get(cols["state"]).upper(), get(cols["name"])
        if st not in codes or not name or name.lower().startswith(("total", "adjustment")):
            continue
        if "service" in cols and get(cols["service"]).lower() not in ("bundled", ""):
            continue
        if "owner" in cols and get(cols["owner"]).lower() in NOT_UTILITIES:
            continue
        if name.lower().startswith(SOLAR_SELLERS):
            continue
        rev, mwh, cust = num(get(res)), num(get(res + 1)), num(get(res + 2))
        if not rev or not mwh or not cust:
            continue
        if year is None and "year" in cols:
            y = num(get(cols["year"]))
            year = int(y) if y else None
        key = get(cols.get("number", cols["name"])) or name
        u = by_state.setdefault(st, {}).setdefault(key, {"name": name, "revenue_k": 0.0, "sales_mwh": 0.0, "customers": 0.0})
        u["revenue_k"] += rev
        u["sales_mwh"] += mwh
        u["customers"] += cust
    states = {}
    for st, utils in by_state.items():
        items = []
        for u in utils.values():
            if u["customers"] < MIN_CUSTOMERS:
                continue
            price = u["revenue_k"] / u["sales_mwh"] * 100  # thousand $ / MWh = $ per kWh -> cents
            if not PRICE_RANGE[0] <= price <= PRICE_RANGE[1]:
                continue
            items.append({"name": u["name"], "customers": round(u["customers"]),
                          "price": round(price, 2),
                          "avg_kwh": round(u["sales_mwh"] * 1000 / u["customers"] / 12),
                          "avg_bill": round(u["revenue_k"] * 1000 / u["customers"] / 12, 2)})
        items.sort(key=lambda x: -x["customers"])
        if items:
            states[st] = items[:TOP_N]
    return states, year


def download(year: int) -> bytes | None:
    req = urllib.request.Request(URL.format(year=year), headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return r.read()
    except Exception as e:  # noqa: BLE001
        log(f"{year}: not available ({e})")
        return None


def sales_sheet(zdata: bytes) -> bytes:
    z = zipfile.ZipFile(io.BytesIO(zdata))
    names = [n for n in z.namelist() if re.search(r"Sales_Ult_Cust_\d{4}\.xlsx$", n, re.I)]
    if not names:
        raise ValueError("Sales_Ult_Cust_YEAR.xlsx is not in the zip")
    return z.read(names[0])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--year", type=int)
    ap.add_argument("--file")
    args = ap.parse_args()
    codes = {s["code"] for s in load_states_meta()}
    old = load_json(OUT_FILE, {}) or {}

    if args.file:
        with open(args.file, "rb") as f:
            zdata, year = f.read(), args.year
    else:
        zdata, year = None, None
        years = [args.year] if args.year else [today().year - 1, today().year - 2]
        for y in years:
            if old.get("year") and y <= old["year"] and not args.year and old.get("version", 1) >= VERSION:
                log(f"Already have {old['year']}; nothing newer than {y} to fetch.")
                return 0
            zdata = download(y)
            if zdata:
                year = y
                log(f"Downloaded EIA-861 {y}: {len(zdata):,} bytes")
                break
        if not zdata:
            log("No EIA-861 file downloaded. The existing data stays in place.")
            return 0

    try:
        states, file_year = parse(read_sheets(sales_sheet(zdata)), codes)
    except Exception as e:  # noqa: BLE001
        gh_warning(f"EIA-861 parse failed: {e}")
        return 1
    if len(states) < 45:
        gh_warning(f"EIA-861: only {len(states)} states parsed; keeping the existing data.")
        return 1
    year = file_year or year
    save_json(OUT_FILE, {
        "source": "U.S. Energy Information Administration, Form EIA-861, Sales to Ultimate Customers",
        "source_url": PAGE_URL, "license": "Public domain", "version": VERSION, "year": year, "fetched_at": utc_now_iso(),
        "note": "Full-service (bundled) residential customers only. Price = revenue / kWh sold; bill = revenue / customers / 12.",
        "states": dict(sorted(states.items())),
    })
    log(f"Wrote {OUT_FILE.name}: {year}, {len(states)} states, {sum(len(v) for v in states.values())} utilities")
    return 0


if __name__ == "__main__":
    sys.exit(main())
