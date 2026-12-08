#!/usr/bin/env python3
"""Check every file under data/ against the schemas and the rules a schema cannot express.

    pip install -r requirements.txt
    python3 scripts/validate.py
    python3 scripts/validate.py --previous registry.json   # also: no id has disappeared since then

Prints one line per problem and exits with 1 if there is any. The pull request check runs this.

Beyond schema/method.schema.json and schema/provider.schema.json it checks that:
  - a file's name is its id, and ids are unique;
  - names and aliases are plain text: single spaces, no < or >, no control or invisible characters
    (other websites print them);
  - countries are ISO 3166-1 alpha-2 codes and currencies current ISO 4217 codes (scripts/codes.py);
  - no two methods have the same name, and no alias is another method's name;
  - a coverage entry names an existing method, once per provider, in order of method id;
  - `checked` is a real date, not in the future;
  - data/moved.yaml maps ids that have left to an id that exists, or to nothing, and no id in it is
    in use again;
  - with --previous (a registry.json built earlier, see build.py): every id in that file is still
    here or is in data/moved.yaml. The pull request check compares with the published file;
  - scripts/fetch-map/<provider>.yaml (read by refresh.py) names a provider that exists and, on
    each line, a method that exists, so a method that is merged or removed takes its lines along.
"""
import argparse
import collections
import datetime
import glob
import json
import os
import re
import sys
import unicodedata

sys.dont_write_bytecode = True
try:
    import jsonschema
    import yaml
except ImportError:
    sys.exit("Missing packages. Run: pip install -r requirements.txt")
from codes import COUNTRIES, CURRENCIES

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
problems = []


def problem(path, message):
    problems.append(f"{os.path.relpath(path, ROOT)}: {message}")


class Loader(yaml.SafeLoader):
    """YAML as most readers load it, except that a key may not appear twice and a date stays text
    (so `checked: 2026-13-45` is reported here, not thrown by the reader)."""

    def construct_mapping(self, node, deep=False):
        keys = [self.construct_object(key, deep=True) for key, _ in node.value]
        twice = [key for key, n in collections.Counter(keys).items() if n > 1]
        if twice:
            raise yaml.constructor.ConstructorError(None, None, f"key appears twice: {twice[0]}", node.start_mark)
        return super().construct_mapping(node, deep)


Loader.yaml_implicit_resolvers = {
    first: [(tag, pattern) for tag, pattern in resolvers if tag != "tag:yaml.org,2002:timestamp"]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


def same(text):
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]", "", plain) or text.lower()


def codes(path, where, values, known, kind):
    """Report list items that are not codes. YAML reads a bare NO (Norway) as false."""
    for value in values if isinstance(values, list) else []:
        if value is False or value is True:
            problem(path, f'{where}: write Norway as "NO" in quotes; a bare NO means false in YAML')
        elif isinstance(value, str) and re.fullmatch(r"[A-Z]+", value) and value not in known:
            problem(path, f"{where}: {value} is not {kind}")


def text(path, where, value):
    """Names and aliases are printed by other websites, so they are plain text and nothing else."""
    if not isinstance(value, str):
        return
    if value != " ".join(value.split()):
        problem(path, f"{where}: {value!r} has spaces at the ends, repeated spaces or a tab; use single plain spaces")
    if "<" in value or ">" in value:
        problem(path, f"{where}: {value!r} contains < or >, which a name cannot have")
    if any(unicodedata.category(c).startswith("C") for c in value):
        problem(path, f"{where}: {value!r} has a control or invisible character; type the name again by hand")


