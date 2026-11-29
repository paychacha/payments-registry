#!/usr/bin/env python3
"""Read the payment method lists that eight providers publish, one parser per provider.

    python3 scripts/fetch.py                       # all eight, into .cache/fetch/
    python3 scripts/fetch.py stripe nuvei          # only these
    python3 scripts/fetch.py --cache D             # keep downloads in D and reuse them next time

This is the first half of scripts/refresh.py, which turns what is read here into the providers'
`coverage` and is the command to run. Run on its own, this file only shows what the pages say.

Needs Python 3.9+ and curl; no packages. About 650 requests, most of them Nuvei's one page per
method, several at a time. It is run by hand on a person's computer, never by a workflow: what
comes back is text to parse, never anything to run, and nothing reaches data/ without a pull
request that a person reads.

It writes <out>/<provider>.json: the provider's entries as its pages give them (name, type, payer
and merchant countries, currencies, the page that shows the entry), and <out>/excluded.json: the
entries a parser left out by rule. Neither is part of the registry; .cache/ is not committed.

Sources and what each gives:
  Stripe    stripe.com/payments/payment-methods: a JSON block in the page (every method with type,
            countries, currencies and properties).
  Antom     antom.com/payment-methods: the list sits in one of the page's script bundles (name,
            type, area); the current wording comes from the text table in the page.
            Countries, currencies and properties come from docs.antom.com, which serves every
            method page as Markdown (<page>.md).
            The complete list (API values per country, card brands, banks, which methods support
            tokenized and subscription payments) is the "Payment method enumeration values" page.
  Adyen     adyen.com/payment-methods: the page's Nuxt data block (every method with type, the
            countries where it is available, currencies and properties).
  Airwallex airwallex.com/docs/payments/payment-methods: the table's rows are a JSON string in the
            page's Next.js data (name, type, payer and business locations, currencies, features).
  dLocal    docs.dlocal.com: llms.txt lists one coverage page per country; each page, served as
            Markdown, has a "Cards supported" and an "Alternative Payment Method supported" table.
            dlocal.com's regional pages (Latin America; Africa and the Middle East) name more:
            the banks a payer can transfer from, and local brands the docs leave out. Each country
            section lists its methods by group (cards, wallets, cash, bank transfers, ...);
            they join the docs' entries of the same name and add the rest.
  Nuvei     nuvei.com/apm: a paged list (name, type) and one page per method
            with its countries, currencies and features. Payout-only entries are left out.
  PayerMax  docs.payermax.com: the payment method list page loads its rows from a JSON address
            (one row per country, type and institution). The rows carry codes, not names; the
            names are in PAYERMAX_NAMES below.
  KyrenPay  kyrenpay.com: one <article class="product-card"> per product.

The pages change without notice. Each parser checks that it found a plausible number of entries and
stops before anything is written if it did not; fix the parser, then run again.
"""
import argparse
import collections
import concurrent.futures
import datetime
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# A plain browser identity: Stripe and Antom answer scripted clients with a different page.
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"

STRIPE_PAGE = "https://stripe.com/payments/payment-methods"
ANTOM_PAGE = "https://www.antom.com/payment-methods"
ANTOM_DOCS = "https://docs.antom.com"
ANTOM_DOCS_ENTRY = "/ac/antomop/gcash"  # any method page: its sidebar lists all of them
ANTOM_ENUMS = "/ac/pm/enumeration_values.md"
ADYEN_PAGE = "https://www.adyen.com/payment-methods"
KYREN_PAGE = "https://kyrenpay.com"
AIRWALLEX_DOCS = "https://www.airwallex.com/docs"
AIRWALLEX_PAGE = AIRWALLEX_DOCS + "/payments/payment-methods"
DLOCAL_INDEX = "https://docs.dlocal.com/llms.txt"
DLOCAL_PAGE = "https://docs.dlocal.com/docs/payment-method"
DLOCAL_WEB_PAGES = [
    "https://www.dlocal.com/payment-processors-in-latin-america/",
    "https://www.dlocal.com/payment-processors-in-africa-and-middle-east/",
]
NUVEI_PAGE = "https://www.nuvei.com/apm"
PAYERMAX_PAGE = "https://docs.payermax.com/en/202606-version/acquiring/payment-method-capabilities/payment-method-list/standard-acquiring-products.html"
PAYERMAX_DATA = "https://mmc-gateway.payermax.com/developer-center-p/paymentMethod/v2/all"

# Provider wording -> shared type.
TYPES = {
    # Stripe
    "Wallets": "wallet",
    "Buy now, pay later": "bnpl",
    "Cards": "card",
    "Real-time payments": "real_time_payment",
    "Bank debit": "bank_debit",
    "Bank redirect": "bank_redirect",
    "Cash-based voucher": "cash_voucher",
    "Bank transfer": "bank_transfer",
    "Crypto": "stablecoin",
    # Antom docs
    "Digital wallet": "wallet",
    "Online banking": "bank_redirect",
    "Buy now pay later": "bnpl",
    "Real-time payment": "real_time_payment",
    "Carrier billing": "carrier_billing",
    "Cash payment": "cash_voucher",
    "Direct debit": "bank_debit",
    "Card": "card",
    # Antom marketing page
    "Alipay payment method": "wallet",
    "Global card": "card",
    "Local card": "card",
    "Fast payment": "real_time_payment",
    # Adyen (the first type when a method has several)
    "Digital wallets": "wallet",
    "Cash": "cash_voucher",
    "Vouchers, prepaid and giftcards": "prepaid_voucher",
    "Mobile": "wallet",  # mobile payment apps such as Vipps and TWINT
    # Airwallex
    "E-wallet": "wallet",
    "Card payment": "card",
    "Prepaid voucher": "prepaid_voucher",
    # Nuvei (the first tag on the card)
    "Cash Payment": "cash_voucher",
    "Real-time Bank transfer": "real_time_payment",
    "Mobile Payments": "wallet",  # mobile money; the carrier-billing ones are in NUVEI_CARRIER_BILLING
    "Prepaid - Voucher - Giftcard": "prepaid_voucher",
    "Online Banking": "bank_redirect",
    "Buy Now Pay Later": "bnpl",
    "ACH": "bank_debit",
    # PayerMax
    "WALLET": "wallet",
    "BANK_TRANSFER": "bank_transfer",
    "OTC": "cash_voucher",
    "CARD": "card",
    "REDIRECT_CARD": "card",
    "NET_BANKING": "bank_redirect",
    "REALTIME_PAYMENT": "real_time_payment",
    "PRE_PAID": "prepaid_voucher",
    "CARRIER_BILLING": "carrier_billing",
    "DIRECT_DEBIT": "bank_debit",
    "APPLEPAY": "wallet",
    "GOOGLEPAY": "wallet",
    # dLocal (payment_method_type, used when the Details column says nothing clearer)
    "TICKET": "cash_voucher",
    "QR": "real_time_payment",
    # KyrenPay (data-type on the card)
    "ewallet": "wallet",
    "digital": "wallet",
    "bank": "bank_transfer",
    "card": "card",
    "bnpl": "bnpl",
    "crypto": "stablecoin",
}

# Country and region names as the sources write them -> ISO 3166-1 alpha-2. Stripe's own names are
# added at run time. "GLOBAL" stands for "Global" and "多国家、地区".
REGIONS = {
    "China": "CN",
    "Hong Kong, China": "HK",
    "Hongkong, China": "HK",
    "Hongkong": "HK",
    "Macao, China": "MO",
    "Macao": "MO",
    "Taiwan, China": "TW",
    "Taiwan": "TW",
    "South Korea": "KR",
    "Vietnam": "VN",
    "Indonesia": "ID",
    "Philippines": "PH",
    "Mongolia": "MN",
    "Turkey": "TR",
    "Peru": "PE",
    "Chile": "CL",
    "Saudi Arabia": "SA",
    "United Arab Emirates": "AE",
    "India": "IN",
    "Brazil": "BR",
    "Mexico": "MX",
    "Thailand": "TH",
    "Malaysia": "MY",
    "Singapore": "SG",
    "Japan": "JP",
    "Kazakhstan": "KZ",
    "Slovakia": "SK",
    "Czech Republic": "CZ",
    "Lithuania": "LT",
    "Latvia": "LV",
    "Estonia": "EE",
    "Greece": "GR",
    "Global": "GLOBAL",
    "中国大陆": "CN",
    "中国香港": "HK",
    "中国台湾": "TW",
    "俄罗斯": "RU",
    "新加坡": "SG",
    "马来西亚": "MY",
    "印度尼西亚": "ID",
    "韩国": "KR",
    "多国家、地区": "GLOBAL",
}

