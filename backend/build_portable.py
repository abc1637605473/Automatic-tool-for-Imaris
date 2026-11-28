"""Assemble the Windows x64 portable release from the source checkout."""

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from datetime import date
from importlib.metadata import distributions
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from version import TOOL_VERSION


BACKEND = Path(__file__).resolve().parent
PREFIX = "MOAB2_ROI_Tool_Portable"
CHECKSUMS = "SHA256SUMS"
NOTICE = "THIRD_PARTY_LICENSES.txt"
APP_FILES = (
    "README.md", "analysis_manager.py", "app.py", "batch_runner.py",
    "completion_recovery.py", "core.py", "directories.py", "excel_delivery.py",
    "field_registry.py", "maintenance.py", "resources.py", "sample_registry.py",
    "version.py", "Restore-Imaris-Registry.ps1", "Run-Local.ps1",
    "Select-Folder.ps1", "Start-Imaris-Local.ps1", "Start-Tool.ps1", "Stop-Tool.ps1", "Tool-Loopback.ps1",
    "启动选区工具.cmd", "停止选区工具.cmd", "恢复Imaris默认缓存设置.cmd",
    "engine/calibration.py", "engine/convert_cli.py", "engine/inspect_ims.py",
    "engine/local_env.py", "engine/native_paths.py",
    "engine/output_route.py", "engine/prepare_run.py",
    "engine/verify_run.py", "engine/xt_worker.py",
)
EMPTY_DIRS = (
    "data", "inputs", "logs", "outputs", "results", "work",
    "runtime/cache/imaris_arena", "runtime/cache/imaris_data",
    "runtime/pip-cache", "runtime/registry_backup", "runtime/temp",
)
EMBEDDED = {
    "python313": ("3.13.17", "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"),
    "python37": ("3.7.9", "18627a097adf47829a847053febac5532376075243e233bd9ec61d6ea09dee1f"),
}
WEB_ASSET = re.compile(r"assets/index-[A-Za-z0-9_-]+\.(?:js|css)")
PIP_REQUIREMENT = re.compile(r"([A-Za-z0-9_.-]+)==([A-Za-z0-9_.-]+)")
PACKAGE_LOCK = BACKEND / "portable-requirements.txt"
PACKAGE_LOCK_PY37 = BACKEND / "portable-requirements-py37.txt"


def sha256(stream):
    return hashlib.file_digest(stream, "sha256").hexdigest()


def file_hash(path):
    with path.open("rb") as stream:
        return sha256(stream)


def checked_path(path, directory=False, optional=False):
    """Accept regular files and directories, including all path ancestors."""
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            if part == path and optional:
                return False
            raise
        attributes = getattr(info, "st_file_attributes", 0)
        is_expected = stat.S_ISDIR if part != path or directory else stat.S_ISREG
        if (attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT) or not is_expected(info.st_mode):
            raise ValueError(f"Expected a real {'directory' if part != path or directory else 'file'}: {part}")
    return True


def copy_file(source, destination):
    checked_path(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)


def stage_application(stage):
    for name in APP_FILES:
        copy_file(BACKEND / name, stage / name)
    for name in ("LICENSE", "CHANGELOG.md"):
        copy_file(BACKEND.parent / name, stage / name)
    copy_file(BACKEND / "portable-notices" / "CPython-3.7.9.rst",
              stage / "runtime" / "python37" / "THIRD_PARTY_LICENSES.rst")

    web = stage / "web"
    for name in ("index.html", "build-meta.json", "favicon.svg", NOTICE):
        copy_file(BACKEND / "web" / name, web / name)
    html = (web / "index.html").read_text(encoding="utf-8")
    assets = re.findall(r'(?:src|href)="/(assets/[^"]+)"', html)
    metadata = json.loads((web / "build-meta.json").read_text(encoding="utf-8"))
    if (metadata.get("source") != "moab2-studio" or metadata.get("version") != TOOL_VERSION
            or metadata.get("license_file") != NOTICE
            or "MOAB2 Studio" not in html or '<div id="root"></div>' not in html
            or len(assets) != 2 or {Path(name).suffix for name in assets} != {".js", ".css"}
            or any(not WEB_ASSET.fullmatch(name) for name in assets)):
        raise ValueError("Unexpected frontend build; run npm run deploy in frontend.")
    for name in assets:
        copy_file(BACKEND / "web" / name, web / name)
    hashes = {name: file_hash(web / name) for name in ("index.html", "favicon.svg", NOTICE, *assets)}
    if metadata.get("files") != hashes:
        raise ValueError("Frontend SHA-256 mismatch; run npm run deploy in frontend.")


