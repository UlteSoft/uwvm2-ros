import shutil
import subprocess
from pathlib import Path

from relay import EXPECTED, operation, platform_cases


def build(lang, d, sdk, env, entry=None):
    ident = entry["ident"] if entry else "abb"
    module = entry["platform"] if entry else "abb"
    encode = entry["encode_fn"] if entry else "wire.encode"
    count = len(entry["wire_types"]) if entry else 3
    platform = sdk / "include/u2rosv2/platform" / module
    source = platform / lang
    cc = env.get("CC", "clang-22")

    def run(*args):
        with (d / "build.log").open("a") as f:
            print(*args, file=f, flush=True)
            subprocess.run(
                list(map(str, args)),
                env=env,
                cwd=d,
                check=True,
                timeout=120,
                stdout=f,
                stderr=subprocess.STDOUT,
            )

    (d / "build.log").write_text("")

    def write(file, txt):
        (d / file).write_text(txt + "\n")
        return file

    def cases(suffix="", mem="", skip=False):
        for w, rc in zip(platform_cases(entry), EXPECTED):
            yield (
                ", ".join(
                    str(val) + (mem if j == 1 else suffix) for j, val in enumerate(w) if j != 1 or not skip
                ),
                rc,
                w[1],
            )

    extra = []
    if lang in ("objc", "objcpp"):
        extra.append("-DOBJC_CLIENT")
    if lang in ("swift", "ada", "fortran"):
        extra += ["-DCALL_PROBE"]
    if lang in ["java", "kotlin"]:
        inc = Path(shutil.which("javac")).resolve().parents[1] / "include"
        extra += ["-DJVM", "-I" + str(inc), "-I" + str(inc / "linux")]
    # JNI uses _1 for the literal underscores in a package component.
    template = Path(__file__).with_name("bridge.c").read_text()
    bridge = (
        template.replace("abb.wire.encode", operation(entry))
        .replace("platform_abb_Robot", "platform_" + ident.replace("_", "_1") + "_Robot")
        .replace("_abb_wire_encode", "_abb_" + encode.replace(".", "_"))
        .replace("_abb_", "_" + ident + "_")
    )
    run(cc, "-fPIC", "-O2", "-c", write("bridge.c", bridge), *extra, "-o", "bridge.o")
    exe = [str(d / "probe")]
    if lang in ("java", "kotlin"):
        run(cc, "-shared", "bridge.o", "-o", "libjvmprobe.so")
        cp = str(d) + ":" + env["TEAVM_JAR"]
        src = platform / "java/src/u2rosv2/platform" / ident
        run("javac", "-encoding", "utf8", "-cp", cp, "-d", d, *src.glob("*.java"))
        if lang == "java":
            checks = "\n".join(
                f"if (Robot.rawEncode({a}) != {rc}) throw new AssertionError();" for a, rc, _ in cases("L")
            )
            write(
                "Main.java",
                "import u2rosv2.platform."
                + ident
                + ".Robot;\npublic class Main { public static void main(String[] args) { System.load(args[0]);\n"
                + checks
                + "\n} }",
            )
            run("javac", "-cp", cp, "Main.java")
            return ["java", "-cp", cp, "Main", d / "libjvmprobe.so"]
        checks = "\n".join(
            f"check(KotlinRobotClient({mem}).encodeWireAt({a}) == {rc})"
            for a, rc, mem in cases("L", skip=True)
        )
        write(
            "Main.kt",
            "import u2rosv2.platform."
            + ident
            + ".KotlinRobotClient\nfun main(args: Array<String>) {\nSystem.load(args[0])\n"
            + checks
            + "\n}",
        )
        run("kotlinc", "-cp", cp, *source.rglob("*.kt"), "Main.kt", "-include-runtime", "-d", "probe.jar")
        return ["java", "-cp", cp + ":probe.jar", "MainKt", d / "libjvmprobe.so"]
    if lang in ("csharp", "visual-basic", "fsharp"):
        ext = {"csharp": "cs", "visual-basic": "vb", "fsharp": "fs"}[lang]
        run(
            cc,
            "-shared",
            "-include",
            "stdint.h",
            "-O2",
            "-fPIC",
            "-Wno-unknown-attributes",
            "-ffunction-sections",
            source / "wros_platform_imports.c",
            "bridge.o",
            "-o",
            "libwros_platform.so",
        )
        env["LD_LIBRARY_PATH"] = str(d) + ":" + env.get("LD_LIBRARY_PATH", "")
        if ext == "cs":
            body = "\n".join(
                f"if (UwRosV2.Platform.RobotClient.RawEncode({a}) != {rc}u) return 1;"
                for a, rc, _ in cases("UL", "u")
            )
            write("Main.cs", "class Probe { static int Main() {\n" + body + "\nreturn 0;\n} }")
        elif ext == "fs":
            body = "\n".join(
                f'    if UwRosV2.PlatformRobot.rawEncode({a}) <> {rc}u then failwith "status"'
                for a, rc, _ in cases("UL", "u")
            )
            write("Main.fs", "module Probe\n[<EntryPoint>]\nlet main argv =\n" + body + "\n    0")
        else:
            body = "\n".join(
                f"If UwRosV2VbRobot.RawEncode({a}) <> {rc}UI Then Return 1" for a, rc, _ in cases("UL", "UI")
            )
            write(
                "Main.vb",
                "Module Probe\nFunction Main() As Integer\n" + body + "\nReturn 0\nEnd Function\nEnd Module",
            )
        dotnet = Path(env["DOTNET_ROOT"]) / "dotnet"
        pack = next(dotnet.parent.glob("sdk/*/FSharp/library-packs"), d)
        write(
            "NuGet.Config",
            f'<configuration><packageSources><clear/><add key="packs" value="{pack}"/></packageSources></configuration>',
        )
        files = [source / ("Observation." + ext), source / ("Robot." + ext), "Main." + ext]
        items = "".join(f'<Compile Include="{f}" />' for f in files)
        project = write(
            "Probe." + ext + "proj",
            f"""<Project Sdk="Microsoft.NET.Sdk">
          <PropertyGroup><OutputType>Exe</OutputType><TargetFramework>net10.0</TargetFramework>
          <EnableDefaultCompileItems>false</EnableDefaultCompileItems><RootNamespace></RootNamespace>
          <AllowUnsafeBlocks>true</AllowUnsafeBlocks><NuGetAudit>false</NuGetAudit></PropertyGroup>
          <ItemGroup>{items}</ItemGroup></Project>""",
        )
        run(
            dotnet,
            "build",
            "--disable-build-servers",
            "-p:UseSharedCompilation=false",
            project,
            "-o",
            "bin",
        )
        return [dotnet, "bin/Probe.dll"]
    if lang == "nim":
        checks = "\n".join(f"if rawEncode({a}) != {rc}'u32: quit(1)" for a, rc, _ in cases("'u64", "'u32"))
        write("client.nim", "import wros_platform_robot\n" + checks)
        run(
            "nim",
            "c",
            "--nimcache:cache",
            "--path:" + str(source),
            "--passL:" + str(d / "bridge.o"),
            "-o:probe",
            "client.nim",
        )
        return exe
    if lang == "d":
        checks = "\n".join(
            f"if (uwrosv2_d_plat_{ident}_encode({a}) != {rc}) return 1;" for a, rc, _ in cases("UL", "u")
        )
        write("client.d", "import uwrosv2." + ident + ".robot;\nint main() {\n" + checks + "\nreturn 0; }")
        run("ldc2", "-I=" + str(source), "-of=probe", "client.d", "bridge.o")
        return exe
    if lang in ("swift", "ada", "fortran", "pascal", "moonbit"):
        imports = source / ("wros_platform_imports.c" if lang == "moonbit" else "wros_platform_c.c")
        run(
            cc,
            "-I" + str(platform / "c"),
            "-O2",
            "-ffunction-sections",
            "-fdata-sections",
            "-c",
            imports,
            "-o",
            "imports.o",
        )
        link = ["bridge.o", "imports.o", "-Wl,--gc-sections", "-o", "probe"]
        if lang == "ada":
            body = "\n".join(
                f"if Wros_Robot.wros_plat_encode_at ({a}) /= {rc} then return 1; end if;"
                for a, rc, _ in cases()
            )
            write(
                "probe.adb",
                "with Interfaces; with Interfaces.C; with Wros_Robot;\nfunction Probe return Interfaces.C.int is\nuse type Interfaces.Unsigned_32;\nbegin\n"
                + body
                + "\nreturn 0;\nend Probe;",
            )
            run(
                env["GNAT1"],
                "-I" + env["ADA_INCLUDE"],
                "-I" + str(source),
                "-gnat2022",
                "-gnatp",
                "-quiet",
                "probe.adb",
                "-o",
                "probe.s",
            )
            run(cc, "probe.s", "-Wl,--defsym,probe=_ada_probe", *link)
        if lang == "fortran":
            body = "\n".join(
                f"if (wros_plat_encode_at({a}) /= {rc}) return"
                for a, rc, _ in cases("_c_int64_t", "_c_int32_t")
            )
            write(
                "probe.f90",
                "function probe() bind(c) result(rc)\nuse wros_platform_robot\ninteger(c_int) :: rc\nrc=1\n"
                + body
                + "\nrc=0\nend function",
            )
            run(
                env.get("FC", "gfortran"),
                "-ffree-line-length-none",
                "-O2",
                "-ffunction-sections",
                "-c",
                source / "wros_platform_obs.f90",
                source / "wros_platform_robot.f90",
                "probe.f90",
            )
            run(cc, "probe.o", *link)
        if lang == "pascal":
            body = "\n".join(f"if wros_plat_encode_at({a}) <> {rc} then halt(1);" for a, rc, _ in cases())
            write(
                "probe.pas",
                "program probe;\n{$mode objfpc}\n{$I wros_platform.inc}\nbegin\n" + body + "\nend.",
            )
            run(
                env.get("PPCX64", "ppcx64"),
                "-Fu" + env["PASCAL_RTL"],
                "-Fi" + str(source),
                "-kbridge.o",
                "-kimports.o",
                "-k--gc-sections",
                "-k-lc",
                "-k--dynamic-linker=/lib64/ld-linux-x86-64.so.2",
                "-oprobe",
                "probe.pas",
            )
        if lang == "swift":
            body = "\n".join(f"if wros_plat_encode_at({a}) != {rc} {{ return 1 }}" for a, rc, _ in cases())
            write(
                "Probe.swift",
                'import RobotBindings\n@_cdecl("probe") public func probe() -> Int32 {\n'
                + body
                + "\nreturn 0\n}",
            )
            swift = env.get("SWIFT_FRONTEND", "swift-frontend")
            # The platform SDK declares its C imports with @_extern(c, ...).
            options = [
                "-O",
                "-enable-experimental-feature",
                "Extern",
                "-module-cache-path",
                env["SWIFT_MODULECACHE_PATH"],
            ]
            run(
                swift,
                "-emit-module",
                *options,
                "-module-name",
                "RobotBindings",
                *source.glob("*.swift"),
                "-o",
                "RobotBindings.swiftmodule",
            )
            run(
                swift,
                "-c",
                "-parse-as-library",
                *options,
                "-module-name",
                "Probe",
                "-I.",
                "Probe.swift",
                "-o",
                "probe.o",
            )
            run(cc, "probe.o", *link)
        if lang != "moonbit":
            return exe
        if lang == "moonbit":
            mb = Path(env["MOON_HOME"])
            core = Path(env["MB_NATIVE"])
            moonc = mb / "bin/moonc"
            checks = "\n".join(
                f'if wros_plat_encode_at({a}) != {rc}U {{ abort("status") }}' for a, rc, _ in cases("UL", "U")
            )
            write("main.mbt", "fn main {\n" + checks + "\n}")
            run(
                moonc,
                "build-package",
                "-target",
                "native",
                "-std-path",
                core,
                "-pkg",
                "client",
                "-is-main",
                "-o",
                "client.core",
                *source.glob("*.mbt"),
                "main.mbt",
            )
            run(
                moonc,
                "link-core",
                "-target",
                "native",
                "-main",
                "client",
                *core.rglob("*.core"),
                "client.core",
                "-o",
                "probe.c",
            )
            run(
                cc,
                "-O2",
                "-I" + str(mb / "include"),
                "-ffunction-sections",
                "probe.c",
                *[mb / "lib/runtime" / f for f in ("runtime.c", "env.c", "backtrace.c", "utf.c")],
                mb / "lib/libbacktrace.a",
                "-lm",
                *link,
            )
            return exe
    if lang == "odin":
        body = "\n".join(f'if robot.host_encode({a}) != {rc} {{ panic("status") }}' for a, rc, _ in cases())
        write(
            "client.odin",
            'package main\nimport robot "sdk:' + module + '/odin"\nmain :: proc() {\n' + body + "\n}",
        )
        run(
            Path(env["ODIN_ROOT"]) / "bin/odin",
            "build",
            "client.odin",
            "-file",
            "-collection:sdk=" + str(platform.parent),
            "-thread-count:1",
            "-build-mode:obj",
            "-out:probe.o",
        )
        run(
            cc,
            f"-Wl,--defsym,{encode}=transfer",
            "-no-pie",
            "bridge.o",
            *d.glob("probe-*.o"),
            "-lm",
            "-o",
            "probe",
        )
        return exe
    if lang in ("objc", "objcpp"):
        cpp = lang == "objcpp"
        ext = "mm" if cpp else "m"
        file = "probe." + ext
        cls = "UWRRobot" + "".join(x.capitalize() for x in ident.split("_")) + ("Cpp" if cpp else "")
        code = f"#include <uwrosv2/{ident}/Robot." + ("hh" if cpp else "h") + ">\n"
        code += "@implementation UWRObject\n+ (instancetype)create { return class_createInstance(self,0); }\n- (void)dispose { object_dispose(self); }\n@end\n"
        code += "int main(void) {\nif ([" + cls + f" wireTypeCount] != {count}) return 2;\n"
        for a, rc, mem in cases("ULL", skip=True):
            if cpp:
                code += f"if (uwrosv2::{ident}::RobotClient({mem}u).encode_wire_at({a}) != {rc}u) return 1;\n"
            else:
                code += f"{{ uwrosv2_{ident}_client_t c=uwrosv2_{ident}_client_init({mem}u,0); if(uwrosv2_{ident}_client_encode_wire_at(&c,{a}) != {rc}u) return 1; }}\n"
        write(file, code + "return 0; }")
        inc = [platform / x for x in (lang, "c++", "c")] + [sdk / "include/u2rosv2/universal/objc"]
        gcc = subprocess.check_output(["gcc", "-print-file-name=include"], text=True).strip()
        run(
            cc,
            "-O2",
            "-ffunction-sections",
            "-Wl,--gc-sections",
            *["-I" + str(p) for p in inc],
            "-idirafter",
            gcc,
            file,
            "bridge.o",
            "-l:libobjc.so.4",
            "-lm",
            "-o",
            "probe",
        )
        return exe
    raise ValueError(lang)