# Entries a parser leaves out by rule, because the registry is for online checkout, bill pay and
# payment links: Nuvei entries that only pay out, Adyen entries whose only channel is "In person",
# and Adyen entries marked as no longer available. Filled during a run. Entries left out one by
# one, by a person's judgement, are in scripts/fetch-map/<provider>.yaml.
EXCLUDED_ROWS = []


def exclude(provider, id_, name, reason, note):
    EXCLUDED_ROWS.append({"provider": provider, "id": id_, "name": name, "reason": reason, "note": note})



class SourceChanged(Exception):
    """A page no longer has the structure the parser expects."""


def expect(condition, message):
    if not condition:
        raise SourceChanged(message)


def slug(text):
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()  # "Automático" -> "Automatico"
    text = text.lower().replace("&", " and ").replace("+", " plus ").replace("'", "")
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


class Fetcher:
    def __init__(self, directory):
        self.directory = directory
        os.makedirs(directory, exist_ok=True)

    def path(self, url):
        return os.path.join(self.directory, re.sub(r"[^A-Za-z0-9._-]+", "_", url)[-180:])

    def file(self, url, pause=0.0):
        """Download url (or reuse the cached copy) and return the local path, or None."""
        path = self.path(url)
        if os.path.exists(path) and os.path.getsize(path) > 0:
            return path
        result = subprocess.run(
            ["curl", "-sL", "-A", UA, "--max-time", "40", "-o", path, "-w", "%{http_code}", url],
            capture_output=True,
            text=True,
        )
        if pause:
            time.sleep(pause)
        if result.stdout.strip() != "200" or not os.path.exists(path) or os.path.getsize(path) == 0:
            if os.path.exists(path):
                os.remove(path)
            return None
        return path

    def fetch_all(self, urls):
        """Download many addresses a few at a time; later file() and text() calls find them cached."""
        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            list(pool.map(self.file, dict.fromkeys(urls)))

    def text(self, url, pause=0.0):
        path = self.file(url, pause)
        expect(path, f"could not fetch {url}")
        with open(path, encoding="utf8", errors="replace") as f:
            return f.read()


def region_codes(text, unmapped):
    """'Saudi Arabia; United Arab Emirates' or 'Hong Kong, China, Japan' -> ISO codes."""
    codes = []
    for part in re.split(r"\s*[;；]\s*|,\s*(?!China)", text or ""):
        part = part.strip().rstrip(".")
        if not part:
            continue
        if part in REGIONS:
            codes.append(REGIONS[part])
        else:
            unmapped[part] += 1
    return list(dict.fromkeys(codes))


def without_none(values):
    return {k: v for k, v in values.items() if v is not None}


# ---------------------------------------------------------------------------------------- Stripe


def stripe(fetcher):
    page = fetcher.text(STRIPE_PAGE)
    blocks = re.findall(r'<script[^>]*id="paymentMethodJSONData"[^>]*>(.*?)</script>', page, re.S)
    expect(blocks, "Stripe: no paymentMethodJSONData block in the page")
    methods = json.loads(max(blocks, key=len))
    expect(isinstance(methods, list) and len(methods) > 80, "Stripe: the data block is not the method list")

    for method in methods:  # Stripe's country names help read Antom's
        for key in ("countries", "featuredCountries"):
            for country in method.get(key) or []:
                if country.get("name") and country.get("countryCode"):
                    REGIONS.setdefault(country["name"], country["countryCode"])

    rows = []
    for method in methods:
        name = method["name"]
        id_ = {"d": "d-barai"}.get(slug(name), slug(name))  # "d払い" keeps only its Latin letter
        kind = (method.get("type") or {}).get("title")
        expect(kind in TYPES, f"Stripe: unknown type {kind!r} on {name}")
        path = (method.get("url") or "").replace("mkt:", "")
        local = method.get("localizedName")
        rows.append(
            {
                "provider": "stripe",
                "id": id_,
                "name": name,
                "local_name": local if local and local != name else None,
                "type": TYPES[kind],
                "provider_type": kind,
                # The page's two filters: where customers are, and where the business is.
                "customer_regions": [c["countryCode"] for c in method.get("featuredCountries") or [] if c.get("countryCode")],
                "customer_regions_text": None,
                "merchant_regions": [c["countryCode"] for c in method.get("countries") or [] if c.get("countryCode")],
                "currencies": [c["isoCurrencySymbol"] for c in method.get("presentmentCurrency") or [] if c.get("isoCurrencySymbol")],
                "url": ("https://stripe.com" + path) if path else None,
                "docs_url": method.get("docsUrl"),
                "attributes": without_none(
                    {
                        "external": method.get("external"),
                        "recurring_payments": method.get("recurringPayments"),
                        "refunds_partial_refunds": method.get("refundsPartialRefunds"),
                        "dispute_support": method.get("disputeSupport"),
                        "payment_confirmation": method.get("paymentConfirmation"),
                        "payout_timing": method.get("payoutTiming"),
                        "connect_support": method.get("connectSupport"),
                        "terminal": method.get("supportedByStripeTerminal"),
                        "use_cases": [u["name"] for u in method.get("useCases") or [] if u.get("name")] or None,
                        "note": method.get("additionalInformation"),
                    }
                ),
            }
        )
    return rows


# ----------------------------------------------------------------------------------------- Antom


def antom_marketing(fetcher):
    """The list on antom.com: [{id, area, name, type, description, logo, docs}]."""
    page = fetcher.text(ANTOM_PAGE)
    # The page's text table (key -> current wording) arrives in the Next.js data stream.
    stream = "".join(json.loads('"' + chunk + '"') for chunk in re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', page, re.S))
    texts = {k: json.loads('"' + v + '"') for k, v in re.findall(r'"(apw\.[^"]+)":"((?:[^"\\]|\\.)*)"', stream)}

    # The list itself is a constant in one of the script bundles.
    bundle = None
    for path in dict.fromkeys(re.findall(r'/_next/static/chunks/[^"\\]+\.js', page)):
        source = fetcher.text("https://www.antom.com" + path)
        if "payment-methods.constants.AsiaList" in source:
            bundle = source
            break
    expect(bundle, "Antom: no script bundle holds the payment method list")

    def js_string(raw, quote):
        if quote == "'":
            raw = raw.replace("\\'", "'").replace('"', '\\"')
        try:
            return json.loads('"' + raw + '"')
        except ValueError:
            return raw

    def value(expression):
        """A text-table lookup with its default, a string literal, or a docs address."""
        expression = expression.strip()
        m = re.match(r"\w+\.\w+\.get\(\{id:\"([^\"]+)\",dm:(?:\"((?:[^\"\\]|\\.)*)\"|'((?:[^'\\]|\\.)*)')\}\)", expression, re.S)
        if m:
            default = js_string(m.group(2), '"') if m.group(2) is not None else js_string(m.group(3), "'")
            return texts.get(m.group(1), default)
        m = re.match(r'"((?:[^"\\]|\\.)*)"$', expression)
        if m:
            return js_string(m.group(1), '"')
        m = re.match(r'""\.concat\([^,]+,"([^"]+)"\)', expression)
        return m.group(1) if m else None

    areas = [(m.start(), value(m.group(1))) for m in re.finditer(r"\{id:\d+,area:(\w+\.\w+\.get\(\{id:\"[^\"]+\",dm:\"[^\"]*\"\}\)),list:\[", bundle)]
    starts = [m.start() for m in re.finditer(r'\{id:"(?:Asia|Europe|Global|Latin|North)-\d+"', bundle)]
    expect(areas and len(starts) > 50, "Antom: the list in the script bundle has a new shape")

    items = []
    for start, end in zip(starts, starts[1:] + [None]):
        segment = bundle[start : end if end and end - start < 8000 else start + 8000]

        def field(name, following):
            m = re.search(name + r":(.*?)," + following + ":", segment, re.S)
            return value(m.group(1)) if m else None

        kind = re.search(r"payTypeEn:(\w+\.\w+\.get\(\{.*?\}\))", segment, re.S)
        item = {
            "id": re.match(r'\{id:"([^"]+)"', segment).group(1),
            "area": [name for position, name in areas if position < start][-1],
            "name": field("title", "descEn"),
            "description": field("descEn", "icon"),
            "logo": field("icon", "docsLink"),
            "docs": field("docsLinkEn", "payTypeEn"),
            "type": value(kind.group(1)) if kind else None,
        }
        expect(item["name"] and item["logo"] and item["type"], f"Antom: incomplete entry {item['id']}")
        items.append(item)
    return items


def antom_docs(fetcher):
    """Property tables from docs.antom.com: {page: {title, summary, tables: [ {property: value} ]}}."""
    entry = fetcher.text(ANTOM_DOCS + ANTOM_DOCS_ENTRY)
    pages = {}
    for m in re.finditer(r'<a[^>]+href="(/ac/antomop/[^"#?]+)"[^>]*>(.*?)</a>', entry, re.S):
        label = html.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
        if label:
            pages.setdefault(m.group(1), label)
    expect(len(pages) > 80, "Antom docs: the sidebar no longer lists the method pages")

    def key_name(cell):
        key = re.sub(r"\*|\u200b", "", cell)
        key = re.sub(r"\s*/\s*", "/", re.sub(r"\s+", " ", key).strip())
        return {"refund": "Refund", "Funding source type": "Funding source"}.get(key, key)

    def clean(cell):
        cell = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cell)  # links -> their text
        cell = cell.replace("\\.", ".").replace("\\[", "[").replace("\\]", "]")
        return re.sub(r"\s+", " ", cell).strip()

    def is_property_table(table):
        return bool(table) and ("Buyer country/region" in table or "Processing currency" in table)

    bold = re.compile(r"\*\*(.+?)\*\*\s*$")
    docs = {}
    for path, label in pages.items():
        markdown = fetcher.file(ANTOM_DOCS + path + ".md", pause=0.25)
        if not markdown:
            continue
        with open(markdown, encoding="utf8") as f:
            text = f.read()
        tables, current = [], None
        for line in text.split("\n"):
            if re.match(r"^\s*\|.*\|\s*$", line):
                current = {} if current is None else current
                cells = [c.strip() for c in line.strip().strip("|").split("|")]
                leading = [i for i, c in enumerate(cells[:2]) if bold.match(c)]
                if len(cells) > 4 and leading and (len(leading) == 2 or (leading == [1] and not cells[0])):
                    # Card pages: one column per acquirer. Keep the distinct values.
                    values = list(dict.fromkeys(clean(v) for v in cells[leading[-1] + 1 :] if v.strip()))
                    if values:
                        current[key_name(bold.match(cells[leading[-1]]).group(1))] = values[0] if len(values) == 1 else values
                else:
                    # Other pages: property, value, property, value.
                    for name, val in zip(cells[0::2], cells[1::2]):
                        if bold.match(name) and val and not bold.match(val):
                            current[key_name(bold.match(name).group(1))] = clean(val)
            elif line.strip():
                # A line of text ends the table; blank lines inside one do not.
                if is_property_table(current):
                    tables.append(current)
                current = None
        if is_property_table(current):
            tables.append(current)
        if tables:
            title = re.search(r"^# (.+)$", text, re.M)
            summary = re.search(r"^> (.+)$", text, re.M)
            docs[os.path.basename(path)] = {
                "title": title.group(1).strip() if title else label,
                "summary": summary.group(1).strip() if summary else "",
                "tables": tables,
            }
    expect(len(docs) > 60, "Antom docs: too few pages have a property table")
    return docs


