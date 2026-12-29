"""Independent expected membership from the frozen catalog and header declarations."""

import csv
import json

from evidence import BASE, SDK, check


def expected_names():
    index = json.loads((SDK / "src/platform/abb/declarations.json").read_bytes())
    groups = {}
    with (BASE / "native-methods.csv").open() as f:
        for row in csv.DictReader(f):
            platform, name = row["platform"], row["catalog_name"]
            valid = platform != "abb" or index["labels"][name]["kind"] in ("public_member", "header")
            group = groups.setdefault(platform, {})
            check(name not in group, (platform, name))
            group[name] = valid
    for name, decls in index["additional_declarations"].items():
        if name.startswith("RWSClient::"):
            check(name not in groups["abb"] and all(row[2] == "abb::rws::RWSClient" for row in decls), name)
            groups["abb"][name] = True
    check(
        len(groups) == 36
        and sum(map(len, groups.values())) == 8807
        and sum(sum(x.values()) for x in groups.values()) == 8547,
        "name set",
    )
    return groups
