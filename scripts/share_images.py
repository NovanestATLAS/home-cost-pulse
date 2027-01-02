"""Social share images (Open Graph 1200×630) and Pinterest pins (1000×1500).

Generated at build time with matplotlib when it is installed (the GitHub workflow installs it).
If matplotlib is missing the site still builds; pages simply have no og:image.
"""
from __future__ import annotations

from pathlib import Path

from common import add_months, fmt_int, fmt_money, month_name
from components import CHANGE_EDGES, TILES, klass, signed

INK, PAPER, VOLT, MUTED, WIRE, LOW, HIGH = "#1D2733", "#F2F4F3", "#F4C21B", "#4A5664", "#1F5FA8", "#1D7357", "#B3261E"


def available() -> bool:
    try:
        import matplotlib  # noqa: F401
        return True
    except ImportError:
        return False


class Canvas:
    """Tiny pixel-coordinate helper over a matplotlib figure (origin at top left)."""

    def __init__(self, w: int, h: int):
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.patches import FancyBboxPatch, Rectangle
        self.plt, self.Rect, self.Fancy = plt, Rectangle, FancyBboxPatch
        self.w, self.h = w, h
        self.fig = plt.figure(figsize=(w / 100, h / 100), dpi=100)
        self.fig.patch.set_facecolor(PAPER)

    def _fx(self, x): return x / self.w
    def _fy(self, y): return 1 - y / self.h

    def rect(self, x, y, w, h, color, rounded=0.0):
        if rounded:
            p = self.Fancy((self._fx(x), self._fy(y + h)), w / self.w, h / self.h,
                           boxstyle=f"round,pad=0,rounding_size={rounded / self.w}",
                           transform=self.fig.transFigure, facecolor=color, edgecolor="none")
        else:
            p = self.Rect((self._fx(x), self._fy(y + h)), w / self.w, h / self.h,
                          transform=self.fig.transFigure, facecolor=color, edgecolor="none")
        self.fig.add_artist(p)

    def text(self, x, y, s, size, color=INK, weight="normal", ha="left", va="top"):
        self.fig.text(self._fx(x), self._fy(y), s, fontsize=size * 0.72, color=color, weight=weight,
                      ha=ha, va=va, family="DejaVu Sans")

    def save(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.fig.savefig(path, dpi=100, facecolor=PAPER)
        self.plt.close(self.fig)


def _meter_cells(c: Canvas, x, y, price, cell_w, cell_h, size):
    """Draw price digits; digits after the decimal point get the yellow cells."""
    s = f"{price:.2f}"
    cx, after = x, False
    for ch in s:
        if ch == ".":
            c.text(cx + 4, y + cell_h, ".", size, INK, "bold", va="bottom")
            cx += int(cell_w * 0.35)
            after = True
            continue
        c.rect(cx, y, cell_w, cell_h, VOLT if after else INK, rounded=6)
        c.text(cx + cell_w / 2, y + cell_h / 2 + 2, ch, size, INK if after else "#FFFFFF", "bold", ha="center", va="center")
        cx += cell_w + 8
    return cx


def _header(c: Canvas, site: str, domain: str):
    c.rect(0, 0, c.w, 64, INK)
    c.rect(28, 20, 24, 24, VOLT, rounded=5)
    c.text(64, 32, site, 26, "#FFFFFF", "bold", va="center")
    c.text(c.w - 28, 32, domain, 20, "#DCE3EA", ha="right", va="center")


def state_og(c_path: Path, s: dict, us: dict, site: str, domain: str):
    c = Canvas(1200, 630)
    _header(c, site, domain)
    c.text(60, 108, f"{s['name']} electricity price", 50, INK, "bold")
    end = _meter_cells(c, 60, 196, s["price"], 92, 132, 84)
    c.text(end + 16, 312, "¢ per kWh", 34, MUTED, "bold", va="bottom")
    vs = s.get("vs_us_pct")
    line = f"{month_name(s['period'])}. "
    if vs is not None:
        line += f"{abs(vs):.0f}% {'below' if vs < 0 else 'above'} the U.S. average of {us['price']:.2f}¢."
    c.text(60, 372, line, 28, INK)
    if s.get("avg_bill"):
        c.text(60, 422, f"Average home: {fmt_int(s['avg_kwh'])} kWh and {fmt_money(s['avg_bill'], 0)} a month ({s['usage_basis']}).", 26, MUTED)
    c.text(60, 580, "Source: U.S. Energy Information Administration", 22, MUTED)
    c.save(c_path)


def state_pin(c_path: Path, s: dict, site: str, domain: str):
    c = Canvas(1000, 1500)
    _header(c, site, domain)
    c.text(70, 130, "What electricity costs", 58, INK, "bold")
    c.text(70, 205, f"in {s['name']}", 58, INK, "bold")
    end = _meter_cells(c, 70, 320, s["price"], 104, 150, 96)
    c.text(end + 14, 470, "¢/kWh", 38, MUTED, "bold", va="bottom")
    c.text(70, 520, month_name(s["period"]), 30, MUTED)
    p = s["price"] / 100
    rows = [
        ("1,000 kWh", 1000 * p),
        ("Central AC, 8 h a day for a month", 840 * p),
        ("Space heater, 8 h a day for a month", 360 * p),
        ("1,000 miles in an EV", 317.46 * p),
        ("Electric dryer, 12 loads", 36 * p),
    ]
    y = 640
    for label, cost in rows:
        c.rect(70, y + 70, 860, 2, "#C9D1D8")
        c.text(70, y + 18, label, 30, INK)
        c.text(930, y + 18, fmt_money(cost), 34, INK, "bold", ha="right")
        y += 104
    c.text(70, 1300, "Estimates at the state's average residential price.", 24, MUTED)
    c.text(70, 1340, "Source: U.S. Energy Information Administration.", 24, MUTED)
    c.rect(0, 1410, 1000, 90, VOLT)
    c.text(500, 1455, f"Check your bill: {domain}", 34, INK, "bold", ha="center", va="center")
    c.save(c_path)


def simple_og(c_path: Path, title: str, subtitle: str, site: str, domain: str, price: float | None = None):
    c = Canvas(1200, 630)
    _header(c, site, domain)
    c.text(60, 120, title, 54, INK, "bold")
    c.text(60, 200, subtitle, 30, MUTED)
    if price:
        end = _meter_cells(c, 60, 300, price, 84, 120, 76)
        c.text(end + 14, 404, "¢ per kWh, U.S. average", 30, MUTED, "bold", va="bottom")
    c.save(c_path)


CHANGE_COLORS = ("#8DB6DC", "#DDE2E6", "#F4D2BC", "#E29A70", "#B04A1D")


def change_map(c_path: Path, changes: dict[str, float], period: str, us_change: float | None, site: str, domain: str):
    """Tile map of the one-year price change, for the monthly report and anyone who wants to reuse it."""
    c = Canvas(1200, 630)
    _header(c, site, domain)
    c.text(60, 92, "Electricity prices: change in a year", 42, INK, "bold")
    line = f"Average home price per kWh, {month_name(period)} against {month_name(add_months(period, -12))}."
    if us_change is not None:
        line += f" U.S.: {signed(us_change)}."
    c.text(60, 150, line, 23, MUTED)
    size, gap, x0, y0 = 46, 4, 60, 188
    for code, (row, col) in TILES.items():
        if code not in changes:
            continue
        k = klass(changes[code], CHANGE_EDGES)
        x, y = x0 + col * (size * 1.16 + gap), y0 + row * (size + gap)
        ink = "#FFFFFF" if k == 5 else INK
        c.rect(x, y, size * 1.16, size, CHANGE_COLORS[k - 1])
        c.text(x + size * 0.58, y + 15, code, 16, ink, "bold", ha="center", va="center")
        c.text(x + size * 0.58, y + 32, signed(changes[code], 0), 14, ink, ha="center", va="center")
    lx = 830
    for i, lbl in enumerate(("Down more than 2%", "Within 2%", "Up 2 to 6%", "Up 6 to 10%", "Up 10% or more")):
        c.rect(lx, 206 + i * 40, 28, 28, CHANGE_COLORS[i])
        c.text(lx + 42, 220 + i * 40, lbl, 22, INK, va="center")
    ups = sorted(changes.items(), key=lambda kv: -kv[1])[:3]
    c.text(lx, 424, "Biggest rises", 22, INK, "bold")
    for i, (code, ch) in enumerate(ups):
        c.text(lx, 456 + i * 30, f"{NAMES.get(code, code)}  {signed(ch)}", 21, INK)
    c.text(60, 608, "Source: U.S. Energy Information Administration", 18, MUTED, va="center")
    c.save(c_path)


NAMES: dict[str, str] = {}


def report_maps(dist: Path, S: dict, eia: dict | None, site: str, domain: str) -> dict[str, str]:
    """One map for each of the six newest months (the months that have a report page)."""
    if S["mode"] != "live" or not eia:
        return {}
    NAMES.update({s["code"]: s["name"] for s in S["states"]})
    out = {}
    for i in range(6):
        m = add_months(S["latest_period"], -i)
        ch = {}
        for code, rows in eia["states"].items():
            by = {r["period"]: r["price"] for r in rows}
            if by.get(m) and by.get(add_months(m, -12)):
                ch[code] = (by[m] - by[add_months(m, -12)]) / by[add_months(m, -12)] * 100
        us = ch.pop("US", None)
        if len(ch) < 50:
            continue
        change_map(dist / "og" / f"electricity-price-change-{m}.png", ch, m, us, site, domain)
        out[f"map:{m}"] = f"/og/electricity-price-change-{m}.png"
    return out


def generate(dist: Path, S: dict, calcs: list[dict], cfg: dict, eia: dict | None = None) -> dict[str, str]:
    """Writes images into dist/og and dist/pins. Returns page-key -> URL path of its og image."""
    site = cfg.get("site_name", "Home Cost Pulse")
    domain = cfg.get("site_url", "").replace("https://", "").replace("http://", "").rstrip("/") or "homecostpulse.com"
    us = S["us"]
    out: dict[str, str] = {}
    simple_og(dist / "og" / "home.png", "What electricity costs where you live",
              f"Official prices for 50 states and D.C., {month_name(S['latest_period'])}", site, domain, us["price"])
    out["home"] = "/og/home.png"
    simple_og(dist / "og" / "rates.png", "Electricity rates by state",
              f"Average residential price, {month_name(S['latest_period'])}", site, domain, us["price"])
    out["rates"] = "/og/rates.png"
    simple_og(dist / "og" / "default.png", site, "Electricity rates by state and home cost calculators", site, domain)
    out["default"] = "/og/default.png"
    for s in S["states"]:
        if not s.get("price"):
            continue
        state_og(dist / "og" / f"{s['slug']}.png", s, us, site, domain)
        state_pin(dist / "pins" / f"{s['slug']}.png", s, site, domain)
        out[f"state:{s['code']}"] = f"/og/{s['slug']}.png"
    for calc in calcs:
        simple_og(dist / "og" / f"calc-{calc['id']}.png", calc["h1"], calc["short"], site, domain)
        out[f"calc:{calc['id']}"] = f"/og/calc-{calc['id']}.png"
    simple_og(dist / "og" / "bill-check.png", "Is your electric bill too high?", "Compare it with the average home in your state, same month", site, domain)
    out["check"] = "/og/bill-check.png"
    simple_og(dist / "og" / "appliances.png", "What appliances cost to run", "At your state's electricity price", site, domain, us["price"])
    out["appliances"] = "/og/appliances.png"
    out.update(report_maps(dist, S, eia, site, domain))
    return out
