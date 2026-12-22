"""Rebuild every JVM and .NET SDK binding before invoking its public API."""

import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import method_typed as harness
from evidence import ROOT, SDK, check, guard
from names_typed import batches, groups

java_check = """
        Class<?> clsApi=Class.forName(root+(kt?"KotlinRobotClient":"Robot"));
        Object receiver=kt ? clsApi.getConstructor().newInstance() : null;
        var lookup=clsApi.getMethod("hasNativeMethod",String.class);
        for(String item:Files.readAllLines(Path.of("../../names",args[1]))){
            boolean actual=(boolean)lookup.invoke(receiver,item.substring(1));
            if (actual!=(item.charAt(0)=='1')) throw new AssertionError(item);
        }
"""
cs_check = """
var lookup=asm.GetTypes().SelectMany(t=>t.GetMethods(BindingFlags.Static|BindingFlags.Public))
    .Single(m=>m.Name.Equals("HasNativeMethod",StringComparison.OrdinalIgnoreCase));
foreach(string item in File.ReadLines("../../names/"+new DirectoryInfo("..").Name)){
    bool actual=(bool)lookup.Invoke(null,new object[]{item.Substring(1)});
    if(actual!=(item[0]=='1'))throw new Exception(item);
}
"""


def run():
    guard()
    entries = json.loads((SDK / "src/platform/platform_contracts.json").read_bytes())["platforms"]
    out = ROOT / "managed-names"
    out.mkdir(exist_ok=True)
    (out / "names").mkdir(exist_ok=True)
    libraries = ROOT / "managed-build"
    libs = SDK / "include/u2rosv2/platform"
    langs = sys.argv[1:] or ["csharp", "fsharp", "visual-basic", "java", "kotlin"]
    args = SimpleNamespace(output=out, clients=libraries, sdk=SDK, languages=langs)
    for p, e in entries.items():
        text = "".join(str(int(v)) + s + "\n" for v, labels in batches(p) for s in labels)
        for key in (p, e["ident"]):
            (out / "names" / key).write_text(text)
    if set(harness.DOTNET) & set(langs):
        src = harness.CS.replace("var client=Activator", cs_check + "\nvar client=Activator")
        check(cs_check in src, "managed hook")
        harness.prepare(args, cs=src, jvm=False)
    if set(harness.JVM) & set(langs):
        marker = "for(String line:Files.readAllLines"
        check(marker in harness.JAVA, "java hook")
        (out / "Check.java").write_text(harness.JAVA.replace(marker, java_check + marker))
        (out / "Address.java").write_text(harness.ADDRESS)
        subprocess.run(["javac", "-d", ".", "Check.java", "Address.java"], cwd=out, check=True)

    def one(pair):
        p, lang = pair
        job = out / p / lang
        if (job / "result.json").exists():
            return True
        if job.is_dir():
            job.rename(job.with_name(lang + ".partial-" + str(time.time_ns())))
        dest = libraries / p / "clients" / lang
        dest.mkdir(parents=True, exist_ok=True)
        with (dest / "compile.log").open("w") as log:

            def build(*cmd):
                subprocess.run(cmd, cwd=dest, check=True, timeout=360, stdout=log, stderr=log)

            try:
                if lang in harness.DOTNET:
                    ext = {"csharp": "cs", "fsharp": "fs", "visual-basic": "vb"}[lang]
                    files = [libs / p / lang / (n + "." + ext) for n in ["Observation", "Robot"]]
                    project = dest / ("Probe." + ext + "proj")
                    items = "".join(f'<Compile Include="{f}"/>' for f in files)
                    project.write_text(f"""<Project Sdk="Microsoft.NET.Sdk">
<PropertyGroup><TargetFramework>net10.0</TargetFramework><RootNamespace></RootNamespace>
<EnableDefaultCompileItems>false</EnableDefaultCompileItems><CopyLocalLockFileAssemblies>true</CopyLocalLockFileAssemblies><AllowUnsafeBlocks>true</AllowUnsafeBlocks>
<NuGetAudit>false</NuGetAudit></PropertyGroup><ItemGroup>{items}</ItemGroup></Project>""")
                    pack = next((Path(os.environ["DOTNET_ROOT"]) / "sdk").glob("*/FSharp/library-packs"))
                    (dest / "NuGet.Config").write_text(
                        f'<configuration><packageSources><clear/><add key="packs" value="{pack}"/></packageSources></configuration>'
                    )
                    build(
                        Path(os.environ["DOTNET_ROOT"]) / "dotnet",
                        "build",
                        "--disable-build-servers",
                        "-p:UseSharedCompilation=false",
                        project,
                        "-o",
                        "bin",
                    )
                else:
                    cp = os.pathsep.join([str(dest), os.environ["TEAVM_JAR"]])
                    build(
                        "javac",
                        "-encoding",
                        "utf8",
                        "-cp",
                        cp,
                        "-d",
                        ".",
                        *(libs / p / "java/src").rglob("*.java"),
                    )
                    if lang == "kotlin":
                        build(
                            "kotlinc",
                            "-cp",
                            cp,
                            *(libs / p / lang / "src").rglob("*.kt"),
                            "-include-runtime",
                            "-d",
                            "probe.jar",
                        )
            except subprocess.SubprocessError:
                print("BUILD FAILED", p, lang, flush=True)
                return False
        row = harness.run_job(args, entries[p], lang)
        if row:
            row["names"] = len(groups[p])
            (job / "result.json").write_text(json.dumps(row))
        return bool(row)

    items = [(p, l) for p in sorted(entries, key=lambda p: -len(groups[p])) for l in langs]
    with ThreadPoolExecutor(5) as pool:
        result = list(pool.map(one, items))
    check(all(result), "managed failures")


if __name__ == "__main__":
    run()
