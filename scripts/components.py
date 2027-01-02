"""Reusable page pieces: tile map, charts, freshness line and utility names. Standard library only."""
from __future__ import annotations

import json
import re

from common import add_months, esc, fmt_cents, fmt_int, fmt_money, month_name, month_short

# One equal-sized square per state, (row, column). Checked against the real neighbours: NC sits north-west of SC,
# SC east of GA (readers pointed out misplaced Carolinas on an earlier map).
TILES = {
    "AK": (0, 0), "ME": (0, 11), "VT": (1, 10), "NH": (1, 11),
    "WA": (2, 1), "ID": (2, 2), "MT": (2, 3), "ND": (2, 4), "MN": (2, 5), "WI": (2, 6), "MI": (2, 7), "NY": (2, 9), "MA": (2, 10), "RI": (2, 11),
    "OR": (3, 1), "NV": (3, 2), "WY": (3, 3), "SD": (3, 4), "IA": (3, 5), "IL": (3, 6), "IN": (3, 7), "OH": (3, 8), "PA": (3, 9), "NJ": (3, 10), "CT": (3, 11),
    "CA": (4, 1), "UT": (4, 2), "CO": (4, 3), "NE": (4, 4), "MO": (4, 5), "KY": (4, 6), "WV": (4, 7), "VA": (4, 8), "MD": (4, 9), "DE": (4, 10),
    "AZ": (5, 2), "NM": (5, 3), "KS": (5, 4), "AR": (5, 5), "TN": (5, 6), "NC": (5, 7), "DC": (5, 9),
    "OK": (6, 4), "MS": (6, 5), "AL": (6, 6), "GA": (6, 7), "SC": (6, 8),
    "HI": (7, 0), "TX": (7, 4), "LA": (7, 5), "FL": (7, 8),
}
CHANGE_EDGES = (-2, 2, 6, 10)   # percent over a year; the middle step reads "about the same"


def edges(values, step):
    """Four rounded cut points that put about a fifth of the places in each of five classes."""
    v = sorted(values)
    out: list[float] = []
    for i in range(1, 5):
        e = round(v[int(len(v) * i / 5)] / step) * step
        out.append(e if not out or e > out[-1] else out[-1] + step)
    return out


def klass(value, cuts) -> int:
    return 1 + sum(value >= c for c in cuts)


def signed(p, d=1) -> str:
    if round(p, d) == 0:
        return "0%"
    return f"{'+' if p > 0 else ''}{p:.{d}f}%"


def _legend(view, labels) -> str:
    return (f'<ul class="map-legend" data-for="{view}">'
            + "".join(f'<li><i class="{view[0]}{i}"></i>{esc(t)}</li>' for i, t in enumerate(labels, 1)) + "</ul>")