def antom_enums(fetcher):
    """The complete list from the API reference: methods per country, card brands, banks."""
    text = fetcher.text(ANTOM_DOCS + ANTOM_ENUMS)
    tables, section = [], None
    for line in text.split("\n"):
        heading = re.match(r"^#+ (.+)$", line)
        if heading:
            section = heading.group(1).strip()
        if not line.startswith("|") or re.match(r"^\|\s*-", line):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if cells[0].startswith("**"):
            tables.append({"section": section, "header": [re.sub(r"\*|\xa0", " ", c).strip() for c in cells], "rows": []})
        elif tables:
            header = tables[-1]["header"]
            if len(cells) == len(header) + 1:  # "[iDEAL \| Wero](...)": a bar inside the name
                cells = [cells[0], cells[1].rstrip("\\ ") + " | " + cells[2]] + cells[3:]
            tables[-1]["rows"].append(dict(zip(header, [c.strip("` ") if not c.startswith("[") else c for c in cells])))
    by_section = {t["section"]: t["rows"] for t in tables}
    methods = by_section.get("One-time Payments") or []
    expect(len(methods) > 100 and "Enum value" in methods[0], "Antom: the enumeration page has a new shape")

    def link(cell):
        m = re.search(r"\[(.+?)\]\(([^)]+)\)", cell)  # "[FPX](...) (Online banking)"
        name, page = (m.group(1), os.path.basename(m.group(2)).replace(".md", "")) if m else (cell, None)
        return name.replace("\\", "").strip(), page

    listed = collections.OrderedDict()  # (page or name) -> the rows of one method
    for row in methods:
        name, page = link(row["Payment method"])
        entry = listed.setdefault(page or slug(name), {"name": name, "page": page, "category": row["Payment method category"].replace("Banking", "banking"), "countries": [], "enums": []})
        if row["Country/Region"] not in entry["countries"]:
            entry["countries"].append(row["Country/Region"])
        entry["enums"].append(row["Enum value"])

    def pages(section):
        return {link(row["Payment method"])[1] for row in by_section.get(section) or []}

    banks = collections.defaultdict(list)  # page or API value -> banks
    for section in ("For Przelewy24 and FPX", "For Korean Virtual Account", "For Pay by Bank"):
        for row in by_section.get(section) or []:
            first = next(iter(row.values()))  # a link to the method's page, or one of its API values
            owner = link(first)[1] or first
            banks[owner].append({"name": row["Bank short name"], "code": row["Bank identifier code"]})
    return {
        "methods": listed,
        "tokenized": pages("Tokenized Payment"),
        "subscription": pages("Subscription Payment"),
        "card_brands": by_section.get("Card brands") or [],
        "banks": banks,
        "counts": {"api_values": len({r["Enum value"] for r in methods}), "card_brand_rows": len(by_section.get("Card brands") or []), "bank_rows": sum(len(v) for v in banks.values())},
    }


def antom(fetcher, unmapped):
    marketing, docs, enums = antom_marketing(fetcher), antom_docs(fetcher), antom_enums(fetcher)
    flat = lambda v: v if isinstance(v, str) else ", ".join(v) if v else ""

    # One entry per name. The marketing page comes first (its areas; card networks appear under
    # both "Global" and "North America"); a docs page joins by its address or by its title.
    entries = collections.OrderedDict()
    for item in marketing:
        entry = entries.setdefault(slug(item["name"]), {"marketing": item, "areas": [], "page": os.path.basename(item["docs"]) if item["docs"] else None})
        if item["area"] not in entry["areas"]:
            entry["areas"].append(item["area"])
    linked = {entry["page"]: key for key, entry in entries.items() if entry["page"]}
    for page, doc in docs.items():
        key = linked.get(page) or slug(doc["title"])
        if key in entries:
            if entries[key]["page"] not in docs:
                entries[key]["page"] = page
        else:
            entries[key] = {"marketing": None, "areas": [], "page": page}
    # The enumeration page lists every method; it adds the few that have no page of their own.
    linked = {entry["page"]: key for key, entry in entries.items() if entry["page"]}
    for listing in enums["methods"].values():
        key = linked.get(listing["page"]) or slug(listing["name"])
        if key in ("card", "cards"):  # "Card" stands for the card brands, which are entries already
            continue
        entry = entries.setdefault(key, {"marketing": None, "areas": [], "page": listing["page"]})
        entry["listing"] = listing

    rows = []
    for entry in entries.values():
        item, doc, listing = entry["marketing"], docs.get(entry["page"] or ""), entry.get("listing")
        tables = doc["tables"] if doc else []
        first = tables[0] if tables else {}
        name = item["name"] if item else doc["title"] if doc else listing["name"]
        id_ = slug(name)
        kind = flat(first.get("Payment type")) or (item or {}).get("type") or ("Card" if "Card brand" in first else None) or (listing or {}).get("category")
        expect(kind in TYPES or kind in ("Checkout", "Others"), f"Antom: unknown type {kind!r} on {name}")

        buyers = sorted({flat(t.get("Buyer country/region")) for t in tables if t.get("Buyer country/region")}, key=len)
        region_text = "; ".join(dict.fromkeys(buyers)) or None
        region_source = "docs properties table" if region_text else None
        if not region_text and listing:
            region_text, region_source = ", ".join(listing["countries"]), "enumeration values page"
        if not region_text:
            # No docs table: use the country when the name and description name exactly one.
            text = name + " " + ((item or {}).get("description") or "")
            found = list(dict.fromkeys(code for label, code in REGIONS.items() if label.isascii() and len(label) > 4 and label != "Global" and re.search(r"\b" + re.escape(label), text)))
            if len(found) == 1:
                region_text = next(label for label, code in REGIONS.items() if code == found[0] and label.isascii())
                region_source = "description on the marketing page"

        currencies, locations = [], []
        for table in tables:
            for code in re.findall(r"\b[A-Z]{3}\b", flat(table.get("Processing currency"))):
                if code not in currencies and code not in ("See", "AVS"):
                    currencies.append(code)
            for place in re.split(r"[,，]\s*", flat(table.get("Merchant entity location"))):
                if place.strip() and place.strip() not in locations:
                    locations.append(place.strip())

        codes = region_codes(region_text, unmapped) if region_text else []
        api_values = list(dict.fromkeys(listing["enums"])) if listing else None
        if kind in ("Card", "Global card", "Local card"):
            # Card brands by issuing region: a network gets its own value; a country's card entry gets
            # the brands issued there (for South Korea these are the issuers).
            own = [b for b in enums["card_brands"] if slug(b["Card brand"]) in (id_, {"american-express": "amex", "diners": "diners"}.get(id_, id_)) or (id_ == "american-express" and b["Card brand"] in ("Amex", "American Express"))]
            if own:
                api_values = list(dict.fromkeys(b["Enum value"] for b in own))
            local = [b for b in enums["card_brands"] if b["Payment method region"] != "GLOBAL" and codes == [b["Payment method region"]] and not own]
            card_brands = [{"brand": b["Card brand"], "api_value": b["Enum value"]} for b in local] or None
        else:
            card_brands = None
        owners = [o for o in [entry["page"]] + (api_values or []) if o]
        banks = [dict(bank, api_value=owner) if owner != entry["page"] else bank for owner in owners for bank in enums["banks"].get(owner, [])] or None
        rows.append(
            {
                "provider": "antom",
                "id": id_,
                "name": name,
                "local_name": None,
                "type": TYPES.get(kind, "other"),
                "provider_type": kind,
                "customer_regions": codes,
                "customer_regions_text": region_text,
                "merchant_regions": locations,
                "currencies": currencies,
                "url": ANTOM_PAGE if item else None,
                "docs_url": f"{ANTOM_DOCS}/ac/antomop/{entry['page']}" if entry["page"] else None,
                "attributes": without_none(
                    {
                        "listed_on_marketing_page": bool(item),
                        "customer_region_source": region_source,
                        "marketing_areas": entry["areas"] or None,
                        "marketing_type": (item or {}).get("type"),
                        "api_values": api_values,
                        "tokenized_payment": (entry["page"] in enums["tokenized"]) or None,
                        "subscription_payment": (entry["page"] in enums["subscription"]) or None,
                        "card_brands": card_brands,
                        "banks": banks,
                        "properties": first or None,
                        "property_variants": len(tables) if len(tables) > 1 else None,
                    }
                ),
            }
        )
    ANTOM_COUNTS.update(enums["counts"])
    return rows


