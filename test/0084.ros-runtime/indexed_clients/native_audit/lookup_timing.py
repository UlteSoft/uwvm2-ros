"""Compare identical full C lookup tables. Compile separately without LTO."""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from core_timing import cpus
from evidence import ROOT, SDK, check, digest, guard
from lookup_names import expected_names


def run():
    guard()
    sys.path.insert(0, str(SDK / "src/platform"))
    from native_inventory import inventory
    from official_parity import registry_comma_chunks

    groups = expected_names()
    tables = inventory(SDK / "src/platform/platform_contracts.json")["lookups"]
    wd = ROOT / "bench-names"
    wd.mkdir(exist_ok=True)
    cc = ["clang-19", "-std=c11", "-O3", "-fno-lto"]

    def compile_one(p):
        ident = p.replace("-", "_")
        header = SDK / "include/u2rosv2/platform" / p / "c/uwrosv2" / ident / "robot.h"
        chunks = registry_comma_chunks(tables[p])
        (wd / (p + ".c")).write_text(f"""
#include "{header}"
typedef int (*Lookup)(const char *);
static int scan(const char *q) {{
    static const char *const chunks[]={{{",".join(map(json.dumps, chunks))}}};
    return uwrosv2_{ident}_chunk_contains(chunks,{len(chunks)},q);
}}
unsigned test_{ident}(int indexed) {{
    static const char *const queries[]={{{",".join(map(json.dumps, groups[p]))}}};
    static const unsigned char expected[]={{{",".join(str(int(v)) for v in groups[p].values())}}};
    Lookup volatile lookup=indexed ? uwrosv2_{ident}_has_native_method : scan;
    unsigned hits=0;
    for(size_t i=0;i<sizeof(expected);++i) {{
        int actual=lookup(queries[i]);
        if(actual!=expected[i]) __builtin_trap();
        hits+=actual;
    }}
    return hits;
}}
""")
        subprocess.run([*cc, "-c", p + ".c", "-o", p + ".o"], cwd=wd, check=True)
        return ident

    with ThreadPoolExecutor(4) as pool:
        ids = list(pool.map(compile_one, sorted(groups)))
    (wd / "bench.c").write_text(
        """
#define _POSIX_C_SOURCE 200809L
#include <stdint.h>
#include <stdio.h>
#include <time.h>
"""
        + "\n".join(f"unsigned test_{i}(int);" for i in ids)
        + """
static uint64_t now(void){
    struct timespec t;
    if(clock_gettime(CLOCK_THREAD_CPUTIME_ID,&t)!=0) __builtin_trap();
    return t.tv_sec*1000000000ull+t.tv_nsec;
}
static uint64_t trial(int indexed){
    unsigned loops=indexed ? 128 : 1;
    uint64_t t=now();
    for(unsigned j=0;j<loops;++j){
        unsigned hits=0;
"""
        + "\n".join(f"        hits+=test_{i}(indexed);" for i in ids)
        + """
        if(hits!=8547) __builtin_trap();
    }
    return now()-t;
}
int main(void){
    trial(0);
    trial(1);
    for(int i=0;i<8;++i){
        uint64_t pair[2];
        pair[i%2]=trial(i%2);
        pair[1-i%2]=trial(1-i%2);
        printf("%llu %llu\\n",(unsigned long long)pair[0],(unsigned long long)pair[1]);
    }
}
"""
    )
    subprocess.run([*cc, "bench.c", *sorted(wd.glob("*.o")), "-o", "bench"], cwd=wd, check=True)
    raw = dict(
        names=8807,
        hits=8547,
        clock="CLOCK_THREAD_CPUTIME_ID",
        flags=cc,
        iterations=[1, 128],
        compiler=subprocess.check_output([cc[0], "--version"], text=True).splitlines()[0],
        binary=digest((wd / "bench").read_bytes()),
        trials=[],
    )
    for group in ("core", "atom"):
        ids = cpus(Path("/sys/devices/cpu_" + group + "/cpus"))
        if not ids:
            continue
        cpu = ids[len(ids) // 2]
        data = subprocess.check_output(["taskset", "-c", str(cpu), wd / "bench"], cwd=wd, text=True)
        pairs = [list(map(int, line.split())) for line in data.splitlines()]
        check(len(pairs) == 8, group)
        raw["trials"].append(dict(group=group, cpu=cpu, pairs=pairs))
    (wd / "results.json").write_text(json.dumps(raw))


if __name__ == "__main__":
    run()