def tilemap(rows, views=("price", "bill", "change"), default="price") -> str:
    """rows: dicts with code, name, url, price, bill, change. Every tile is a plain link, so the map works without JavaScript."""
    have = [r for r in rows if r.get("price") and r["code"] in TILES]
    views = [v for v in views if sum(r.get(v) is not None for r in have) >= 50]
    if len(have) < 50 or not views:
        return ""
    if default not in views:
        default = views[0]
    cuts = {"price": edges([r["price"] for r in have], 1)}
    if "bill" in views:
        cuts["bill"] = edges([r["bill"] for r in have if r.get("bill")], 10)
    cuts["change"] = CHANGE_EDGES
    tiles = []
    for r in sorted(have, key=lambda r: TILES[r["code"]]):
        y, x = TILES[r["code"]]
        cls, vals, words = [], [], []
        if "price" in views:
            cls.append(f'p{klass(r["price"], cuts["price"])}')
            vals.append(f'<span class="v" data-v="price">{r["price"]:.1f}¢</span>')
            words.append(f'{fmt_cents(r["price"])} per kWh')
        if "bill" in views and r.get("bill"):
            cls.append(f'b{klass(r["bill"], cuts["bill"])}')
            vals.append(f'<span class="v" data-v="bill">{fmt_money(r["bill"], 0)}</span>')
            words.append(f'average bill {fmt_money(r["bill"], 0)} a month')
        if "change" in views and r.get("change") is not None:
            cls.append(f'c{klass(r["change"], cuts["change"])}')
            vals.append(f'<span class="v" data-v="change">{signed(r["change"], 0)}</span>')
            words.append(f'{signed(r["change"])} in a year')
        tiles.append(f'<a class="tile {" ".join(cls)}" style="grid-area:{y + 1}/{x + 1}" href="{esc(r["url"])}" '
                     f'aria-label="{esc(r["name"])}: {esc(", ".join(words))}" data-tip="{esc(r["name"])}|{esc("|".join(words))}">'
                     f'<b>{r["code"]}</b>{"".join(vals)}</a>')
    p, names = cuts["price"], {"price": "Price per kWh", "bill": "Average bill", "change": "Change in a year"}
    leg = {"price": [f"Under {p[0]}¢", f"{p[0]} to {p[1]}¢", f"{p[1]} to {p[2]}¢", f"{p[2]} to {p[3]}¢", f"{p[3]}¢ and up"],
           "change": ["Down more than 2%", "Within 2%", "Up 2 to 6%", "Up 6 to 10%", "Up 10% or more"]}
    if "bill" in cuts:
        b = cuts["bill"]
        leg["bill"] = [f"Under ${b[0]}", f"${b[0]} to ${b[1]}", f"${b[1]} to ${b[2]}", f"${b[2]} to ${b[3]}", f"${b[3]} and up"]
    buttons = "".join(f'<button type="button" data-view="{v}" aria-pressed="{"true" if v == default else "false"}">{names[v]}</button>' for v in views)
    bar = f'<div class="map-views" role="group" aria-label="Color the map by" hidden>{buttons}</div>' if len(views) > 1 else ""
    return (f'<figure class="tilemap" data-view="{default}">{bar}<div class="tiles">{"".join(tiles)}</div>'
            f'{"".join(_legend(v, leg[v]) for v in views)}</figure>')


# ---------------------------------------------------------------- charts
def bill_columns_svg(monthly, us_monthly, name, w=440, h=250) -> str:
    """Twelve columns, one per month: the state's average bill, with a tick at the U.S. average for the same month."""
    if len(monthly) < 9:
        return ""
    us = {r["period"]: r["bill"] for r in (us_monthly or [])}
    top = max([r["bill"] for r in monthly] + [us.get(r["period"], 0) for r in monthly])
    L, R, T, B = 8, 8, 26, 30
    pw, ph = w - L - R, h - T - B
    slot = pw / len(monthly)
    bar = min(slot - 6, 26)
    hi = max(monthly, key=lambda r: r["bill"])["period"]

    def Y(v):
        return T + ph * (1 - v / top)
    out = [f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="Column chart: average {esc(name)} electric bill for each of the last {len(monthly)} months. '
           f'The numbers are in the table below.">', f'<line class="axis" x1="{L}" x2="{w - R}" y1="{h - B}" y2="{h - B}"/>']
    for i, r in enumerate(monthly):
        cx = L + slot * (i + 0.5)
        y = Y(r["bill"])
        x0, x1, yb, rad = cx - bar / 2, cx + bar / 2, h - B, 4
        out.append(f'<path class="col" d="M{x0:.1f} {yb}V{y + rad:.1f}q0 -{rad} {rad} -{rad}H{x1 - rad:.1f}q{rad} 0 {rad} {rad}V{yb}z"/>')
        tip = f'{month_name(r["period"])}|{fmt_money(r["bill"], 0)} for {fmt_int(r["kwh"])} kWh'
        if us and r["period"] in us:
            uy = Y(us[r["period"]])
            out.append(f'<line class="us-tick" x1="{x0 - 2:.1f}" x2="{x1 + 2:.1f}" y1="{uy:.1f}" y2="{uy:.1f}"/>')
            tip += f'|U.S. average {fmt_money(us[r["period"]], 0)}'
        if r["period"] == hi:
            top_y = min(y, Y(us[r["period"]])) if r["period"] in us else y
            out.append(f'<text class="label-strong" x="{cx:.1f}" y="{top_y - 6:.1f}" text-anchor="middle">{fmt_money(r["bill"], 0)}</text>')
        out.append(f'<text x="{cx:.1f}" y="{h - 10}" text-anchor="middle">{month_short(r["period"])[0]}</text>')
        out.append(f'<rect class="hit" x="{L + slot * i:.1f}" y="0" width="{slot:.1f}" height="{h - B}" data-tip="{esc(tip)}"/>')
    out.append("</svg>")
    return "".join(out)


