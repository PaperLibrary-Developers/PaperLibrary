"""Opt-in Windows acceptance. Uses real installers in a disposable folder on a clean test account."""
import argparse
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.installer_wizard_acceptance import relocate  # noqa: E402
from paperlib.data.store import Store  # noqa: E402
from paperlib.update import release, staging  # noqa: E402

REG = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{C5BD0D99-1107-4A15-9395-4BC4FF0DE990}_is1"
SILENT = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]
PDF = b"%PDF-1.4\nportable library acceptance"


def require(value, message):
    if not value:
        raise RuntimeError(message)


def registered():
    import winreg
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(hive, REG, 0, winreg.KEY_READ | view):
                    return True
            except FileNotFoundError:
                pass
    return False


def registered_at(folder):
    import winreg
    for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG, 0, winreg.KEY_READ | view) as key:
                value, _ = winreg.QueryValueEx(key, "InstallLocation")
                uninstaller, _ = winreg.QueryValueEx(key, "UninstallString")
                exe = Path(uninstaller.strip('"'))
                if Path(value) == folder and exe.parent == folder / "maintenance" and exe.is_file():
                    return True
        except FileNotFoundError:
            pass
    return False


def verify_shortcut(link, expected):
    # Resolve the .lnk through Windows Shell. Preserve Unicode across PowerShell's
    # redirected stdout; log the WSH spelling too to make alias/encoding issues visible.
    script = """
    $ErrorActionPreference='Stop'
    $shell=New-Object -ComObject Shell.Application
    $folder=$shell.Namespace([IO.Path]::GetDirectoryName($env:PL_TEST_LINK))
    $item=$folder.ParseName([IO.Path]::GetFileName($env:PL_TEST_LINK))
    if (-not $item.IsLink) { throw 'Not a Shell link' }
    $info=@{shell=[string]$item.GetLink.Path;
            wsh=[string](New-Object -ComObject WScript.Shell).CreateShortcut($env:PL_TEST_LINK).TargetPath}
    [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(($info | ConvertTo-Json -Compress)))
    """
    raw = subprocess.check_output(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                                  env=dict(os.environ, PL_TEST_LINK=str(link)), timeout=15)
    info = json.loads(base64.b64decode(raw.strip(), validate=True).decode("utf-8"))
    actual = Path(info["shell"])
    evidence = f"Shell={str(actual)!a}, WSH={info['wsh']!a}, expected={str(expected)!a}"
    print("Start menu shortcut: " + evidence, flush=True)
    # Both paths must exist and name the SAME filesystem object, not just share
    # a suffix. Windows Shell may expand 8.3 components in the fixture's temp path.
    require(actual.is_absolute() and actual.is_file() and expected.is_file()
            and actual.samefile(expected), "shortcut does not resolve to the new launcher: " + evidence)


def verify_library(data):
    require((data / "settings.json").read_bytes() == b'{"fixture":"keep-me"}', "settings changed")
    store = Store(data)
    try:
        store.load()
        require(store.find_paper("setup-test")["title"] == "中文测试论文", "paper missing")
        require((store.papers_dir / "fixture.pdf").read_bytes() == PDF, "PDF changed")
    finally:
        store.repo.close()


def run(cmd, cwd=None, *, check=True):
    cmd = list(cmd)
    if "/VERYSILENT" in cmd and not Path(cmd[0]).name.startswith("unins"):
        with tempfile.TemporaryDirectory() as logs:
            log = Path(logs) / "setup.log"
            proc = subprocess.run(cmd + ["/LOG=" + str(log)], cwd=cwd, timeout=200,
                                  creationflags=subprocess.CREATE_NO_WINDOW)
            if check and proc.returncode and log.exists():
                lines = log.read_text("utf-8-sig", errors="replace").splitlines()
                print("\n".join(lines[:32]))
                for i, line in enumerate(lines):
                    if "Exception message:" in line:
                        print("\n".join(lines[i:i + 8]))
            if check:
                proc.check_returncode()
            return proc
    return subprocess.run(cmd, cwd=cwd, check=check, timeout=200, creationflags=subprocess.CREATE_NO_WINDOW)


