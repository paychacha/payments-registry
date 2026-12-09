#!/usr/bin/env python3
"""Write the whole registry as one JSON file, for programs that would rather not read hundreds of YAML files.

    pip install -r requirements.txt
    python3 scripts/build.py                      # writes dist/registry.json
    python3 scripts/build.py --out FILE --commit SHA --updated 2026-11-28 --previous OLD.json

It runs every check of scripts/validate.py first and writes nothing if one fails. The output depends
only on the files under data/ and on the options: the same data gives the same bytes, so a consumer
can pin a version by its SHA-256.

After each change to data/ on `main`, a workflow publishes the file on the `dist` branch:
https://raw.githubusercontent.com/paychacha/payments-registry/dist/registry.json
A program that depends on it should fetch one commit of that branch, not the branch, and check the
hash: https://raw.githubusercontent.com/paychacha/payments-registry/<commit of dist>/registry.json

The file:

  schema_version  1. It changes when a field is removed, renamed or changes meaning, or when a new
                  value is added to a closed list (a method's `type`, a provider's `roles`, a
                  `source_type`). New fields may appear without a change, so a reader should ignore
                  fields it does not know.
  commit          the last commit of `main` that changed data/ (absent in a local build).
  updated         the day of that commit, YYYY-MM-DD (absent in a local build). It is not the day
                  any source was read: that is each coverage entry's `checked`.
  counts          methods, providers and coverage entries, for a reader's sanity check.
  methods         every file of data/methods/, in order of id.
  providers       every file of data/providers/, in order of id, each with its `coverage`.
  moved           data/moved.yaml: for methods and for providers, the ids that have left, each with
                  the id it became or null if it was removed. An id is never used again.

Which providers cover a method is the providers whose `coverage` has an entry for it.

Fields are the ones the schemas in schema/ define, with the same names. A field a YAML file leaves
out is left out here too: missing means unknown. Country and currency lists are sorted.
"""
import argparse
import json
import os
import re
import sys

import validate

METHOD = ["id", "name", "aliases", "type", "global", "excluded_countries", "countries", "currencies", "website"]
PROVIDER = ["id", "name", "website", "roles", "merchant_countries", "merchant_countries_source", "maintainers"]
COVERAGE = ["method", "global", "countries", "currencies", "source", "source_type", "checked"]
SORTED = {"countries", "excluded_countries", "currencies", "merchant_countries"}


def pick(item, fields):
    return {f: sorted(item[f]) if f in SORTED else item[f] for f in fields if f in item}


def line(value):
    return json.dumps(value, ensure_ascii=False, separators=(", ", ": "))


def render(head, methods, providers):
    """One method and one coverage entry per line, so that a change to the data is a short diff."""
    out = ["{"] + [f" {line(key)}: {line(value)}," for key, value in head.items()]
    out.append(' "methods": [')
    out.append(",\n".join("  " + line(pick(m, METHOD)) for m in methods))
    out.append(' ],\n "providers": [')
    blocks = []
    for p in providers:
        start = "  " + line(pick(p, PROVIDER))[:-1] + ', "coverage": ['
        rows = [f"   {line(pick(row, COVERAGE))}" for row in p["coverage"]]
        blocks.append(start + ("\n" + ",\n".join(rows) + "\n  ]}" if rows else "]}"))
    out.append(",\n".join(blocks))
    out.append(" ]\n}")
    return "\n".join(out) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", default=os.path.join(validate.ROOT, "dist", "registry.json"))
    parser.add_argument("--commit", help="the commit the data comes from, recorded in the file")
    parser.add_argument("--updated", help="the day of that commit, YYYY-MM-DD, recorded in the file")
    parser.add_argument("--previous", help="a registry.json built earlier: no id in it may have disappeared")
    args = parser.parse_args()
    if args.updated and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.updated):
        sys.exit("--updated is a day: YYYY-MM-DD")
    if args.commit and not re.fullmatch(r"[0-9a-f]{7,40}", args.commit):
        sys.exit("--commit is a commit id")

    methods, providers, rows, moved = validate.check(args.previous)
    if validate.problems:
        print("\n".join(validate.problems))
        sys.exit(f"\n{len(validate.problems)} problem(s). Nothing written.")

    head = {
        "schema_version": 1,
        "source": "https://github.com/paychacha/payments-registry",
        "license": "CC-BY-4.0",
        **({"commit": args.commit} if args.commit else {}),
        **({"updated": args.updated} if args.updated else {}),
        "counts": {"methods": len(methods), "providers": len(providers), "coverage": rows},
        "moved": {kind: dict(sorted(moved[kind].items())) for kind in ("methods", "providers")},
    }
    text = render(head, [methods[i] for i in sorted(methods)], [providers[i] for i in sorted(providers)])

    # What was written must read back as what was meant.
    back = json.loads(text)
    assert [m["id"] for m in back["methods"]] == sorted(methods), "methods lost or reordered"
    assert [p["id"] for p in back["providers"]] == sorted(providers), "providers lost or reordered"
    assert sum(len(p["coverage"]) for p in back["providers"]) == rows, "coverage entries lost"

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf8", newline="\n") as f:
        f.write(text)
    print(f"Wrote {args.out}: {len(methods)} methods, {len(providers)} providers, "
          f"{rows} coverage entries, {len(text.encode('utf8')):,} bytes.")


if __name__ == "__main__":
    main()
