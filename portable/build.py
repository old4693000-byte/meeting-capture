"""Assemble a Windows x64 offline distribution from a standard CPython 3.12 install.

Run with the build venv. --deps is a fresh pip --target directory populated with
requirements-transcription.txt and msvc-runtime (no other packages).
--stage must be new. --output is the destination ZIP.
"""
import argparse
import hashlib
import shutil
import sys
import sysconfig
import zipfile
from pathlib import Path


def build(deps, stage, output, prepare_only=False):
    app = Path(__file__).resolve().parents[1]
    python = Path(sys.base_prefix)
    if sys.version_info[:2] != (3, 12) or sysconfig.get_platform() != "win-amd64":
        raise RuntimeError("Build with 64-bit CPython 3.12 for Windows")
    stage.mkdir(parents=True, exist_ok=False)
    runtime = stage / "runtime"
    runtime.mkdir()
    for name in ("python.exe", "pythonw.exe", "python3.dll", "python312.dll",
                 "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt"):
        shutil.copy2(python / name, runtime / name)
    ignore = shutil.ignore_patterns("site-packages", "__pycache__", "*.pyc")
    shutil.copytree(python / "DLLs", runtime / "DLLs")
    shutil.copytree(python / "Lib", runtime / "Lib", ignore=ignore)
    for name in ("tcl8", "tcl8.6", "tk8.6"):
        shutil.copytree(python / "tcl" / name, runtime / "tcl" / name)
    # Isolate module resolution from host Python, registry, current directory and user site.
    (runtime / "python312._pth").write_text(
        "..\n.\nDLLs\nLib\nLib/site-packages\n", encoding="ascii")
    package = stage / "meeting_capture"
    package.mkdir()
    for name in ("__init__", "__main__", "app", "audio", "demo", "notes", "screen", "storage", "transcribe"):
        shutil.copy2(app / "meeting_capture" / (name + ".py"), package)
    for name in ("Start.cmd", "使用說明.txt"):
        shutil.copy2(app / "portable" / name, stage)
    model = stage / "models" / "faster-whisper-small"
    model.mkdir(parents=True)
    for name in ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt"):
        shutil.copy2(app / "models" / model.name / name, model / name)
    with (model / "model.bin").open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    if digest != "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671":
        raise RuntimeError("Unexpected small model weights")
    shutil.copy2(app / "portable" / "Whisper-LICENSE.txt", model)
    if not prepare_only:
        finish(deps, stage, output)


def finish(deps, stage, output):
    runtime = stage / "runtime"
    site = runtime / "Lib" / "site-packages"
    if not (deps / "faster_whisper").is_dir():
        raise RuntimeError("Missing clean wheel installation")
    shutil.copytree(deps, site, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "bin", "Scripts"))
    # pip --target may flatten wheel data into the target. The Windows loader
    # needs the MSVC runtime next to the interpreter before it imports extensions.
    for binary in site.glob("*.dll"):
        shutil.copy2(binary, runtime / binary.name)
    if not (runtime / "msvcp140.dll").is_file():
        raise RuntimeError("App-local MSVC runtime missing")
    if output.exists():
        raise FileExistsError(output)
    temp = output.with_suffix(".zip.building")
    with zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED, compresslevel=3) as archive:
        for file in sorted(stage.rglob("*")):
            if file.is_file():
                archive.write(file, "MeetingCapture/" + file.relative_to(stage).as_posix())
    temp.replace(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("deps", "stage", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare-only", action="store_true")
    mode.add_argument("--finish-only", action="store_true")
    args = parser.parse_args()
    if args.finish_only:
        finish(args.deps, args.stage, args.output)
    else:
        build(args.deps, args.stage, args.output, args.prepare_only)
