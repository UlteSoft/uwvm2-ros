"""Replay independently generated frames in C/C++ Wasm and scripting SDKs."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from generic import WASI
from field_scripts import evaluate
from observation_cases import edits
from relay import verify_output
from run_scene_vm import verify_gate, sha


GUEST = """
#ifdef __cplusplus
#include <uwrosv2/IDENT/robot.hpp>
#else
#include <uwrosv2/IDENT/robot.h>
#endif
struct Vec {const void *p; uint32_t n;};
__attribute__((import_module("wasi_snapshot_preview1"), import_name("fd_write")))
extern int send_data(int, const struct Vec*, int, uint32_t*);
static const uint8_t frames[][CAPACITY] = {INPUTS};
static const uint32_t sizes[] = {SIZES};
static uint8_t out[CAPACITY];
__attribute__((export_name("_start"))) void run(void) {
    for (unsigned i=0; i<sizeof(sizes)/sizeof(sizes[0]); ++i) {
        uint32_t n=0, sent=0;
#ifdef __cplusplus
        uwrosv2::IDENT::ObservationRecord rec;
        if (uwrosv2::IDENT::ObservationRecord::decode(frames[i], sizes[i], rec)) {
            CPP_EDITS
            n = rec.encode(out, sizeof(out));
        }
#else
        uwrosv2_IDENT_observation_t rec;
        if (uwrosv2_IDENT_observation_decode(frames[i], sizes[i], &rec)) {
            C_EDITS
            n = uwrosv2_IDENT_observation_encode(&rec, out, sizeof(out));
        }
#endif
        if (n>sizeof(out)) __builtin_trap();
        struct Vec v[] = {{&n,4},{out,n}};
        if (send_data(1,v,n?2:1,&sent) || sent!=n+4) __builtin_trap();
    }
}
"""

SCRIPT = """
import {ObservationRecord} from "./robot.mjs";
let i=0;
for(const a of INPUTS){
  const r = ObservationRecord.decode(Uint8Array.from(a));
  if(!r) throw new Error("rejected");
  JS_EDITS
  i++;
  const out = new Uint8Array(CAPACITY);
  const n = r ? r.encode(out) : 0;
  if(n>out.length) throw new Error("out of range");
  console.log(JSON.stringify(n>0 ? Array.from(out.slice(0,n)) : []));
}
"""
TSC = """
const ts = require(process.argv[1]);
const p = ts.createProgram(process.argv.slice(2),{strict:true,lib:["lib.es2022.d.ts"],
    module:ts.ModuleKind.NodeNext,target:ts.ScriptTarget.ES2022});
