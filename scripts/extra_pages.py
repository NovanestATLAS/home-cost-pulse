"""Bill check, appliance cost pages and the data downloads page (a mixin for build_site.Site)."""
from __future__ import annotations

import csv
import io
import json
import re

from common import CONTENT_DIR, DIST_DIR, esc, fmt_cents, fmt_int, fmt_money, load_eia, load_json, month_name
from components import checker_data, dumps, equation_table, freshness, utility_name

CHECK_PAGE = "/calculators/electric-bill-check/"
APPLIANCES = "/appliance-costs/"
DATA_PAGE = "/data/"

# EIA pages where anyone can check the figures.
EIA_TABLE = "https://www.eia.gov/electricity/monthly/epm_table_grapher.php?t=epmt_5_6_a"
EIA_861M = "https://www.eia.gov/electricity/data/eia861m/"
EIA_861 = "https://www.eia.gov/electricity/data/eia861/"
EIA_BROWSER = "https://www.eia.gov/electricity/data/browser/"
EIA_API = "https://www.eia.gov/opendata/"

MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]


class ExtraPages:
    # ------------------------------------------------------------ bill check
    @property
    def has_check(self) -> bool:
        return self.S["mode"] == "live" and len(self.S["us"]["monthly"]) >= 12

    def check_form(self, state=None) -> str:
        """The bill check: form on the left, result slip on the right. Works for one state or any state."""
        S, us = self.S, self.S["us"]
        place = state or us
        last = place["monthly"][-1]
        by_month = {int(r["period"][5:]): r["period"] for r in us["monthly"]}
        opts = "".join(f'<option value="{by_month[m]}"{" selected" if by_month[m] == S["latest_period"] else ""}>{MONTHS[m - 1]}</option>'
                       for m in range(1, 13) if m in by_month)
        who = f'the average {state["name"]} home' if state else "the average U.S. home"
        pick = (f'<input type="hidden" name="state" value="{state["code"]}">' if state else
                f'<div class="field"><label for="ck-state">Your state</label><select id="ck-state" name="state">{self.state_options()}</select></div>')
        return (
            '<div class="check"><form class="calc check-form" data-bill-check novalidate>'
            f'{pick}<div class="field"><label for="ck-month">Month on the bill</label><select id="ck-month" name="month">{opts}</select></div>'
            '<div class="field"><label for="ck-bill">Total for electricity</label><div class="input-unit"><input id="ck-bill" name="bill" type="number" '
            'inputmode="decimal" min="0" step="0.01" placeholder="180" autocomplete="off"><span class="unit">$</span></div></div>'
            '<div class="field"><label for="ck-kwh">Electricity used <span class="opt">(optional)</span></label><div class="input-unit"><input id="ck-kwh" name="kwh" type="number" '
            'inputmode="decimal" min="0" step="1" placeholder="950" autocomplete="off"><span class="unit">kWh</span></div>'
            '<p class="help">With the kWh, we can tell whether the reason is how much you use or the price you pay.</p></div>'
            '<noscript><p class="note">The comparison needs JavaScript. The averages it uses are in the tables on each state page.</p></noscript></form>'
            '<div class="receipt"><div class="receipt-head"><strong>How your bill compares</strong><span>Source: EIA</span></div>'
            f'<div data-check-result aria-live="polite"><dl class="lines"><div class="line"><dt>{esc(who[0].upper() + who[1:])}, {month_name(last["period"])}</dt>'
            f'<dd>{fmt_money(last["bill"])}</dd></div><div class="line"><dt>Electricity used</dt><dd>{fmt_int(last["kwh"])} kWh</dd></div></dl>'
            '<p class="note">Type the total from your bill to compare it.</p></div></div></div>')

    def check_json(self, codes=None) -> str:
        d = checker_data(self.S, codes)
        d["base"] = self.url("/electricity-rates/")
        d["tools"] = self.url(APPLIANCES)
        d["chart"] = self.url(CHECK_PAGE) + "#chart"
        d["choice"] = [c for c in self.choice if codes is None or c in codes]
        return f'<script id="hcp-check" type="application/json">{dumps(d)}</script>'

    def check_page(self):
        if not self.has_check:
            return
        S, us = self.S, self.S["us"]
        m = us["monthly"]
        hi, lo = max(m, key=lambda r: r["bill"]), min(m, key=lambda r: r["bill"])
        states = [s for s in S["states"] if s["avg_bill"]]
        top, low = max(states, key=lambda s: s["avg_bill"]), min(states, key=lambda s: s["avg_bill"])
        faqs = [
            ("What is a normal electric bill?",
             f"The average U.S. home paid {fmt_money(us['avg_bill'], 0)} a month over the {us['usage_basis']}, but normal depends on the state and the month. "
             f"State averages run from {fmt_money(low['avg_bill'], 0)} in {low['name']} to {fmt_money(top['avg_bill'], 0)} in {top['name']}, and the national average moved "
             f"from {fmt_money(lo['bill'], 0)} in {month_name(lo['period'])} to {fmt_money(hi['bill'], 0)} in {month_name(hi['period'])}."),
            ("Why is my electric bill so high all of a sudden?",
             "Look at two numbers on the bill: the kWh used and the total divided by those kWh. If the kWh jumped, something ran longer, usually heating, cooling, hot water, "
             "a pool pump or a new appliance, or the utility estimated an earlier reading and is catching up. If the kWh are normal, the price went up: a rate change, "
             "the end of a fixed-price contract or a peak-hours rate."),
            ("Why compare with the same month instead of a yearly average?",
             "Bills follow the weather. A July bill compared with a yearly average looks high almost everywhere that uses air conditioning. Comparing July with July removes the season."),
            ("My bill is newer than the data. Is the comparison still fair?",
             f"EIA publishes each month about two months later, so the check uses the newest {month_name(S['latest_period']).split()[0]} and the 11 months before it. "
             "For a bill from a newer month it compares with the same month a year earlier and shows how much prices rose in your state over the last year."),
            ("Should I include gas or water if they are on the same bill?",
             "No. Enter only the electricity part: supply, delivery, and the electric customer charge, fees and taxes. Leave out gas, water, trash and any balance carried over from last month."),
        ]
        body = (f'<h1>Is your electric bill too high?</h1><p class="lede">Compare your bill with the average home in your state for the same month, using official EIA data. '
                f'Add your kWh and you also see why it differs: how much you use, or the price you pay.</p>{freshness(S)}'
                f'{self.check_form()}{equation_table(S, self.state_url)}{self.ad("in_content")}'
                '<h2>How the comparison works</h2>'
                '<p>The average bill is what all homes in a state paid for electricity in that month, divided by the number of residential customers. It includes delivery, fixed charges and most fees, so compare it with the full electricity total on your bill.</p>'
                '<p>The difference between your bill and the average has two causes. The usage part is the gap in kWh times the average of the two prices. The price part is the gap in price times the average of the two usages. Together they add up exactly to the difference.</p>'
                '<h2>What to do with the result</h2><ul>'
                f'<li><strong>If the reason is usage,</strong> start with heating, cooling and hot water. The <a href="{self.url(APPLIANCES)}">appliance cost list</a> shows what each one costs a month at your state\'s price.</li>'
                '<li><strong>If the reason is price,</strong> check which rate plan you are on. Ask your utility about other plans, and look for a fixed monthly charge: it weighs more when you use little.</li>'
                '<li><strong>If you live in a state with supplier choice,</strong> compare your supply price with the offers on the state regulator\'s own site. Your state page links to it.</li></ul>'
                '<p class="small muted">An average is not a target. A big family, an electric car, electric heating or a home office all raise a bill for good reasons.</p>'
                + self.faq_block(faqs, "Common questions")
                + f'<h2>Average bills in every state</h2>{self.compare_list()}{self.ad("bottom")}{self.sources()}')
        html = self.layout(path=CHECK_PAGE, title="Is My Electric Bill Too High? Compare It With Your State",
                           description="Enter your electric bill and see how it compares with the average home in your state for the same month, and whether the reason is your usage or your price. Official EIA data.",
                           body=body + self.check_json(), crumbs=[("Home", "/"), ("Calculators", "/calculators/"), ("Is your electric bill too high?", None)],
                           ld=[{"@context": "https://schema.org", "@type": "WebApplication", "name": "Electric bill check", "url": self.abs(CHECK_PAGE),
                                "applicationCategory": "UtilitiesApplication", "operatingSystem": "Any",
                                "description": "Compares an electric bill with the average home in the same state and month.",
                                "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD"}}, self.faq_ld(faqs)],
                           og_key="check", scripts=("calc-core.js", "site.js"), nav=CHECK_PAGE)
        self.write(CHECK_PAGE, html, 0.9, lastmod=self.mixed_lastmod())

    # ------------------------------------------------------------ appliance costs
    def money_fill(self, text: str) -> str:
        """{$360} -> cost of 360 kWh at the U.S. price; {lo$360} / {hi$360} -> in the cheapest / dearest state."""
        S, us = self.S, self.S["us"]
        priced = sorted([s for s in S["states"] if s["price"]], key=lambda s: s["price"])
        src = {"": us, "lo": priced[0], "hi": priced[-1]}

        def cost(m):
            v = float(m.group(2)) * src[m.group(1)]["price"] / 100
            return fmt_money(v, 0 if v >= 10 else 2)
        text = re.sub(r"\{(lo|hi|)\$([\d.]+)\}", cost, text)
        return (text.replace("{price}", fmt_cents(us["price"])).replace("{month}", month_name(S["latest_period"]))
                .replace("{lo}", priced[0]["name"]).replace("{hi}", priced[-1]["name"]))

    def cost_cells(self, kwh: float) -> str:
        p = self.S["us"]["price"] / 100
        return f'<td class="r" data-kwh="{kwh:g}">{fmt_money(kwh * p)}</td>'

    def cost_state_picker(self, label="Show costs for") -> str:
        """Filled and shown by site.js: without JavaScript the tables stay at the U.S. average."""
        return (f'<div class="cost-state" data-cost-state hidden><label for="cost-state">{esc(label)}</label>'
                f'<select id="cost-state">{self.state_options()}</select><span class="cost-price" data-cost-price>{fmt_cents(self.S["us"]["price"])} per kWh</span></div>')

    PRICE_NOTE = ("Prices are averages of everything homes paid, so they spread fixed monthly charges over every kWh. "
                  "Switching something off saves a little less than its cost here, because the fixed charge stays.")

    def appliance_pages(self):
        src = load_json(CONTENT_DIR / "appliances.json")
        guides = src["guides"]
        self.appliance_hub(src["table"], guides)
        for g in guides:
            self.appliance_guide(g, guides)
        self.guides = [(f'{APPLIANCES}{g["slug"]}/', g["name"]) for g in guides]

    def appliance_hub(self, groups, guides):
        S, us = self.S, self.S["us"]
        slugs = {g["slug"] for g in guides}
        rows = ""
        for grp in groups:
            rows += f'<tr class="grp"><th colspan="4" scope="colgroup">{esc(grp["group"])}</th></tr>'
            for it in grp["items"]:
                link = self.url(f'{APPLIANCES}{it["guide"]}/') if it.get("guide") in slugs else self.url(it["link"]) if it.get("link") else ""
                name = f'<a href="{link}">{esc(it["label"])}</a>' if link else esc(it["label"])
                k, mon = it["kwh"], it.get("months", 12)
                basis = it["basis"] + (f", {mon} months a year" if mon != 12 else "")
                rows += (f'<tr><td>{name}<br><span class="small muted">{esc(basis)}</span></td><td class="r">{k:,.0f} kWh</td>'
                         f'{self.cost_cells(k)}{self.cost_cells(k * mon)}</tr>')
        flat = sorted([i for g in groups for i in g["items"]], key=lambda i: -i["kwh"])
        p = us["price"] / 100
        faqs = [
            ("What uses the most electricity in a home?",
             f"Usually heating and cooling, then hot water. On this list the biggest are {flat[0]['label'].lower()} ({fmt_int(flat[0]['kwh'])} kWh a month), "
             f"{flat[1]['label'].lower()} and {flat[2]['label'].lower()} ({fmt_int(flat[1]['kwh'])} kWh each), against {fmt_int(us['avg_kwh'])} kWh for everything in the average U.S. home."),
            ("How do I work out what an appliance costs to run?",
             f"Multiply watts by hours and divide by 1,000 to get kWh, then multiply by your price per kWh. A 1,000 W appliance running 3 hours uses 3 kWh, which costs {fmt_money(3 * p)} at the U.S. average of {fmt_cents(us['price'])}."),
            ("Do appliances use electricity when they are off?",
             "Many do: TVs, game consoles, chargers and anything with a clock or remote. Each draws a few watts or less, and together they can add up. Ten watts left on all year is 88 kWh, "
             f"about {fmt_money(87.6 * p, 0)} at the U.S. average price."),
        ]
        body = (f'<h1>What appliances cost to run</h1><p class="lede">The monthly and yearly running cost of {len(flat)} things in a home, at your state\'s electricity price. '
                f'The table starts at the U.S. average of {fmt_cents(us["price"])} per kWh.</p>{freshness(S)}{self.ad("top")}'
                f'{self.cost_state_picker()}<div class="table-wrap"><table class="data costs" data-costs><thead><tr><th>Appliance and use</th><th class="r">Energy a month</th><th class="r">Cost a month</th><th class="r">Cost a year</th></tr></thead>'
                f'<tbody>{rows}</tbody></table></div>'
                '<p class="small muted">Energy use is an estimate for the use shown under each name. Seasonal items show the months counted in the yearly cost. '
                f'{self.PRICE_NOTE}</p>'
                f'<p><a class="btn" href="{self.url("/calculators/appliance-energy-cost/")}">Price your own appliance</a></p>{self.ad("in_content")}'
                '<h2>Guides to the big ones</h2><ul class="calc-list">'
                + "".join(f'<li><a href="{self.url(APPLIANCES + g["slug"] + "/")}">{esc(g["name"])}</a><span>{self.money_fill(g["hub"])}</span></li>' for g in guides)
                + '</ul><h2>Where the money goes</h2><p>Anything that makes heat or cold costs far more than anything that makes light, sound or pictures. '
                'An hour of a 1,500 W heater uses as much electricity as a 100 W TV in 15 hours. So look at heating, cooling, hot water and the dryer first, and do not worry about phone chargers.</p>'
                + self.faq_block(faqs, "Common questions") + self.ad("bottom") + self.sources())
        html = self.layout(path=APPLIANCES, title="What Appliances Cost to Run at Your State's Electric Rate",
                           description=f"Monthly and yearly running cost of {len(flat)} appliances at your state's electricity price, from air conditioners ({fmt_money(840 * p, 0)} a month) to Wi-Fi routers ({fmt_money(7.2 * p)}).",
                           body=body, crumbs=[("Home", "/"), ("Appliance costs", None)], ld=[self.faq_ld(faqs)], og_key="appliances",
                           scripts=("calc-core.js", "site.js"), data_json=self.calc_data(), nav=APPLIANCES, og_type="article")
        self.write(APPLIANCES, html, 0.9, lastmod=self.mixed_lastmod())

    def appliance_guide(self, g, guides):
        S = self.S
        path = f'{APPLIANCES}{g["slug"]}/'
        f = self.money_fill
        rows = "".join(f'<tr><td>{esc(r["label"])}<br><span class="small muted">{esc(r["basis"])}</span></td><td class="r">{r["kwh"]:,.0f} kWh</td>{self.cost_cells(r["kwh"])}</tr>'
                       for r in g["scenarios"])
        each = g.get("state_each") or ({"label": "Per hour", "kwh": g["state_hour"]} if g.get("state_hour") else None)
        priced = sorted([s for s in S["states"] if s["price"]], key=lambda s: s["price"])
        srows = "".join(
            f'<tr><td data-v="{esc(s["name"])}"><a href="{self.state_url(s)}">{esc(s["name"])}</a></td><td class="r" data-v="{s["price"]:.2f}">{fmt_cents(s["price"])}</td>'
            + (f'<td class="r" data-v="{each["kwh"] * s["price"]:.3f}">{fmt_money(each["kwh"] * s["price"] / 100)}</td>' if each else "")
            + f'<td class="r" data-v="{g["state_kwh"] * s["price"]:.2f}">{fmt_money(g["state_kwh"] * s["price"] / 100)}</td></tr>' for s in priced)
        table = ('<div class="table-wrap tall"><table class="data" data-sortable><thead><tr><th data-sort="text"><button type="button">State</button></th>'
                 '<th class="r" data-sort="num" aria-sort="ascending"><button type="button">Price per kWh</button></th>'
                 + (f'<th class="r" data-sort="num"><button type="button">{esc(each["label"])}</button></th>' if each else "")
                 + f'<th class="r" data-sort="num"><button type="button">Per month</button></th></tr></thead><tbody>{srows}</tbody></table></div>')
        calc = next(c for c in self.calcs if c["id"] == "appliance-energy-cost")
        values = {**self.default_values(calc), **{k: float(v) for k, v in g["preset"].items() if k != "preset"}}
        calc = {**calc, "fields": [{**x, "default": g["preset"]["preset"]} if x["id"] == "preset" else x for x in calc["fields"]]}
        fields = "".join(self.field_html(calc, x, values) for x in calc["fields"])
        kwh = values["watts"] / 1000 * values["hours"] * values["days"]
        cost = fmt_money(kwh * self.S["us"]["price"] / 100)
        faqs = [(f(q["q"]), f(q["a"])) for q in g["faqs"]]
        others = "".join(f'<li><a href="{self.url(APPLIANCES + o["slug"] + "/")}">{esc(o["name"])}</a><span>{f(o["hub"])}</span></li>' for o in guides if o["slug"] != g["slug"])
        name = g["a"]
        body = (f'<h1>What it costs to run {esc(name)}</h1><p class="lede">{f(g["lede"])}</p>{freshness(S)}{self.ad("top")}'
                f'{self.cost_state_picker()}<div class="table-wrap"><table class="data costs" data-costs><thead><tr><th>Use</th><th class="r">Energy a month</th><th class="r">Cost a month</th></tr></thead><tbody>{rows}</tbody></table></div>'
                + (f'<p class="small muted">{esc(g["scenario_note"])}</p>' if g.get("scenario_note") else "")
                + '<h2>Work out yours</h2><p>The form starts with the example above. Change the power, the hours or the price to match your home.</p>'
                f'<div class="calc-layout"><form class="calc" data-calc="appliance-energy-cost" novalidate>{fields}</form>'
                f'<div class="receipt"><div class="receipt-head"><strong>Your estimate</strong><span>Rates: EIA, {month_name(S["latest_period"])}</span></div>'
                f'<div data-receipt-for="appliance-energy-cost" aria-live="polite"><p class="total"><span>Per month</span><strong>{cost}</strong></p></div></div></div>{self.ad("in_content")}'
                + "".join(f'<h2>{esc(s["h2"])}</h2>{f(s["html"])}' for s in g["sections"])
                + f'<h2>Cost in every state</h2><p>{esc(g["state_basis"][0].upper() + g["state_basis"][1:])}, at each state\'s average residential price for {month_name(S["latest_period"])}. Select a heading to sort.</p>{table}'
                f'<p class="small muted">{self.PRICE_NOTE}</p>'
                + self.faq_block(faqs, "Common questions") + f'<h2>Other appliances</h2><ul class="calc-list">{others}</ul>'
                f'<p><a href="{self.url(APPLIANCES)}">See all appliances in one table</a></p>' + self.ad("bottom") + self.sources())
        html = self.layout(path=path, title=f(g["title"]), description=f(g["description"]), body=body,
                           crumbs=[("Home", "/"), ("Appliance costs", APPLIANCES), (g["name"], None)], ld=[self.faq_ld(faqs)], og_key="appliances",
                           scripts=("calc-core.js", "site.js"), data_json=self.calc_data(), nav=APPLIANCES, og_type="article")
        self.write(path, html, 0.8, lastmod=self.mixed_lastmod())

    # ------------------------------------------------------------ data downloads
    def data_files(self) -> list[tuple[str, str, str]]:
        """Writes the CSV and JSON downloads. Returns (file name, title, what is in it)."""
        out_dir = DIST_DIR / "data"
        out_dir.mkdir(parents=True, exist_ok=True)
        S = self.S
        made = []

        def write_csv(name, header, rows):
            buf = io.StringIO()
            w = csv.writer(buf, lineterminator="\n")
            w.writerow(header)
            w.writerows(rows)
            (out_dir / name).write_text(buf.getvalue(), encoding="utf-8")

        def r(v, d):
            return "" if v is None else round(v, d)
        rows = [[s["code"], s["name"], s["period"], r(s["price"], 2), r(s["prev_price"], 2), r(s["change_pct"], 1), r(s["avg_kwh"], 0), r(s["price_12m"], 2), r(s["avg_bill"], 2)]
                for s in [S["us"]] + S["states"]]
        head = ["code", "name", "month", "price_cents_per_kwh", "price_year_ago_cents", "change_percent", "avg_monthly_kwh_12m", "avg_price_cents_12m", "avg_monthly_bill_usd_12m"]
        write_csv("electricity-by-state-latest.csv", head, rows)
        (out_dir / "electricity-by-state-latest.json").write_text(json.dumps(
            {"source": "U.S. Energy Information Administration, residential retail sales", "month": S["latest_period"], "loaded": (S.get("fetched_at") or "")[:10],
             "page": self.abs(DATA_PAGE), "rows": [dict(zip(head, x)) for x in rows]}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        made.append(("electricity-by-state-latest.csv", "Latest month, every state",
                     f"Price for {month_name(S['latest_period'])}, the price a year earlier, and average usage and bill over 12 months."))
        made.append(("electricity-by-state-latest.json", "The same table as JSON", "For scripts and apps. The address stays the same and the content updates each month."))
        eia = load_eia()
        if S["mode"] == "live" and eia:
            names = {**{s["code"]: s["name"] for s in S["states"]}, "US": "United States"}
            hist = []
            for code in ["US"] + [s["code"] for s in S["states"]]:
                for x in sorted(eia["states"].get(code, []), key=lambda x: x["period"]):
                    c = x["customers"]
                    hist.append([code, names[code], x["period"], r(x["price"], 2), r(x["sales"] * 1e6 / c if c and x["sales"] is not None else None, 1),
                                 r(x["revenue"] * 1e6 / c if c and x["revenue"] is not None else None, 2), r(c, 0)])
            write_csv("electricity-by-state-monthly.csv", ["code", "name", "month", "price_cents_per_kwh", "avg_kwh_per_customer", "avg_bill_usd", "residential_customers"], hist)
            made.append(("electricity-by-state-monthly.csv", "36 months, every state", "Price, average usage, average bill and number of residential customers, month by month."))
        utils = self.utils.get("states") or {}
        if utils:
            year = self.utils.get("year")
            urows = []
            for s in S["states"]:
                for u in utils.get(s["code"], []):
                    nm, legal = utility_name(u["name"], s["code"])
                    urows.append([s["code"], nm, legal or nm, u["name"], year, u["price"], u["avg_kwh"], u["avg_bill"], u["customers"]])
            write_csv("electricity-by-utility.csv", ["state", "utility", "legal_name", "eia_name", "year", "price_cents_per_kwh", "avg_monthly_kwh", "avg_monthly_bill_usd", "residential_customers"], urows)
            made.append(("electricity-by-utility.csv", f"Largest utilities in each state, {year}", f"{len(urows)} rows: average residential price, usage and bill for full-service customers (EIA Form 861)."))
        return made

    def data_page(self):
        S = self.S
        files = self.data_files()
        items = "".join(f'<li><a href="{self.url(DATA_PAGE + n)}" download>{esc(t)}</a><span>{esc(d)} <code>{n}</code></span></li>' for n, t, d in files)
        m = month_name(S["latest_period"])
        cite = f'Home Cost Pulse, "Residential electricity prices and bills by state, {m}," {self.abs(DATA_PAGE)}. Data: U.S. Energy Information Administration.'
        ld = self.dataset_ld(DATA_PAGE, "Residential electricity prices, usage and bills by U.S. state",
                             "Monthly average residential electricity price, usage and bill for the 50 states, D.C. and the United States, from U.S. Energy Information Administration data.",
                             f"{S['us']['trend'][0][0]}/{S['latest_period']}" if S["us"]["trend"] else S["latest_period"])
        ld["distribution"] = [{"@type": "DataDownload", "encodingFormat": "application/json" if n.endswith("json") else "text/csv", "contentUrl": self.abs(DATA_PAGE + n)} for n, _, _ in files]
        body = (f'<h1>Download the data</h1><p class="lede">Every table on this site as a plain file. Free to use in articles, research, classes and apps.</p>{freshness(S)}'
                f'<ul class="calc-list files">{items}</ul>'
                f'<h2>How to cite it</h2><p>The figures come from the U.S. Energy Information Administration and are in the public domain. If you use our calculations, files or maps, please link to this page:</p>'
                f'<blockquote class="cite" id="cite">{esc(cite)}</blockquote><p><button type="button" data-copy="#cite" hidden>Copy citation</button></p>'
                '<h2>What the columns mean</h2><ul>'
                '<li><code>price_cents_per_kwh</code>: residential revenue divided by kWh sold that month. It includes delivery, fixed charges and fees.</li>'
                '<li><code>avg_monthly_kwh_12m</code>, <code>avg_monthly_bill_usd_12m</code>: kWh sold and revenue divided by residential customers, averaged over the latest 12 months.</li>'
                '<li><code>avg_price_cents_12m</code>: the 12-month bill divided by the 12-month usage. Use this one, not the latest month\'s price, if you want usage times price to equal the bill.</li></ul>'
                f'<h2>Check it at the source</h2>{self.source_links()}'
                '<p>Recent months are preliminary. EIA revises them, and this site picks up the revision the next time it loads data.</p>'
                f'<h2>Maps and charts for articles</h2><p>Each <a href="{self.url("/reports/" if S["mode"] == "live" else "/electricity-rates/")}">monthly report</a> has a ready-made map image you can use with a link. '
                f'For a custom cut of the data, <a href="{self.url("/contact/")}">write to us</a>.</p>')
        html = self.layout(path=DATA_PAGE, title="U.S. Electricity Price Data by State: Free CSV and JSON Downloads",
                           description=f"Free CSV and JSON files of residential electricity prices, usage and bills for every state: {m}, 36 months of history and the largest utilities. From EIA data.",
                           body=body, crumbs=[("Home", "/"), ("Data downloads", None)], ld=[ld], og_key="rates", scripts=("site.js",), nav=DATA_PAGE)
        self.write(DATA_PAGE, html, 0.7, lastmod=self.mixed_lastmod())

    # ------------------------------------------------------------ sources
    def source_links(self) -> str:
        return ('<ul>'
                f'<li><a href="{EIA_TABLE}" rel="noopener">EIA Electric Power Monthly, Table 5.6.A</a>: the latest average price in every state.</li>'
                f'<li><a href="{EIA_861M}" rel="noopener">EIA Form 861M data files</a>: monthly revenue, sales and customers by state, the inputs behind our bills and usage.</li>'
                f'<li><a href="{EIA_861}" rel="noopener">EIA Form 861</a>: yearly figures by utility.</li>'
                f'<li><a href="{EIA_BROWSER}" rel="noopener">EIA electricity data browser</a> and <a href="{EIA_API}" rel="noopener">EIA open data API</a>: the same series, charted or by code.</li></ul>')

    def sources(self, extra="") -> str:
        S = self.S
        return (f'<div class="sources"><p><strong>Measured:</strong> prices, usage and bills are EIA figures for {month_name(S["latest_period"])} and earlier '
                f'(<a href="{EIA_TABLE}" rel="noopener">price table</a>, <a href="{EIA_861M}" rel="noopener">monthly files</a>). Recent months are preliminary and EIA may revise them. '
                '<strong>Estimated:</strong> appliance, car and calculator results use the assumptions shown next to them.</p>'
                f'{extra}<p><a href="{self.url("/methodology/")}">How we calculate</a>. <a href="{self.url(DATA_PAGE)}">Download the data</a>.</p></div>')
