#!/usr/bin/env python3
"""Bring the coverage of the providers that have a parser up to date with their public pages.

    pip install -r requirements.txt
    python3 scripts/refresh.py                 # read all eight providers' pages, update their coverage
    python3 scripts/refresh.py stripe nuvei    # only these
    python3 scripts/refresh.py --check         # change nothing; report what would change
    python3 scripts/refresh.py --prune         # also delete coverage whose entries have left the pages
    python3 scripts/refresh.py --rows DIR      # use entries already read (the output of fetch.py)

It is run by hand, and what it changes goes into a pull request for a person to read. It never
commits, pushes or merges anything.

What it does, for each provider:

  1. scripts/fetch.py reads the provider's pages into entries.
  2. scripts/fetch-map/<provider>.yaml says which payment method each entry is, or that the entry is
     left out. An entry with no line there is new: it is reported and left out of the data until a
     person adds its line (and the method's file, if the method is new to the registry). A line
     can also correct a payer country the page gets wrong, with a note saying how that is known.
  3. The entries of one method become one coverage entry: every payer country and currency they
     state, the page that shows the method, `source_type: provider_docs` and today as `checked`.
  4. data/providers/<id>.yaml gets the new coverage. Nothing else in the file changes.

What it leaves alone:

  - Method files. A name, type or country in data/methods/ is never changed here; where the pages
    now say more than a method file does, the report says so and a person decides.
  - Coverage entries a provider wrote itself (`source_type: self_reported`) or that rest on another
    source (`third_party`): they are kept as they are, and reported if the pages disagree.
  - Coverage whose entries have left the pages: kept with its old `checked` date and reported,
    unless --prune is given. A page can lose an entry by mistake, so removal is a person's call.

It ends by running every check of scripts/validate.py on the result.
"""
import argparse
import collections
import datetime
import json
import os
import sys

sys.dont_write_bytecode = True
try:
    import yaml
except ImportError:
    sys.exit("Missing packages. Run: pip install -r requirements.txt")
import fetch
import validate
from import_paychacha import currency_codes, emit, place, same, slug, source_for, tidy

ROOT = validate.ROOT
MAPS = os.path.join(ROOT, "scripts", "fetch-map")
REASONS = {"in_person_only", "payout_only", "discontinued", "bundle"}
HEAD = ["id", "name", "website", "roles", "merchant_countries", "merchant_countries_source", "maintainers"]
ROW = ["method", "global", "countries", "currencies", "source", "source_type", "checked"]


def load_yaml(path):
    with open(path, encoding="utf8") as f:
        return yaml.load(f, Loader=validate.Loader)


def load_map(provider):
    path = os.path.join(MAPS, f"{provider}.yaml")
    if not os.path.exists(path):
        sys.exit(f"scripts/fetch-map/{provider}.yaml is missing: it says which method each of {provider}'s entries is.")
    table = load_yaml(path) or {}
    for key, value in table.items():
        left_out = isinstance(value, dict) and set(value) == {"exclude", "note"} and value["exclude"] in REASONS
        corrected = (
            isinstance(value, dict)
            and set(value) == {"method", "countries", "note"}
            and isinstance(value["method"], str)
            and isinstance(value["countries"], dict)
            and all(code in validate.COUNTRIES and (new is None or new in validate.COUNTRIES) for code, new in value["countries"].items())
        )
        if not isinstance(key, str) or not (isinstance(value, str) or left_out or corrected):
            sys.exit(f"scripts/fetch-map/{provider}.yaml: {key!r} must be a method id, "
                     f"{{exclude: <{', '.join(sorted(REASONS))}>, note: <why>}}, or "
                     "{method: <id>, countries: {<code on the page>: <right code, or null to drop it>}, note: <how it is known>}")
    return table


def link(url):
    """A page address as the registry writes it: no bare quote mark or space."""
    return url.replace("'", "%27").replace(" ", "%20")


def read_rows(folder, providers):
    """Entries from files written by fetch.py: {provider: rows}, and the day each was read."""
    found, days = {}, {}
    for provider in providers:
        path = os.path.join(folder, f"{provider}.json")
        if not os.path.exists(path):
            sys.exit(f"{path} is missing. Run: python3 scripts/fetch.py {provider} --out {folder}")
        with open(path, encoding="utf8") as f:
            data = json.load(f)
        found[provider], days[provider] = data["methods"], data["retrieved_at"]
    return found, days