def smoke(old_setup, new_zip, new_setup):
    require(not registered(), "Existing PaperLibrary install detected. Use a clean test account.")
    with tempfile.TemporaryDirectory(prefix="paperlibrary-setup-") as tmp:
        work = Path(tmp)
        install = work / "测试 安装"
        app = install / "program"
        data = app / "data"
        old = work / "旧版 文献库" / "data"
        store = Store(old)
        try:
            store.load()
            store.insert_paper({"id": "setup-test", "title": "中文测试论文", "fileName": "fixture.pdf"})
            (store.papers_dir / "fixture.pdf").write_bytes(PDF)
        finally:
            store.repo.close()
        (old / "settings.json").write_bytes(b'{"fixture":"keep-me"}')
        group = "PaperLibrary"
        link = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs" / group / "PaperLibrary.lnk"
        require(not link.parent.exists(), "Existing PaperLibrary Start menu folder detected. Use a clean test account.")
        desktop = Path(os.environ["USERPROFILE"]) / "Desktop/PaperLibrary.lnk"
        require(not desktop.exists(), "Existing desktop shortcut detected. Use a clean test account.")
        # Test copies as received by a user, under the test account's own temporary folder.
        test_update = old_setup is not None
        old_setup = Path(shutil.copyfile(old_setup or new_setup, work / "old-setup.exe"))
        new_setup = Path(shutil.copyfile(new_setup, work / "new-setup.exe"))
        flags = SILENT + ["/TASKS=", "/GROUP=" + group, "/DIR=" + str(install)]
        moved = work / "迁移 B 目标"
        def uninstall(folder):
            require(registered_at(folder), "refusing to uninstall an unexpected registration")
            exe = next((folder / "maintenance").glob("unins*.exe"))
            run([str(exe), *SILENT])
            for _ in range(600):
                if not registered() and not link.exists() and not exe.exists():
                    break
                time.sleep(.1)
            require(not registered() and not link.exists() and not exe.exists(), "uninstall did not complete")
        try:
            # A corrupt DB passes the wizard's file-exists check but must fail
            # before Setup registers the app or leaves a launcher blocking retries.
            invalid = work / "损坏的库"
            invalid.mkdir()
            (invalid / "library.db").write_bytes(b"not a database")
            failed = run([str(new_setup), *flags, "/LIBRARY=" + str(invalid)], check=False)
            require(failed.returncode != 0, "invalid library was reported as installed")
            require(not registered() and not link.exists() and not (app / "PaperLibrary.exe").exists()
                    and not data.exists(), "failed migration left a half-installed application")
            require((invalid / "library.db").read_bytes() == b"not a database", "failure changed source")
            run([str(old_setup), *flags, "/LIBRARY=" + str(old)])
            require(link.is_file() and registered(), "missing Start menu link or uninstall entry")
            verify_library(data)
            old_version = json.loads((app / "version.json").read_text("utf-8"))["version"]
            new_version = old_version
            if test_update:
                helper = Path(shutil.copy2(app / "tools/updater/PaperLibraryUpdater.exe", work))
                stage = work / "staging"
                problems, _ = release.check_zip(new_zip, require_version_file=True)
                require(not problems, str(problems))
                with zipfile.ZipFile(new_zip) as archive:
                    staging.inspect_entries(archive.infolist())
                    archive.extractall(stage)
                new_version = json.loads((stage / "version.json").read_text("utf-8"))["version"]
                require(old_version != new_version, "use two distinct releases")
                backup = data / "updates/backups" / ("app-" + old_version)
                run([str(helper), "backup-program", "--program-root", str(app), "--backup", str(backup),
                     "--old-version", old_version])
                run([str(helper), "replace-program", "--program-root", str(app), "--staging", str(stage),
                     "--new-version", new_version])
            verify_library(data)
            require(link.is_file() and (app / "PaperLibrary.exe").is_file(), "update lost application entry")
            run([str(app / "runtime/portable/python.exe"), "-B", "-c",
                 "from paperlib.data.store import Store; s=Store('data'); s.load(); "
                 "assert s.find_paper('setup-test')['fileName']=='fixture.pdf'; s.repo.close()"], cwd=app)
            # Explicitly selecting the installed folder is not permission to remove it,
            # and /SUPPRESSMSGBOXES must never convert a move into implicit approval.
            for target in (install, moved):
                quiet_move = run([str(new_setup), *SILENT, "/DIR=" + str(target)], check=False)
                require(quiet_move.returncode != 0, "silent setup replaced the existing install")
                require(registered_at(install) and link.is_file() and (app / "PaperLibrary.exe").is_file(),
                        "silent setup changed the original installation")
            relocate(new_setup, install, moved, approve=False)
            require(registered_at(install) and link.is_file() and (app / "PaperLibrary.exe").is_file(),
                    "declining relocation changed the original installation")
            require(not (moved / "program").exists(), "decline created a second program tree")
            verify_library(data)
            relocate(new_setup, install, moved, approve=True)
            require(registered_at(moved) and link.is_file(), "relocation did not move the registered install")
            require(not (app / "PaperLibrary.exe").exists(), "old launcher survived relocation")
            require((moved / "program/PaperLibrary.exe").is_file(), "new launcher missing")
            verify_library(data)  # old copy remains a backup
            verify_library(moved / "program/data")
            verify_shortcut(link, moved / "program/PaperLibrary.exe")
            uninstall(moved)
            verify_library(moved / "program/data")
            require(not (app / "PaperLibrary.exe").exists(), "updated launcher survived uninstall")
            verify_library(data)
            run([str(new_setup), *flags])
            verify_library(data)
            uninstall(install)
            verify_library(old)
            verify_library(data)
            transition = f", updated to {new_version}" if test_update else ""
            print(f"PASS: installed {old_version}, imported PDF + SQLite{transition}, "
                  "declined and confirmed changing directories in the real wizard, preserved data, reinstalled")
        finally:
            if registered_at(install):
                uninstall(install)
            elif registered_at(moved):
                uninstall(moved)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--old-setup", type=Path, help="different installed version for updater acceptance")
    for key in ("new-zip", "new-setup"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    smoke(args.old_setup.resolve() if args.old_setup else None, args.new_zip.resolve(), args.new_setup.resolve())
