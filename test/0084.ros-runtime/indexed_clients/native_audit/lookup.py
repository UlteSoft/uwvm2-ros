"""Exercise each complete C SDK lookup through a real Wasm guest. A lookup is not an OEM method call."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from evidence import ROOT, SDK, check, digest, guard
from host_tools import host_tools
from lookup_names import expected_names
from run_ros_memory_types import command, sha, verify_gate

workspace = Path(os.environ["Z"])
build = ROOT / "lookup"
build.mkdir(exist_ok=True)
triples = {"aarch64": "aarch64-linux-gnu", "armhf": "arm-linux-gnueabihf", "arm": "arm-linux-gnueabi"}
hosts = ["x86_64", "i686", *triples]
targets = ["wasm32", "wasm64", "wasm64_adm16"]
prelude = """
#include <stddef.h>
#include <stdint.h>
#include <string.h>
size_t strlen(const char *s){ size_t n=0;while(s[n])++n;return n; }
int memcmp(const void *a,const void *b,size_t n){
    const unsigned char *x=a,*y=b;
    for(size_t i=0;i<n;++i)if(x[i]!=y[i])return x[i]-y[i];
    return 0;
}
void *memchr(const void *s,int ch,size_t n){
    const unsigned char *p=s;
    for(size_t i=0;i<n;++i)if(p[i]==(unsigned char)ch)return (void *)(p+i);
    return NULL;
}
volatile unsigned count;
static volatile const char anchor[]="native-lookup-good";
void check_names(const char *const *labels, const unsigned char *expected, unsigned size,
                 int (*query)(const char *), int (*sized)(const char *, size_t)) {
    if(query(NULL) || sized(NULL,1) || sized("",0) || sized("x",SIZE_MAX)) __builtin_trap();
    for(unsigned i=0;i<size;i++) {
        size_t n=strlen(labels[i]);
        int want=expected[i];
        // Invert one real expected membership in the negative image.
        if(count==0 && anchor[14]!='g') want=!want;
        if(query(labels[i])!=want || sized(labels[i],n)!=want || sized(labels[i],n+1)) __builtin_trap();
        ++count;
    }
    if(query("") || query("missing") || query("prefix,suffix")) __builtin_trap();
}
"""


def prepare():
    groups = expected_names()
    files = []
    entry = []
    for platform, group in sorted(groups.items()):
        ident = platform.replace("-", "_")
        inc = SDK / "include/u2rosv2/platform" / platform / "c"
        header = inc / "uwrosv2" / ident / "robot.h"
        expr = "uwrosv2_" + ident + "_has_native_method"
        nameset = ",".join(json.dumps(name) for name in group)
        expected = ",".join(str(int(ok)) for ok in group.values())
        code = f"""
#include "{header}"
extern void check_names(const char *const *,const unsigned char *,unsigned,
                        int (*)(const char *),int (*)(const char *,size_t));
void probe_{ident}(void){{
    static const char *const labels[]={{ {nameset} }};
    static const unsigned char expected[]={{ {expected} }};
    check_names(labels,expected,sizeof(expected),{expr},{expr}_n);
}}
"""
        path = build / (ident + ".c")
        path.write_text(code)
        files.append(path)
        entry.append("extern void probe_" + ident + "(void);probe_" + ident + "();")
    main = build / "all.c"
    main.write_text(
        prelude
        + '\n__attribute__((export_name("_start"))) void run(void){\n'
        + "\n".join(entry)
        + "\nif(count!="
        + str(sum(map(len, groups.values())))
        + ")__builtin_trap();\n}\n"
    )
    return [main, *files]


def compile_one(target):
    dest = build / (target + ".wasm")
    inc = SDK / "include/sysroot/c"
    subprocess.run(
        [
            workspace / "bin/packagecc",
            target,
            "-Oz",
            "-isystem",
            inc,
            "-isystem",
            inc / "config" / ("mte" if "_adm" in target else "nomte"),
            "-I",
            SDK / "include/u2rosv2/platform/shared",
            *units,
            "-o",
            dest,
        ],
        cwd=build,
        check=True,
    )
    raw = dest.read_bytes()
    check(raw.count(b"native-lookup-good") == 1, target)
    (build / (target + "-negative.wasm")).write_bytes(
        raw.replace(b"native-lookup-good", b"native-lookup-fail")
    )


def replay(arch, t, suffix):
    vm, expected, runner = host_tools(arch, "--release" in sys.argv)
    rows = []
    for mode in ["int", "aot"]:
        path = build / (t + suffix + ".wasm")
        args = [*runner, vm, "--runtime-" + mode, *command(dict(file=path, libraries=[]))]
        out = subprocess.run(args, cwd=build, capture_output=True, timeout=3600)
        print(arch, t, mode, suffix, out.returncode, out.stderr[-140:], flush=True)
        check(
            (out.returncode == 120 and b"catch unreachable" in out.stderr if suffix else out.returncode == 0)
            and not out.stdout,
            (arch, t, mode, out.stderr[-380:]),
        )
        rows.append(
            dict(
                vm=expected,
                target=t,
                engine=mode,
                negative=bool(suffix),
                exit_code=out.returncode,
                wasm=sha(path),
                error=digest(out.stderr),
            )
        )
    check(sha(vm) == expected, arch)
    return rows


def run_hosts():
    jobs = [(a, t, s) for t in reversed(targets) for a in hosts for s in ("", "-negative")]
    with ThreadPoolExecutor(min(18, len(os.sched_getaffinity(0)))) as pool:
        pending = {job: pool.submit(replay, *job) for job in jobs}
        for arch in hosts:
            records = [row for job in jobs if job[0] == arch for row in pending[job].result()]
            (build / (arch + ".json")).write_text(json.dumps(records))


if __name__ == "__main__":
    guard()
    verify_gate()
    if "--reuse" not in sys.argv:
        units = prepare()
        with ThreadPoolExecutor(3) as pool:
            list(pool.map(compile_one, targets))
    run_hosts()