def coverage_from(provider, rows, table, day):
    """The provider's entries as coverage entries, by method id; the entries with no line in the map."""
    by_method, unknown = collections.defaultdict(list), []
    for row in rows:
        target = table.get(row["id"])
        if target is None:
            unknown.append(row)
        elif isinstance(target, str):
            by_method[target].append(row)
        elif "method" in target:  # the page states a payer country that is known to be wrong
            right = [target["countries"].get(code, code) for code in row["customer_regions"]]
            by_method[target["method"]].append(dict(row, customer_regions=[code for code in dict.fromkeys(right) if code]))
    entries = {}
    for method, mine in by_method.items():
        # The entry named like the method comes before its variants ("Pix" before "Pix Automático").
        mine = sorted(mine, key=lambda row: method not in (row["id"], slug(row["name"])))
        lead = mine[0]
        is_global, countries = place([code for row in mine for code in row["customer_regions"]], f"{provider}/{method}")
        entries[method] = {
            "method": method,
            "global": is_global,
            "countries": countries,
            "currencies": currency_codes(mine) or None,
            "source": link(source_for(provider, lead, countries)),
            "source_type": "provider_docs",
            "checked": day,
        }
        entries[method] = {key: value for key, value in entries[method].items() if value is not None}
    return entries, unknown, by_method


def write_provider(path, provider, coverage):
    lines = emit([(key, provider.get(key)) for key in HEAD])
    if coverage:
        lines.append("coverage:")
        for row in coverage:
            body = emit([(key, row.get(key)) for key in ROW], 4)
            lines.append("  - " + body[0][4:])
            lines.extend(body[1:])
    else:
        lines.append("coverage: []")
    text = "\n".join(lines) + "\n"
    with open(path, encoding="utf8") as f:
        before = f.read()
    if text != before:
        with open(path, "w", encoding="utf8") as f:
            f.write(text)
    return text != before


def suggest(row, methods, names):
    """The method an unknown entry looks like, by its id or its name."""
    for key in (row["id"], slug(row["name"])):
        if key in methods:
            return key
    return names.get(same(tidy(row["name"])))


def facts(entry):
    return {key: entry.get(key) for key in ("global", "countries", "currencies", "source")}


def describe(old, new):
    """What changed between two coverage entries of one method, in words."""
    parts = []
    if bool(old.get("global")) != bool(new.get("global")):
        parts.append("now worldwide" if new.get("global") else "no longer worldwide")
    for key in ("countries", "currencies"):
        before, after = set(old.get(key) or []), set(new.get(key) or [])
        if after - before:
            parts.append(f"{key} +{' '.join(sorted(after - before))}")
        if before - after:
            parts.append(f"{key} -{' '.join(sorted(before - after))}")
    if old.get("source") != new.get("source"):
        parts.append(f"source {new.get('source')}")
    return "; ".join(parts)