const errors=ts.getPreEmitDiagnostics(p);
if(errors.length){console.error(errors.map(e=>ts.flattenDiagnosticMessageText(e.messageText," ")));process.exit(1);}
if(p.emit().emitSkipped)process.exit(2);
"""


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


def require(value, where):
    if not value:
        raise ValueError(where)


def guest(args, entry, frames, lang, changes):
    name = entry["platform"]
    d = args.output / name / lang
    d.mkdir(exist_ok=False)
    source = d / ("test." + lang)
    base = len(frames)
    expected = frames + [e.expected for e in changes]
    frames = frames + [frames[-1]] * len(changes)
    (d / "expected.bin").write_bytes(b"".join(len(x).to_bytes(4, "little") + x for x in expected))
    data = ",".join("{" + ",".join(map(str, buf)) + "}" for buf in frames)
    cap = max(map(len, frames))
    source.write_text(
        GUEST.replace("IDENT", entry["ident"])
        .replace(
            "CPP_EDITS", "\n".join(f"if(i=={base + e.index}) rec.raw.{e.name}={e.value};" for e in changes)
        )
        .replace("C_EDITS", "\n".join(f"if(i=={base + e.index}) rec.{e.name}={e.value};" for e in changes))
        .replace("INPUTS", data)
        .replace("SIZES", ",".join(str(len(b)) for b in frames))
        .replace("CAPACITY", str(cap))
    )
    binary = d / "test.wasm"
    inc = args.sdk / "include"
    headers = inc / "u2rosv2/platform" / name
    lib = args.sdk / "lib/wasm32-wasip1/core3.0-noeh-nomte/libc.a"
    opts = ["-fno-exceptions", "-fno-rtti"] if lang == "c++" else []
    with (d / "log").open("wb") as log:
        subprocess.run(
            [
                args.compiler,
                "wasm32",
                *opts,
                "-I",
                headers / "c",
                "-I",
                headers / "c++",
                "-I",
                inc / "u2rosv2/universal/c",
                "-I",
                inc / "u2rosv2/universal/c++",
                "-isystem",
                inc / "sysroot/c",
                "-isystem",
                inc / "sysroot/c/config/nomte",
                source,
                lib,
                "-o",
                binary,
            ],
            stdout=log,
            stderr=log,
            cwd=d,
            check=True,
            timeout=90,
        )
        for engine in ("int", "aot"):
            result = subprocess.run(
                [
                    args.runtime,
                    "--runtime-" + engine,
                    "--runtime-compile-threads",
                    "1",
                    "--runtime-llvm-jit-cache-path",
                    "disable",
                    "--wasm-set-main-module-name",
                    "main",
                    *WASI,
                    "--run",
                    binary,
                ],
                cwd=d,
                stdout=subprocess.PIPE,
                stderr=log,
                timeout=90,
                check=True,
            )
            raw = result.stdout
            outputs = []
            for _ in frames:
                require(len(raw) >= 4, d)
                n = int.from_bytes(raw[:4], "little")
                require(n <= cap and len(raw) >= n + 4, d)
                outputs.append(raw[4 : n + 4])
                raw = raw[n + 4 :]
            require(not raw, d)
            yield lang + "_" + engine, outputs


def prepare_js(args, name, frames, obs):
    changes = list(edits(obs, frames[-1]))
    assignments = []
    for e in changes:
        t = obs["readings"][e.index]["field_type"]
        val = str(e.value)
        if t in ("u64", "i64"):
            val += "n"
        if t == "bool":
            val = "true" if e.value else "false"
        assignments.append(f"if(i=={len(frames) + e.index}) r.{e.name}={val};")
    frames = frames + [frames[-1]] * len(changes)
    d = args.output / name / "js"
    d.mkdir(parents=True, exist_ok=False)
    source = args.sdk / "include/u2rosv2/platform" / name
    for module in ("robot", "observation"):
        shutil.copyfile(source / "js" / (module + ".mjs"), d / (module + ".mjs"))
        shutil.copyfile(source / "typescript" / (module + ".d.ts"), d / (module + ".d.mts"))
    code = (
        SCRIPT.replace("JS_EDITS", "\n".join(assignments))
        .replace("INPUTS", json.dumps(list(map(list, frames))))
        .replace("CAPACITY", str(max(map(len, frames))))
    )
    (d / "test.mjs").write_text(code)
    (d / "typed.mts").write_text("declare const console: {log(x: string): void};\n" + code)
    return d / "typed.mts"


def compare(args, entry, frames, row):
    verify_gate()
    name = entry["platform"]
    changes = list(edits(entry["observation"], frames[-1]))
    outputs = dict(evaluate(args, name, frames, changes))
    for lang in ("c", "c++"):
        outputs.update(guest(args, entry, frames, lang, changes))
    for lang, source in (("js", "test.mjs"), ("typescript", "typed.mjs")):
        raw = subprocess.check_output(["node", source], cwd=args.output / name / "js", timeout=60)
        outputs[lang] = [bytes(json.loads(line)) for line in raw.splitlines()]
    for lang, values in outputs.items():
        require(values[: len(frames)] == frames, (name, lang, "roundtrip"))
        require(values[len(frames) :] == [e.expected for e in changes], (name, lang, "edited field"))
    results = []
    for i, case in enumerate(row["fields"], 1):
        hashes = {lang: digest(values[i]) if values[i] else None for lang, values in outputs.items()}
        hashes["py"] = case["output"]
        results.append(dict(field=case["field"], input=case["input"], outputs=hashes))
    counts = {lang: sum(c["input"] == c["outputs"][lang] for c in results) for lang in results[0]["outputs"]}
    print(name, len(results), counts, flush=True)
    return dict(platform=name, fields=results, preserved=counts, edits=len(changes))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("runtime", "compiler", "sdk", "reference", "output"):
        parser.add_argument("--" + key, type=lambda v: Path(v).resolve(), required=True)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--require-lossless", action="store_true")
    args = parser.parse_args()
    verify_gate()
    verify_output(args.output)
    vm = sha(args.runtime)
    ref = args.reference / "report.json"
    contracts = args.sdk / "src/platform/platform_contracts.json"
    platforms = json.loads(contracts.read_text())["platforms"]
    report = json.loads(ref.read_text())
    require(not report["failed"] and report["contracts"] == sha(contracts), ref)
    require(sorted(r["platform"] for r in report["rows"]) == sorted(platforms), "platforms")
    (args.output / "shared").mkdir(parents=True, exist_ok=False)
    shutil.copyfile(
        args.sdk / "include/u2rosv2/platform/shared/reader.mjs", args.output / "shared/reader.mjs"
    )
    jobs = []
    typed = []
    for row in report["rows"]:
        name = row["platform"]
        frames = [
            bytes.fromhex(s) for s in json.loads((args.reference / (name + ".vectors.json")).read_text())
        ]
        require(list(map(digest, frames)) == [row["sample"], *[x["input"] for x in row["fields"]]], name)
        frames += [bytes.fromhex(x) for x in row["extra_frames"]]
        typed.append(prepare_js(args, name, frames, platforms[name]["observation"]))
        jobs.append((args, platforms[name], frames, row))
    subprocess.run(
        ["node", "-e", TSC, args.sdk / "src/compilers/typescript/compiler/typescript.js", *typed],
        cwd=args.output,
        check=True,
        timeout=120,
    )
    with ThreadPoolExecutor(args.jobs) as pool:
        rows = list(pool.map(lambda job: compare(*job), jobs))
    require(vm == sha(args.runtime), "VM changed")
    (args.output / "report.json").write_text(
        json.dumps(dict(vm=vm, reference=sha(ref), rows=rows), indent=2) + "\n"
    )
    return args.require_lossless and any(n < len(r["fields"]) for r in rows for n in r["preserved"].values())


if __name__ == "__main__":
    sys.exit(main())
