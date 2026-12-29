"""Repeat the same differential harness on one P core and one E core, if exposed."""

import json
import os
import subprocess
import sys
from pathlib import Path

from evidence import OUT, check, guard

from verify import timing


def cpus(path):
    choices = set()
    if path.exists():
        for spec in path.read_text().strip().split(","):
            ids = list(map(int, spec.split("-")))
            choices.update(range(ids[0], ids[-1] + 1))
    return sorted(choices & os.sched_getaffinity(0))


def sample(cpu):
    os.sched_setaffinity(0, {cpu})
    from validation import benchmark, matrix, requests

    rows, r = matrix()
    r.update(binder=benchmark(rows), request=requests())
    check(os.sched_getaffinity(0) == {cpu}, "lost affinity")
    timing(r)
    print(json.dumps(r))


def run():
    core = cpus(Path("/sys/devices/cpu_core/cpus"))
    atom = cpus(Path("/sys/devices/cpu_atom/cpus"))
    if not core or not atom:
        print("Hybrid CPU groups unavailable")
        return
    # Independent processes and reversed core order for the second pair.
    p, e = core[len(core) // 2], atom[len(atom) // 2]
    trials = []
    for cpu in [p, e, e, p]:
        r = json.loads(subprocess.check_output([sys.executable, __file__, str(cpu)]))
        print(cpu, *[(n, r[n]["speedup"]) for n in ("binder", "request")], flush=True)
        trials.append(dict(cpu=cpu, measurement=r))
    (OUT / "core-timing.json").write_text(json.dumps(dict(core=core, atom=atom, trials=trials)))


if __name__ == "__main__":
    guard()
    if len(sys.argv) > 1:
        sample(int(sys.argv[1]))
    else:
        run()
