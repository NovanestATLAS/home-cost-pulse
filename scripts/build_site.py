#!/usr/bin/env python3
"""Build the whole static site into dist/.

  python3 scripts/build_site.py            # normal build
  SITE_URL=https://example.com python3 scripts/build_site.py

Standard library only. If matplotlib is installed, share images are generated too.
If Node.js is installed, each calculator page gets a worked example computed by
assets/calc-core.js (the same code the browser runs).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(__file__))
import share_images  # noqa: E402
import summaries  # noqa: E402
from components import SOLAR_HOUSE, bill_columns_svg, freshness, signed, tilemap, trend_svg, utility_name  # noqa: E402
from extra_pages import APPLIANCES, CHECK_PAGE, DATA_PAGE, EIA_TABLE, ExtraPages  # noqa: E402
from common import (ASSETS_DIR, CONTENT_DIR, DATA_DIR, DIST_DIR, ROOT, SEED_FILE, SOLAR_FILE, add_months,  # noqa: E402
                    esc, fmt_cents, fmt_int, fmt_money, load_config, load_eia, load_json, load_states_meta, log,
                    month_name, month_short, ordinal, today)

EVERYDAY = [
    ("1,000 kWh", 1000, "a round reference amount"),
    ("Central air conditioner", 840, "3.5 kW running 8 hours a day for 30 days"),
    ("Space heater", 360, "1.5 kW running 8 hours a day for 30 days"),
    ("Electric car, 1,000 miles", 317.46, "3.5 miles per kWh with 10% charging losses"),
    ("Electric clothes dryer", 36, "3 kW, twelve one-hour loads"),
    ("LED TV", 15, "100 W for 5 hours a day for 30 days"),
]

# EV assumptions, the same ones as the "Electric car, 1,000 miles" row above and the EV calculator's defaults.
EV_MI_PER_KWH, EV_LOSS = 3.5, 0.10
EV_KWH_PER_100 = 100 / EV_MI_PER_KWH / (1 - EV_LOSS)
GAS_MPG = 30   # the EV calculator's default gas car

BILL_PAGE = "/average-electric-bill/"
EV_PAGE = "/ev-charging-cost-by-state/"

LOGO_SVG = ('<svg viewBox="0 0 32 32" aria-hidden="true"><rect width="32" height="32" rx="7" fill="#2B3846"/>'
            '<path d="M7 21a9 9 0 0 1 18 0" fill="none" stroke="#F4C21B" stroke-width="3" stroke-linecap="round"/>'
            '<path d="M16 21l5-7" stroke="#fff" stroke-width="2.5" stroke-linecap="round"/>'
            '<circle cx="16" cy="21" r="2.2" fill="#fff"/></svg>')


# ---------------------------------------------------------------- helpers
def pct_phrase(p, below="below", above="above", same="about the same as"):
    if p is None:
        return ""
    if abs(p) < 1:
        return same
    return f"{abs(p):.0f}% {below if p < 0 else above}"


def change_phrase(p):
    if p is None:
        return ""
    if abs(p) < 0.05:
        return "unchanged"
    return f"{'up' if p > 0 else 'down'} {abs(p):.1f}%"


def rank_phrase(rank, n):
    if rank == 1:
        return "the lowest price of all"
    if rank == n:
        return "the highest price of all"
    if rank <= (n + 1) // 2:
        return f"the {ordinal(rank)} lowest"
    return f"the {ordinal(n - rank + 1)} highest"


def bill_rank_phrase(rank, n):
    if rank == 1:
        return "the lowest of the 50 states and D.C."
    if rank == n:
        return "the highest of the 50 states and D.C."
    if rank <= (n + 1) // 2:
        return f"the {ordinal(rank)} lowest of the 50 states and D.C."
    return f"the {ordinal(n - rank + 1)} highest of the 50 states and D.C."


def days_in(period: str) -> int:
    """'2026-09' -> 30."""
    import calendar
    y, m = (int(x) for x in period.split("-")[:2])
    return calendar.monthrange(y, m)[1]


def kwh_day(kwh: float, monthly: bool = True) -> str:
    """Average daily use, one decimal: a monthly figure is spread over 365/12 days."""
    v = kwh * 12 / 365 if monthly else kwh
    return f"{v:,.1f}"


def faq_html(items, heading) -> str:
    return (f'<h2 id="questions">{esc(heading)}</h2><div class="faq">'
            + "".join(f"<details><summary>{esc(q)}</summary><p>{esc(a)}</p></details>" for q, a in items) + "</div>")


def faq_ld(items) -> dict:
    return {"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
        {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in items]}


def jsonld(obj) -> str:
    return '<script type="application/ld+json">' + json.dumps(obj, ensure_ascii=False).replace("</", "<\\/") + "</script>"


def meter(price, unit="¢ per kWh", small=False, label=None):
    s = f"{price:.2f}"
    whole, dec = s.split(".")
    cells = "".join(f'<span class="d">{ch}</span>' for ch in whole)
    cells += '<span class="sep">.</span>' + "".join(f'<span class="d dec">{ch}</span>' for ch in dec)
    aria = esc(label or f"{s} cents per kilowatt-hour")
    return (f'<div class="meter{" meter-sm" if small else ""}" role="img" aria-label="{aria}">'
            f'<span class="meter-digits" aria-hidden="true">{cells}</span>'
            f'<span class="meter-unit" aria-hidden="true">{esc(unit)}</span></div>')


def lines_html(r: dict) -> str:
    h = '<dl class="lines">' + "".join(f'<div class="line"><dt>{esc(a)}</dt><dd>{esc(b)}</dd></div>' for a, b in r["lines"]) + "</dl>"
    h += f'<p class="total"><span>{esc(r["total"][0])}</span><strong>{esc(r["total"][1])}</strong></p>'
    if r.get("extra"):
        h += '<dl class="lines extra">' + "".join(f'<div class="line"><dt>{esc(a)}</dt><dd>{esc(b)}</dd></div>' for a, b in r["extra"]) + "</dl>"
    h += "".join(f'<p class="note">{esc(n)}</p>' for n in r.get("notes", []))
    return h


# ---------------------------------------------------------------- site
class Site(ExtraPages):
    def __init__(self, cfg, S, calcs):
        self.cfg, self.S, self.calcs = cfg, S, calcs
        self.pages: list[tuple[str, str, float]] = []
        self.og: dict[str, str] = {}
        self.examples: dict = {}
        self.v = {}
        self.build_date = today().isoformat()
        # Date of the last hand-made change to texts and calculators. Used as <lastmod> for pages that do not
        # depend on EIA data, so the sitemap does not claim that every page changes every week.
        self.content_date = str(cfg.get("content_updated") or self.build_date)
        self.pages_date = str(cfg.get("pages_updated") or self.content_date)
        self.choice = (load_json(DATA_DIR / "electric_choice.json", {}) or {}).get("states", {})
        self.utils = load_json(DATA_DIR / "eia861_utilities.json", {}) or {}
        # Hand-written additions for single state pages (content/state_notes.json), e.g. Texas retail choice.
        self.notes = (load_json(CONTENT_DIR / "state_notes.json", {}) or {}).get("states", {})
        self.guides: list[tuple[str, str]] = []
        self.has_bill_page = self.has_ev_page = False   # set in main() once those pages are built

    faq_block = staticmethod(faq_html)
    faq_ld = staticmethod(faq_ld)

    def map_rows(self, prices=None):
        """Tile map input. prices: {code: (price, change)} for a past month; default is the latest data."""
        return [{"code": s["code"], "name": s["name"], "url": self.state_url(s),
                 "price": prices[s["code"]][0] if prices else s["price"], "bill": None if prices else s["avg_bill"],
                 "change": prices[s["code"]][1] if prices else s["change_pct"]}
                for s in self.S["states"] if (not prices or s["code"] in prices)]

    def compare_list(self, skip=None) -> str:
        """Links to the all-state comparison pages that exist in this build."""
        items = [(BILL_PAGE, self.has_bill_page, "Average electric bill by state", "Every state ranked by its monthly bill, with usage."),
                 (EV_PAGE, self.has_ev_page, "Cost to charge an electric car by state", "Home charging cost per 100 miles, per month and per year."),
                 ("/electricity-rates/", True, "Electricity rates by state", "All 50 states and D.C. ranked by price per kWh.")]
        lis = "".join(f'<li><a href="{self.url(p)}">{esc(t)}</a><span>{esc(d)}</span></li>' for p, ok, t, d in items if ok and p != skip)
        return f'<ul class="calc-list">{lis}</ul>' if lis else ""

    # urls
    def url(self, path: str) -> str:
        return self.cfg["base_path"] + path

    def abs(self, path: str) -> str:
        return self.cfg["site_url"] + path

    def state_url(self, s) -> str:
        return self.url(f"/electricity-rates/{s['slug']}/")

    # output
    def write(self, path: str, html: str, priority: float = 0.6, lastmod: str | None = None, sitemap=True):
        target = DIST_DIR / "404.html" if path == "/404.html" else DIST_DIR / path.strip("/") / "index.html"
        if path == "/":
            target = DIST_DIR / "index.html"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(html, encoding="utf-8")
        if sitemap:
            self.pages.append((path, lastmod or self.build_date, priority))

    def copy_assets(self):
        out = DIST_DIR / "assets"
        out.mkdir(parents=True, exist_ok=True)
        for f in ASSETS_DIR.iterdir():
            if f.is_file():
                shutil.copy2(f, out / f.name)
                self.v[f.name] = hashlib.sha1(f.read_bytes()).hexdigest()[:10]
        shutil.copytree(ASSETS_DIR / "fonts", out / "fonts")   # self-hosted: no request to Google Fonts
        shutil.copy2(ASSETS_DIR / "favicon.svg", DIST_DIR / "favicon.svg")
        # Installable web app: the service worker must sit at the site root to cover every page.
        shutil.copy2(ASSETS_DIR / "sw.js", DIST_DIR / "sw.js")
        shutil.copy2(ASSETS_DIR / "apple-touch-icon.png", DIST_DIR / "apple-touch-icon.png")
        cfg = self.cfg
        manifest = {
            "id": self.url("/"), "name": cfg["site_name"], "short_name": cfg["site_name"],
            "description": cfg.get("tagline", ""), "lang": cfg.get("language", "en-US"),
            "start_url": self.url("/") + "?utm_source=app&utm_medium=pwa", "scope": self.url("/"),
            "display": "standalone", "background_color": "#1D2733", "theme_color": "#1D2733",
            "categories": ["utilities", "finance"],
            "icons": [{"src": self.url("/assets/icon-192.png"), "sizes": "192x192", "type": "image/png"},
                      {"src": self.url("/assets/icon-512.png"), "sizes": "512x512", "type": "image/png"},
                      {"src": self.url("/assets/icon-maskable-512.png"), "sizes": "512x512", "type": "image/png", "purpose": "maskable"}],
        }
        (DIST_DIR / "manifest.webmanifest").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    def asset(self, name: str) -> str:
        return self.url(f"/assets/{name}?v={self.v.get(name, '1')}")

    # pieces
    def ad(self, slot: str) -> str:
        code = (self.cfg.get("ads", {}).get("slots", {}) or {}).get(slot, "")
        return f'<div class="ad-slot">{code}</div>' if code.strip() else ""

    def partner(self, key: str, state=None, page: str = "solar-calculator") -> str:
        """A labeled partner (affiliate) button. Hidden until its url is filled in site.config.json."""
        P = self.cfg.get("partners", {}) or {}
        item = P.get(key) or {}
        url = ""
        if state:
            url = ((item.get("state_urls") or {}).get(state["code"]) or "").strip()
        url = url or (item.get("url") or "").strip()
        if not url.startswith("https://"):
            return ""
        url = url.replace("{page}", f'state-{state["code"].lower()}' if state else page)
        label = (item.get("label") or "See offers").replace("{state}", state["name"] if state else "your state")
        note = item.get("note") or P.get("disclosure") or "affiliate link, we may earn a commission"
        link = f'<a class="btn" href="{esc(url)}" target="_blank" rel="sponsored nofollow noopener">{esc(label)}</a>'
        if item.get("title"):
            return (f'<aside class="partner partner-card">{SOLAR_HOUSE}<div class="partner-body"><p class="partner-title">{esc(item["title"])}</p>'
                    f'<p class="partner-text">{esc(item.get("text") or "")}</p>{link}<p class="partner-note">{esc(note)}</p></div></aside>')
        return f'<aside class="partner">{link}<p class="partner-note">{esc(note)}</p></aside>'

    def has_partners(self) -> bool:
        P = self.cfg.get("partners", {}) or {}
        for item in P.values():
            if isinstance(item, dict) and ((item.get("url") or "").startswith("https://")
                                           or any((u or "").startswith("https://") for u in (item.get("state_urls") or {}).values())):
                return True
        return False

    def note_vars(self, s) -> dict:
        """Values the state notes can use. Escaped, since most notes are HTML."""
        return {"name": esc(s["name"]), "price": fmt_cents(s["price"]), "month": month_name(s["period"]),
                "avg_kwh": fmt_int(s["avg_kwh"]) if s["avg_kwh"] else "", "usage_basis": esc(self.basis_words(s["usage_basis"])),
                "year": str(self.utils.get("year") or ""), "us_price": fmt_cents(self.S["us"]["price"])}

    def note(self, s, key, default=None):
        return (self.notes.get(s["code"]) or {}).get(key, default)

    def fill(self, s, text: str) -> str:
        return text.format_map(self.note_vars(s))

    def note_sections(self, s) -> str:
        """State-specific sections; when the note says so they replace the generic supplier-choice block."""
        out = []
        for sec in self.note(s, "sections", []) or []:
            sid = f' id="{esc(sec["id"])}"' if sec.get("id") else ""
            out.append(f'<h2{sid}>{self.fill(s, sec["h2"])}</h2>{self.fill(s, sec["html"])}')
        if out and self.note(s, "replace_choice") and s["code"] in self.choice:
            out.append(self.partner("electricity_plans", s))
        return "".join(out)

    def choice_block(self, s) -> str:
        """States where homes can pick their electricity supplier: what that means and the regulator's own site."""
        c = self.choice.get(s["code"])
        if not c or self.note(s, "replace_choice"):
            return ""
        name, price = esc(s["name"]), fmt_cents(s["price"])
        link = f'<a href="{esc(c["url"])}" rel="noopener">{esc(c["site"])}</a>'
        if c["kind"] == "required":
            first = (f"In most of {name}, you have to. Homes in the areas open to competition must pick a retail electricity provider. "
                     "Areas served by city-owned utilities or electric cooperatives, such as Austin and San Antonio, have a single provider.")
        else:
            first = (f"Yes. {name} lets most homes buy the supply part of their electricity from a competing supplier "
                     "instead of the utility's default rate. Your local utility still delivers the power and sends the bill.")
        return (f'<h2 id="supplier">Can you choose your electricity supplier in {name}?</h2><p>{first}</p>'
                f'<p>Only the supply charge changes when you switch. The {price} average on this page covers supply and delivery together, for all homes. '
                f'Compare current offers on {link}, run by the {esc(c["by"])}. Before you sign, check the contract length, any monthly or '
                f'cancellation fee, and the rate after a fixed term ends.</p>{self.partner("electricity_plans", s)}')

    def crumbs(self, items) -> str:
        out = []
        for label, path in items:
            out.append(f'<a href="{self.url(path)}">{esc(label)}</a>' if path else f'<span aria-current="page">{esc(label)}</span>')
        return '<nav class="crumbs" aria-label="Breadcrumb">' + '<span aria-hidden="true">/</span>'.join(out) + "</nav>"

    def crumbs_ld(self, items):
        return {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": i, "name": label, **({"item": self.abs(path)} if path else {})}
            for i, (label, path) in enumerate(items, 1)]}

    def layout(self, *, path, title, description, body, crumbs=None, ld=None, og_key=None, scripts=(),
               data_json=None, og_type="website", nav=None):
        cfg = self.cfg
        canonical = self.abs(path)
        head = [
            '<meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            f"<title>{esc(title)}</title>",
            f'<meta name="description" content="{esc(description)}">',
            f'<link rel="canonical" href="{esc(canonical)}">' if path != "/404.html" else '<meta name="robots" content="noindex">',
            f'<meta property="og:type" content="{og_type}">',
            f'<meta property="og:site_name" content="{esc(cfg["site_name"])}">',
            f'<meta property="og:title" content="{esc(title)}">',
            f'<meta property="og:description" content="{esc(description)}">',
            f'<meta property="og:url" content="{esc(canonical)}">',
            '<meta name="theme-color" content="#1D2733">',
            f'<link rel="icon" href="{self.url("/favicon.svg")}" type="image/svg+xml">',
            f'<link rel="apple-touch-icon" href="{self.url("/apple-touch-icon.png")}">',
            f'<link rel="manifest" href="{self.url("/manifest.webmanifest")}">',
            f'<link rel="preload" href="{self.url("/assets/fonts/public-sans-var.woff2")}" as="font" type="font/woff2" crossorigin>',
            f'<link rel="preload" href="{self.url("/assets/fonts/barlow-condensed-600.woff2")}" as="font" type="font/woff2" crossorigin>',
            f'<link rel="stylesheet" href="{self.asset("style.css")}">',
        ]
        og = (self.og.get(og_key) if og_key else None) or self.og.get("default")
        if og:
            head += [f'<meta property="og:image" content="{esc(self.abs(og))}">',
                     '<meta property="og:image:width" content="1200">', '<meta property="og:image:height" content="630">',
                     '<meta name="twitter:card" content="summary_large_image">']
        for key, name in (("google_site_verification", "google-site-verification"),
                          ("bing_site_verification", "msvalidate.01"), ("pinterest_domain_verify", "p:domain_verify")):
            if cfg.get(key):
                head.append(f'<meta name="{name}" content="{esc(cfg[key])}">')
        for tag in (cfg.get("site_verification", {}).get("meta_tags") or []):
            tag = str(tag).strip()
            if re.fullmatch(r"<meta\s[^<>]*>", tag, re.I):          # only a single <meta ...> tag is accepted
                head.append(tag)
        if cfg.get("ads", {}).get("head_html", "").strip():
            head.append(cfg["ads"]["head_html"])
        an = cfg.get("analytics", {})
        if an.get("ga4_id"):
            g = esc(an["ga4_id"])
            head.append(f'<script async src="https://www.googletagmanager.com/gtag/js?id={g}"></script>'
                        f"<script>window.dataLayer=window.dataLayer||[];function gtag(){{dataLayer.push(arguments);}}"
                        f"gtag('js',new Date());gtag('config','{g}');</script>")
        for item in ([self.crumbs_ld(crumbs)] if crumbs else []) + (ld or []):
            head.append(jsonld(item))

        navlinks = [("Rates by state", "/electricity-rates/", "Rates"), ("Check your bill", CHECK_PAGE, "Bill check"),
                    ("Calculators", "/calculators/", "Calculators"), ("Appliance costs", APPLIANCES, "Appliances"), ("Monthly reports", "/reports/", "Reports")]
        if self.S["mode"] != "live":
            navlinks = [n for n in navlinks if n[1] not in ("/reports/", CHECK_PAGE)]
        current = ' aria-current="page"'
        # Phones show the short label so the whole menu fits on one line; aria-label keeps the full name.
        nav_html = "".join(
            f'<a href="{self.url(p)}"{current if nav == p else ""} aria-label="{esc(lbl)}">'
            f'<span class="nav-long">{esc(lbl)}</span><span class="nav-short" aria-hidden="true">{esc(short)}</span></a>'
            for lbl, p, short in navlinks)

        tail = []
        if data_json is not None:
            tail.append('<script id="hcp-data" type="application/json">' + json.dumps(data_json, separators=(",", ":")).replace("</", "<\\/") + "</script>")
        for sname in scripts:
            tail.append(f'<script src="{self.asset(sname)}" defer></script>')
        tail.append(f'<script src="{self.asset("install.js")}" defer></script>')
        if an.get("cloudflare_token"):
            tail.append(f"<script defer src=\"https://static.cloudflareinsights.com/beacon.min.js\" "
                        f"data-cf-beacon='{{\"token\": \"{esc(an['cloudflare_token'])}\"}}'></script>")

        year = today().year
        cols = [("Compare states", [("Electricity rates", "/electricity-rates/"), ("Average electric bill", BILL_PAGE), ("EV charging cost", EV_PAGE)]
                 + ([("Monthly reports", "/reports/")] if self.S["mode"] == "live" else [])),
                ("Work out a cost", ([("Is your bill too high?", CHECK_PAGE)] if self.has_check else [])
                 + [(c["h1"], f'/calculators/{c["slug"]}/') for c in self.calcs if c["group"] == "energy"] + [("Appliance costs", APPLIANCES)]),
                ("About the site", [("How we calculate", "/methodology/"), ("Download the data", DATA_PAGE), ("About", "/about/"), ("Contact", "/contact/"),
                                    ("Privacy", "/privacy/"), ("Terms", "/terms/")])]
        foot_nav = "".join(f'<nav aria-label="{esc(h)}"><h2>{esc(h)}</h2><ul>' + "".join(f'<li><a href="{self.url(u)}">{esc(lbl)}</a></li>' for lbl, u in links) + "</ul></nav>"
                           for h, links in cols)
        footer = (
            f'<footer class="site-footer"><div class="wrap"><div class="foot-cols">{foot_nav}</div>'
            f"<p>Electricity data: U.S. Energy Information Administration (public domain). Solar estimates: PVWatts, National Laboratory of the Rockies. "
            f"All figures are estimates for planning, not quotes or financial advice.</p>"
            f"<p>© {year} {esc(cfg.get('publisher_name', cfg['site_name']))}. Not affiliated with any government agency or utility.</p>"
            "</div></footer>"
        )
        return ("<!doctype html>\n" f'<html lang="{esc(cfg.get("language", "en-US"))}">\n<head>\n' + "\n".join(head) +
                "\n</head>\n<body>\n" '<a class="skip" href="#main">Skip to content</a>\n'
                f'<header class="site-header"><div class="wrap header-row"><a class="brand" href="{self.url("/")}">{LOGO_SVG}<span>{esc(cfg["site_name"])}</span></a>'
                f'<button class="install-app" type="button" data-install data-sw="{self.url("/sw.js")}" hidden aria-label="Install the app" title="Install the app">'
                '<svg aria-hidden="true" viewBox="0 0 24 24" width="17" height="17"><path d="M12 3v11m0 0-4.5-4.5M12 14l4.5-4.5M5 19h14" fill="none" '
                'stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg><span>App</span></button>'
                f'<nav aria-label="Main">{nav_html}</nav></div></header>\n'
                f'<main id="main" class="wrap">\n{self.crumbs(crumbs) if crumbs else ""}\n{body}\n</main>\n{footer}\n' + "\n".join(tail) + "\n</body>\n</html>\n")

    def state_options(self, selected="US"):
        opts = [f'<option value="US"{" selected" if selected == "US" else ""}>U.S. average</option>']
        for s in self.S["states"]:
            opts.append(f'<option value="{s["code"]}"{" selected" if selected == s["code"] else ""}>{esc(s["name"])}</option>')
        return "".join(opts)

    def calc_data(self):
        us = self.S["us"]
        d = {"US": {"name": "U.S. average", "price": round(us["price"], 2), "kwh": round(us["avg_kwh"]), "solar": None}}
        for s in self.S["states"]:
            if s["price"]:
                d[s["code"]] = {"name": s["name"], "price": round(s["price"], 2),
                                "kwh": round(s["avg_kwh"]) if s["avg_kwh"] else None,
                                "solar": round(s["solar"]["per_kw"]) if s["solar"] else None}
        return d

    def default_values(self, calc):
        us = self.S["us"]
        vals = {}
        for f in calc["fields"]:
            if f["type"] == "state":
                continue
            v = f.get("default")
            if f.get("bind") == "price":
                v = round(us["price"], 2)
            elif f.get("bind") == "kwh":
                v = round(us["avg_kwh"])
            if f["type"] == "number":
                v = float(v) if v is not None else None   # optional fields (prices) start empty
            vals[f["id"]] = v
        return vals

    # ------------------------------------------------------------ calculators
    def field_html(self, calc, f, values):
        cid, fid = calc["id"], f["id"]
        dom = f"f-{cid}-{fid}"
        help_html = f'<p class="help" id="{dom}-h">{esc(f["help"])}</p>' if f.get("help") else ""
        described = f' aria-describedby="{dom}-h"' if f.get("help") else ""
        # "when": {"basis": "tariff"} shows the field only while that choice is selected (site.js).
        cond = next(iter(f["when"].items())) if f.get("when") else None
        hidden = cond and next((x.get("default") for x in calc["fields"] if x["id"] == cond[0]), None) != cond[1]
        when = f' data-when="{esc(cond[0])}={esc(cond[1])}"{" hidden" if hidden else ""}' if cond else ""
        if f["type"] == "state":
            return (f'<div class="field"><label for="{dom}">{esc(f["label"])}</label>'
                    f'<select id="{dom}" name="state" data-role="state">{self.state_options()}</select></div>')
        if f["type"] == "select":
            opts = "".join(f'<option value="{esc(o["value"])}"{" selected" if o["value"] == f.get("default") else ""}>{esc(o["label"])}</option>' for o in f["options"])
            sets = f' data-sets="{esc(f["sets"])}"' if f.get("sets") else ""
            return (f'<div class="field"{when}><label for="{dom}">{esc(f["label"])}</label>'
                    f'<select id="{dom}" name="{fid}"{sets}{described}>{opts}</select>{help_html}</div>')
        if f["type"] == "checkbox":
            checked = " checked" if f.get("default") else ""
            return f'<div class="field"><label class="check" for="{dom}"><input id="{dom}" type="checkbox" name="{fid}"{checked}> {esc(f["label"])}</label></div>'
        kind = f.get("kind")
        unit = esc(f.get("unit", "")) if not kind else esc({
            "length": "ft", "small": "in", "area": "ft²", "coverage": "ft²/gal", "density": "tons/yd³",
            "price_volume": "$ per yd³", "price_area": "$ per ft²", "price_liquid": "$ per gal"}[kind])
        attrs = [f'id="{dom}"', f'name="{fid}"', 'type="number"', 'inputmode="decimal"',
                 f'value="{values[fid]:g}"' if values.get(fid) is not None else 'placeholder="optional"']
        for a in ("min", "max", "step"):
            if a in f:
                attrs.append(f'{a}="{f[a]}"')
        if kind:
            attrs.append(f'data-kind="{kind}"')
        if f.get("bind"):
            attrs.append(f'data-bind="{f["bind"]}" data-default="{f["default"]}"')
        kind_attr = f' data-kind="{kind}"' if kind else ""
        unit_html = f'<span class="unit"{kind_attr}>{unit}</span>' if unit else ""
        only = f' data-only="{esc(f["only"])}"' if f.get("only") else ""   # shown in one unit system only
        return (f'<div class="field"{only}{when}><label for="{dom}">{esc(f["label"])}</label>'
                f'<div class="input-unit"><input {" ".join(attrs)}{described}>{unit_html}</div>{help_html}</div>')

    def calc_page(self, calc):
        S, us = self.S, self.S["us"]
        path = f"/calculators/{calc['slug']}/"
        values = self.default_values(calc)
        fields = "".join(self.field_html(calc, f, values) for f in calc["fields"])
        units = ""
        if calc.get("units"):
            units = (f'<div class="field"><label for="u-{calc["id"]}">Units</label><select id="u-{calc["id"]}" name="units">'
                     '<option value="us">Feet and inches</option><option value="metric">Meters and centimeters</option></select></div>')
        ex = self.examples.get(calc["id"])
        example_html = lines_html(ex) if ex and "error" not in ex else '<p class="note">Enter your numbers to see the estimate.</p>'
        basis = f"Rates: EIA, {month_name(S['latest_period'])}" if calc["group"] == "energy" else "Estimate"
        how = "".join(f"<p>{esc(p)}</p>" for p in calc["how"])
        tips = "<ul>" + "".join(f"<li>{esc(t)}</li>" for t in calc["tips"]) + "</ul>"
        faqs = [(q["q"], q["a"]) for q in calc["faqs"]]
        by_id = {c["id"]: c for c in self.calcs}
        related = '<ul class="calc-list">' + "".join(
            f'<li><a href="{self.url("/calculators/" + by_id[r]["slug"] + "/")}">{esc(by_id[r]["h1"])}</a><span>{esc(by_id[r]["short"])}</span></li>'
            for r in calc["related"] if r in by_id)
        if self.has_check:
            related += f'<li><a href="{self.url(CHECK_PAGE)}">Is your electric bill too high?</a><span>Your bill against the average home, same state, same month.</span></li>'
        related += f'<li><a href="{self.url(APPLIANCES)}">What appliances cost to run</a><span>21 appliances at your state\'s price.</span></li></ul>'
        example_text = ""
        if ex and "error" not in ex:
            example_text = (f'<h2>Worked example</h2><p>With the starting values shown in the form'
                            f'{" (U.S. average price of " + fmt_cents(us["price"]) + " per kWh)" if calc["group"] == "energy" else ""}, '
                            f'the result is <strong>{esc(ex["total"][1])}</strong> ({esc(ex["total"][0].lower())}). Change any number and the estimate updates as you type.</p>')
        states_block = ""
        if calc["group"] == "energy":
            see = ""
            if calc["id"] == "electric-bill" and self.has_bill_page:
                see = f' To see how bills compare, open the <a href="{self.url(BILL_PAGE)}">average electric bill by state</a>.'
            elif calc["id"] == "ev-charging-cost" and self.has_ev_page:
                see = f' For every state side by side, see the <a href="{self.url(EV_PAGE)}">cost to charge an electric car by state</a>.'
            states_block = ('<h2>Prices by state</h2><p>Pick a state in the form above, or open its page for the full picture: '
                            f'price history, average bill and what everyday appliances cost there.{see}</p>' + self.states_grid())
        partner = self.partner("solar_quotes") + self.partner("solar_kits") if calc["id"] == "solar-payback" else ""
        if calc["id"] == "electric-bill":
            partner = self.partner("solar_kits", page="bill-calculator")
        body = (f'<h1>{esc(calc["h1"])}</h1><p class="lede">{esc(calc["intro"])}</p>{freshness(S)}'
                f'<div class="calc-layout"><form class="calc" data-calc="{calc["id"]}" novalidate>{units}{fields}'
                '<noscript><p class="note">This calculator needs JavaScript. The result on the right is a worked example with the starting values.</p></noscript></form>'
                f'<div class="receipt"><div class="receipt-head"><strong>Your estimate</strong><span>{esc(basis)}</span></div>'
                f'<div data-receipt-for="{calc["id"]}" aria-live="polite">{example_html}</div></div></div>'
                f'{partner}{self.ad("in_content")}<h2>How it is calculated</h2>{how}{example_text}<h2>Tips</h2>{tips}'
                f'{faq_html(faqs, "Common questions")}{states_block}<h2>Related calculators</h2>{related}{self.ad("bottom")}{self.sources()}')
        ld = [{"@context": "https://schema.org", "@type": "WebApplication", "name": calc["h1"],
               "url": self.abs(path), "applicationCategory": "UtilitiesApplication", "operatingSystem": "Any",
               "description": calc["description"], "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD"}}, faq_ld(faqs)]
        html = self.layout(path=path, title=calc["title"], description=calc["description"], body=body,
                           crumbs=[("Home", "/"), ("Calculators", "/calculators/"), (calc["h1"], None)],
                           ld=ld, og_key=f"calc:{calc['id']}", scripts=("calc-core.js", "site.js"),
                           data_json=self.calc_data() if calc["group"] == "energy" else None, nav="/calculators/")
        # Energy calculators load the newest rates, so they change when the data does.
        self.write(path, html, 0.8, lastmod=max(self.content_date, self.data_lastmod()) if calc["group"] == "energy" else self.content_date)

    # Home-project calculators removed on 2026-12-27; their old addresses forward to the calculators list.
    REMOVED_CALCS = ("concrete", "gravel-mulch", "paint", "drywall", "flooring-tile", "roofing")

    def removed_calc_pages(self):
        target = self.abs("/calculators/")
        for slug in self.REMOVED_CALCS:
            html = ('<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Moved</title>'
                    f'<meta name="robots" content="noindex"><link rel="canonical" href="{esc(target)}">'
                    f'<meta http-equiv="refresh" content="0; url={esc(target)}"></head>'
                    f'<body><p>This calculator has moved. <a href="{esc(target)}">See the electricity cost calculators</a>.</p></body></html>')
            self.write(f"/calculators/{slug}/", html, sitemap=False)

    def states_grid(self):
        return '<ul class="states-grid">' + "".join(
            f'<li><a href="{self.state_url(s)}">{esc(s["name"])}</a><span class="num">{fmt_cents(s["price"])}</span></li>'
            for s in self.S["states"] if s["price"]) + "</ul>"

    def calculators_index(self):
        def group(g):
            return '<ul class="calc-list">' + "".join(
                f'<li><a href="{self.url("/calculators/" + c["slug"] + "/")}">{esc(c["h1"])}</a><span>{esc(c["short"])}</span></li>'
                for c in self.calcs if c["group"] == g) + "</ul>"
        body = ('<h1>Electricity cost calculators</h1><p class="lede">Free calculators for what electricity costs your home. '
                'Each one loads your state\'s latest official electricity price, and you can type your own rate instead.</p>' + freshness(self.S)
                + '<ul class="calc-list">' + "".join(f'<li><a href="{self.url(u)}">{esc(a)}</a><span>{esc(b)}</span></li>' for u, a, b in
                   ([(CHECK_PAGE, "Is your electric bill too high?", "Your bill against the average home, same state, same month.")] if self.has_check else []))
                   + group("energy").replace('<ul class="calc-list">', "", 1)
                + f'<h2>Running costs, already worked out</h2><p><a href="{self.url(APPLIANCES)}">What appliances cost to run</a>: 21 appliances at your state\'s price, with guides to '
                + ", ".join(f'<a href="{self.url(u)}">{esc(n.lower())}s</a>' for u, n in self.guides) + ".</p>" + self.sources())
        html = self.layout(path="/calculators/", title="Electricity Cost Calculators: Bill, Appliances, EV Charging and Solar",
                           description="Free calculators for your electric bill, appliance running costs, EV charging and solar payback, using each state's latest official electricity price.",
                           body=body, crumbs=[("Home", "/"), ("Calculators", None)], nav="/calculators/")
        self.write("/calculators/", html, 0.8, lastmod=self.mixed_lastmod())

    # ------------------------------------------------------------ states
    def state_page(self, s):
        S, us, n = self.S, self.S["us"], self.S["count"]
        path = f"/electricity-rates/{s['slug']}/"
        mname, name = month_name(s["period"]), esc(s["name"])
        vs = pct_phrase(s["vs_us_pct"])
        first = (f"Homes in {name} paid an average of <strong>{fmt_cents(s['price'])} per kWh</strong> in {mname}, "
                 f"{vs} the U.S. average of {fmt_cents(us['price'])}. That is {rank_phrase(s['rank'], n)} "
                 f"among the 50 states and D.C.")
        change = ""
        if s["change_pct"] is not None:
            cls = "up" if s["change_pct"] > 0 else "down"
            change = f' The price is <span class="{cls}">{change_phrase(s["change_pct"])}</span> {esc(s["change_label"])}.'
        bill_box = ""
        if s["avg_kwh"] and s["avg_bill"]:
            # usage x 12-month price = 12-month bill, so the three figures agree; the latest month's price is shown apart.
            bill_box = (f'<div class="receipt"><div class="receipt-head"><strong>The average {name} home</strong>'
                        f'<span>{esc(s["usage_basis"])}</span></div><dl class="lines">'
                        f'<div class="line"><dt>Electricity used per month</dt><dd>{fmt_int(s["avg_kwh"])} kWh</dd></div>'
                        f'<div class="line"><dt>Electricity used per day</dt><dd>{kwh_day(s["avg_kwh"])} kWh</dd></div>'
                        f'<div class="line"><dt>Average price over that time</dt><dd>{fmt_cents(s["price_12m"])}</dd></div>'
                        f'</dl><p class="total"><span>Average monthly bill</span><strong>{fmt_money(s["avg_bill"])}</strong></p>'
                        f'<dl class="lines extra"><div class="line"><dt>U.S. average bill</dt><dd>{fmt_money(us["avg_bill"])}</dd></div></dl>'
                        f'<p class="note">At the {esc(month_short(s["period"]))} price of {fmt_cents(s["price"])}, the same usage would cost {fmt_money(s["bill_now"])} a month. '
                        'Bills include the fixed charges and fees utilities collect.</p></div>')
        price_note = f'<p class="callout">{self.fill(s, self.note(s, "price_note"))}</p>' if self.note(s, "price_note") else ""
        top = (f'<div class="state-top"><div><h1>{name} electricity rates and average bill</h1>{freshness(S)}'
               f'<p class="muted meter-label">Residential price in {name} ({esc(s["code"])}), {esc(mname)}</p>{meter(s["price"])}'
               f'<p>{first}{change}</p></div>{bill_box}</div>{price_note}')

        check = ""
        if self.has_check and len(s["monthly"]) >= 12:
            check = (f'<h2 id="check">Is your {name} bill too high?</h2><p>Compare it with the average {name} home for the same month.</p>{self.check_form(s)}')

        chart = ""
        if len(s["trend"]) >= 6:
            cname = (f"Line chart: {s['name']} residential electricity price from {month_name(s['trend'][0][0])} to "
                     f"{month_name(s['trend'][-1][0])}, ending at {s['trend'][-1][1]:.2f} cents per kWh, with the U.S. average for comparison.")
            rows = "".join(f'<tr><td>{month_name(p)}</td><td class="r">{v:.2f}¢</td></tr>' for p, v in reversed(s["trend"]))
            tr = s["trend"]
            lo3, hi3 = min(tr, key=lambda r: r[1]), max(tr, key=lambda r: r[1])
            chart = (f'<h2 id="trend">{name} price over {len(tr)} months</h2><p>The lowest month was {month_name(lo3[0])} at <strong>{fmt_cents(lo3[1])}</strong>, '
                     f'the highest {month_name(hi3[0])} at <strong>{fmt_cents(hi3[1])}</strong>.</p>'
                     f'<figure class="chart">{trend_svg(tr, us["trend"], cname, s["name"])}'
                     f'<figcaption class="legend"><span><i></i>{name}</span><span><i class="us"></i>U.S. average</span></figcaption></figure>'
                     f'<details class="numbers"><summary>Price for each month</summary><div class="table-wrap"><table class="data"><thead><tr><th>Month</th><th class="r">Price</th></tr></thead>'
                     f'<tbody>{rows}</tbody></table></div></details>')
        by_month = self.bills_by_month(s, f'{s["name"]} electric bill by month', f'the average {s["name"]} bill')
        charts = f'<div class="split charts"><section>{by_month}</section><section>{chart}</section></div>' if by_month and chart else by_month + chart

        p = s["price"] / 100
        ev_rows = "".join(f'<tr><td>{esc(lbl)}<br><span class="small muted">{esc(note)}</span></td>'
                          f'<td class="r">{fmt_int(k)} kWh</td><td class="r">{fmt_money(k * p)}</td></tr>' for lbl, k, note in EVERYDAY)
        everyday = (f'<h2 id="everyday">What everyday things cost in {name}</h2><p>At the average {name} price of {fmt_cents(s["price"])} per kWh, which already spreads fixed charges over every kWh.</p>'
                    f'<div class="table-wrap"><table class="data"><thead><tr><th>Item</th><th class="r">Energy</th><th class="r">Cost</th></tr></thead>'
                    f'<tbody>{ev_rows}</tbody></table></div>'
                    f'<p class="small muted">Thermostat-controlled appliances cycle on and off, so real use is often lower. '
                    f'<a href="{self.url(APPLIANCES)}#state={s["code"]}">See {name} costs for 21 appliances</a>, or '
                    f'<a href="{self.url("/calculators/appliance-energy-cost/")}#state={s["code"]}">price your own</a>.</p>')

        solar = ""
        if s["solar"]:
            pk = s["solar"]["per_kw"]
            solar = (f'<h2 id="solar">Rooftop solar in {name}</h2><p>A 1 kW rooftop system near {esc(s["solar"]["city"])} produces about '
                     f'<strong>{fmt_int(pk)} kWh a year</strong>, according to the PVWatts model. A 7 kW system would make about {fmt_int(pk * 7)} kWh, '
                     f'worth up to {fmt_money(pk * 7 * p, 0)} a year at {name}\'s average price.</p>'
                     f'<p>"Up to", because solar does not remove the fixed part of a bill, and some utilities pay less for power you send back than they charge for power you buy.</p>'
                     f'<p class="callout">The 30% federal tax credit for solar you buy (Section 25D) ended on December 31, 2025. '
                     f'<a href="{self.url("/calculators/solar-payback/")}#state={s["code"]}">Work out payback with your own quote</a>.</p>'
                     + self.partner("solar_quotes", s) + self.partner("solar_kits", s))
        both = f'<div class="split"><section>{everyday}</section><section>{solar}</section></div>' if solar else everyday

        peers = sorted([x for x in S["states"] if x["region"] == s["region"] and x["price"]], key=lambda x: x["price"])
        current_row = ' class="is-current"'
        peer_rows = "".join(
            f'<tr{current_row if x["code"] == s["code"] else ""}><td data-v="{esc(x["name"])}">'
            + (esc(x["name"]) if x["code"] == s["code"] else f'<a href="{self.state_url(x)}">{esc(x["name"])}</a>')
            + f'</td><td class="r" data-v="{x["price"]:.2f}">{fmt_cents(x["price"])}</td><td class="r" data-v="{x["avg_bill"] or 0:.2f}">{fmt_money(x["avg_bill"], 0) if x["avg_bill"] else "-"}</td>'
            f'<td class="r" data-v="{x["change_pct"] or 0:.2f}">{signed(x["change_pct"]) if x["change_pct"] is not None else "-"}</td></tr>'
            for x in peers)
        region = (f'<h2 id="region">{name} compared with the {esc(s["region"])}</h2><div class="table-wrap"><table class="data" data-sortable><thead><tr>'
                  '<th data-sort="text"><button type="button">State</button></th><th class="r" data-sort="num" aria-sort="ascending"><button type="button">Price</button></th>'
                  '<th class="r" data-sort="num"><button type="button">Average bill</button></th><th class="r" data-sort="num"><button type="button">Change</button></th>'
                  f'</tr></thead><tbody>{peer_rows}</tbody></table></div>')

        tools = ('<h2 id="tools">Tools with ' + name + ' prices loaded</h2><ul class="calc-list">' + "".join(
            f'<li><a href="{self.url("/calculators/" + c["slug"] + "/")}#state={s["code"]}">{esc(c["h1"])}</a><span>{esc(c["short"])}</span></li>'
            for c in self.calcs if c["group"] == "energy") + "</ul>")
        extra = (f'<p>{name}: <a href="https://www.eia.gov/electricity/state/{s["slug"].replace("-", "")}/" rel="noopener">EIA state electricity profile</a>. '
                 f'Average bill and usage: {esc(s["usage_basis"])}, computed from EIA revenue, sales and customer counts.</p>'
                 + ('<p>Solar: PVWatts v8 by the National Laboratory of the Rockies, 1 kW fixed roof system, 20° tilt, facing south, 14% losses.</p>' if s["solar"] else "")
                 + "".join(f'<p>{esc(x["label"])}: <a href="{esc(x["url"])}" rel="noopener">{esc(x["url"].split("//", 1)[-1].rstrip("/"))}</a></p>'
                           for x in (self.note(s, "sources", []) or []) if x.get("url", "").startswith("https://")))

        choice, notes = self.choice_block(s), self.note_sections(s)
        utils = self.utility_block(s)
        faqs = self.state_faqs(s)
        compare = f'<h2>Compare {name} with other states</h2>{self.compare_list()}'
        supplier_id = "supplier" if choice else ((self.note(s, "sections") or [{}])[0].get("id", "") if notes else "")
        jump = [("check", "Check your bill", check), ("by-month", "Bill by month", by_month), ("trend", "Price trend", chart), ("utilities", "Utilities", utils),
                (supplier_id, "Choosing a supplier", supplier_id), ("everyday", "Appliance costs", True), ("solar", "Solar", solar), ("region", f'{s["region"]} states', True), ("questions", "Questions", True)]
        jump_html = ('<nav class="jump" aria-label="On this page"><ul>' + "".join(f'<li><a href="#{i}">{esc(lbl)}</a></li>' for i, lbl, on in jump if on) + "</ul></nav>")
        body = (top + jump_html + self.ad("top") + check + charts + utils + choice + notes + self.ad("in_content") + both + tools + region
                + faq_html(faqs, f'{s["name"]} electricity: common questions') + compare + self.ad("bottom") + self.sources(extra))
        if check:
            body += self.check_json([s["code"]])
        bill_txt = f"Average bill {fmt_money(s['avg_bill'], 0)} a month. " if s["avg_bill"] else ""
        # Most searches that show these pages ask for the average bill ("average electric bill in ..."),
        # so the description answers that first, then the rate (Search Console, Dec 2026).
        extra_desc = "bills by month, EV charging costs and supplier choice" if choice else "bills by month, EV charging costs and solar output"
        if s["avg_bill"] and s["avg_kwh"]:
            # Generic searches ("kwh cost", "electric bill per month") also land on state pages, so the
            # description gives the U.S. figures too (Search Console, Dec 21 2026).
            desc = (f"The average {s['name']} home pays {fmt_money(s['avg_bill'], 0)} a month for electricity, using about "
                    f"{kwh_day(s['avg_kwh'])} kWh a day at {fmt_cents(s['price'])} per kWh ({mname}). "
                    f"U.S. average: {fmt_money(us['avg_bill'], 0)} a month at {fmt_cents(us['price'])}.")
        else:
            desc = (f"{s['name']} ({s['code']}) homes paid {fmt_cents(s['price'])} per kWh in {mname}, {vs} the U.S. average. {bill_txt}"
                    f"See {extra_desc}.")
        trend_cov = f"{s['trend'][0][0]}/{s['trend'][-1][0]}" if s["trend"] else s["period"]
        ld = [{"@context": "https://schema.org", "@type": "Dataset",
               "name": f"{s['name']} residential electricity price and average bill",
               "description": f"Average residential electricity price, usage and bill in {s['name']}, from U.S. Energy Information Administration data.",
               "url": self.abs(path), "isAccessibleForFree": True,
               "creator": {"@type": "Organization", "name": "U.S. Energy Information Administration", "url": "https://www.eia.gov"},
               "license": "https://www.eia.gov/about/copyrights_reuse.php",
               "spatialCoverage": {"@type": "Place", "name": f"{s['name']}, United States"},
               "temporalCoverage": trend_cov, "dateModified": self.data_lastmod(),
               "variableMeasured": ["Average residential electricity price (cents per kWh)", "Average monthly usage (kWh)", "Average monthly bill (USD)"]},
              faq_ld(faqs)]
        # The numbers in the title are what searchers compare in the results page.
        title = (f"Average Electric Bill in {s['name']}: {fmt_money(s['avg_bill'], 0)}/mo · Rates {fmt_cents(s['price'])}/kWh ({month_short(s['period'])})"
                 if s["avg_bill"] else f"{s['name']} Electricity Rates: {fmt_cents(s['price'])} per kWh ({month_short(s['period'])})")
        html = self.layout(path=path, title=title,
                           description=desc, body=body,
                           crumbs=[("Home", "/"), ("Electricity rates", "/electricity-rates/"), (s["name"], None)],
                           ld=ld, og_key=f"state:{s['code']}", scripts=("calc-core.js", "site.js"), nav="/electricity-rates/",
                           og_type="article")
        self.write(path, html, 0.9, lastmod=self.mixed_lastmod())

    def utility_rows(self, s):
        return (self.utils.get("states") or {}).get(s["code"]) or []

    def utility_block(self, s) -> str:
        """Largest utilities in the state with their average residential price and bill (EIA-861, yearly).
        Many searches that show the state pages name a utility ("pso kwh rate", "georgia power price per kwh")."""
        rows = self.utility_rows(s)
        if not rows:
            return ""
        year = self.utils.get("year")

        def nm(u):
            return utility_name(u["name"], s["code"])
        trs = "".join(
            f'<tr><td data-v="{esc(nm(u)[0])}">{esc(nm(u)[0])}{f"<br><span class=\'small muted\'>{esc(nm(u)[1])}</span>" if nm(u)[1] else ""}</td><td class="r">{fmt_cents(u["price"])}</td><td class="r">{fmt_money(u["avg_bill"], 0)}</td>'
            f'<td class="r">{fmt_int(u["avg_kwh"])} kWh</td><td class="r">{fmt_int(u["customers"])}</td></tr>' for u in rows)
        lo = min(rows, key=lambda u: u["price"])
        hi = max(rows, key=lambda u: u["price"])
        spread = ""
        if len(rows) > 1 and hi["price"] - lo["price"] >= 0.5:
            spread = (f' Among them, {esc(nm(lo)[0])} had the lowest average price ({fmt_cents(lo["price"])}) and '
                      f'{esc(nm(hi)[0])} the highest ({fmt_cents(hi["price"])}).')
        c = self.choice.get(s["code"])
        required = bool(c and c.get("kind") == "required")
        word, words = ("provider", "electricity providers") if required else ("utility", "utilities")
        choice = ""
        if c:
            choice = (" Where homes can choose a supplier, the local utility still delivers the power; "
                      "companies that only deliver it are not listed.")
        return (f'<h2 id="utilities">Electric rates by {word} in {esc(s["name"])}</h2>'
                f'<p>What residential customers of {esc(s["name"])}\'s largest {words} paid on average in {year}, '
                f'for customers who buy both their power and its delivery from one company.{spread}</p>'
                f'<div class="table-wrap" tabindex="0" role="region" aria-label="Electric rates by {word}"><table class="data"><thead><tr><th>{word.capitalize()}</th><th class="r">Price per kWh</th>'
                '<th class="r">Average bill</th><th class="r">Usage per month</th><th class="r">Customers</th></tr></thead>'
                f'<tbody>{trs}</tbody></table></div>'
                f'<p class="small muted">Yearly averages from EIA Form 861 ({year}): residential revenue divided by kWh sold and by customers, '
                f'so they include fixed charges and differ from the monthly state figures above.{choice} '
                + (f'{self.fill(s, self.note(s, "utility_note"))} ' if self.note(s, "utility_note") else "")
                + 'Your own bill or plan has your exact rates.</p>')

    @staticmethod
    def basis_words(b: str) -> str:
        """'12 months to September 2026' -> 'over the 12 months to September 2026'; seed data -> '(2025 average)'."""
        return f"over the {b}" if b.startswith("12 ") else f"({b})"

    def bills_by_month(self, s, heading, who):
        """Month-by-month average bill and usage (live data only)."""
        m = s.get("monthly") or []
        if len(m) < 9:
            return ""
        hi = max(m, key=lambda r: r["bill"])
        lo = min(m, key=lambda r: r["bill"])
        rows = "".join(
            f'<tr><td>{month_short(r["period"])}</td><td class="r"><strong>{fmt_money(r["bill"], 0)}</strong></td>'
            f'<td class="r">{fmt_int(r["kwh"])} kWh</td><td class="r">{fmt_cents(r["price"]) if r["price"] else "-"}</td></tr>'
            for r in reversed(m))
        own = s["code"] != "US"
        legend = (f'<figcaption class="legend"><span><i class="box"></i>{esc(s["name"])}</span><span><i class="tick"></i>U.S. average, same month</span></figcaption>' if own else "")
        return (f'<h2 id="by-month">{esc(heading)}</h2><p>Over the {len(m)} months to {month_name(m[-1]["period"])}, {esc(who)} ranged from '
                f'<strong>{fmt_money(lo["bill"], 0)}</strong> in {month_name(lo["period"])} to <strong>{fmt_money(hi["bill"], 0)}</strong> '
                f'in {month_name(hi["period"])}.</p>'
                f'<figure class="chart">{bill_columns_svg(m, self.S["us"]["monthly"] if own else None, s["name"])}{legend}</figure>'
                '<details class="numbers"><summary>Bill, usage and price for each month</summary><div class="table-wrap"><table class="data"><thead><tr><th>Month</th><th class="r">Bill</th><th class="r">Usage</th>'
                f'<th class="r">Price</th></tr></thead><tbody>{rows}</tbody></table></div>'
                '<p class="small muted">Residential revenue and kWh sold each month, divided by the number of residential customers (EIA).</p></details>')

    def state_faqs(self, s):
        """Questions people search for, answered only with this page's own numbers."""
        S, us, n = self.S, self.S["us"], self.S["count"]
        name, mname, price = s["name"], month_name(s["period"]), fmt_cents(s["price"])
        out = []
        if s["avg_bill"] and s["avg_kwh"]:
            n_billed = sum(1 for x in S["states"] if x["avg_bill"])
            rank = f", {bill_rank_phrase(s['rank_bill'], n)}" if (n_billed == n and s.get("rank_bill")) else ""
            more = "more" if s["avg_bill"] > us["avg_bill"] else "less"
            out.append((f"What is the average electric bill in {name}?",
                        f"The average {name} home paid {fmt_money(s['avg_bill'], 0)} a month for electricity {self.basis_words(s['usage_basis'])}, "
                        f"using about {fmt_int(s['avg_kwh'])} kWh a month. That is {more} than the U.S. average of {fmt_money(us['avg_bill'], 0)}{rank}"
                        + ("" if rank.endswith(".") else ".") + " "
                        "The figure is residential revenue divided by customers, so it includes the fixed charges utilities collect."))
            day = kwh_day(s["avg_kwh"])
            peak = ""
            if len(s.get("monthly") or []) >= 9:
                hi = max(s["monthly"], key=lambda r: r["kwh"])
                lo = min(s["monthly"], key=lambda r: r["kwh"])
                peak = (f" Use changes with the seasons: about {kwh_day(hi['kwh'] / days_in(hi['period']), monthly=False)} kWh a day "
                        f"in {month_name(hi['period'])} and about {kwh_day(lo['kwh'] / days_in(lo['period']), monthly=False)} kWh a day in {month_name(lo['period'])}.")
            out.append((f"How many kWh does the average {name} home use per day?",
                        f"About {day} kWh a day, or {fmt_int(s['avg_kwh'])} kWh a month, {self.basis_words(s['usage_basis'])}. "
                        f"The U.S. average home uses about {kwh_day(us['avg_kwh'])} kWh a day.{peak} "
                        f"At {fmt_cents(s['price'])} per kWh, {day} kWh costs about {fmt_money(float(day.replace(',', '')) * s['price'] / 100)} a day, fixed charges included."))
        last12 = (s.get("trend") or [])[-12:]
        if len(last12) >= 9:
            hi = max(last12, key=lambda r: r[1])
            lo = min(last12, key=lambda r: r[1])
            kwh_answer = (f"{price} per kWh on average in {mname}, the latest month EIA has published. Over the "
                          f"{len(last12)} months to {month_name(last12[-1][0])}, the monthly average ran from {fmt_cents(lo[1])} "
                          f"({month_name(lo[0])}) to {fmt_cents(hi[1])} ({month_name(hi[0])}). Your own rate depends on your "
                          "utility, your plan and how much you use, because fixed charges are spread over every kWh in this average.")
        else:
            kwh_answer = (f"{price} per kWh on average in {mname}, the latest month EIA has published, against "
                          f"{fmt_cents(us['price'])} for the whole country.")
        out.append((f"How much is electricity per kWh in {name}?", kwh_answer))
        urows = self.utility_rows(s)
        if urows:
            yr = self.utils.get("year")
            parts = "; ".join(f"{utility_name(u['name'], s['code'])[0]}, {fmt_cents(u['price'])} per kWh and {fmt_money(u['avg_bill'], 0)} a month"
                              for u in urows[:3])
            c = self.choice.get(s["code"])
            words = "electricity providers" if (c and c.get("kind") == "required") else "utilities"
            out.append((f"What do the main {words} in {name} charge per kWh?",
                        f"On average in {yr}, residential customers who bought both power and delivery from one company paid: {parts} (EIA Form 861). "
                        "These are all-in averages, including fixed charges, so check your utility's tariff for your exact rate."))
        m = s.get("monthly") or []
        if len(m) >= 9:
            hi = max(m, key=lambda r: r["bill"])
            lo = min(m, key=lambda r: r["bill"])
            out.append((f"Which month has the highest electric bills in {name}?",
                        f"Over the {len(m)} months to {month_name(m[-1]['period'])}, the average {name} bill was highest in "
                        f"{month_name(hi['period'])} ({fmt_money(hi['bill'], 0)} for {fmt_int(hi['kwh'])} kWh) and lowest in "
                        f"{month_name(lo['period'])} ({fmt_money(lo['bill'], 0)} for {fmt_int(lo['kwh'])} kWh)."))
        if s["change_pct"] is not None:
            two = ""
            if s.get("price_2y"):
                two = f" and {change_phrase((s['price'] - s['price_2y']) / s['price_2y'] * 100)} vs {month_name(s['period_2y'])}"
            out.append((f"Are electricity rates going up in {name}?",
                        f"The {mname} price of {price} per kWh was {change_phrase(s['change_pct'])} {s['change_label']}{two}. "
                        "Prices also move with the seasons, so compare the same month across years."))
        p = s["price"] / 100
        out.append((f"How much does it cost to charge an electric car in {name}?",
                    f"At {price} per kWh, charging at home costs about {fmt_money(EV_KWH_PER_100 * p)} per 100 miles, or about "
                    f"{fmt_money(EV_KWH_PER_100 * 10 * p, 0)} for 1,000 miles, for an EV that goes {EV_MI_PER_KWH:g} miles per kWh with "
                    f"{EV_LOSS * 100:.0f}% charging losses. Public fast chargers usually cost more per kWh than charging at home."))
        out.append((f"How much does 1,000 kWh of electricity cost in {name}?",
                    f"About {fmt_money(1000 * p, 0)} at the {mname} average price of {price} per kWh. That price already spreads typical fixed charges over every kWh."
                    + (f" The average {name} home uses about {fmt_int(s['avg_kwh'])} kWh a month." if s["avg_kwh"] else "")))
        c = self.choice.get(s["code"])
        if c:
            first = (f"In most of {name}, yes: homes in areas open to competition must pick a retail electricity provider."
                     if c["kind"] == "required" else
                     f"Yes. Most {name} homes can buy the supply part of their electricity from a competing supplier, "
                     "while the local utility still delivers it and sends the bill.")
            out.append((f"Can you choose your electricity provider in {name}?",
                        f"{first} Compare offers on {c['site']}, run by the {c['by']}."))
        # Hand-written questions: same question replaces the generated answer, new ones go at the end.
        # FAQ text is plain (escaped on output), so fill placeholders with unescaped values.
        plain = {**self.note_vars(s), "name": name}
        for f in self.note(s, "faqs", []) or []:
            q, a = f["q"].format_map(plain), f["a"].format_map(plain)
            for i, (oq, _) in enumerate(out):
                if oq == q:
                    out[i] = (q, a)
                    break
            else:
                out.append((q, a))
        return out

    def bill_page(self):
        """Every state ranked by its average monthly bill."""
        S, us = self.S, self.S["us"]
        billed = sorted([s for s in S["states"] if s["avg_bill"] and s["avg_kwh"] and s["price"]], key=lambda s: s["avg_bill"])
        if len(billed) < 50 or not us["avg_bill"]:
            return False
        lo, hi = billed[0], billed[-1]
        m, basis = month_name(S["latest_period"]), us["usage_basis"]
        bw = self.basis_words(basis)
        facts = (f'<div class="facts"><div><strong>{fmt_money(us["avg_bill"], 0)}</strong><span>U.S. average monthly bill ({esc(basis)})</span></div>'
                 f'<div><strong>{fmt_money(lo["avg_bill"], 0)}</strong><span>Lowest: {esc(lo["name"])}</span></div>'
                 f'<div><strong>{fmt_money(hi["avg_bill"], 0)}</strong><span>Highest: {esc(hi["name"])}</span></div></div>')
        rows = "".join(
            f'<tr><td data-v="{esc(s["name"])}"><a href="{self.state_url(s)}">{esc(s["name"])}</a></td>'
            f'<td class="r" data-v="{s["avg_bill"]:.2f}">{fmt_money(s["avg_bill"])}</td>'
            f'<td class="r" data-v="{s["avg_kwh"]:.0f}">{fmt_int(s["avg_kwh"])} kWh</td>'
            f'<td class="r" data-v="{s["price"]:.2f}">{fmt_cents(s["price"])}</td>'
            f'<td class="r" data-v="{(s["avg_bill"] - us["avg_bill"]) / us["avg_bill"] * 100:.1f}">'
            f'{"+" if s["avg_bill"] > us["avg_bill"] else ""}{(s["avg_bill"] - us["avg_bill"]) / us["avg_bill"] * 100:.0f}%</td></tr>'
            for s in billed)
        table = ('<div class="table-wrap"><table class="data" data-sortable><thead><tr>'
                 '<th data-sort="text"><button type="button">State</button></th>'
                 '<th class="r" data-sort="num" aria-sort="ascending"><button type="button">Average bill</button></th>'
                 '<th class="r" data-sort="num"><button type="button">Usage</button></th>'
                 f'<th class="r" data-sort="num"><button type="button">Price ({esc(month_short(S["latest_period"]))})</button></th>'
                 '<th class="r" data-sort="num"><button type="button">vs U.S. bill</button></th>'
                 f'</tr></thead><tbody>{rows}</tbody></table></div>')
        # Why price and bill rank differently, with real examples from this month's data.
        cheap_high = [s for s in billed if s["price"] < us["price"] and s["avg_bill"] > us["avg_bill"]]
        dear_low = [s for s in billed if s["price"] > us["price"] and s["avg_bill"] < us["avg_bill"]]
        why = ('<h2>Why a low price can still mean a high bill</h2><p>The bill is price times usage. Usage depends on climate, home size, '
               'and whether homes heat, cool and cook with electricity, so it varies far more between states than most people expect.</p>')
        if cheap_high:
            a = max(cheap_high, key=lambda s: s["avg_bill"])
            why += (f'<p><a href="{self.state_url(a)}">{esc(a["name"])}</a> paid {fmt_cents(a["price"])} per kWh in {esc(m)}, below the U.S. average of '
                    f'{fmt_cents(us["price"])}, yet its average bill of {fmt_money(a["avg_bill"], 0)} is above the U.S. average of '
                    f'{fmt_money(us["avg_bill"], 0)}, because homes there use about {fmt_int(a["avg_kwh"])} kWh a month against {fmt_int(us["avg_kwh"])} nationally.')
            if dear_low:
                b = min(dear_low, key=lambda s: s["avg_bill"])
                why += (f' <a href="{self.state_url(b)}">{esc(b["name"])}</a> is the reverse: an above-average {fmt_cents(b["price"])} per kWh, '
                        f'but a bill of {fmt_money(b["avg_bill"], 0)}, because homes use about {fmt_int(b["avg_kwh"])} kWh.')
            why += "</p>"
        cheapest = min(billed, key=lambda s: s["price"])
        dearest = max(billed, key=lambda s: s["price"])
        faqs = [
            ("What is the average electric bill in the U.S.?",
             f"The average U.S. home paid {fmt_money(us['avg_bill'], 0)} a month for electricity {bw} and used about "
             f"{fmt_int(us['avg_kwh'])} kWh a month. In {m} the average residential price was {fmt_cents(us['price'])} per kWh."),
            ("Which state has the highest average electric bill?",
             f"{hi['name']}, at {fmt_money(hi['avg_bill'], 0)} a month {bw}. Homes there use about {fmt_int(hi['avg_kwh'])} kWh a month "
             f"and paid {fmt_cents(hi['price'])} per kWh in {m}."),
            ("Which state has the lowest average electric bill?",
             f"{lo['name']}, at {fmt_money(lo['avg_bill'], 0)} a month {bw}. Homes there use about {fmt_int(lo['avg_kwh'])} kWh a month "
             f"and paid {fmt_cents(lo['price'])} per kWh in {m}."),
            ("How much is the average power bill per month?",
             f"The power bill, or light bill, is the electric bill. The U.S. average was {fmt_money(us['avg_bill'], 0)} a month {bw}, "
             f"from {fmt_money(lo['avg_bill'], 0)} in {lo['name']} to {fmt_money(hi['avg_bill'], 0)} in {hi['name']}. "
             "Open your state's page for its bill month by month."),
            ("How much is a 1,000 kWh electric bill?",
             f"At the U.S. average price of {fmt_cents(us['price'])} per kWh in {m}, 1,000 kWh costs about {fmt_money(us['price'] * 10, 0)} "
             f"with typical fixed charges included, because the average price spreads them over every kWh. By state it runs from about {fmt_money(cheapest['price'] * 10, 0)} in {cheapest['name']} "
             f"to about {fmt_money(dearest['price'] * 10, 0)} in {dearest['name']}."),
            ("What does the average bill include?",
             "It is residential revenue divided by the number of residential customers, from U.S. Energy Information Administration data, "
             "so it includes energy, delivery and the fixed charges utilities collect. Some local taxes may not be included."),
        ]
        body = (f'<h1>Average electric bill by state</h1><p class="lede">The average U.S. home paid <strong>{fmt_money(us["avg_bill"], 0)} a month</strong> '
                f'for electricity {esc(bw)}. Here is every state and D.C., ranked by the average monthly electric bill (the power bill, or light bill), '
                'with usage and price, from official EIA data.</p>'
                f'{freshness(S)}{facts}{tilemap(self.map_rows(), default="bill")}{self.ad("top")}<h2>Average monthly electric bill, all states</h2>'
                '<p class="small muted">Select a column heading to sort. Open a state for its bill month by month.</p>'
                f'{table}{self.ad("in_content")}'
                + self.bills_by_month(us, "U.S. electric bill by month", "the average U.S. bill")
                + why
                + f'<h2>Estimate your own bill</h2><p>Your usage is on your bill, in kWh. The <a href="{self.url("/calculators/electric-bill/")}">electric bill calculator</a> '
                  'turns it into a monthly and yearly cost at your state\'s latest price.'
                  + (f' Already have a bill? <a href="{self.url(CHECK_PAGE)}">Check whether it is high for your state</a>.</p>' if self.has_check else "</p>")
                + faq_html(faqs, "Common questions")
                + self.partner("solar_kits", page="average-bill")
                + f'<h2>More comparisons</h2><ul class="calc-list"><li><a href="{self.url(EV_PAGE)}">Cost to charge an electric car by state</a>'
                  '<span>Home charging cost per 100 miles, per month and per year.</span></li>'
                  f'<li><a href="{self.url("/electricity-rates/")}">Electricity rates by state</a><span>All 50 states and D.C. ranked by price per kWh.</span></li></ul>'
                + self.ad("bottom")
                + self.sources(f'<p>Average bill and usage: {esc(basis)}, computed from EIA revenue, sales and customer counts.</p>'))
        ld = [self.dataset_ld(BILL_PAGE, f"Average residential electric bill by U.S. state, {basis}",
                              f"Average monthly residential electric bill and usage for all 50 states and D.C., {basis}.", S["latest_period"]),
              faq_ld(faqs)]
        ld[0]["variableMeasured"] = ["Average monthly bill (USD)", "Average monthly usage (kWh)", "Average residential electricity price (cents per kWh)"]
        html = self.layout(path=BILL_PAGE, title=f"Average Electric Bill by State ({S['latest_period'][:4]}): U.S. Average {fmt_money(us['avg_bill'], 0)}/Month",
                           description=(f"The average U.S. home pays {fmt_money(us['avg_bill'], 0)} a month for electricity. Monthly bill, usage and price "
                                        f"for every state, from {lo['name']} ({fmt_money(lo['avg_bill'], 0)}) to {hi['name']} ({fmt_money(hi['avg_bill'], 0)})."),
                           body=body, crumbs=[("Home", "/"), ("Electricity rates", "/electricity-rates/"), ("Average electric bill by state", None)],
                           ld=ld, og_key="rates", scripts=("site.js",), nav="/electricity-rates/", og_type="article")
        self.write(BILL_PAGE, html, 0.9, lastmod=self.mixed_lastmod())
        return True

    def ev_page(self):
        """Home EV charging cost in every state, with the same assumptions as the EV calculator."""
        S, us = self.S, self.S["us"]
        priced = sorted([s for s in S["states"] if s["price"]], key=lambda s: s["price"])
        if len(priced) < 50:
            return False

        def per100(cents):
            return EV_KWH_PER_100 * cents / 100

        lo, hi = priced[0], priced[-1]
        m, ms = month_name(S["latest_period"]), month_short(S["latest_period"])
        us100 = per100(us["price"])
        gal100 = 100 / GAS_MPG
        facts = (f'<div class="facts"><div><strong>{fmt_money(us100)}</strong><span>U.S. average per 100 miles, {esc(m)}</span></div>'
                 f'<div><strong>{fmt_money(per100(lo["price"]))}</strong><span>Lowest: {esc(lo["name"])}</span></div>'
                 f'<div><strong>{fmt_money(per100(hi["price"]))}</strong><span>Highest: {esc(hi["name"])}</span></div></div>')
        rows = "".join(
            f'<tr><td data-v="{esc(s["name"])}"><a href="{self.state_url(s)}">{esc(s["name"])}</a></td>'
            f'<td class="r" data-v="{s["price"]:.2f}">{fmt_cents(s["price"])}</td>'
            f'<td class="r" data-v="{per100(s["price"]):.3f}">{fmt_money(per100(s["price"]))}</td>'
            f'<td class="r" data-v="{per100(s["price"]) * 10:.2f}">{fmt_money(per100(s["price"]) * 10, 0)}</td>'
            f'<td class="r" data-v="{per100(s["price"]) * 120:.2f}">{fmt_money(per100(s["price"]) * 120, 0)}</td></tr>'
            for s in priced)
        table = ('<div class="table-wrap"><table class="data" data-sortable><thead><tr>'
                 '<th data-sort="text"><button type="button">State</button></th>'
                 '<th class="r" data-sort="num"><button type="button">Price per kWh</button></th>'
                 '<th class="r" data-sort="num" aria-sort="ascending"><button type="button">Per 100 miles</button></th>'
                 '<th class="r" data-sort="num"><button type="button">1,000 miles</button></th>'
                 '<th class="r" data-sort="num"><button type="button">12,000 miles</button></th>'
                 f'</tr></thead><tbody>{rows}</tbody></table></div>')
        calc = self.url("/calculators/ev-charging-cost/")
        faqs = [
            ("How much does it cost to charge an electric car at home?",
             f"At the U.S. average residential price of {fmt_cents(us['price'])} per kWh in {m}, about {fmt_money(us100)} per 100 miles, "
             f"{fmt_money(us100 * 10, 0)} for 1,000 miles and {fmt_money(us100 * 120, 0)} for 12,000 miles a year, for an EV that goes "
             f"{EV_MI_PER_KWH:g} miles per kWh with {EV_LOSS * 100:.0f}% charging losses."),
            ("Which state is cheapest for charging an EV at home?",
             f"{lo['name']}, where electricity cost {fmt_cents(lo['price'])} per kWh in {m}: about {fmt_money(per100(lo['price']))} per 100 miles."),
            ("Which state is the most expensive for charging an EV at home?",
             f"{hi['name']}, where electricity cost {fmt_cents(hi['price'])} per kWh in {m}: about {fmt_money(per100(hi['price']))} per 100 miles."),
            ("How many kWh does an electric car use per 100 miles?",
             f"About {EV_KWH_PER_100:.1f} kWh from the outlet for a car that goes {EV_MI_PER_KWH:g} miles per kWh, once {EV_LOSS * 100:.0f}% charging "
             f"losses are added. A more efficient car at 4 miles per kWh needs about {100 / 4 / (1 - EV_LOSS):.1f} kWh."),
            ("Is charging an EV cheaper than buying gas?",
             f"A {GAS_MPG} mpg gas car burns {gal100:.2f} gallons per 100 miles. At the U.S. average electricity price, home charging costs "
             f"{fmt_money(us100)} per 100 miles, so it is cheaper whenever gas costs more than {fmt_money(us100 / gal100)} a gallon. "
             f"In {hi['name']}, the most expensive state, the break-even is {fmt_money(per100(hi['price']) / gal100)} a gallon."),
        ]
        body = (f'<h1>Cost to charge an electric car at home, by state</h1><p class="lede">What home charging costs in every state and D.C. at the '
                f'average residential electricity price for {esc(m)}, from official EIA data. The U.S. average is <strong>{fmt_money(us100)} per 100 miles</strong>.</p>'
                f'{freshness(S)}{facts}{self.ad("top")}<h2>EV charging cost, all states</h2>'
                f'<p class="small muted">Select a column heading to sort. 1,000 miles is roughly a month of driving; 12,000 miles, roughly a year.</p>'
                f'{table}{self.ad("in_content")}'
                '<h2>How the cost is worked out</h2>'
                f'<p>Cost per 100 miles = 100 ÷ {EV_MI_PER_KWH:g} miles per kWh ÷ {1 - EV_LOSS:.2f} (for {EV_LOSS * 100:.0f}% charging losses) × the state\'s price. '
                f'That is {EV_KWH_PER_100:.1f} kWh per 100 miles. Your own car\'s efficiency and your utility\'s rate change the answer: '
                f'<a href="{calc}">use the EV charging cost calculator</a> with your numbers.</p>'
                '<h2>EV or gas: the break-even gas price</h2>'
                f'<p>A gas car that gets {GAS_MPG} mpg burns {gal100:.2f} gallons every 100 miles. Divide a state\'s EV cost per 100 miles by {gal100:.2f} '
                f'and you get the gas price at which both cost the same: {fmt_money(us100 / gal100)} a gallon at the U.S. average electricity price, '
                f'and {fmt_money(per100(hi["price"]) / gal100)} in {esc(hi["name"])}, the most expensive state.</p>'
                '<h2>Paying less to charge</h2><p>Many utilities offer time-of-use or EV rates with cheaper electricity overnight, which is when most home '
                'charging happens. Check your utility\'s rate options before you set a charging schedule. Public fast chargers usually cost more per kWh than charging at home.</p>'
                + faq_html(faqs, "Common questions")
                + f'<h2>More comparisons</h2>{self.compare_list(skip=EV_PAGE)}'
                + self.ad("bottom")
                + self.sources(f'<p>EV assumptions: {EV_MI_PER_KWH:g} miles per kWh, {EV_LOSS * 100:.0f}% charging losses, home charging at the state\'s average residential price. '
                               'That price spreads fixed monthly charges over every kWh, so the extra cost of adding a car to a bill you already pay is usually a little lower.</p>'))
        ld = [self.dataset_ld(EV_PAGE, f"Home electric vehicle charging cost by U.S. state, {m}",
                              f"Cost to charge an electric car at home per 100 miles in all 50 states and D.C., at the average residential electricity price for {m}.",
                              S["latest_period"]), faq_ld(faqs)]
        html = self.layout(path=EV_PAGE, title=f"Cost to Charge an Electric Car at Home by State ({ms})",
                           description=(f"Home EV charging costs {fmt_money(us100)} per 100 miles at the U.S. average electricity price. "
                                        f"Every state, from {lo['name']} ({fmt_money(per100(lo['price']))}) to {hi['name']} ({fmt_money(per100(hi['price']))}), and the gas break-even."),
                           body=body, crumbs=[("Home", "/"), ("Electricity rates", "/electricity-rates/"), ("EV charging cost by state", None)],
                           ld=ld, og_key="calc:ev-charging-cost", scripts=("site.js",), nav="/electricity-rates/", og_type="article")
        self.write(EV_PAGE, html, 0.9, lastmod=self.mixed_lastmod())
        return True

    def dataset_ld(self, path, name, description, coverage):
        return {"@context": "https://schema.org", "@type": "Dataset", "name": name, "description": description,
                "url": self.abs(path), "isAccessibleForFree": True,
                "creator": {"@type": "Organization", "name": "U.S. Energy Information Administration", "url": "https://www.eia.gov"},
                "license": "https://www.eia.gov/about/copyrights_reuse.php",
                "spatialCoverage": {"@type": "Place", "name": "United States"}, "temporalCoverage": coverage,
                "variableMeasured": ["Average residential electricity price (cents per kWh)"]}

    def mixed_lastmod(self):
        """Pages built from both EIA data and hand-written text change when either does."""
        return max(self.content_date, self.data_lastmod())

    def data_lastmod(self):
        fa = self.S.get("fetched_at")
        return fa[:10] if fa else self.build_date

    def rates_table(self, states, change=True):
        head = ('<thead><tr><th data-sort="text"><button type="button">State</button></th>'
                '<th class="r" data-sort="num" aria-sort="ascending"><button type="button">Price per kWh</button></th>'
                '<th class="r" data-sort="num"><button type="button">vs U.S.</button></th>'
                + ('<th class="r" data-sort="num"><button type="button">Change</button></th>' if change else "")
                + '<th class="r" data-sort="num"><button type="button">Usage</button></th>'
                '<th class="r" data-sort="num"><button type="button">Average bill</button></th></tr></thead>')
        rows = []
        for s in sorted(states, key=lambda x: (x["price"] or 999)):
            ch = s["change_pct"]
            rows.append(
                f'<tr><td data-v="{esc(s["name"])}"><a href="{self.state_url(s)}">{esc(s["name"])}</a></td>'
                f'<td class="r" data-v="{s["price"]:.2f}">{fmt_cents(s["price"])}</td>'
                f'<td class="r" data-v="{s["vs_us_pct"]:.1f}">{"+" if s["vs_us_pct"] > 0 else ""}{s["vs_us_pct"]:.0f}%</td>'
                + (f'<td class="r" data-v="{ch if ch is not None else ""}"><span class="{"up" if (ch or 0) > 0 else "down"}">{("+" if (ch or 0) > 0 else "") + f"{ch:.1f}%" if ch is not None else "-"}</span></td>' if change else "")
                + f'<td class="r" data-v="{s["avg_kwh"] or ""}">{fmt_int(s["avg_kwh"]) + " kWh" if s["avg_kwh"] else "-"}</td>'
                f'<td class="r" data-v="{s["avg_bill"] or ""}">{fmt_money(s["avg_bill"]) if s["avg_bill"] else "-"}</td></tr>')
        return f'<div class="table-wrap"><table class="data" data-sortable>{head}<tbody>{"".join(rows)}</tbody></table></div>'

    def rates_index(self):
        S, us = self.S, self.S["us"]
        priced = sorted([s for s in S["states"] if s["price"]], key=lambda s: s["price"])
        lo, hi = priced[0], priced[-1]
        m = month_name(S["latest_period"])
        change_label = S["states"][0]["change_label"]
        facts = (f'<div class="facts"><div><strong>{fmt_cents(us["price"])}</strong><span>U.S. average per kWh, {esc(m)}</span></div>'
                 f'<div><strong>{fmt_money(us["avg_bill"], 0)}</strong><span>U.S. average monthly bill ({esc(us["usage_basis"])})</span></div>'
                 f'<div><strong>{fmt_cents(lo["price"])} to {fmt_cents(hi["price"])}</strong><span>{esc(lo["name"])} to {esc(hi["name"])}</span></div></div>')
        chart = ""
        if len(us["trend"]) >= 6:
            chart = (f'<h2>U.S. average price</h2><figure class="chart">{trend_svg(us["trend"], None, "Line chart of the U.S. average residential electricity price by month", "U.S. average")}'
                     '</figure>')
        choice_states = [s for s in sorted(S["states"], key=lambda x: x["name"]) if s["code"] in self.choice and s["price"]]
        choice_html = ""
        if choice_states:
            links = ", ".join(f'<a href="{self.state_url(s)}">{esc(s["name"])}</a>' for s in choice_states)
            choice_html = ('<h2>States where you can choose your supplier</h2><p>In these places most homes can buy the supply part of their '
                           f'electricity from a competing supplier, and in most of Texas they must: {links}. Each page links to the state '
                           'regulator\'s own comparison site. Everywhere else, your local utility is the only seller.</p>')
        body = (f'<h1>Electricity rates by state</h1><p class="lede">Average residential price per kWh in {esc(m)} for all 50 states and D.C., '
                f'with usage and bills. Data from the U.S. Energy Information Administration, refreshed when EIA publishes a new month.</p>'
                f'{freshness(S)}{facts}{tilemap(self.map_rows())}{self.ad("top")}<h2>All states, ranked</h2><p class="small muted">Select a column heading to sort. Change is {esc(change_label)}.</p>'
                f'{self.rates_table(priced)}{self.ad("in_content")}{chart}'
                '<h2>Why prices differ so much</h2><p>The price per kWh mostly reflects how a state\'s power is generated and delivered: fuel costs, '
                'grid and storm-hardening investment, and state policy. Bills also depend on how much electricity homes use, which climate and '
                'the share of homes heating with electricity drive. That is why some lower-price Southern states still have higher average bills.</p>'
                f'{choice_html}'
                + (f'<h2>More comparisons</h2>{self.compare_list(skip="/electricity-rates/")}' if (self.has_bill_page or self.has_ev_page) else "")
                + self.sources())
        html = self.layout(path="/electricity-rates/", title=f"Electricity Rates by State ({month_short(S['latest_period'])}): Cost per kWh, All 50 Ranked",
                           description=(f"The U.S. average electricity rate was {fmt_cents(us['price'])} per kWh in {m}, from {fmt_cents(lo['price'])} in {lo['name']} "
                                        f"to {fmt_cents(hi['price'])} in {hi['name']}. Price per kWh, usage and monthly bill for every state."),
                           body=body, crumbs=[("Home", "/"), ("Electricity rates", None)], og_key="rates",
                           ld=[self.dataset_ld("/electricity-rates/", f"Residential electricity prices by U.S. state, {m}",
                                               f"Average residential electricity price, usage and monthly bill for all 50 states and D.C. in {m}.",
                                               S["latest_period"])],
                           scripts=("site.js",), nav="/electricity-rates/")
        self.write("/electricity-rates/", html, 1.0, lastmod=self.mixed_lastmod())

    # ------------------------------------------------------------ monthly reports (live data only)
    def reports(self):
        eia = load_eia()
        if not eia or self.S["mode"] != "live":
            return []
        states = eia["states"]
        names = {s["code"]: s for s in self.S["states"]}
        months = sorted({r["period"] for r in states.get("TX", [])}, reverse=True)
        made = []
        for mth in months[:6]:
            ya = add_months(mth, -12)
            rows = []
            for code, srows in states.items():
                if code not in names:
                    continue
                cur = next((r for r in srows if r["period"] == mth), None)
                old = next((r for r in srows if r["period"] == ya), None)
                if cur and old and cur["price"] and old["price"]:
                    rows.append((code, cur["price"], (cur["price"] - old["price"]) / old["price"] * 100))
            if len(rows) < 50:
                continue
            us_rows = states.get("US") or []
            usc = next((r for r in us_rows if r["period"] == mth), None)
            uso = next((r for r in us_rows if r["period"] == ya), None)
            if usc and uso and usc["price"] and uso["price"]:
                us_price, us_change = usc["price"], (usc["price"] - uso["price"]) / uso["price"] * 100
            else:
                us_price, us_change = None, None
            made.append(mth)
            self.report_page(mth, rows, us_price, us_change, names)
        if made:
            items = "".join(f'<li><a href="{self.url("/reports/" + m + "/")}">Electricity prices by state, {month_name(m)}</a></li>' for m in made)
            body = ('<h1>Monthly electricity price reports</h1><p class="lede">A new report each time the U.S. Energy Information Administration '
                    f'publishes another month of state data, usually about two months after the month ends.</p><ul>{items}</ul>')
            html = self.layout(path="/reports/", title="Monthly Electricity Price Reports by State | Home Cost Pulse",
                               description="Monthly reports on residential electricity prices in every U.S. state: biggest increases, biggest decreases and the full ranking.",
                               body=body, crumbs=[("Home", "/"), ("Monthly reports", None)], nav="/reports/")
            self.write("/reports/", html, 0.7, lastmod=self.data_lastmod())
        return made

    def report_page(self, mth, rows, us_price, us_change, names):
        path = f"/reports/{mth}/"
        m, ya = month_name(mth), month_name(add_months(mth, -12))
        ups = [r for r in sorted(rows, key=lambda r: -r[2]) if r[2] > 0][:5]
        downs = [r for r in sorted(rows, key=lambda r: r[2]) if r[2] < 0][:5]
        ranked = sorted(rows, key=lambda r: r[1])

        def bars(items, cls):
            if not items:
                return '<p class="muted">No state moved in this direction over the year.</p>'
            return f'<ol class="bars {cls}">' + "".join(
                f'<li><a href="{self.state_url(names[c])}">{esc(names[c]["name"])}</a><span class="bar" style="width:{max(abs(ch), 0.5) / max(abs(items[0][2]), 0.5) * 100:.0f}%"></span>'
                f'<span class="v">{"+" if ch > 0 else ""}{ch:.1f}%</span></li>' for c, p, ch in items) + "</ol>"

        lead = f"The average U.S. home paid {fmt_cents(us_price)} per kWh in {m}, {change_phrase(us_change)} from {ya}." if us_price else ""
        table_rows = "".join(
            f'<tr><td data-v="{i}">{i}</td><td data-v="{esc(names[c]["name"])}"><a href="{self.state_url(names[c])}">{esc(names[c]["name"])}</a></td>'
            f'<td class="r" data-v="{p:.2f}">{fmt_cents(p)}</td><td class="r" data-v="{ch:.2f}"><span class="{"up" if ch > 0 else "down"}">{"+" if ch > 0 else ""}{ch:.1f}%</span></td></tr>'
            for i, (c, p, ch) in enumerate(ranked, 1))
        body = (f'<h1>Electricity prices by state, {esc(m)}</h1><p class="lede">{esc(lead)} '
                f'Here is every state, from the cheapest to the most expensive, and where prices moved most over the year.</p>'
                f'<div class="facts"><div><strong>{fmt_cents(ranked[0][1])}</strong><span>Lowest: {esc(names[ranked[0][0]]["name"])}</span></div>'
                f'<div><strong>{fmt_cents(ranked[-1][1])}</strong><span>Highest: {esc(names[ranked[-1][0]]["name"])}</span></div>'
                f'<div><strong>{sum(1 for r in rows if r[2] > 0)} of {len(rows)}</strong><span>Places with higher prices than in {esc(ya)} (50 states and D.C.)</span></div></div>'
                f'{tilemap(self.map_rows({c: (p, ch) for c, p, ch in rows}), default="change")}'
                f'{self.ad("top")}<div class="split"><div><h2>Biggest increases</h2>{bars(ups, "high")}</div>'
                f'<div><h2>Biggest decreases</h2>{bars(downs, "low")}</div></div>'
                f'<h2>All states, {esc(m)}</h2><div class="table-wrap"><table class="data" data-sortable><thead><tr>'
                '<th data-sort="num" aria-sort="ascending"><button type="button">Rank</button></th><th data-sort="text"><button type="button">State</button></th>'
                '<th class="r" data-sort="num"><button type="button">Price</button></th><th class="r" data-sort="num"><button type="button">Change in a year</button></th>'
                f'</tr></thead><tbody>{table_rows}</tbody></table></div>{self.report_reuse(mth, path)}{self.ad("bottom")}'
                + self.sources())
        key = f"map:{mth}" if f"map:{mth}" in self.og else "rates"
        html = self.layout(path=path, title=f"Electricity Prices by State, {m}: Every State Ranked",
                           description=f"Residential electricity prices in all 50 states and D.C. for {m}: cheapest, most expensive and the biggest changes since {ya}.",
                           body=body, crumbs=[("Home", "/"), ("Monthly reports", "/reports/"), (m, None)], scripts=("site.js",),
                           ld=[self.dataset_ld(path, f"Residential electricity prices by U.S. state, {m}",
                                               f"Residential electricity price in every U.S. state for {m}, with the change since {ya}.", mth)],
                           og_key=key, nav="/reports/", og_type="article")
        self.write(path, html, 0.7, lastmod=self.data_lastmod())

    def report_reuse(self, mth, path) -> str:
        """Map image, citation and data links for anyone writing about the month."""
        m = month_name(mth)
        img = self.og.get(f"map:{mth}")
        cite = f'Home Cost Pulse, "Electricity prices by state, {m}," {self.abs(path)}. Data: U.S. Energy Information Administration.'
        pic = ""
        if img:
            pic = (f'<figure class="reuse"><img src="{self.url(img)}" width="1200" height="630" loading="lazy" decoding="async" alt="Map of the change in residential electricity prices by state over the year to {m}">'
                   f'<figcaption><a href="{self.url(img)}" download>Download this map (PNG)</a></figcaption></figure>')
        return (f'<h2 id="reuse">Use this report</h2><p>Writing about electricity prices? You are free to use the map and the numbers. Please link to this page as the source.</p>{pic}'
                f'<blockquote class="cite" id="cite">{esc(cite)}</blockquote><p><button type="button" data-copy="#cite" hidden>Copy citation</button></p>'
                f'<p>The full tables are on the <a href="{self.url(DATA_PAGE)}">data downloads</a> page, as CSV and JSON.</p>')

    # ------------------------------------------------------------ home + static pages
    def home(self, reports):
        S, us = self.S, self.S["us"]
        priced = sorted([s for s in S["states"] if s["price"]], key=lambda s: s["price"])
        m = month_name(S["latest_period"])

        def rank(items):
            return '<ol class="rank">' + "".join(f'<li><a href="{self.state_url(s)}">{esc(s["name"])}</a><span class="num">{fmt_cents(s["price"])}</span></li>' for s in items) + "</ol>"
        if self.has_check:
            hero = ('<section class="hero"><h1>Is your electric bill too high?</h1>'
                    '<p class="lede">Compare it with the average home in your state for the same month. Official U.S. government data, no sign-up.</p>'
                    f'{self.check_form()}</section>')
        else:
            hero = ('<section class="hero"><h1>What does electricity cost where you live?</h1>'
                    f'<p class="lede">Official electricity prices for all 50 states and D.C., {esc(m)}.</p></section>')
        line = (f'The average U.S. home paid <strong>{fmt_cents(us["price"])} per kWh</strong> in {esc(m)}'
                + (f', {change_phrase(us["change_pct"])} from a year earlier' if us["change_pct"] is not None else "")
                + f'. Over the {esc(us["usage_basis"])} it used {fmt_int(us["avg_kwh"])} kWh a month at {fmt_cents(us["price_12m"])} and paid <strong>{fmt_money(us["avg_bill"], 0)} a month</strong>.')
        board = (f'<section class="board"><h2>What electricity costs in each state</h2><p>{line}</p>'
                 f'<div class="board-grid">{tilemap(self.map_rows())}'
                 f'<div class="board-side"><div><h3>Lowest prices</h3>{rank(priced[:5])}</div><div><h3>Highest prices</h3>{rank(list(reversed(priced[-5:])))}</div>'
                 f'<p><a href="{self.url("/electricity-rates/")}">All states in one table</a></p></div></div>{freshness(S)}</section>')
        report_link = (f'<li><a href="{self.url("/reports/" + reports[0] + "/")}">The {esc(month_name(reports[0]))} report</a>'
                       '<span>Where prices rose and fell most over the year, with a map you can reuse.</span></li>') if reports else ""
        tools = ('<h2>Work out a cost</h2><ul class="tools">' + "".join(
            f'<li><a href="{self.url(u)}">{esc(t)}</a><span>{esc(d)}</span></li>' for t, u, d in
            [(c["h1"], f'/calculators/{c["slug"]}/', c["short"]) for c in self.calcs if c["group"] == "energy"]
            + [("What appliances cost to run", APPLIANCES, "21 appliances, from air conditioning to Wi-Fi, at your state's price.")]
            + ([("Is your bill too high?", CHECK_PAGE, "Your bill against the average home, same state, same month.")] if self.has_check else [])) + "</ul>")
        body = (hero + self.ad("top") + board + tools + self.ad("in_content")
                + '<div class="split"><section><h2>Compare states</h2><ul class="calc-list stack">'
                + report_link
                + f'<li><a href="{self.url(BILL_PAGE)}">Average electric bill by state</a><span>Every state ranked by its monthly bill, with usage.</span></li>'
                f'<li><a href="{self.url(EV_PAGE)}">Cost to charge an electric car by state</a><span>Home charging per 100 miles, per month and per year.</span></li>'
                f'<li><a href="{self.url(DATA_PAGE)}">Download the data</a><span>Every table as CSV or JSON, free to reuse.</span></li></ul></section>'
                f'<section>{self.promo_video()}</section></div>'
                f'<h2>Every state</h2>{self.states_grid()}'
                '<h2>Where the numbers come from</h2><p>Prices, usage and bills come from the '
                f'<a href="{EIA_TABLE}" rel="noopener">U.S. Energy Information Administration</a>, which collects them from utilities every month. '
                'Solar output is an estimate from PVWatts, the model run by the National Laboratory of the Rockies. '
                f'Every formula is written out on the <a href="{self.url("/methodology/")}">How we calculate</a> page.</p>')
        if self.has_check:
            body += self.check_json()
        # Site name for Google: searches for "home cost pulse" showed other "Home Pulse" brands first (Dec 2026).
        # WebSite name + alternateName on the home page is how Google picks a site name.
        name = self.cfg["site_name"]
        video_ld = self.promo_video_ld()
        ld = [{"@context": "https://schema.org", "@type": "WebSite", "@id": self.abs("/#website"), "name": name,
               "alternateName": [name.replace(" ", ""), "homecostpulse.com"], "url": self.abs("/"),
               "description": self.cfg.get("tagline", ""), "inLanguage": self.cfg.get("language", "en-US"),
               "publisher": {"@id": self.abs("/#publisher")}},
              self.publisher_ld()] + ([video_ld] if video_ld else [])
        html = self.layout(path="/", title=f"{self.cfg['site_name']}: Electricity Rates by State & Electric Bill Check",
                           description=f"Is your electric bill too high? Compare it with your state's average, see official electricity prices for every state ({m}), and work out appliance, EV and solar costs.",
                           body=body, ld=ld, og_key="home", scripts=("calc-core.js", "site.js"))
        self.write("/", html, 1.0, lastmod=self.mixed_lastmod())

    # Promo video on the home page (Dec 2026). The files sit in assets/; the page shows only a poster until
    # the visitor presses Play, then site.js loads the vertical cut on phones and the 16:9 cut elsewhere.
    PROMO = {"wide": "promo-16x9.mp4", "tall": "promo-9x16.mp4", "poster_wide": "promo-poster-16x9.jpg",
             "poster_tall": "promo-poster-9x16.jpg", "seconds": 50, "uploaded": "2026-12-28", "data": "October 2026"}

    def promo_files_ok(self) -> bool:
        return all((ASSETS_DIR / self.PROMO[k]).is_file() for k in ("wide", "tall", "poster_wide", "poster_tall"))

    def promo_video(self) -> str:
        if not self.promo_files_ok():
            return ""
        p = self.PROMO
        secs = p["seconds"]
        length = f"{secs // 60}:{secs % 60:02d}"
        return (
            '<section class="promo" aria-labelledby="promo-title">'
            '<h2 id="promo-title">The site in one minute</h2>'
            f'<div class="promo-player" data-wide="{self.asset(p["wide"])}" data-tall="{self.asset(p["tall"])}" '
            f'data-poster-wide="{self.asset(p["poster_wide"])}" data-poster-tall="{self.asset(p["poster_tall"])}">'
            f'<button type="button" class="promo-play" aria-label="Play the {length} video about Home Cost Pulse, with sound">'
            f'<picture><source media="(max-width: 640px)" srcset="{self.asset(p["poster_tall"])}">'
            f'<img src="{self.asset(p["poster_wide"])}" width="1280" height="720" alt="" loading="lazy" decoding="async"></picture>'
            f'<span class="promo-cta"><span class="promo-icon" aria-hidden="true"></span>Play video <span class="promo-len">{length} · with sound</span></span>'
            '</button>'
            f'<noscript><video controls preload="none" poster="{self.asset(p["poster_wide"])}" src="{self.asset(p["wide"])}"></video></noscript>'
            '</div>'
            f'<p class="small muted">Recorded with {self.PROMO["data"]} figures. Captions are in the video.</p>'
            '</section>')

    def promo_video_ld(self):
        if not self.promo_files_ok():
            return None
        p = self.PROMO
        return {"@context": "https://schema.org", "@type": "VideoObject",
                "name": f"{self.cfg['site_name']}: what electricity costs where you live",
                "description": "A one-minute tour of Home Cost Pulse: official EIA electricity prices for all 50 states and D.C., "
                               "average monthly bills, 36 months of prices and a monthly report.",
                "thumbnailUrl": [self.abs(f"/assets/{p['poster_wide']}")], "uploadDate": p["uploaded"],
                "duration": f"PT{p['seconds']}S", "contentUrl": self.abs(f"/assets/{p['wide']}"),
                "inLanguage": "en-US", "publisher": {"@id": self.abs("/#publisher")}}

    def publisher_ld(self):
        """The publisher as a schema.org Organization (site.config.json), on the home and About pages."""
        cfg = self.cfg
        org = {"@context": "https://schema.org", "@type": "Organization", "@id": self.abs("/#publisher"),
               "name": cfg.get("publisher_name", cfg["site_name"]), "url": cfg.get("publisher_url") or self.abs("/"),
               "logo": self.abs("/favicon.svg")}
        if cfg.get("publisher_description"):
            org["description"] = cfg["publisher_description"]
        if cfg.get("contact_email"):
            org["email"] = cfg["contact_email"]
            org["contactPoint"] = {"@type": "ContactPoint", "contactType": "customer support", "email": cfg["contact_email"], "availableLanguage": "English"}
        return org

    def static_pages(self):
        cfg, S = self.cfg, self.S
        pub, site, mail = cfg.get("publisher_name", cfg["site_name"]), cfg["site_name"], cfg.get("contact_email", "")
        form_key = (cfg.get("contact_form", {}) or {}).get("web3forms_access_key", "").strip()
        mail_link = f'<a href="mailto:{esc(mail)}">{esc(mail)}</a>' if mail else ""
        pub_url = cfg.get("publisher_url", "")
        pub_desc = cfg.get("publisher_description", "")
        if form_key:  # visitors write through the form; the public address is shown next to it
            reach = f'<a href="{self.url("/contact/")}">contact form</a>' + (f" or at {mail_link}" if mail else "")
            contact_block = f"""
<form class="contact-form" action="https://api.web3forms.com/submit" method="post" data-contact-form>
<input type="hidden" name="access_key" value="{esc(form_key)}">
<input type="hidden" name="subject" value="[{esc(site)}] Contact form">
<input type="hidden" name="from_name" value="{esc(site)}">
<div class="cf-row">
<div class="field"><label for="cf-name">Your name <span class="opt">(optional)</span></label><input id="cf-name" name="name" type="text" autocomplete="name" maxlength="80"></div>
<div class="field"><label for="cf-email">Your email <span class="opt">(optional, so we can reply)</span></label><input id="cf-email" name="email" type="email" autocomplete="email" inputmode="email" maxlength="120"></div>
</div>
<div class="field"><label for="cf-topic">Subject</label><select id="cf-topic" name="topic">
<option value="correction">A number or calculation looks wrong</option><option value="idea">An idea for a new calculator</option>
<option value="problem">A problem with the site</option><option value="privacy">A privacy request</option><option value="other">Something else</option></select></div>
<div class="field"><label for="cf-message">Message</label>
<textarea id="cf-message" name="message" rows="7" minlength="10" maxlength="5000" required aria-describedby="cf-hint"></textarea>
<p id="cf-hint" class="hint">For a correction, tell us the page and the number you think is right.</p></div>
<input type="checkbox" name="botcheck" tabindex="-1" autocomplete="off" hidden>
<div class="cf-send"><button type="submit">Send the message</button><p class="cf-status" role="status" aria-live="polite" data-contact-status></p></div>
</form>""" + (f'<p>You can also email {mail_link}.</p>' if mail else "")
        else:
            reach = f'<a href="mailto:{esc(mail)}">{esc(mail)}</a>'
            contact_block = f'<p>Email: {reach}</p>'
        sol = S.get("solar_meta", {}).get("system", {})
        funding = "The site is free to use and may show advertising. Ads never change the numbers. "
        funding += ("Some buttons are affiliate links: if you use one, we may earn a commission at no cost to you. Each one is labeled where it appears, "
                    "and partners have no say over the data or the calculations." if self.has_partners()
                    else "If we ever add affiliate links, they will be labeled where they appear.")
        partner_privacy = ("<h2>Affiliate links</h2><p>Some buttons are affiliate links, and each one is labeled. If you click one, the partner's site may set a cookie "
                           "to record that you came from here, under its own privacy policy. We do not send it what you typed.</p>\n" if self.has_partners() else "")
        pages = {
            "/about/": ("About Home Cost Pulse", f"Who publishes {site}, where the data comes from and how the site is funded.", f"""
<h1>About {esc(site)}</h1>
<p class="lede">{esc(site)} answers one question for U.S. households: what will this cost me? It turns official public data into plain numbers and free calculators.</p>
<h2>Publisher</h2><p><strong>{esc(pub)}</strong>: {esc(pub_desc)}{f' Website: <a href="{esc(pub_url)}" rel="noopener">{esc(pub_url.split("//")[-1].rstrip("/"))}</a>.' if pub_url else ''}</p>
{f'<p>Contact: {mail_link}</p>' if mail else ''}
<h2>How the content is researched</h2><p>Data pages, calculators and guides are researched and written independently from public sources and updated when those sources publish new figures. Electricity prices, usage and bills come from the U.S. Energy Information Administration (EIA). Solar output estimates come from PVWatts, run by the National Laboratory of the Rockies (formerly NREL). Appliance, car and solar results are estimates, with their assumptions shown next to them. Every formula is on the <a href="{self.url("/methodology/")}">How we calculate</a> page.</p>
<h2>Independence</h2><p>This site ({esc(cfg["site_url"].split("//")[-1])}) is an independent resource published by {esc(pub)}. It is not affiliated with any government agency, utility or energy retailer, and none of them pays us.</p>
<h2>How the site is funded</h2><p>{funding}</p>
<h2>Corrections</h2><p>Found a mistake? Tell us through the {reach} and we will fix it.</p>"""),
            "/methodology/": ("How We Calculate", "Data sources, formulas and update schedule behind every number on the site.", f"""
<h1>How we calculate</h1>
<p class="lede">Every number on this site comes from a public source or a formula written out below.</p>
<h2>Electricity prices, usage and bills</h2>
<p>Source: U.S. Energy Information Administration (EIA), electricity retail sales, residential sector, by state and month (API route electricity/retail-sales). EIA collects these figures from utilities and publishes them in its Electric Power Monthly, usually about two months after the month ends. This site checks for new data every week and rebuilds when EIA publishes a new month.</p>
<ul><li>Price (cents per kWh) is EIA's average price: total residential revenue divided by kWh sold. Because it uses all residential revenue, it includes energy, delivery, fixed monthly customer charges and other fees, spread over every kWh sold.</li>
<li>Average monthly usage = residential kWh sold ÷ number of residential customers, averaged over the latest 12 months.</li>
<li>Average monthly bill = residential revenue ÷ number of residential customers, averaged over the same 12 months. It includes fixed monthly customer charges and other fees on the bill; some local taxes may be excluded.</li>
<li>Change is the price compared with the same month a year earlier.</li></ul>
<p>Monthly figures are preliminary and EIA revises them; when it does, the site picks up the revision on the next weekly check.</p>
<h3>Why usage times the latest price does not equal the average bill</h3>
<p>The headline price is for one month and the average bill covers 12. In {month_name(S["latest_period"])} the U.S. price was {fmt_cents(S["us"]["price"])}, but over the {esc(S["us"]["usage_basis"])} homes paid {fmt_cents(S["us"]["price_12m"])} on average. {fmt_int(S["us"]["avg_kwh"])} kWh × {fmt_cents(S["us"]["price_12m"])} = {fmt_money(S["us"]["avg_kwh"] * S["us"]["price_12m"] / 100)}, the average monthly bill. Each state page shows the 12-month price next to the bill for this reason.</p>
<h2>Measured or estimated</h2>
<div class="table-wrap"><table class="data"><thead><tr><th>Figure</th><th>Type</th><th>Source</th><th>Updated</th></tr></thead><tbody>
<tr><td>Price, usage and bill by state</td><td>Measured</td><td>EIA monthly survey of utilities</td><td>Monthly</td></tr>
<tr><td>Price and bill by utility</td><td>Measured</td><td>EIA Form 861</td><td>Yearly</td></tr>
<tr><td>Bill check</td><td>Measured average against your own bill</td><td>EIA, and what you type</td><td>Monthly</td></tr>
<tr><td>Solar output</td><td>Estimated</td><td>PVWatts model</td><td>Yearly</td></tr>
<tr><td>Appliance, EV and solar costs</td><td>Estimated</td><td>EIA price and the assumptions shown with each result</td><td>Monthly</td></tr></tbody></table></div>
<h2>Check the numbers yourself</h2>{self.source_links()}<p>Our own tables are on the <a href="{self.url(DATA_PAGE)}">data downloads</a> page.</p>
<h2>Solar output</h2><p>Source: PVWatts v8 by the National Laboratory of the Rockies (formerly NREL), for one large city per state, using a fixed roof-mounted system facing south ({esc(sol.get("azimuth", 180))}° azimuth) at a {esc(sol.get("tilt", 20))}° tilt with {esc(sol.get("losses", 14))}% system losses and standard modules. Your roof's direction, shading and tilt change the result.</p>
<h2>Calculators</h2><p>Each calculator page explains its own formula. The math runs in your browser; nothing you type is sent anywhere.</p>
<p>Calculators that load a state price use the all-in average, which spreads fixed monthly charges over every kWh. That is right for a whole bill. For one appliance or a solar system it slightly overstates what you save, because the fixed charge stays; the solar calculator takes it out.</p>
<h2>Bill check</h2><p>The <a href="{self.url(CHECK_PAGE) if self.has_check else self.url("/calculators/")}">bill check</a> compares your bill with the average home in the same state and calendar month. It splits the difference in two: usage gap × the average of the two prices, and price gap × the average of the two usages. The two parts add up to the whole difference.</p>
<h2>Choosing a supplier</h2><p>Some state pages explain that homes there can choose their electricity supplier. That list follows the U.S. Energy Information Administration's description of retail choice and is reviewed by hand, and each page links to the state regulator's own site. Rules differ by utility, so confirm with yours.</p>
<h2>What these numbers are not</h2><p>They are averages and estimates for planning. They are not a quote, a bill, or financial, tax or legal advice. Your utility's tariff and your installer's quote are the final word.</p>"""),
            "/privacy/": ("Privacy Policy", f"How {site} handles calculator inputs, analytics, cookies, advertising and the contact form, and how to make a privacy request.", f"""
<h1>Privacy policy</h1><p class="lede">Last updated {esc(self.pages_date)}.</p>
<h2>What you type into calculators</h2><p>Calculator inputs are processed in your browser. We do not receive or store them. The bill check remembers the last bill you typed until you close that browser tab, so it can compare it with every state.</p>
<h2>Analytics</h2><p>We use Google Analytics to count visits and see which pages are useful. It sets cookies and collects technical data such as pages viewed, approximate location, device and browser type. What you type into a calculator or the bill check is not sent to it.</p>
<h2>Advertising</h2><p>We may show ads from third-party networks. These partners may use cookies or similar technologies to show ads and measure them, including ads based on your interests. You can control interest-based ads through your browser settings and, where available, the consent message shown on this site. Google's use of advertising cookies is explained at <a href="https://policies.google.com/technologies/ads">policies.google.com/technologies/ads</a>.</p>
{partner_privacy}<h2>Children</h2><p>This site is not directed to children under 13 and we do not knowingly collect their data.</p>
<h2>Your choices and rights</h2><p>Depending on where you live (for example California, the EU or the UK), you may have rights to access, delete or opt out of the sale or sharing of personal data. Use the {reach} to make a request.</p>
<h2>Contact form</h2><p>Messages sent through the contact form are delivered to us by Web3Forms, a form service. We use what you write, and your email address if you give one, only to answer you.</p>
<h2>Contact</h2><p>{esc(pub)}, through the {reach}.</p>"""),
            "/terms/": ("Terms of Use", f"Terms for using {site}: estimates and public statistics for general information, not quotes, bills or professional advice.", f"""
<h1>Terms of use</h1><p class="lede">Last updated {esc(self.pages_date)}.</p>
<p>{esc(site)} provides estimates and public statistics for general information. They are not quotes, bills, or financial, tax, or legal advice. Always confirm prices with your utility and get professional quotes before you buy.</p>
<p>We work to keep the data accurate and current but provide the site "as is", without warranties of any kind. We are not liable for decisions made using it.</p>
<p>Government data on this site (EIA and NLR) is public domain and credited to its source. The site's design, text and code belong to {esc(pub)}.</p>
<p>We may change these terms; the date above shows the latest version.</p>"""),
            "/contact/": ("Contact", f"Contact {site} with a question, a correction or an idea for a new calculator. Use the form; no account is needed.", f"""
<h1>Contact</h1><p class="lede">Questions, corrections or ideas for a new calculator are welcome.</p>
{contact_block}
<p>We cannot help with your utility account or bill disputes; please contact your utility for those.</p>"""),
        }
        about_ld = [{"@context": "https://schema.org", "@type": "AboutPage", "url": self.abs("/about/"), "name": f"About {site}",
                     "publisher": {"@id": self.abs("/#publisher")}}, self.publisher_ld()]
        for path, (title, desc, body) in pages.items():
            name = title if path != "/methodology/" else "How we calculate"
            html = self.layout(path=path, title=f"{title} | {site}", description=desc, body=body,
                               ld=about_ld if path == "/about/" else None,
                               crumbs=[("Home", "/"), (name, None)], nav=path if path == "/methodology/" else None,
                               scripts=("site.js",) if path == "/contact/" else ())
            self.write(path, html, 0.3, lastmod=self.pages_date)
        html = self.layout(path="/404.html", title=f"Page not found | {site}", description="This page does not exist.",
                           body=f'<h1>Page not found</h1><p class="lede">The address may be mistyped, or the page has moved.</p>'
                                f'<p><a href="{self.url("/electricity-rates/")}">See electricity rates by state</a> or '
                                f'<a href="{self.url("/calculators/")}">browse the calculators</a>.</p>')
        self.write("/404.html", html, sitemap=False)

    # ------------------------------------------------------------ technical files
    def technical_files(self):
        cfg = self.cfg
        urls = "".join(f"<url><loc>{esc(self.abs(p))}</loc><lastmod>{lm}</lastmod><priority>{pr:.1f}</priority></url>"
                       for p, lm, pr in sorted(self.pages))
        (DIST_DIR / "sitemap.xml").write_text('<?xml version="1.0" encoding="UTF-8"?>\n'
                                              f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>\n', encoding="utf-8")
        (DIST_DIR / "robots.txt").write_text(f"User-agent: *\nAllow: /\n\nSitemap: {self.abs('/sitemap.xml')}\n", encoding="utf-8")
        lines = cfg.get("ads", {}).get("ads_txt_lines") or []
        if lines:
            (DIST_DIR / "ads.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        for name, body in (cfg.get("site_verification", {}).get("files") or {}).items():
            if re.fullmatch(r"[A-Za-z0-9._-]+\.(txt|html)", name or ""):   # a plain file at the site root, nothing else
                (DIST_DIR / name).write_text(str(body), encoding="utf-8")
        key = cfg.get("indexnow_key", "")
        if key:
            (DIST_DIR / f"{key}.txt").write_text(key, encoding="utf-8")
        (DIST_DIR / ".nojekyll").write_text("", encoding="utf-8")

    # ------------------------------------------------------------ examples via node
    def compute_examples(self):
        node = shutil.which("node")
        if not node:
            log("Node.js not found: calculator pages will build without worked examples.")
            return
        jobs = [{"id": c["id"], "units": "us", "values": self.default_values(c)} for c in self.calcs]
        try:
            res = subprocess.run([node, str(ROOT / "scripts" / "calc_examples.js")], input=json.dumps({"jobs": jobs}),
                                 capture_output=True, text=True, timeout=60, check=True)
            self.examples = json.loads(res.stdout)
        except Exception as e:  # noqa: BLE001
            log(f"Worked examples skipped: {e}")


def main() -> int:
    cfg = load_config()
    meta = load_states_meta()
    S = summaries.build(meta, load_eia(), load_json(SEED_FILE), load_json(SOLAR_FILE))
    calcs = json.loads((CONTENT_DIR / "calculators.json").read_text(encoding="utf-8").replace("{year}", str(today().year)))["calculators"]
    log(f"Mode: {S['mode']}. Latest month: {S['latest_period']}. Solar data: {'yes' if S['has_solar'] else 'no'}.")

    if DIST_DIR.exists():
        shutil.rmtree(DIST_DIR)
    DIST_DIR.mkdir(parents=True)
    site = Site(cfg, S, calcs)
    site.copy_assets()
    site.compute_examples()

    if share_images.available() and os.environ.get("SKIP_IMAGES") != "1":
        try:
            site.og = share_images.generate(DIST_DIR, S, calcs, cfg, load_eia())
            log(f"Share images: {len(site.og)} Open Graph images plus Pinterest pins.")
        except Exception as e:  # noqa: BLE001
            log(f"Share images skipped: {e}")
    else:
        log("matplotlib not installed (or SKIP_IMAGES=1): building without share images.")

    reports = site.reports()
    site.has_bill_page = site.bill_page()
    site.has_ev_page = site.ev_page()
    site.appliance_pages()
    site.check_page()
    site.data_page()
    site.home(reports)
    site.rates_index()
    for s in S["states"]:
        if s["price"]:
            site.state_page(s)
    site.calculators_index()
    site.removed_calc_pages()
    for c in calcs:
        site.calc_page(c)
    site.static_pages()
    site.technical_files()
    log(f"Built {len(site.pages)} pages into {DIST_DIR.relative_to(ROOT)}/ ({len(reports)} monthly reports).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