def stage_python(runtime, scratch, sources):
    for name, (version, expected_hash) in EMBEDDED.items():
        filename = f"python-{version}-embed-amd64.zip"
        archive_path = (sources or scratch) / filename
        if sources:
            checked_path(archive_path)
        else:
            url = f"https://www.python.org/ftp/python/{version}/{filename}"
            with urlopen(url, timeout=60) as response, archive_path.open("xb") as target:
                shutil.copyfileobj(response, target)
        with archive_path.open("rb") as stream:
            if sha256(stream) != expected_hash:
                raise ValueError(f"Official Python ZIP SHA-256 mismatch: {filename}")
            stream.seek(0)
            with ZipFile(stream) as archive:
                folder = runtime / name
                folder.mkdir(parents=True, exist_ok=True)
                # The pinned upstream embed archives have only flat files.
                for member in archive.infolist():
                    if not re.fullmatch(r"[A-Za-z0-9_.-]+\.(?:exe|dll|pyd|zip|_pth|txt|cat)", member.filename):
                        raise ValueError(f"Unexpected Python archive member: {member.filename}")
                    with archive.open(member) as source, (folder / member.filename).open("xb") as target:
                        shutil.copyfileobj(source, target)

    # Start-Tool uses the embedded interpreter for imports from the tool root.
    pth = runtime / "python313" / "python313._pth"
    pth.write_text("python313.zip\n.\n..\\..\n..\\deps\n", encoding="ascii")
    pth37 = runtime / "python37" / "python37._pth"
    pth37.write_text("python37.zip\n.\n..\\deps37\n", encoding="ascii")


def canonical_name(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def requirements(path, hashed=False):
    checked_path(path)
    result = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.partition("#")[0].strip()
        if not line:
            continue
        requirement, _, flags = line.partition(" ")
        match = PIP_REQUIREMENT.fullmatch(requirement)
        if not match or (hashed and not re.fullmatch(r"--hash=sha256:[a-f0-9]{64}", flags.strip())):
            raise ValueError(f"Invalid release requirement in {path.name}: {line}")
        name, version = match.groups()
        name = canonical_name(name)
        if name in result:
            raise ValueError(f"Duplicate release requirement in {path.name}: {name}")
        result[name] = version
    return result


def stage_dependencies(runtime, scratch, sources):
    expected = requirements(PACKAGE_LOCK, hashed=True)
    direct = requirements(BACKEND / "requirements.txt")
    if any(expected.get(name) != version for name, version in direct.items()):
        raise ValueError("portable-requirements.txt is out of sync with requirements.txt.")
    deps = runtime / "deps"
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("PIP_")}
    env.update(TEMP=str(scratch), TMP=str(scratch), TMPDIR=str(scratch), PIP_CONFIG_FILE=os.devnull)
    indexes = ["--no-index", "--find-links", str(sources)] if sources else ["--index-url", "https://pypi.org/simple"]
    subprocess.run([
        sys.executable, "-B", "-I", "-m", "pip", "--disable-pip-version-check", "--no-cache-dir",
        "install", "--ignore-installed", "--only-binary=:all:", "--require-hashes",
        "--no-compile", "--target", str(deps), *indexes, "-r", str(PACKAGE_LOCK),
    ], env=env, cwd=scratch, check=True)
    installed = {}
    licenses = []
    for dist in distributions(path=[str(deps)]):
        name = canonical_name(dist.metadata["Name"])
        installed[name] = dist.version
        # Keep vendor text in place, including additional notices within wheels.
        notices = sorted(str(path) for path in (dist.files or ()) if path.parts[0].endswith(".dist-info")
                         and ("licenses" in path.parts or re.match(r"licen[cs]e|copying|notice", path.name, re.I))
                         and dist.locate_file(path).is_file())
        if not notices:
            raise ValueError(f"Missing license text for {name} {dist.version}.")
        licenses.append(f"- {name} {dist.version}: " + ", ".join(f"`runtime/deps/{path}`" for path in notices))
    if installed != expected:
        raise ValueError("Installed Python wheels do not match the portable requirements lock.")
    deps37 = runtime / "deps37"
    expected37 = requirements(PACKAGE_LOCK_PY37, hashed=True)
    subprocess.run([
        sys.executable, "-B", "-I", "-m", "pip", "--disable-pip-version-check", "--no-cache-dir",
        "install", "--platform", "win_amd64", "--python-version", "37", "--implementation", "cp", "--abi", "cp37m",
        "--ignore-installed", "--only-binary=:all:", "--no-deps", "--require-hashes",
        "--no-compile", "--target", str(deps37), *indexes, "-r", str(PACKAGE_LOCK_PY37),
    ], env=env, cwd=scratch, check=True)
    installed37 = {}
    for dist in distributions(path=[str(deps37)]):
        name = canonical_name(dist.metadata["Name"])
        installed37[name] = dist.version
        notices = sorted(str(path) for path in (dist.files or ()) if path.parts[0].endswith(".dist-info")
                         and ("licenses" in path.parts or re.match(r"licen[cs]e|copying|notice", path.name, re.I))
                         and dist.locate_file(path).is_file())
        if not notices:
            raise ValueError(f"Missing license text for py37 {name} {dist.version}.")
        licenses.append(f"- {name} {dist.version} (py37): " + ", ".join(f"`runtime/deps37/{path}`" for path in notices))
    if installed37 != expected37:
        raise ValueError("Installed Python 3.7 wheels do not match portable-requirements-py37.txt.")
    (runtime.parent / "THIRD_PARTY_LICENSES.md").write_text(
        "# Third-party notices\n\n"
        "- Browser bundle: `web/THIRD_PARTY_LICENSES.txt`\n"
        "- CPython 3.13.17: `runtime/python313/LICENSE.txt`\n"
        "- CPython 3.7.9: `runtime/python37/LICENSE.txt` and "
        "`runtime/python37/THIRD_PARTY_LICENSES.rst`\n"
        "- Additional native library notices are retained where provided within each wheel.\n\n"
        "## Python wheels\n\n" + "\n".join(sorted(licenses)) + "\n", encoding="utf-8"
    )