ANTOM_COUNTS = {}  # how Antom's own "300+" adds up, printed at the end


# ----------------------------------------------------------------------------------------- Adyen


def adyen(fetcher):
    page = fetcher.text(ADYEN_PAGE)
    block = re.search(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    expect(block, "Adyen: no Nuxt data block in the page")
    cells = json.loads(block.group(1))  # a flat list; objects and lists hold indexes into it
    wrappers = ("Reactive", "ShallowReactive", "Ref", "ShallowRef", "EmptyRef", "EmptyShallowRef", "Set", "Map", "Date")
    resolved = {}

    def resolve(index):
        if index in resolved:
            return resolved[index]
        cell = cells[index]
        is_index = lambda v: isinstance(v, int) and not isinstance(v, bool)
        if isinstance(cell, dict):
            value = resolved[index] = {}
            for key, v in cell.items():
                value[key] = resolve(v) if is_index(v) else v
        elif isinstance(cell, list) and cell and isinstance(cell[0], str) and cell[0] in wrappers:
            value = resolved[index] = resolve(cell[1]) if len(cell) > 1 and is_index(cell[1]) else None
        elif isinstance(cell, list):
            value = resolved[index] = []
            value.extend(resolve(v) if is_index(v) else v for v in cell)
        else:
            value = resolved[index] = cell
        return value

    methods, countries, names = [], {}, {}
    for index, cell in enumerate(cells):
        if not isinstance(cell, dict) or "sys" not in cell:
            continue
        record = resolve(index)
        identity = (record.get("sys") or {}).get("id") if isinstance(record.get("sys"), dict) else None
        if "paymentMethodTypeCollection" in record:
            methods.append(record)
        if identity and record.get("countryCode"):
            countries[identity] = record["countryCode"]
        if identity and isinstance(record.get("name"), str):
            names.setdefault(identity, record["name"])
    expect(len(methods) > 60 and countries, "Adyen: the data block has a new shape")

    rows = []
    for method in methods:
        raw_name = method["name"].strip()
        discontinued = bool(re.search(r"\(no longer (available|supported)\)", raw_name))
        name = re.sub(r"\s*\(no longer (available|supported)\)|™️?", "", raw_name).strip()
        id_ = slug(name) or {"コンビニ決済": "konbini"}.get(name)
        expect(id_, f"Adyen: no id for {raw_name!r}")
        kinds = [t["name"] for t in (method.get("paymentMethodTypeCollection") or {}).get("items") or []]
        expect(kinds and all(k in TYPES for k in kinds), f"Adyen: unknown type {kinds!r} on {name}")
        # Several types: a wallet first (Apple Pay is "Digital wallets, Cards"), then a card
        # (UnionPay is "Vouchers, prepaid and giftcards, Cards"), then the first one listed.
        kind = next((k for k in ("Digital wallets", "Cards") if k in kinds), kinds[0])
        kind_type = TYPES[kind]  # "Mobile network operators (like M-Pesa)" is mobile money, a wallet
        available = method.get("countryData") or []
        channels = list(dict.fromkeys(names[c] for row in available for c in row.get("channels") or [] if c in names))
        if discontinued:
            exclude("adyen", id_, name, "discontinued", "Adyen's page marks it as no longer available.")
            continue
        if channels == ["In person"]:
            exclude("adyen", id_, name, "in_person_only", "Adyen lists only the in-person channel.")
            continue
        codes = lambda key: [c["isoCode"] for c in (method.get(key) or {}).get("items") or [] if c.get("isoCode")]
        rows.append(
            {
                "provider": "adyen",
                "id": id_,
                "name": "Konbini" if id_ == "konbini" else name,
                "local_name": name if id_ == "konbini" else None,
                "type": kind_type,
                "provider_type": ", ".join(kinds),
                # Adyen lists the countries where a method is available to a business, not where its
                # payers are (WeChat Pay: 27 countries), so they are merchant regions.
                "customer_regions": [],
                "customer_regions_text": None,
                "merchant_regions": list(dict.fromkeys(countries[c["country"]] for c in available if c.get("country") in countries)),
                "currencies": codes("processingCurrencyCollection"),
                "url": ADYEN_PAGE,
                "docs_url": None,
                "attributes": without_none(
                    {
                        "channels": channels or None,
                        "areas": list(dict.fromkeys(names[c["region"]] for c in available if c.get("region") in names)) or None,
                        "all_processing_currencies": method.get("processingCurrencyAll"),
                        "settlement_currencies": codes("settlementCurrencyCollection") or None,
                        "settlement_delay": method.get("settlementDelay"),
                        "refunds": method.get("refunds"),
                        "partial_refunds": method.get("partialRefunds"),
                        "chargeback": method.get("chargeback"),
                        "recurring": method.get("recurring"),
                        "secure_3d": method.get("secure3D"),
                        "entity_required": method.get("entityRequired"),
                        "sales_day_payout": method.get("salesDayPayout"),
                        "variants": [v["name"] for v in (method.get("submethodCollection") or {}).get("items") or [] if v.get("name")] or None,
                    }
                ),
            }
        )
    return rows


# -------------------------------------------------------------------------------------- KyrenPay


def kyrenpay(fetcher, unmapped):
    page = fetcher.text(KYREN_PAGE)
    type_labels = dict(re.findall(r'<option value="(\w+)">([^<]+)</option>', page))
    cards = re.findall(r'<article class="product-card"(.*?)</article>', page, re.S)
    expect(len(cards) > 10 and type_labels, "KyrenPay: the product cards have a new shape")

    rows = []
    for card in cards:

        def find(pattern):
            m = re.search(pattern, card, re.S)
            return html.unescape(m.group(1)) if m else ""

        id_, market, kind = find(r'id="([^"]+)"'), find(r'data-market="([^"]+)"'), find(r'data-type="([^"]+)"')
        expect(id_ and market and kind in TYPES, f"KyrenPay: incomplete card {id_!r}")
        alt = find(r'<div class="product-logo"><img src="[^"]+" alt="([^"]*)"')
        title = find(r"<h3>([^<]+)")
        english = alt if alt and alt.isascii() else (title if title.isascii() else None)
        attributes = {
            "market_label": market,
            "type_label": find(r'<p class="product-type">([^<]+)'),
            "category_label": type_labels.get(kind),
            "summary": find(r'<p class="product-summary">([^<]+)'),
            "keywords": find(r'data-keywords="([^"]+)"'),
        }
        if kind == "crypto":
            attributes["assets"] = ["USDT", "USDC"]
            # Crypto Wallet Pay opens an exchange or wallet app and the payer signs an authorization;
            # the other stablecoin product shows an address and the payer sends the transfer.
            attributes["payer_flow"] = "wallet_authorization" if id_ == "crypto-wallet-pay" else "address_transfer"
        rows.append(
            {
                "provider": "kyrenpay",
                "id": id_,
                "name": english or title,
                "local_name": title if title != (english or title) else None,
                "type": TYPES[kind],
                "provider_type": type_labels.get(kind, kind),
                "customer_regions": region_codes(market, unmapped),
                "customer_regions_text": market,
                "merchant_regions": [],
                "currencies": ["USDT", "USDC"] if kind == "crypto" else [],
                "url": f"{KYREN_PAGE}/#{id_}",
                "docs_url": None,
                "attributes": attributes,
            }
        )
    return rows


# ------------------------------------------------------------------------------------- Airwallex

EU_MEMBERS = "AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE".split()


def airwallex(fetcher):
    page = fetcher.text(AIRWALLEX_PAGE)
    block = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    expect(block, "Airwallex: no Next.js data block in the page")

    def strings(value):
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            for v in value.values():
                yield from strings(v)
        elif isinstance(value, list):
            for v in value:
                yield from strings(v)

    # The table is a component in the compiled page source; its rows are a JSON string literal.
    source = next((s for s in strings(json.loads(block.group(1))) if "CapabilityExplorer" in s and "dataSource" in s), None)
    literal = re.search(r'dataSource:\s*"((?:[^"\\]|\\.)*)"', source or "")
    expect(literal, "Airwallex: the payment method table has moved")
    methods = json.loads(json.loads('"' + literal.group(1) + '"')).get("rows") or []
    expect(len(methods) > 60, f"Airwallex: only {len(methods)} rows in the table")

    rows = []
    for method in methods:
        name = method["name"].strip()
        id_ = slug(name)
        expect(method.get("type") in TYPES, f"Airwallex: unknown type {method.get('type')!r} on {name}")
        shoppers = method.get("shopper_regions") or []
        shoppers = [shoppers] if isinstance(shoppers, str) else shoppers
        regions = []
        for code in shoppers:
            regions += ["GLOBAL"] if code == "Global" else EU_MEMBERS if code == "EU" else ["GB" if code == "UK" else code]
        expect(all(re.fullmatch(r"[A-Z]{2}|GLOBAL", c) for c in regions), f"Airwallex: unreadable shopper locations {shoppers!r} on {name}")
        rows.append(
            {
                "provider": "airwallex",
                "id": id_,
                "name": name,
                "local_name": None,
                "type": TYPES[method["type"]],
                "provider_type": method["type"],
                "customer_regions": list(dict.fromkeys(regions)),
                "customer_regions_text": ", ".join(shoppers) or None,
                # Airwallex's own wording: "EU", "EEA" and "UK" stay as written, without the "(Beta)" marks.
                "merchant_regions": list(dict.fromkeys(re.sub(r"\s*\(Beta\)", "", r) for r in method.get("merchant_regions") or [])),
                "currencies": method.get("presentment_currency") or [],
                "url": AIRWALLEX_PAGE,
                "docs_url": AIRWALLEX_DOCS + method["link"] if method.get("link") else None,
                "attributes": without_none(
                    {
                        "status": method.get("status"),
                        "features": method.get("features") or None,
                        "settlement_schedule": method.get("settlement_schedule"),
                        "beta_merchant_regions": [re.sub(r"\s*\(Beta\)", "", r) for r in method.get("merchant_regions") or [] if "Beta" in r] or None,
                        "checkout_integrations": method.get("integration_checkout") or None,
                    }
                ),
            }
        )
    return rows


# ---------------------------------------------------------------------------------------- dLocal


def markdown_tables(text):
    """Every table in a ReadMe page served as Markdown, as lists of {header: cell}. The pages mix
    three notations: pipe tables, <Table> markup and [block:parameters] JSON."""
    clean = lambda cell: re.sub(r"<br\s*/?>", "\n", cell).replace("​", "").strip()
    found = []
    for block in re.findall(r"\[block:parameters\]\s*(\{.*?\})\s*\[/block\]", text, re.S):
        data = json.loads(block)
        cells, columns = data["data"], range(data["cols"])
        heads = [clean(cells.get(f"h-{c}", "")) for c in columns]
        found.append([{heads[c]: clean(cells.get(f"{r}-{c}", "")) for c in columns} for r in range(data["rows"])])
    for block in re.findall(r"<Table.*?</Table>", text, re.S):
        lines = [[clean(c) for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", r, re.S)] for r in re.findall(r"<tr[^>]*>(.*?)</tr>", block, re.S)]
        if lines:
            found.append([dict(zip(lines[0], line)) for line in lines[1:]])
    for block in re.findall(r"(?:^\|.*\|[ \t]*\n)+", text, re.M):
        lines = [[clean(c) for c in line.strip().strip("|").split("|")] for line in block.strip().split("\n")]
        if len(lines) > 2 and set("".join(lines[1])) <= set(":- "):
            found.append([dict(zip(lines[0], line)) for line in lines[2:]])
    return [[{key.strip("` "): value for key, value in row.items()} for row in table] for table in found if table]


def dlocal_type(method_type, details):
    """dLocal's payment_method_type is about the integration (M-Pesa is BANK_TRANSFER, PicPay is
    TICKET); the Details column, where a page has one, says what the payer uses."""
    text = (details or "").lower()
    if "boleto" in text or "cash" in text:
        return "cash_voucher"
    if "bnpl" in text or "installment" in text:
        return "bnpl"
    if "wallet" in text:
        return "wallet"
    if "pix" in text or "qr" in text or "codi" in text:
        return "real_time_payment"
    if "debit" in text:
        return "bank_debit"
    if "bank transfer online" in text:
        return "bank_redirect"
    return TYPES.get(method_type, "bank_transfer")


# dlocal.com's group headings -> shared type.
DLOCAL_WEB_GROUPS = {
    "credit and debit cards": "card",
    "wallets": "wallet",
    "mobile money": "wallet",
    "cash-based payments": "cash_voucher",
    "omnichannel (cash, mobile, bank)": "cash_voucher",
    "bank transfers": "bank_transfer",
    "buy now, pay later": "bnpl",
    "pix": "real_time_payment",
    "qr payment": "real_time_payment",
}
# Country names on dlocal.com that REGIONS does not hold.
DLOCAL_WEB_COUNTRIES = {
    "Argentina": "AR", "Bolivia": "BO", "Colombia": "CO", "Costa Rica": "CR", "Dominican Republic": "DO",
    "Ecuador": "EC", "El Salvador": "SV", "Guatemala": "GT", "Honduras": "HN", "Nicaragua": "NI", "Panama": "PA",
    "Paraguay": "PY", "Uruguay": "UY", "Cameroon": "CM", "Egypt": "EG", "Ghana": "GH", "Ivory Coast": "CI",
    "Kenya": "KE", "Morocco": "MA", "Nigeria": "NG", "Rwanda": "RW", "Senegal": "SN", "South Africa": "ZA",
    "Tanzania": "TZ", "UAE": "AE", "Uganda": "UG", "Türkiye": "TR",
}  # fmt: skip
# dlocal.com's spelling -> the docs' entry (or the brand) it names: "Kueski" is Kueski Pay, "Mpesa"
# M-Pesa. Keyed "<slug>" or "<slug>/<country>" where one word names different things by country.
DLOCAL_WEB_SAME = {
    "boleto-bancario": "boleto", "kueski": "kueski-pay", "puntoexpres": "puntoxpress", "mpesa": "m-pesa",
    "mercado-livre": "cartao-mercado-livre", "tarjeta-clave": "clave", "oca-card": "oca", "orange": "orange-money",
    "airtel": "airtel-money", "meeza-network": "meeza", "modo": "modo-cards", "s-paynet": "paynet",
    "infonet-cobranzas": "infonet", "bre-b": "bre-b-qr", "popular": "banco-popular", "banco-do-brazil": "banco-do-brasil",
    "webpay-red-compra": "webpay", "transbank": "webpay", "capitec": "capitec-pay", "mercadopago": "mercado-pago",
    "union-pay": "unionpay", "mixx-by-yup": "mixx-by-yas", "tigo/PY": "tigo-money", "tigo/TZ": "tigo-pesa",
    "freemoney": "mixx-by-yas",  # Senegal's Free Money is now Mixx by Yas
    # One bank's name in several countries is a different bank in each.
    "itau/CL": "itau-chile", "santander/CL": "santander-chile", "santander/BR": "santander-brazil",
    "bbva/CL": "bbva-chile", "itau/AR": "itau-argentina", "santander/AR": "santander-argentina",
    "bbva/AR": "bbva-argentina", "citi/AR": "citi-argentina", "hsbc/AR": "hsbc-argentina",
    "lider/CL": "lider-chile",  # Chile's Lider card, not the docs' Uruguayan one
}  # fmt: skip
# Not one payment method (a generic transfer, the country's QR standard), or a listing the page
# gets wrong (AirtelTigo is Ghana's; Tanzania's page repeats it).
DLOCAL_WEB_SKIP = {"regular-bank-transfers", "interoperable-qr", "airteltigo/TZ", "troy/TZ"}  # Troy is Türkiye's


def dlocal_web(fetcher):
    """[(name, type, country, page)] from dlocal.com's regional pages."""
    fetcher.fetch_all(DLOCAL_WEB_PAGES)
    rows = []
    for page in DLOCAL_WEB_PAGES:
        text = fetcher.text(page)
        sections = list(re.finditer(r'<section id="country-[a-z-]+" class="[^"]*c-country-info', text))
        expect(len(sections) > 10, f"dLocal website: only {len(sections)} country sections on {page}")
        for i, section in enumerate(sections):
            body = text[section.start() : sections[i + 1].start() if i + 1 < len(sections) else section.start() + 400_000]
            title = re.search(r'c-country-info__name[^>]*>.*?alt="[^"]*"[^>]*>\s*([^<]+)', body, re.S)
            name = html.unescape(title.group(1)).strip() if title else ""
            country = DLOCAL_WEB_COUNTRIES.get(name) or REGIONS.get(name)
            kind = None
            for item in re.finditer(r'<h3 class="u-heading">\s*([^<]+?)\s*</h3>|<li class="c-payment-methods__item[^"]*">(.*?)</li>', body, re.S):
                if item.group(1):
                    kind = DLOCAL_WEB_GROUPS.get(html.unescape(item.group(1)).strip().lower())
                    continue
                label = re.search(r'c-tooltip__text">\s*([^<]+?)\s*</span>', item.group(2))
                if label and kind and country:
                    rows.append((html.unescape(label.group(1)).strip(), kind, country, page))
                elif label and not country:
                    expect(False, f"dLocal website: no country code for {name!r}")
    expect(len(rows) > 150, f"dLocal website: only {len(rows)} method listings")
    return rows


def dlocal(fetcher):
    index = fetcher.text(DLOCAL_INDEX)
    pages = re.findall(r"\[([^\]]+)\]\((https://docs\.dlocal\.com/docs/[a-z0-9-]+)\.md\): Learn about the dLocal supported payment methods in ", index)
    expect(len(pages) > 40, f"dLocal: only {len(pages)} country pages in llms.txt")
    fetcher.fetch_all(url + ".md" for _, url in pages)

    found = {}  # id -> what the country pages say about one method

    def add(name, code, kind, raw_type, details, flows, country, url, variant=None):
        name = re.sub(r"\s+", " ", name).strip()
        entry = found.setdefault(
            slug(name), {"name": name, "types": collections.Counter(), "raw": [], "countries": [], "codes": [], "flows": [], "variants": [], "url": url}
        )
        entry["types"][kind] += 1
        entry["raw"].append(" / ".join(x for x in (raw_type, details) if x))
        entry["countries"].append(country)
        entry["codes"].append(code)
        entry["flows"] += flows
        entry["variants"] += [variant] if variant else []

    for title, url in pages:
        tables = markdown_tables(fetcher.text(url + ".md"))
        country = next((re.sub(r"[`\s]", "", row["country` code"]) for table in tables for row in table[:1] if "country` code" in row), None)
        expect(country and re.fullmatch(r"[A-Z]{2}", country), f"dLocal: no country code on the {title} page")
        for table in tables:
            if "payment_method_id" not in table[0]:
                continue
            for row in table:
                raw_type = row.get("payment_method_type", "").strip("` ")
                flows = re.findall(r"\b(?:DIRECT|REDIRECT)\b", row.get("Allowed Flows", ""))
                written = re.sub(r"\s+", " ", row.get("Name", "")).strip()
                ids = [part.strip() for part in row["payment_method_id"].split("\n") if part.strip()]
                if "Brand ID" in row:  # a card brand; "Visa Debit" and "Visa" are one entry
                    brand = re.sub(r"\s+(Debit|Credit|Prepaid)$", "", written)
                    add(brand, row["Brand ID"].strip("` "), "card", raw_type, row.get("Details"), flows, country, url, written if written != brand else None)
                elif any("/" in part for part in ids):  # mobile money: one row or one line per operator
                    for part in ids:
                        code, _, operator = (x.strip("` ") for x in part.partition("/"))
                        if not operator or operator.startswith("All "):
                            name = written
                        else:
                            name = written.split(" - ")[-1] if " - " in written else f"{operator} {written}"
                        add(name, code, "wallet", raw_type, written, flows, country, url)
                elif written and written != "Recurring Payments":
                    # "OVO Recurring", "Yape one-shot" and "Yape Wallet recurring" are one method.
                    name = re.sub(r"\s+(Wallet\s+)?recurring$|\s+one-shot( payments)?$", "", written.split(" - ")[-1], flags=re.I)
                    add(name, ids[0].strip("` "), dlocal_type(raw_type, row.get("Details")), raw_type, row.get("Details"), flows, country, url, written if written != name else None)
    expect(len(found) > 80, f"dLocal: only {len(found)} methods on the country pages")

    # dlocal.com's regional pages: a method the docs list gains the countries the page
    # gives it; one they do not list is added. The docs' entry is found by its slug, its letters
    # alone ("MercadoPago" is "Mercado Pago"), or DLOCAL_WEB_SAME.
    letters = lambda key: key.replace("-", "")
    by_letters = {letters(id_): id_ for id_ in found}
    for name, kind, country, page in dlocal_web(fetcher):
        key = slug(name)
        if key in DLOCAL_WEB_SKIP or f"{key}/{country}" in DLOCAL_WEB_SKIP:
            continue
        key = DLOCAL_WEB_SAME.get(f"{key}/{country}", DLOCAL_WEB_SAME.get(key, key))
        id_ = key if key in found else by_letters.get(letters(key))
        if id_:
            entry = found[id_]
            if country not in entry["countries"]:
                entry["countries"].append(country)
            continue
        entry = found.setdefault(
            key, {"name": name, "types": collections.Counter(), "raw": [], "countries": [], "codes": [], "flows": [], "variants": [], "url": page}
        )
        by_letters[letters(key)] = key
        entry["types"][kind] += 1
        entry["raw"].append(f"dlocal.com: {kind}")
        if country not in entry["countries"]:
            entry["countries"].append(country)

    unique = lambda values: list(dict.fromkeys(values))
    rows = []
    for id_, entry in found.items():
        rows.append(
            {
                "provider": "dlocal",
                "id": id_,
                "name": entry["name"],
                "local_name": None,
                "type": entry["types"].most_common(1)[0][0],
                "provider_type": ", ".join(unique(entry["raw"])),
                "customer_regions": unique(entry["countries"]),
                "customer_regions_text": None,
                "merchant_regions": [],
                "currencies": [],
                "url": DLOCAL_PAGE if entry["codes"] else entry["url"],
                "docs_url": entry["url"] if entry["codes"] else None,
                "attributes": without_none(
                    {
                        "payment_method_ids": unique(entry["codes"]) or None,
                        "flows": unique(entry["flows"]) or None,
                        "variants": unique(entry["variants"]) or None,
                    }
                ),
            }
        )
    return rows


# ----------------------------------------------------------------------------------------- Nuvei

# Country names whose flag file on Nuvei's pages does not end in the country code.
NUVEI_COUNTRIES = {
    "Mexico": "MX", "Lithuania": "LT", "El Salvador": "SV", "Uganda": "UG", "Tanzania": "TZ", "Albania": "AL",
    "Zambia": "ZM", "Chad": "TD", "Gabon": "GA", "Ethiopia": "ET", "Macau": "MO", "Armenia": "AM",
    "Azerbaijan": "AZ", "Bangladesh": "BD", "Cameroon": "CM", "Congo": "CD", "Dominican Republic": "DO",
    "Honduras": "HN", "Kuwait": "KW", "Mongolia": "MN", "Pakistan": "PK", "Sri Lanka": "LK", "Tunisia": "TN",
    "Niger": "NE", "Côte d'Ivoire": "CI", "Rwanda": "RW", "Central African Republic": "CF",
}  # fmt: skip
NUVEI_CARRIER_BILLING = {"boku", "fortumo", "pay-by-mobile"}  # tagged "Mobile Payments" like mobile money


def nuvei(fetcher, unmapped):
    first = fetcher.text(NUVEI_PAGE)
    cards_in = lambda page: [c for c in page.split('class="resource-cms-item w-dyn-item"')[1:] if "resource_item is-apm" in c]
    cards = cards_in(first)
    expect(cards, "Nuvei: no payment method cards on the page")
    # Several lists on the page are paged; the link after the last card belongs to this one.
    pager = re.search(r'href="\?([0-9a-f]+_page)=2"', first[first.rfind("resource_item is-apm") :])
    for number in range(2, 30):
        more = cards_in(fetcher.text(f"{NUVEI_PAGE}?{pager.group(1)}={number}")) if pager else []
        if not more:
            break
        cards += more
    expect(len(cards) > 300, f"Nuvei: only {len(cards)} payment method cards")

    def find(pattern, text):
        m = re.search(pattern, text, re.S)
        return html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).replace("​", "").strip() if m else ""

    listed = []
    for card in cards:
        path = find(r'<a href="/apm/([^"]+)"', card)
        expect(path, "Nuvei: a card without a link")
        listed.append((path, card))
    fetcher.fetch_all(f"{NUVEI_PAGE}/{path}" for path, _ in listed)

    rows, payouts = [], 0
    for path, card in listed:
        name = re.sub(r"\s+", " ", find(r'text-size-large">(.*?)</div>', card))
        tags = [html.unescape(t).strip() for t in re.findall(r"eyebrow-text[^>]*>([^<]+)<", card)]
        detail = fetcher.text(f"{NUVEI_PAGE}/{path}")
        features = {find(r"(.*)", label): not hidden for hidden, label in re.findall(r'class="apm_feature-item( w-condition-invisible)?".*?</div></div><div>(.*?)</div></div>', detail, re.S)}
        if re.search(r"\bpayouts?\b", name, re.I) or (features.get("Payout") and not features.get("Payin")):
            payouts += 1
            exclude("nuvei", slug(path), name, "payout_only", "Nuvei lists it for sending money out, not for taking payments.")
            continue
        expect(name and tags and tags[0] in TYPES, f"Nuvei: unknown type {tags!r} on {name!r}")
        id_ = slug(path)
        country_list = re.search(r'class="country_content is-apm w-dyn-items">(.*?)<div fs-scrolldisable-element', detail, re.S)
        regions = []
        for image, country in re.findall(r'<img[^>]*src="([^"]*)"[^>]*class="country_flag"><div[^>]*>([^<]*)</div>', country_list.group(1) if country_list else ""):
            country = html.unescape(country).strip()
            code = re.search(r"_([a-z]{2})\.svg$", image)
            if code or country in NUVEI_COUNTRIES:
                regions.append(code.group(1).upper() if code else NUVEI_COUNTRIES[country])
            else:
                unmapped[country] += 1
        currency_list = re.search(r'add-info-currency w-dyn-items">(.*?)class="country-cms-wrapper"', detail, re.S)
        rows.append(
            {
                "provider": "nuvei",
                "id": id_,
                "name": name,
                "local_name": None,
                "type": "carrier_billing" if id_ in NUVEI_CARRIER_BILLING else TYPES[tags[0]],
                "provider_type": ", ".join(tags),
                "customer_regions": list(dict.fromkeys(regions)),
                "customer_regions_text": None,
                "merchant_regions": [],
                "currencies": list(dict.fromkeys(re.findall(r'<p class="add-info-text[^"]*">([A-Z]{3})</p>', currency_list.group(1) if currency_list else ""))),
                "url": f"{NUVEI_PAGE}/{path}",
                "docs_url": None,
                "attributes": without_none({"features": [f for f, on in features.items() if on] or None}),
            }
        )
    expect(len(rows) > 300, f"Nuvei: only {len(rows)} pay-in methods")
    NUVEI_COUNTS.update({"cards on the page": len(listed), "payout-only, left out": payouts, "pay-in methods": len(rows)})
    return rows


NUVEI_COUNTS = {}  # how Nuvei's list divides, printed at the end


# -------------------------------------------------------------------------------------- PayerMax

# PayerMax's rows name the institution by code. A code missing here keeps the code as its name and is
# reported at the end of the run.
PAYERMAX_NAMES = {
    "APPLEPAY": "Apple Pay", "GOOGLEPAY": "Google Pay",
    # card brands
    "AMEX": "American Express", "BENEFIT": "Benefit", "DINERSCLUB": "Diners Club", "DISCOVER": "Discover", "ELO": "Elo",
    "HIPERCARD": "Hipercard", "HUMOCARD": "Humo", "JCB": "JCB", "KNET": "KNET", "MADA": "mada", "MASTERCARD": "Mastercard",
    "NAPS": "NAPS", "TROY": "Troy", "UZCARD": "Uzcard", "VISA": "Visa", "CARDPAY": "Indonesian Cards", "DOMESTICCARD": "Korean Cards",
    # bank transfer and online banking
    "BANKTRANSFER": "Bank Transfer", "BB": "Banco do Brasil", "BCA": "BCA", "BNB": "Banco Nacional de Bolivia", "BRADESCO": "Bradesco",
    "CAIXA": "Caixa", "DAVIVIENDA": "Davivienda", "EFECTY": "Efecty", "ITAU": "Itaú", "OPENBANKING": "Open Banking",
    "PAYEASY": "Pay-easy", "PSE": "PSE", "SANTANDER": "Santander", "SERVIPAG": "Servipag", "SPEI": "SPEI", "WEBPAY": "Webpay",
    "YUSHANBANK": "E.SUN Bank", "YUSHANEPAYMENT": "E.SUN Bank ePayment", "SCB_TH": "Siam Commercial Bank",
    "AYUDHYA": "Bank of Ayudhya", "BANCONTACT": "Bancontact", "BANGKOK": "Bangkok Bank", "FPX": "FPX", "KASIKORN": "Kasikorn Bank",
    "KRUNGTHAI": "Krung Thai Bank", "MAKEBYKBANK": "MAKE by KBank", "NETBANKING": "Philippines Online Banking", "UZUMBANK": "Uzum Bank",
    # real-time payments
    "FPS": "FPS", "PAYNOW": "PayNow", "PIX": "Pix", "SMARTPIX": "SmartPix", "PROMPTPAY": "PromptPay", "QRIS": "QRIS", "QRPH": "QR Ph",
    "VIETQR": "VietQR",
    # wallets
    "ALIPAYHK": "AlipayHK", "AUPAY": "au PAY", "DANA": "DANA", "DPAYMENT": "d Barai", "GCASH": "GCash", "GRABPAY": "GrabPay",
    "JKOPAY": "JKOPay", "KAKAOPAY": "Kakao Pay", "LINEPAY": "LINE Pay", "MERCADOPAGO": "Mercado Pago", "MERPAY": "Merpay",
    "NAVERPAY": "Naver Pay", "NEQUI": "Nequi", "OVO": "OVO", "PAOTANGPAY": "Paotang Pay", "PAYCO": "PAYCO", "PAYMAYA": "Maya",
    "PAYPAL": "PayPal", "PAYPAY": "PayPay", "RAKUTENPAY": "Rakuten Pay", "SAMSUNGPAY": "Samsung Pay", "SHOPEEPAY": "ShopeePay",
    "SSGPAY": "SSG Pay", "STCPAY": "stc pay", "TNG": "Touch 'n Go", "TOSS": "Toss Pay", "TRUEMONEY": "TrueMoney",
    "VODAFONE": "Vodafone Cash", "WALLET": "Mobile Wallets (Egypt)", "WECHATPAYHK": "WeChat Pay HK",
    # cash at a counter
    "7-ELEVEN": "7-Eleven", "ABITAB": "Abitab", "BOLETO": "Boleto", "CEBUANA": "Cebuana Lhuillier", "DAILYYAMAZAKI": "Daily Yamazaki",
    "ECPAY": "ECPay", "FAMILYMART": "FamilyMart", "FAWRY": "Fawry", "HILIFE": "Hi-Life", "LAWSON": "Lawson", "MINISTOP": "Ministop",
    "M_LHUILLIER": "M Lhuillier", "OKMART": "OK Mart", "OXXO": "OXXO", "PAGOEFECTIVO": "PagoEfectivo", "RAPIPAGO": "Rapipago",
    "RDPAWNSHOP": "RD Pawnshop", "REDPAGOS": "Redpagos", "SEICOMART": "Seicomart", "SMBILL": "SM Bills Payment",
    # prepaid and carrier billing
    "BITCASH": "BitCash", "CULTURELAND": "Culture Land", "EGGMONEY": "Egg Money", "GASH": "GASH", "GPAY": "GPay", "NETCASH": "NET CASH",
    "TMONEY": "T-money", "WEBMONEY": "WebMoney", "FETNET": "FETnet", "TAIWANMOBILE": "Taiwan Mobile",
}  # fmt: skip
PAYERMAX_UNNAMED = []


def payermax(fetcher):
    try:
        records = json.loads(fetcher.text(PAYERMAX_DATA)).get("data") or []
    except ValueError:
        records = []
    expect(len(records) > 80, "PayerMax: the payment method list no longer loads from the address the docs page used")

    grouped = collections.defaultdict(list)
    for record in records:
        kind, card = record["paymentMethodType"], record.get("cardOrg")
        expect(kind == "ONE_TOUCH" or kind in TYPES, f"PayerMax: unknown type {kind!r}")
        # Apple Pay and Google Pay rows are per card brand; card rows name the brand in cardOrg.
        code = kind if kind in ("APPLEPAY", "GOOGLEPAY") else card or re.sub(r"_CS$", "", record["targetOrg"])
        grouped[code].append(record)

    unique = lambda values: list(dict.fromkeys(values))
    rows = []
    for code, group in grouped.items():
        if code not in PAYERMAX_NAMES:
            PAYERMAX_UNNAMED.append(code)
        name = PAYERMAX_NAMES.get(code, code)
        id_ = slug(code)
        # ONE_TOUCH is the bind-once flow of a method that also has a row under its real type.
        kinds = collections.Counter(r["paymentMethodType"] for r in group if r["paymentMethodType"] != "ONE_TOUCH")
        kind = kinds.most_common(1)[0][0] if kinds else "WALLET"
        countries = unique("GLOBAL" if r["country"] == "UN" else r["country"] for r in group)
        rows.append(
            {
                "provider": "payermax",
                "id": id_,
                "name": name,
                "local_name": None,
                "type": TYPES[kind],
                "provider_type": ", ".join(unique(r["paymentMethodType"] for r in group)),
                "customer_regions": ["GLOBAL"] if "GLOBAL" in countries else countries,
                "customer_regions_text": None,
                "merchant_regions": [],
                "currencies": unique(c for r in group for c in r.get("currencies") or []),
                "url": PAYERMAX_PAGE,
                "docs_url": None,
                "attributes": without_none(
                    {
                        "code": code,
                        "card_brands": unique(r["cardOrg"] for r in group if r.get("cardOrg")) if kind in ("APPLEPAY", "GOOGLEPAY") else None,
                        "one_touch": True if any(r["paymentMethodType"] == "ONE_TOUCH" for r in group) else None,
                        "refund": any(r.get("refund") == "1" for r in group),
                        "partial_refund": any(r.get("partialRefund") == "1" for r in group),
                        "dispute": any(r.get("dispute") == "Y" for r in group),
                        "integration_modes": unique(m for r in group for m in r.get("integrationMode") or []),
                    }
                ),
            }
        )
    return rows


# ------------------------------------------------------------------------------------------ main

PROVIDERS = ["stripe", "antom", "adyen", "airwallex", "dlocal", "nuvei", "payermax", "kyrenpay"]


def known_answers(provider, rows):
    """Entries each parser once got wrong. Each check applies only while the entry is on the page;
    a failure means the page changed in a way the parser reads wrongly."""
    by_id = {row["id"]: row for row in rows}
    left_out = {row["id"]: row["reason"] for row in EXCLUDED_ROWS if row["provider"] == provider}
    regions = lambda id_: by_id[id_]["customer_regions"] if id_ in by_id else None
    if provider == "adyen":
        # BankAxept and girocard are in-person only; Bancontact works online and in person.
        expect("bankaxept" not in by_id, "Adyen: BankAxept, in-person only, was read as an online method")
        expect("giropay" not in by_id, "Adyen: Giropay, marked as no longer available, was kept")
        expect("bancontact" in by_id or "bancontact" not in left_out, "Adyen: Bancontact, online and in person, was left out")
    if provider == "nuvei":
        expect(not [row for row in rows if re.search(r"payout", row["name"], re.I)], "Nuvei: a payout entry was kept")
        expect("visa-direct" not in by_id, "Nuvei: Visa Direct, which only pays out, was kept")
    if provider == "payermax" and "tng" in by_id:
        # PayerMax gives codes, not names; the names are PAYERMAX_NAMES'.
        expect(by_id["tng"]["name"] == "Touch 'n Go", "PayerMax: the code TNG lost its name")
    if provider == "dlocal" and "mercado-pago" in by_id:
        # dLocal lists a method once per country; the listings are one entry.
        expect(len(regions("mercado-pago")) > 2, "dLocal: Mercado Pago's countries were not joined into one entry")
    if provider == "airwallex" and "sepa-direct-debit" in by_id:
        expect("DE" in regions("sepa-direct-debit"), 'Airwallex: "EU" was not spelled out as its member countries')
    if provider == "kyrenpay":
        flow = lambda id_: (by_id.get(id_) or {}).get("attributes", {}).get("payer_flow")
        expect("crypto-wallet-pay" not in by_id or flow("crypto-wallet-pay") == "wallet_authorization", "KyrenPay: the wallet payment lost its flow")
        expect("stablecoin-transfer" not in by_id or flow("stablecoin-transfer") == "address_transfer", "KyrenPay: the stablecoin transfer lost its flow")


def read(providers, cache=None):
    """The entries of each provider in `providers`, as {provider: rows}, the entries left out by
    rule, and notes for the person running it. Raises SourceChanged when a page no longer has the
    shape its parser expects."""
    unknown = [p for p in providers if p not in PROVIDERS]
    if unknown:
        sys.exit(f"No parser for {', '.join(unknown)}. The providers that have one: {', '.join(PROVIDERS)}.")
    temporary = None if cache else tempfile.mkdtemp(prefix="registry-fetch-")
    fetcher = Fetcher(cache or temporary)
    unmapped = collections.Counter()
    parsers = {
        "stripe": lambda: stripe(fetcher),
        "antom": lambda: antom(fetcher, unmapped),
        "adyen": lambda: adyen(fetcher),
        "airwallex": lambda: airwallex(fetcher),
        "dlocal": lambda: dlocal(fetcher),
        "nuvei": lambda: nuvei(fetcher, unmapped),
        "payermax": lambda: payermax(fetcher),
        "kyrenpay": lambda: kyrenpay(fetcher, unmapped),
    }
    try:
        found = {}
        if "stripe" not in providers:
            stripe(fetcher)  # one page: its country names help read Antom's, dLocal's and KyrenPay's
        del EXCLUDED_ROWS[:]
        for provider in [p for p in PROVIDERS if p in providers]:
            rows = parsers[provider]()
            ids = collections.Counter(row["id"] for row in rows)
            expect(rows and max(ids.values()) == 1, f"{provider}: duplicate ids {[i for i, n in ids.items() if n > 1]}")
            known_answers(provider, rows)
            found[provider] = rows
    finally:
        if temporary:
            shutil.rmtree(temporary, ignore_errors=True)
    notes = []
    if "antom" in found:
        notes.append(f"Antom's own count: {ANTOM_COUNTS}")
    if "nuvei" in found:
        notes.append(f"Nuvei's list: {NUVEI_COUNTS}")
    if PAYERMAX_UNNAMED:
        notes.append(f"PayerMax codes with no name (add them to PAYERMAX_NAMES): {PAYERMAX_UNNAMED}")
    if unmapped:
        notes.append(f"Region names with no code (add them to REGIONS): {dict(unmapped)}")
    excluded = sorted(EXCLUDED_ROWS, key=lambda row: (row["reason"], row["provider"], row["id"]))
    return found, excluded, notes


def main():
    parser = argparse.ArgumentParser(description="Read the payment method lists that eight providers publish.")
    parser.add_argument("providers", nargs="*", help=f"which to read (default: all): {' '.join(PROVIDERS)}")
    parser.add_argument("--out", default=os.path.join(ROOT, ".cache", "fetch"))
    parser.add_argument("--cache", help="folder for downloads; an existing copy is reused instead of fetched again")
    args = parser.parse_args()
    try:
        found, excluded, notes = read(args.providers or PROVIDERS, args.cache)
    except SourceChanged as error:
        sys.exit(f"Nothing written. {error}")
    os.makedirs(args.out, exist_ok=True)
    today = datetime.date.today().isoformat()
    for provider, rows in found.items():
        with open(os.path.join(args.out, f"{provider}.json"), "w", encoding="utf8") as f:
            json.dump({"provider": provider, "retrieved_at": today, "count": len(rows), "methods": rows}, f, ensure_ascii=False, indent=2)
        types = collections.Counter(row["type"] for row in rows)
        print(f"{provider}: {len(rows)} entries, {sum(1 for r in rows if r['customer_regions'])} with payer countries; {dict(types)}")
    with open(os.path.join(args.out, "excluded.json"), "w", encoding="utf8") as f:
        json.dump({"retrieved_at": today, "count": len(excluded), "methods": excluded}, f, ensure_ascii=False, indent=2)
    print(f"left out by rule: {dict(collections.Counter(row['reason'] for row in excluded))}")
    if notes:
        print("\n".join(notes))
    print(f"Wrote {args.out}.")


if __name__ == "__main__":
    main()
