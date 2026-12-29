"""Collect live language receipts, checking their source digests against the SDK."""

from evidence import ROOT, SDK, check

from verify import load, sha, verify_languages


def collect(rows, extra, base):
    samples = []
    for group in ("typed", "native", "managed", "script"):
        pattern = "*/result.json" if group == "script" else "*/*/result.json"
        for path in sorted((ROOT / (group + "-names")).glob(pattern)):
            entries = load(path)
            for row in entries if group == "script" else [entries]:
                p, t = row["platform"], row["language"]
                expected = ROOT / (group + "-names") / p
                check(path.parent == (expected if group == "script" else expected / t), path)
                fields = SDK / "include/u2rosv2/platform" / p
                if t == "py":
                    info = row["methods"]
                    check(all(x["sdk_dispatch"] == "PASS" and x["platform"] == p for x in info), p)
                    row["methods"] = [x["method"] for x in info]
                    row["bindings"] = {"py/" + p.replace("-", "_") + "_robot.py": row.pop("binding")}
                for rel, h in row["bindings"].items():
                    check(
                        (fields / rel).resolve().is_relative_to(fields.resolve()) and sha(fields / rel) == h,
                        (p, t, rel),
                    )
                samples.append(row)
    samples.sort(key=lambda r: (r["platform"], r["language"]))
    verify_languages(samples, rows, extra, base)
    return samples


if __name__ == "__main__":
    from evidence import BASE, guard
    from lookup_names import expected_names
    from report import dump

    guard()
    names = expected_names()
    import csv

    with (BASE / "native-methods.csv").open() as stream:
        baseline = {(r["platform"], r["catalog_name"]) for r in csv.DictReader(stream)}
    extra = [dict(name=k) for k in names["abb"] if ("abb", k) not in baseline]
    check(len(extra) == 38, "additional ABB names")
    rows = [
        dict(platform=p, name=k, embedded=str(v))
        for p, group in names.items()
        for k, v in group.items()
        if (p, k) in baseline
    ]
    dataset = collect(rows, extra, BASE / "methods.csv")
    dump(ROOT / "languages.json.gz", dataset)
    print(len(dataset), "language/platform combinations")
