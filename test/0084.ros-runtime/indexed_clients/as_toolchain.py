"""Stage exactly the dependency bytes checked by the AssemblyScript SDK manifest."""

from hashlib import sha256
import json
from pathlib import PurePosixPath
import shutil


def stage_compiler(src, work):
    # Importing binaryen eagerly instantiates a large embedded Wasm module.
    # Check and write the same bytes before invoking Node in a per-probe folder.
    files = json.loads((src / "compiler.json").read_bytes())["files"]
    if "binaryen/index.js" not in files or "assemblyscript/package.json" not in files:
        raise ValueError("incomplete AssemblyScript compiler manifest")
    dest = work / "node_modules"
    dest.mkdir()
    for name, digest in files.items():
        rel = PurePosixPath(name)
        if rel.is_absolute() or ".." in rel.parts or len(rel.parts) < 2:
            raise ValueError(name)
        content = (src / "compiler" / rel).read_bytes()
        if sha256(content).hexdigest() != digest:
            raise ValueError(f"AssemblyScript dependency digest mismatch for {name}")
        out = dest / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(content)
    shutil.copyfile(src / "compile.mjs", work / "compile.mjs")