def verify_archive(path, file_hashes, directories):
    manifest = "\n".join(f"{digest}  {name}" for name, digest in file_hashes.items()) + "\n"
    with ZipFile(path) as archive:
        files = [member.filename for member in archive.infolist() if not member.is_dir()]
        folders = [member.filename for member in archive.infolist() if member.is_dir()]
        expected = {f"{PREFIX}/{name}" for name in (*file_hashes, CHECKSUMS)}
        if len(files) != len(expected) or set(files) != expected or sorted(folders) != sorted(directories):
            raise ValueError("ZIP contents do not match the staged package.")
        if archive.read(f"{PREFIX}/{CHECKSUMS}") != manifest.encode("utf-8"):
            raise ValueError("ZIP checksum manifest differs from the staged manifest.")
        for name, digest in file_hashes.items():
            with archive.open(f"{PREFIX}/{name}") as source:
                if sha256(source) != digest:
                    raise ValueError(f"ZIP checksum mismatch: {name}")


def archive_release(stage, path):
    paths = {}
    for directory, folders, filenames in os.walk(stage):
        folders[:] = [name for name in folders if name not in {"__pycache__", "tests", "bin"}]
        for name in filenames:
            if not name.endswith((".pyc", ".pyo")):
                source = Path(directory) / name
                checked_path(source)
                paths[source.relative_to(stage).as_posix()] = source
    ordered = sorted(paths)
    hashes = {name: file_hash(paths[name]) for name in ordered}
    directories = [f"{PREFIX}/{name}/" for name in EMPTY_DIRS]
    with ZipFile(path, "x", ZIP_DEFLATED, compresslevel=6) as archive:
        for folder in directories:
            archive.writestr(folder, b"")
        for name in ordered:
            archive.write(paths[name], f"{PREFIX}/{name}")
        manifest = "\n".join(f"{digest}  {name}" for name, digest in hashes.items()) + "\n"
        archive.writestr(f"{PREFIX}/{CHECKSUMS}", manifest.encode("utf-8"))
    verify_archive(path, hashes, directories)
    return len(hashes)


def check_output(output):
    if (output.suffix.lower() != ".zip" or output.is_relative_to(BACKEND)
            or output.is_relative_to(BACKEND.parent / "frontend")):
        raise ValueError("The package output must be a .zip outside backend and frontend.")
    if checked_path(output, optional=True):
        try:
            with ZipFile(output) as previous:
                previous.getinfo(f"{PREFIX}/app.py")
                previous.getinfo(f"{PREFIX}/version.py")
        except (BadZipFile, KeyError) as error:
            raise ValueError(f"Refusing to overwrite an unrelated file: {output}") from error


def build(output, sources):
    if os.name != "nt" or sys.version_info[:2] != (3, 13) or sys.implementation.cache_tag != "cpython-313":
        raise RuntimeError("Build with Windows x64 CPython 3.13 and pip.")
    import sysconfig

    if sysconfig.get_platform() != "win-amd64":
        raise RuntimeError("Build with Windows x64 CPython 3.13 and pip.")
    check_output(output)
    if sources:
        checked_path(sources, directory=True)
    with tempfile.TemporaryDirectory(prefix=".moab2-build-", dir=output.parent) as work:
        scratch = Path(work)
        stage = scratch / "app"
        stage_application(stage)
        runtime = stage / "runtime"
        stage_python(runtime, scratch, sources)
        stage_dependencies(runtime, scratch, sources)
        for version in ("python313", "python37"):
            smoke_test = "import core, nd2, openpyxl" if version == "python313" else "import ctypes, json, pathlib, numpy; assert __import__('sys').version_info[:2] == (3, 7)"
            subprocess.run([runtime / version / "python.exe", "-B", "-X", "utf8", "-c", smoke_test],
                           cwd=stage, check=True)
        pending = scratch / "release.zip"
        count = archive_release(stage, pending)
        check_output(output)
        os.replace(pending, output)
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    default_name = f"MOAB2_ROI_Tool_v{TOOL_VERSION.replace('.', '_')}_Portable_{date.today():%Y%m%d}.zip"
    parser.add_argument("--output", type=Path, default=BACKEND.parent / default_name)
    parser.add_argument("--runtime-sources", type=Path,
                        help="offline directory containing the two official Python ZIPs and locked PyPI wheels")
    args = parser.parse_args()
    output = Path(os.path.abspath(args.output))
    sources = Path(os.path.abspath(args.runtime_sources)) if args.runtime_sources else None
    count = build(output, sources)
    print(f"Verified {count} packaged files and their SHA-256 hashes: {output}")


if __name__ == "__main__":
    main()