def load(kind, schema_name):
    schema = json.load(open(os.path.join(ROOT, "schema", schema_name), encoding="utf8"))
    validator = jsonschema.Draft202012Validator(schema)
    items = {}
    for path in sorted(glob.glob(os.path.join(ROOT, "data", kind, "*"))):
        name = os.path.basename(path)
        if not name.endswith(".yaml"):
            problem(path, "files here are named <id>.yaml")
            continue
        try:
            with open(path, encoding="utf8") as f:
                item = yaml.load(f, Loader=Loader)
        except yaml.YAMLError as error:
            problem(path, f"not valid YAML: {' '.join(str(error).split())}")
            continue
        if not isinstance(item, dict):
            problem(path, "expected fields (id, name, ...) at the top level")
            continue
        norway = lambda error: error.instance is False and any(
            str(p) in ("countries", "excluded_countries") for p in error.absolute_path)
        for error in sorted(validator.iter_errors(item), key=lambda e: list(map(str, e.absolute_path))):
            if norway(error) or any(norway(e) for e in error.context or []):
                continue  # said better by codes()
            where = ".".join(str(p) for p in error.absolute_path) or "file"
            if error.validator == "not":
                message = "use either `global: true` or `countries`, not both"
            elif error.validator == "dependentRequired" and "excluded_countries" in error.validator_value:
                message = "`excluded_countries` goes with `global: true`: for other methods, leave the country out of `countries`"
            elif error.validator == "dependentRequired":
                message = "`merchant_countries` needs `merchant_countries_source`, the public page that lists them"
            elif error.validator == "pattern" and str(error.validator_value).startswith("^https"):
                message = (f"{error.instance!r} must be an https:// address without spaces, quotes, < or >"
                           " (write ' as %27 and a space as %20)")
            else:
                message = error.message
            problem(path, f"{where}: {message}")
        text(path, "name", item.get("name"))
        for alias in item.get("aliases") if isinstance(item.get("aliases"), list) else []:
            text(path, "aliases", alias)
        if item.get("id") != name[: -len(".yaml")]:
            problem(path, f"id is {item.get('id')!r}; it must be the file name without .yaml")
        items[name[: -len(".yaml")]] = (path, item)
    return items


SLUG = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


def load_moved(current):
    """data/moved.yaml: {"methods": {old id: new id or None}, "providers": {...}}."""
    path = os.path.join(ROOT, "data", "moved.yaml")
    moved = {"methods": {}, "providers": {}}
    if not os.path.exists(path):
        return moved
    try:
        with open(path, encoding="utf8") as f:
            data = yaml.load(f, Loader=Loader)
    except yaml.YAMLError as error:
        problem(path, f"not valid YAML: {' '.join(str(error).split())}")
        return moved
    if not isinstance(data, dict) or set(data) - set(moved):
        problem(path, "expected `methods:` and `providers:` at the top level and nothing else")
        return moved
    for kind in moved:
        entries = data.get(kind) or {}
        if not isinstance(entries, dict):
            problem(path, f"{kind}: expected lines of the form `old-id: new-id` or `old-id: null`")
            continue
        for old, new in entries.items():
            if not isinstance(old, str) or not SLUG.fullmatch(old):
                problem(path, f"{kind}: {old!r} is not an id")
            elif old in current[kind]:
                problem(path, f"{kind}: {old} is in use (data/{kind}/{old}.yaml); an id that has moved is never used again")
            elif new is not None and new not in current[kind]:
                problem(path, f"{kind}: {old} points to {new!r}, which is not in data/{kind}/; write the id it became, or null if it was removed")
            else:
                moved[kind][old] = new
    return moved


def compare(previous, current, moved):
    """Every id in an earlier registry.json is still here, or data/moved.yaml says where it went."""
    try:
        with open(previous, encoding="utf8") as f:
            before = json.load(f)
        ids = {kind: {item["id"] for item in before[kind]} for kind in current}
        gone = {kind: set((before.get("moved") or {}).get(kind) or {}) for kind in current}
    except (OSError, ValueError, KeyError, TypeError) as error:
        problem(previous, f"cannot read it as a registry.json: {error}")
        return
    path = os.path.join(ROOT, "data", "moved.yaml")
    for kind in current:
        for id_ in sorted(ids[kind] - set(current[kind]) - set(moved[kind])):
            problem(path, f"{kind}: data/{kind}/{id_}.yaml is gone. Ids are permanent: put the file back, or add "
                          f"`{id_}: <the id it became>` (or `{id_}: null` if it was removed) under `{kind}:`")
        for id_ in sorted(gone[kind] - set(moved[kind])):
            problem(path, f"{kind}: the entry for {id_} was deleted; entries here are kept for good")


def check_maps(methods, providers):
    """scripts/fetch-map/: which method each entry on a provider's pages is."""
    for path in sorted(glob.glob(os.path.join(ROOT, "scripts", "fetch-map", "*.yaml"))):
        provider = os.path.basename(path)[: -len(".yaml")]
        if provider not in providers:
            problem(path, f"there is no data/providers/{provider}.yaml")
        try:
            with open(path, encoding="utf8") as f:
                table = yaml.load(f, Loader=Loader) or {}
        except yaml.YAMLError as error:
            problem(path, f"not valid YAML: {' '.join(str(error).split())}")
            continue
        if not isinstance(table, dict):
            problem(path, "expected lines of the form `entry-id: method-id`")
            continue
        for key, value in table.items():
            target = value.get("method") if isinstance(value, dict) and "method" in value else value
            if isinstance(value, dict) and "exclude" in value:
                if not isinstance(value.get("note"), str) or not value["note"].strip():
                    problem(path, f"{key}: an excluded entry needs a `note` that says why")
            elif not isinstance(target, str):
                problem(path, f"{key}: expected a method id, {{exclude: ..., note: ...}} or {{method: ..., countries: ..., note: ...}}")
            elif target not in methods:
                problem(path, f"{key}: there is no data/methods/{target}.yaml; point the line at the method it became")