def main():
    parser = argparse.ArgumentParser(description="Bring providers' coverage up to date with their public pages.")
    parser.add_argument("providers", nargs="*", help=f"which to refresh (default: all): {' '.join(fetch.PROVIDERS)}")
    parser.add_argument("--check", action="store_true", help="change nothing; report what would change")
    parser.add_argument("--prune", action="store_true", help="delete coverage whose entries have left the pages")
    parser.add_argument("--rows", help="a folder of entries already read by fetch.py, used instead of reading the pages")
    parser.add_argument("--cache", help="folder for downloads; an existing copy is reused instead of fetched again")
    args = parser.parse_args()
    providers = args.providers or fetch.PROVIDERS
    unknown_providers = [p for p in providers if p not in fetch.PROVIDERS]
    if unknown_providers:
        sys.exit(f"No parser for {', '.join(unknown_providers)}. The providers that have one: {', '.join(fetch.PROVIDERS)}.")

    methods, current, _, _ = validate.check()
    if validate.problems:
        print("\n".join(validate.problems))
        sys.exit(f"\n{len(validate.problems)} problem(s) in data/ before starting. Fix them first.")
    names = {}
    for id_, method in methods.items():
        for name in [method["name"]] + (method.get("aliases") or []):
            names.setdefault(same(tidy(name)), id_)

    today = datetime.date.today().isoformat()
    if args.rows:
        found, days = read_rows(args.rows, providers)
        excluded, notes = [], []
    else:
        try:
            found, excluded, notes = fetch.read(providers, args.cache)
        except fetch.SourceChanged as error:
            sys.exit(f"Nothing changed. {error}\nThe page has a new shape: fix its parser in scripts/fetch.py, then run again.")
        days = {provider: today for provider in providers}

    report, changed_files, todo = [], [], 0
    for provider in [p for p in fetch.PROVIDERS if p in providers]:
        table = load_map(provider)
        rows = found[provider]
        new, unknown, by_method = coverage_from(provider, rows, table, days[provider])
        missing = sorted(method for method in new if method not in methods)
        if missing:
            sys.exit(f"scripts/fetch-map/{provider}.yaml points at {', '.join(missing)}, which data/methods/ does not have. "
                     "Add the method's file or correct the line.")
        old = {row["method"]: row for row in current[provider].get("coverage") or []}

        added, altered, same_as_before, kept_own, left = [], [], 0, [], []
        result = {}
        for method, entry in new.items():
            before = old.get(method)
            if before is None:
                added.append(method)
            elif before.get("source_type") != "provider_docs":
                result[method] = before
                if facts(before) != facts(entry):
                    kept_own.append(f"{method} ({before['source_type']}; the pages say: {describe(before, entry) or 'the same'})")
                continue
            elif facts(before) != facts(entry):
                altered.append(f"{method}: {describe(before, entry)}")
            else:
                same_as_before += 1
            result[method] = entry
        for method, before in old.items():
            if method in new:
                continue
            if before.get("source_type") != "provider_docs":
                result[method] = before
            elif args.prune:
                left.append(method)
            else:
                left.append(method)
                result[method] = before

        # Where the pages now name a payer country the method's own file does not have.
        wider = []
        for method in added + [line.split(":")[0] for line in altered]:
            mine = methods[method]
            extra = set(new[method].get("countries") or []) - set((old.get(method) or {}).get("countries") or [])
            if not mine.get("global") and mine.get("countries") and extra - set(mine["countries"]):
                wider.append(f"{method}: {' '.join(sorted(extra - set(mine['countries'])))}")

        seen = {row["id"] for row in rows}
        by_rule = collections.Counter(row["reason"] for row in excluded if row["provider"] == provider)
        by_hand = sum(1 for key, value in table.items() if isinstance(value, dict) and "exclude" in value and key in seen)
        stale = sorted(key for key in table if key not in seen and not any(row["provider"] == provider and row["id"] == key for row in excluded))

        report.append(f"\n{current[provider]['name']}: {len(rows)} entries on its pages, {len(new)} methods"
                      + (f"; left out by rule {dict(by_rule)}" if by_rule else "") + (f"; left out by hand {by_hand}" if by_hand else ""))
        report.append(f"  coverage: {same_as_before} unchanged, {len(altered)} changed, {len(added)} added, "
                      f"{len(left)} {'removed' if args.prune else 'no longer on the pages (kept)'}")
        for title, items in (("changed", altered), ("added", added),
                             ("removed" if args.prune else "no longer on the pages; kept with the old date (run with --prune to remove)", left),
                             ("kept as the provider or another source states them", kept_own),
                             ("payer countries the method's own file does not have (edit data/methods/ if they belong there)", wider)):
            if items:
                report.append(f"  {title}:")
                report.extend(f"    {item}" for item in sorted(items))
        if unknown:
            todo += len(unknown)
            report.append(f"  NEW ENTRIES, not in the data until scripts/fetch-map/{provider}.yaml has a line for each:")
            for row in sorted(unknown, key=lambda row: row["id"]):
                guess = suggest(row, methods, names)
                where = " ".join(row["customer_regions"][:8]) or "no payer country given"
                hint = f"looks like {guess}: add `{row['id']}: {guess}`" if guess else f"no method by that name: add data/methods/, then `{row['id']}: <method id>`, or exclude it"
                report.append(f"    {row['id']}  \"{row['name']}\" ({row['type']}; {where})  {hint}")
        if stale and not args.rows:
            report.append(f"  lines in scripts/fetch-map/{provider}.yaml whose entry is no longer on the pages: {' '.join(stale)}")

        coverage = [result[method] for method in sorted(result)]
        if not args.check:
            path = os.path.join(ROOT, "data", "providers", f"{provider}.yaml")
            if write_provider(path, current[provider], coverage):
                changed_files.append(os.path.relpath(path, ROOT))

    print("\n".join(report).lstrip("\n"))
    if notes:
        print("\n" + "\n".join(notes))
    if args.check:
        print("\nNothing was changed (--check).")
        return
    print(f"\nChanged {len(changed_files)} file(s)" + (": " + ", ".join(changed_files) if changed_files else "") + ".")
    del validate.problems[:]
    validate.check()
    if validate.problems:
        print("\n".join(validate.problems))
        sys.exit(f"\n{len(validate.problems)} problem(s) in the result. Fix them, or undo with: git checkout data/providers")
    print("The data passes every check.")
    if todo:
        print(f"{todo} new entr{'y is' if todo == 1 else 'ies are'} waiting for a line in scripts/fetch-map/ (see above).")
    if changed_files:
        print("Read the changes (git diff), then open a pull request.")


if __name__ == "__main__":
    main()