def trend_svg(series, us_series=None, name="", label="", w=440, h=250) -> str:
    """Line chart of monthly prices. series = [(period, cents), ...] ascending. Hover or tap shows each month."""
    if len(series) < 2:
        return ""
    periods = sorted({p for p, _ in series} | {p for p, _ in (us_series or [])})
    periods = [p for p in periods if p >= series[0][0]]
    idx = {p: i for i, p in enumerate(periods)}
    vals = [v for _, v in series] + [v for p, v in (us_series or []) if p in idx]
    lo, hi = min(vals), max(vals)
    span = max(hi - lo, 0.5)
    lo, hi = lo - span * 0.12, hi + span * 0.12
    L, R, T, B = 52, 66, 14, 30
    pw, ph = w - L - R, h - T - B
    n = max(len(periods) - 1, 1)

    def X(p):
        return L + pw * idx[p] / n

    def Y(v):
        return T + ph * (1 - (v - lo) / (hi - lo))
    out = [f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="{esc(name)}">']
    for frac in (0, 0.5, 1):
        v = lo + (hi - lo) * frac
        y = Y(v)
        out.append(f'<line class="grid" x1="{L}" x2="{w - R}" y1="{y:.1f}" y2="{y:.1f}"/>'
                   f'<text x="{L - 8}" y="{y + 4:.1f}" text-anchor="end">{v:.1f}¢</text>')
    for p, anchor in ((periods[0], "start"), (periods[len(periods) // 2], "middle"), (periods[-1], "end")):
        out.append(f'<text x="{X(p):.1f}" y="{h - 8}" text-anchor="{anchor}">{month_short(p)}</text>')
    if us_series:
        out.append('<polyline class="series-us" points="' + " ".join(f"{X(p):.1f},{Y(v):.1f}" for p, v in us_series if p in idx) + '"/>')
    out.append('<polyline class="series" points="' + " ".join(f"{X(p):.1f},{Y(v):.1f}" for p, v in series) + '"/>')
    lp, lv = series[-1]
    out.append(f'<circle class="pt" cx="{X(lp):.1f}" cy="{Y(lv):.1f}" r="5"/>'
               f'<text class="label-strong" x="{X(lp) + 9:.1f}" y="{Y(lv) + 4:.1f}">{lv:.2f}¢</text>')
    us_by, step = dict(us_series or []), pw / n
    for p, v in series:
        tip = f"{month_name(p)}|{label + ' ' if label else ''}{v:.2f}¢" + (f"|U.S. average {us_by[p]:.2f}¢" if p in us_by else "")
        out.append(f'<rect class="hit" x="{X(p) - step / 2:.1f}" y="{T}" width="{step:.1f}" height="{ph}" data-tip="{esc(tip)}" data-x="{X(p):.1f}"/>')
    out.append(f'<line class="cross" x1="0" x2="0" y1="{T}" y2="{h - B}"/></svg>')
    return "".join(out)


# ---------------------------------------------------------------- freshness
def loaded_on(S) -> str:
    """'December 26, 2026', the day the newest EIA figures were read; empty for seed data."""
    fa = S.get("fetched_at")
    if not fa:
        return ""
    y, m, d = fa[:10].split("-")
    return f"{month_name(f'{y}-{m}').split()[0]} {int(d)}, {y}"


def freshness(S) -> str:
    """One line under the heading. EIA publishes a month near the end of the second month after it, so the next
    one is due near the end of the third month after the latest (October data in late December, November's in late January)."""
    latest = S["latest_period"]
    day = loaded_on(S)
    if S["mode"] != "live" or not day:
        return f'<p class="fresh">Data: {month_name(latest)}, the latest month loaded.</p>'
    return (f'<p class="fresh"><strong>{month_name(latest)} data</strong>, the newest month EIA has published. Loaded {day}. '
            f'{month_name(add_months(latest, 1))} is due in late {month_name(add_months(latest, 3))}.</p>')


# ---------------------------------------------------------------- utility names
# EIA lists legal names. Where customers know another name, that one is shown first and the legal name after it.
BRANDS = {
    "Ohio Power Co": "AEP Ohio", "Public Service Co of Oklahoma": "PSO", "Oklahoma Gas & Electric Co": "OG&E",
    "Southwestern Electric Power Co": "SWEPCO", "Public Service Co of Colorado": "Xcel Energy", "Northern States Power Co - Minnesota": "Xcel Energy",
    "Northern States Power Co": "Xcel Energy", "Southwestern Public Service Co": "Xcel Energy", "Connecticut Light & Power Co": "Eversource",
    "NSTAR Electric Company": "Eversource", "Public Service Co of NH": "Eversource", "Massachusetts Electric Co": "National Grid",
    "Niagara Mohawk Power Corp.": "National Grid", "The Narragansett Electric Co": "Rhode Island Energy", "Potomac Electric Power Co": "Pepco",
    "Baltimore Gas & Electric Co": "BGE", "Commonwealth Edison Co": "ComEd", "Virginia Electric & Power Co": "Dominion Energy",
    "Public Service Elec & Gas Co": "PSE&G", "Jersey Central Power & Lt Co": "JCP&L", "Nevada Power Co": "NV Energy, southern Nevada",
    "Sierra Pacific Power Co": "NV Energy, northern Nevada", "Long Island Power Authority": "PSEG Long Island", "New York State Elec & Gas Corp": "NYSEG",
    "Rochester Gas & Electric Corp": "RG&E", "Consolidated Edison Co-NY Inc": "Con Edison", "Union Electric Co - (MO)": "Ameren Missouri",
    "Wisconsin Electric Power Co": "We Energies", "Wisconsin Power & Light Co": "Alliant Energy", "Interstate Power and Light Co": "Alliant Energy",
    "Northern Indiana Pub Serv Co": "NIPSCO", "Southern Indiana Gas & Elec Co": "CenterPoint Energy Indiana", "Cleveland Electric Illum Co": "The Illuminating Company",
    "Dayton Power & Light Co": "AES Ohio", "City of San Antonio - (TX)": "CPS Energy", "City of Memphis - (TN)": "MLGW", "City of Chattanooga - (TN)": "EPB",
    "City of Seattle - (WA)": "Seattle City Light", "City of Tacoma - (WA)": "Tacoma Power", "City of Colorado Springs - (CO)": "Colorado Springs Utilities",
    "City of Huntsville - (AL)": "Huntsville Utilities", "City of Lansing - (MI)": "Lansing Board of Water & Light", "City of Eugene - (OR)": "EWEB",
    "ALLETE, Inc.": "Minnesota Power", "Empire District Electric Co": "Liberty", "South Carolina Public Service Authority": "Santee Cooper",
    "Monongahela Power Co": "Mon Power", "Public Service Co of NM": "PNM", "Arizona Public Service Co": "APS", "Salt River Project": "SRP",
    "Southern California Edison Co": "SCE", "Pacific Gas & Electric Co.": "PG&E", "Los Angeles Department of Water & Power": "LADWP",
    "Sacramento Municipal Util Dist": "SMUD", "San Diego Gas & Electric Co": "SDG&E", "Louisville Gas & Electric Co": "LG&E",
    "Florida Power & Light Co": "FPL", "Sumter Electric Coop, Inc": "SECO Energy", "PUD No 1 of Snohomish County - (WA)": "Snohomish PUD",
    "PUD No 1 of Clark County - (WA)": "Clark Public Utilities", "PUD No 1 of Benton County": "Benton PUD",
}
BRANDS_BY_STATE = {("UT", "PacifiCorp"): "Rocky Mountain Power", ("ID", "PacifiCorp"): "Rocky Mountain Power", ("WY", "PacifiCorp"): "Rocky Mountain Power",
                   ("OR", "PacifiCorp"): "Pacific Power", ("WA", "PacifiCorp"): "Pacific Power"}
_WORDS = [(r"\bE M C\b", "EMC"), (r"\bE C C\b", "ECC"), (r"\bE C\b", "EC"), (r"\bR E A\b", "REA"), (r"\bElec\b", "Electric"), (r"\bEl\b(?! Paso)", "Electric"),
          (r"\bCo-op\b", "Cooperative"), (r"\bCoop\b", "Cooperative"), (r"\bCons Cooperative\b", "Consumers Cooperative"), (r"\bAssn\b", "Association"), (r"\bDist\b", "District"), (r"\bDt\b", "District"),
          (r"\bUt\b", "Utility"), (r"\bUtil\b", "Utility"), (r"\bUtils\b", "Utilities"), (r"\bPub Serv\b", "Public Service"), (r"\bComm\b", "Commission"),
          (r"\bLt\b", "Light"), (r"\bIllum\b", "Illuminating"), (r"\bDept\b", "Department"), (r"\bPwr\b", "Power"), (r"\bRrl\b", "Rural"),
          (r"\bMember Corp\b", "Membership Corporation"), (r"\bElectri$", "Electric)"), (r"\bIL\b", "Illinois"), (r"\bNH\b", "New Hampshire"), (r"\bNM\b", "New Mexico"),
          (r"\bCo-NY$", "Company of New York"), (r"\bCo(?= (?:of|-) )", "Company")]


def legal_name(raw: str) -> str:
    """Spells out EIA's abbreviations and drops 'Inc', 'LLC' and the '- (OH)' state tags."""
    n = re.sub(r"\s*-\s*\([A-Z]{2}\)\s*$", "", raw.strip())
    n = re.sub(r",?\s+(Inc|LLC|L\.L\.C|Ltd)\.?$", "", n)
    for pat, rep in _WORDS:
        n = re.sub(pat, rep, n)
    return re.sub(r"\bCo\.?$", "Company", re.sub(r"\bCorp\.?$", "Corporation", n)).strip(" ,")


def utility_name(raw: str, state: str) -> tuple[str, str]:
    """(name customers know, legal name or '') for one EIA-861 row."""
    legal = legal_name(raw)
    brand = BRANDS_BY_STATE.get((state, raw)) or BRANDS.get(raw)
    return (brand, legal) if brand and brand != legal else (legal, "")


def checker_data(S, codes=None) -> dict:
    """Monthly average bill and kWh per place for the bill check. codes=None means every state plus the U.S."""
    us = S["us"]
    months = [r["period"] for r in us["monthly"]]
    out = {}
    for s in [us] + S["states"]:
        if codes is not None and s["code"] not in codes:
            continue
        by = {r["period"]: r for r in s["monthly"]}
        if len([m for m in months if m in by]) < 12:
            continue
        out[s["code"]] = {"n": s["name"], "u": s.get("slug", ""), "y": round(s["change_pct"], 1) if s["change_pct"] is not None else None,
                          "b": [round(by[m]["bill"], 1) for m in months], "k": [round(by[m]["kwh"]) for m in months]}
    return {"months": months, "latest": S["latest_period"], "places": out}


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")


# ---------------------------------------------------------------- price x usage = bill, every state
def equation_table(S, state_url) -> str:
    """Every state as price x electricity used = bill, with a plain bar under each number. Drawn here at the 12-month
    averages; site.js switches it to the month on the visitor's bill and adds a row for their own home."""
    us = S["us"]
    places = [us] + [s for s in S["states"] if len(s["monthly"]) >= 12]
    if S["mode"] != "live" or len(places) < 51 or len(us["monthly"]) < 12:
        return ""
    top = {"price_12m": max(p["price_12m"] for p in places), "avg_kwh": max(p["avg_kwh"] for p in places), "avg_bill": max(p["avg_bill"] for p in places)}
    show = {"price_12m": lambda v: f"{v:.1f}¢", "avg_kwh": fmt_int, "avg_bill": lambda v: fmt_money(v, 0)}
    rows = []
    for p in sorted(places, key=lambda p: -p["price_12m"]):
        name = "U.S. average" if p["code"] == "US" else p["name"]
        label = esc(name) if p["code"] == "US" else f'<a href="{esc(state_url(p))}">{esc(name)}</a>'
        cells = "".join(f'<td data-v="{p[k]:.3f}"><span>{show[k](p[k])}</span><i style="width:{p[k] / top[k] * 100:.1f}%"></i></td>' for k in show)
        rows.append(f'<tr data-c="{p["code"]}"{" class=us-row" if p["code"] == "US" else ""}><td data-v="{esc(name)}">{label}</td>{cells}</tr>')
    return ('<h2 id="chart">See your home next to every state</h2><p>Price × electricity used = bill. Two states can have the same bill for opposite reasons: one pays a high price, '
            'the other uses a lot. Type your bill and kWh above and your home joins the list.</p>'
            '<p class="eq-rank" data-eq-rank hidden></p>'
            f'<p class="eq-when" data-eq-when>Average home, 12 months to {month_name(S["latest_period"])}</p>'
            '<div class="table-wrap tall eq-box" tabindex="0" role="region" aria-label="Price, electricity used and bill in every state" data-eq-box><table class="data eq" data-sortable data-eq>'
            '<thead><tr>'
            '<th data-sort="text"><button type="button">State</button></th><th data-sort="num" aria-sort="descending"><button type="button">Price</button></th>'
            '<th data-sort="num"><button type="button">kWh used</button></th><th data-sort="num"><button type="button">Bill</button></th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>'
            '<p class="small muted">Price is per kWh and includes delivery and fixed charges. Select a heading to sort.</p>')

# Our own drawing for the solar kits card. Affiliate programs usually forbid copying pictures from their site.
SOLAR_HOUSE = (
    '<svg class="partner-art" viewBox="0 0 320 180" preserveAspectRatio="xMidYMax slice" aria-hidden="true" focusable="false">'
    '<rect width="320" height="180" fill="#CFE3F5"/><circle cx="52" cy="44" r="30" fill="#FBE08A"/><circle cx="52" cy="44" r="19" fill="#F4C21B"/>'
    '<path d="M0 142c46-18 92-16 150-6s120 2 170-12v56H0z" fill="#9CC7A4"/><path d="M0 158h320v22H0z" fill="#6FA97C"/>'
    '<path d="M70 108h134v52H70z" fill="#FFFFFF"/><path d="M204 108l34-58 34 58v52h-68z" fill="#E4EAF0"/>'
    '<path d="M222 122h32v38h-32z" fill="#1F5FA8"/><circle cx="248" cy="142" r="1.8" fill="#F4C21B"/>'
    '<path d="M86 122h28v22H86zM140 122h28v22h-28z" fill="#F9DB6D"/><path d="M100 122v22M154 122v22M86 133h28M140 133h28" stroke="#FFFFFF" stroke-width="2"/>'
    '<path d="M98 46h142l-36 64H60z" fill="#3A4756"/><path d="M240 46l37 63-7 4-31-53-32 53-4-3z" fill="#1D2733"/>'
    '<g transform="matrix(1 0 -.594 1 98 48)"><g fill="#143B66"><rect x="13" y="6" width="26.5" height="22" rx="1.2"/><rect x="42.5" y="6" width="26.5" height="22" rx="1.2"/><rect x="72" y="6" width="26.5" height="22" rx="1.2"/><rect x="101.5" y="6" width="26.5" height="22" rx="1.2"/><rect x="13" y="31" width="26.5" height="22" rx="1.2"/><rect x="42.5" y="31" width="26.5" height="22" rx="1.2"/><rect x="72" y="31" width="26.5" height="22" rx="1.2"/><rect x="101.5" y="31" width="26.5" height="22" rx="1.2"/></g>'
    '<path d="M21.8 6v22M30.7 6v22M51.3 6v22M60.2 6v22M80.8 6v22M89.7 6v22M110.3 6v22M119.2 6v22M21.8 31v22M30.7 31v22M51.3 31v22M60.2 31v22M80.8 31v22M89.7 31v22M110.3 31v22M119.2 31v22M13 17h26.5M42.5 17h26.5M72 17h26.5M101.5 17h26.5M13 42h26.5M42.5 42h26.5M72 42h26.5M101.5 42h26.5" stroke="#4F86BF" stroke-width=".8" fill="none"/>'
    '<path d="M13 28L39.5 6h-12L13 18zM72 53l26.500-22h-12L72 43z" fill="#FFFFFF" opacity=".22"/></g></svg>')
