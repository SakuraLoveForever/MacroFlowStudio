"""Compile the protected release modules without changing the source tree."""
from pathlib import Path
import json
import py_compile
import sys
import sysconfig


PROTECTED_MODULES = (
    "macroflow.execution.timeline",
    "macroflow.services.playback",
    "macroflow.services.workflow",
)
RUNNER_PROTECTED_MODULES = (PROTECTED_MODULES[0], PROTECTED_MODULES[2])
EXTERNAL_RELEASE_PACKAGES = {"pyside6", "shiboken6", "pynput"}


def builtin_plugin_data(source, directory):
    """Collect built-in manifests and compiled entries without plaintext source."""
    source, directory = Path(source), Path(directory)
    entries = []
    for package in sorted(source.iterdir()):
        if not package.is_dir() or not (package / "plugin.json").is_file():
            continue
        manifest = json.loads((package / "plugin.json").read_text(encoding="utf-8"))
        entry = Path(manifest.get("entry") or "main.py")
        target = directory / package.name
        target.mkdir(parents=True, exist_ok=True)
        compiled = target / entry.with_suffix(".pyc")
        compiled.parent.mkdir(parents=True, exist_ok=True)
        destination = Path("macroflow/builtin_plugins") / package.name
        py_compile.compile(
            str(package / entry), cfile=str(compiled),
            dfile=(destination / entry.with_suffix(".pyc")).as_posix(), doraise=True,
            invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
        )
        manifest["entry"] = entry.with_suffix(".pyc").as_posix()
        (target / "plugin.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        entries += [(str(compiled), str(destination / entry.parent)),
                    (str(target / "plugin.json"), str(destination))]
        entries += [(str(item), str(destination)) for item in sorted(package.iterdir())
                    if item.is_file() and item.name != "plugin.json"
                    and item.suffix not in {".py", ".pyc"}]
    return entries


def extension_name(module):
    return module.replace(".", "/") + sysconfig.get_config_var("EXT_SUFFIX")


def freeze_native_modules(analysis, directory, modules=PROTECTED_MODULES):
    """Keep PyInstaller's source dependency analysis, then replace the selected payloads."""
    entries = []
    analyzed = {name for name, *_ in analysis.pure}
    for module in modules:
        if module not in analyzed:
            raise RuntimeError(f"保护模块未被 PyInstaller 分析：{module}")
        name = extension_name(module)
        binary = directory / name
        if not binary.is_file():
            raise RuntimeError(f"缺少原生模块：{binary}")
        entries.append((name, str(binary), "EXTENSION"))
    analysis.pure = [entry for entry in analysis.pure if entry[0] not in modules]
    analysis.binaries += entries


def is_external_release_file(path):
    parts = path.replace("\\", "/").casefold().split("/")
    if any(part in EXTERNAL_RELEASE_PACKAGES or (
            part.startswith(("pyside6-", "pyside6_", "shiboken6-", "pynput-"))
            and part.endswith(".dist-info")) for part in parts):
        return True
    name = parts[-1]
    # PySide6's wheel supplies this matching ICU pair. System/host ICU can have the same names.
    return (name in {"icuuc.dll", "icudt78.dll"} or
            name.startswith(("qt6", "pyside6.", "shiboken6.")) and name.endswith((".dll", ".pyd")))


def externalize_release_dependencies(analysis):
    """Use analysis to retain transitive dependencies, but leave these wheels to the user."""
    analysis.pure = [entry for entry in analysis.pure
                     if entry[0].split(".", 1)[0].casefold() not in EXTERNAL_RELEASE_PACKAGES]
    analysis.binaries = [entry for entry in analysis.binaries
                         if not any(is_external_release_file(path) for path in entry[:2])]
    analysis.datas = [entry for entry in analysis.datas
                      if not any(is_external_release_file(path) for path in entry[:2])]


def build_native_modules(directory):
    from Cython.Build import cythonize
    from setuptools import Distribution, Extension

    extensions = [
        Extension(module, ["src/" + module.replace(".", "/") + ".py"])
        for module in PROTECTED_MODULES
    ]
    dist = Distribution({"ext_modules": cythonize(
        extensions,
        build_dir=str(directory / "generated"),
        force=True,
        compiler_directives={"language_level": 3, "annotation_typing": False,
                             "emit_code_comments": False},
    )})
    command = dist.get_command_obj("build_ext")
    command.build_lib = str(directory)
    command.build_temp = str(directory / "obj")
    command.force = True
    dist.run_command("build_ext")


if __name__ == "__main__":
    build_native_modules(Path(sys.argv[1]).resolve())