def check(previous=None):
    """Run every check. Returns the methods and providers by id, the number of coverage entries and
    the moved ids; what is wrong is in `problems`."""
    methods = load("methods", "method.schema.json")
    providers = load("providers", "provider.schema.json")

    exact = lambda name: " ".join(name.split()).casefold()
    names = {}
    for id_, (path, method) in methods.items():
        if isinstance(method.get("name"), str):
            if exact(method["name"]) in names:
                problem(path, f"name: {method['name']!r} is also the name of {names[exact(method['name'])]}")
            names.setdefault(exact(method["name"]), id_)
    for id_, (path, method) in methods.items():
        codes(path, "countries", method.get("countries"), COUNTRIES, "an ISO 3166-1 alpha-2 country code")
        codes(path, "excluded_countries", method.get("excluded_countries"), COUNTRIES, "an ISO 3166-1 alpha-2 country code")
        codes(path, "currencies", method.get("currencies"), CURRENCIES, "a current ISO 4217 currency code")
        seen = {same(method["name"])} if isinstance(method.get("name"), str) else set()
        for alias in method.get("aliases") if isinstance(method.get("aliases"), list) else []:
            if not isinstance(alias, str):
                continue
            if same(alias) in seen:
                problem(path, f"aliases: {alias!r} repeats the name or another alias")
            elif names.get(exact(alias), id_) != id_:
                problem(path, f"aliases: {alias!r} is the name of {names[exact(alias)]}")
            seen.add(same(alias))

    today = datetime.date.today()
    rows = 0
    for id_, (path, provider) in providers.items():
        codes(path, "merchant_countries", provider.get("merchant_countries"), COUNTRIES, "an ISO 3166-1 alpha-2 country code")
        coverage = provider.get("coverage") if isinstance(provider.get("coverage"), list) else []
        listed = [row.get("method") for row in coverage if isinstance(row, dict)]
        for method, n in collections.Counter(listed).items():
            if n > 1:
                problem(path, f"coverage: {method} appears {n} times; one entry per method")
        if listed != sorted(listed, key=str):
            problem(path, "coverage: keep the entries in order of method id")
        for row in coverage:
            if not isinstance(row, dict):
                continue
            rows += 1
            where = f"coverage {row.get('method')}"
            if isinstance(row.get("method"), str) and row["method"] not in methods:
                problem(path, f"{where}: there is no data/methods/{row['method']}.yaml; add the method first")
            codes(path, f"{where}: countries", row.get("countries"), COUNTRIES, "an ISO 3166-1 alpha-2 country code")
            codes(path, f"{where}: currencies", row.get("currencies"), CURRENCIES, "a current ISO 4217 currency code")
            if isinstance(row.get("checked"), str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", row["checked"]):
                try:
                    if datetime.date.fromisoformat(row["checked"]) > today + datetime.timedelta(days=1):
                        problem(path, f"{where}: checked {row['checked']} is in the future")
                except ValueError:
                    problem(path, f"{where}: checked {row['checked']} is not a date")

    check_maps(methods, providers)
    current = {"methods": methods, "providers": providers}
    moved = load_moved(current)
    if previous:
        compare(previous, current, moved)
    return ({id_: method for id_, (_, method) in methods.items()},
            {id_: provider for id_, (_, provider) in providers.items()}, rows, moved)


def main():
    parser = argparse.ArgumentParser(description="Check every file under data/.")
    parser.add_argument("--previous", help="a registry.json built earlier: no id in it may have disappeared")
    methods, providers, rows, _ = check(parser.parse_args().previous)
    if problems:
        print("\n".join(problems))
        sys.exit(f"\n{len(problems)} problem(s).")
    print(f"OK: {len(methods)} methods, {len(providers)} providers, {rows} coverage entries.")


if __name__ == "__main__":
    main()
