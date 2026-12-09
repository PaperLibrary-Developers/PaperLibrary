"""Build PaperLibrary-Setup.exe from the same payload ZIP used for in-app updates."""
import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from paperlib.update import release, staging  # noqa: E402
from paperlib.version import load  # noqa: E402

NAME = "PaperLibrary-Setup.exe"


def is_reserved(name):
    check = getattr(os.path, "isreserved", None)
    return check(name) if check else Path(name).is_reserved()


def compiler():
    for candidate in (os.environ.get("ISCC"), shutil.which("ISCC.exe"),
                      Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Inno Setup 6/ISCC.exe",
                      Path(os.environ.get("ProgramFiles(x86)", "")) / "Inno Setup 6/ISCC.exe"):
        if candidate and Path(candidate).is_file():
            return str(candidate)
    raise ValueError("Inno Setup 6 compiler missing. Install Inno Setup or set ISCC to ISCC.exe.")


def build(archive, out, version, min_windows):
    if not re.fullmatch(r"\d+\.\d+\.\d+", min_windows):
        raise ValueError("Invalid minimum Windows version")
    problems, _ = release.check_zip(archive, version, require_version_file=True)
    if problems:
        raise ValueError("; ".join(problems))
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp, zipfile.ZipFile(archive) as z:
        try:
            staging.inspect_entries(z.infolist())
        except staging.StagingError as exc:
            raise ValueError(str(exc)) from exc
        for name in z.namelist():
            parts = name.replace("\\", "/").split("/")
            if parts[0].casefold() == "data" or any(
                    ":" in p or p.rstrip(". ") != p or is_reserved(p) for p in parts if p):
                raise ValueError("Invalid Windows payload path: " + name)
        required = {"PaperLibrary.exe.config", "runtime/portable/python.exe", "public/index.html",
                    "public/paperlibrary.ico", "tools/updater/PaperLibraryUpdater.exe"}
        if not required.issubset(z.namelist()):
            raise ValueError("Incomplete installer payload")
        source = Path(tmp) / "payload"
        z.extractall(source)
        subprocess.run([compiler(), "/Q", "/O" + tmp, "/DSourceDir=" + str(source),
                        "/DProductVersion=" + version, "/DMinWindows=" + min_windows,
                        str(ROOT / "installer/PaperLibrary.iss")], check=True)
        (Path(tmp) / NAME).replace(out / NAME)
    return out / NAME


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip", required=True, type=Path)
    parser.add_argument("--out", default="dist", type=Path)
    parser.add_argument("--min-windows", required=True)
    args = parser.parse_args()
    print(build(args.zip, args.out, load(ROOT)["version"], args.min_windows))
