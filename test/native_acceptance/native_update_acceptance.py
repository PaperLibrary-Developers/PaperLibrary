"""Native Windows updater check. Run only on a disposable hosted Windows runner.

Transport is pre-seeded: a per-run key signs the unmodified candidate ZIP (except
the rollback fault fixture). Only the disposable old *copy* trusts that key.
From the visible restart control forward everything is the packaged application.
Never publish or upload the fixture install or use any real signing credentials.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from paperlib import version as versions  # noqa: E402
from paperlib.data.store import Store  # noqa: E402
from paperlib.update import ed25519, keys, manifest, signing, staging, verify  # noqa: E402
from paperlib.update.store import UpdateStore  # noqa: E402

OLD = '0.0.1'  # Test version of the same starting launcher, not a historical binary.
BASE = 'http://127.0.0.1:4321'
PAPER = 'acceptance-native-update'
TITLE = '更新重启测试文献'
PDF = b'%PDF-1.4\nWindows native application update checkpoint\n%%EOF'
OLD_MARKER = 'acceptance-old-only.txt'


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def read_json(p):
    return json.loads(p.read_text('utf-8-sig'))


def wait(fn, timeout=60):
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        try:
            result = fn()
            if result:
                return result
        except (OSError, ValueError) as exc:
            last = exc
        time.sleep(.25)
    raise RuntimeError(f'timed out waiting for {fn.__name__}: {last}')


def get(path, *, binary=False):
    with urlopen(BASE + path, timeout=2) as response:
        return response.read() if binary else json.load(response)


def free_port(port=0):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', port))
        return sock.getsockname()[1]


def seed_old(src, app, public):
    with zipfile.ZipFile(src) as z:
        staging.inspect_entries(z.infolist())
        require('PaperLibrary.exe' in z.namelist() and
                not any(n.startswith('data/') for n in z.namelist()), 'need data-free CI ZIP')
        z.extractall(app)
    record = versions.load(app)
    require(versions.semver(record['version']) > versions.semver(OLD), 'version must advance')
    (app / 'version.json').write_text(json.dumps({**record, 'version': OLD, 'tag': versions.ui_label(OLD)}), 'utf-8')
    keyfile = app / 'paperlib/update/keys.py'
    text = keyfile.read_text('utf-8')
    require(text.count(keys.PUBLIC_KEY_B64) == 1, 'expected exactly one packaged trust anchor')
    keyfile.write_text(text.replace(keys.PUBLIC_KEY_B64, base64.b64encode(public).decode('ascii')), 'utf-8')
    (app / OLD_MARKER).write_text(OLD, encoding='ascii')
    store = Store(app / 'data')
    try:
        store.load()
        store.insert_paper({'id': PAPER, 'title': TITLE, 'pdfFile': 'fixture.pdf'})
        (store.papers_dir / 'fixture.pdf').write_bytes(PDF)
        store.write_prefs({'updateAutoCheck': False, 'updateAutoDownload': False})
    finally:
        store.repo.close()
    return record


def prepare(src, app, record, seed):
    target, tag = record['version'], record['tag']
    store = UpdateStore(app / 'data')
    paths = store.prepare(target)
    # Only the transfer is substituted, not package verification, extraction,
    # apply.json creation, launcher preflight, helper, or the application.
    shutil.copyfile(src, paths.part)
    release_url = 'https://github.com/PaperLibrary-Developers/PaperLibrary/releases/'
    signed = signing.sign_manifest({
        'schema': 1, 'product': 'PaperLibrary', 'channel': 'stable', 'arch': 'x64',
        'version': target, 'tag': tag, 'publishedAt': '2026-01-01T00:00:00Z',
        'minWindows': '10.0.17763', 'releaseNotesUrl': release_url + 'tag/' + tag,
        'assets': {'full': {'url': release_url + 'download/' + tag + '/fixture.zip',
                            'size': src.stat().st_size, 'sha256': verify.sha256_file(src)}}}, seed)
    store.write_manifest(target, manifest.canonical_bytes(signed))
    pub = ed25519.public_key(seed)
    verify.verify_download(store, target, public_key=pub)
    return staging.extract_package(store, target, public_key=pub)


def verify_home(app, env, version):
    def healthy():
        h = get('/api/health')
        return (h if h.get('ok') and h.get('app') == 'literature-vault'
                and Path(h['dataDir']).resolve() == (app / 'data').resolve()
                and get('/api/version').get('version') == version else None)
    h = wait(healthy)
    subprocess.run(['node', HERE / 'native_home.mjs', env['PAPERLIB_WEBVIEW_DEBUG_PORT'], versions.ui_label(version)],
                   env=env, check=True, timeout=75)
    record = get('/api/papers/' + PAPER)
    require(record['paper']['title'] == TITLE and record['pdfExists'], 'old paper inaccessible')
    require(get('/api/papers/' + PAPER + '/pdf', binary=True) == PDF, 'PDF bytes changed')
    require(get('/api/prefs')['prefs'].get('updateAutoCheck') is False, 'update preference lost')
    return h['pid']


def owned_launcher(pid, app):
    cmd = '(Get-Process -Id $env:PL_TEST_PID -ErrorAction Stop).Path'
    child = subprocess.run(['powershell.exe', '-NoProfile', '-Command', cmd], capture_output=True,
                           env=dict(os.environ, PL_TEST_PID=str(pid)), check=True, timeout=15)
    # Fixture uses the hosted runner ASCII temp directory.
    actual = Path(os.fsdecode(child.stdout).strip()).resolve()
    require(actual == (app / 'PaperLibrary.exe').resolve(), 'unexpected relaunched executable: ' + str(actual))


def stop_fixture(work):
    # Limit cleanup to this random fixture, never kill by executable name.
    cmd = """$p = [IO.Path]::GetFullPath($env:PL_TEST_ROOT).TrimEnd('\\') + '\\'
    Get-Process -Name PaperLibrary,PaperLibraryUpdater,python,pythonw -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -and $_.Path.StartsWith($p,[StringComparison]::OrdinalIgnoreCase) } |
        ForEach-Object { taskkill.exe /PID $_.Id /T /F | Out-Null }
    exit 0"""
    subprocess.run(['powershell.exe', '-NoProfile', '-Command', cmd], timeout=40,
                   env=dict(os.environ, PL_TEST_ROOT=str(work)), check=True)


def check_success(app, state, journal, new):
    require(state['phase'] == journal['phase'] == 'success' and
            state['version'] == journal['version'] == new and
            state['fromVersion'] == journal['fromVersion'] == OLD and
            state['healthChecks'] >= 2 and not state['restored'], f'bad success records: {state}')
    backup = app / 'data/updates/backups' / ('app-' + OLD)
    require((backup / OLD_MARKER).read_text('ascii') == OLD and not (app / OLD_MARKER).exists(),
            'old program was not replaced and backed up')
    require(versions.load(backup)['version'] == OLD and versions.load(app)['version'] == new,
            'wrong backup or installed version')
    require((app / 'data/backups' / ('update-' + new) / 'library.db').is_file(), 'no database backup')
    require(not (app / 'data/updates/apply.json').exists(), 'stale apply on success')
    return int(state['launchedPid'])


def run(src, scenario, out):
    require(os.name == 'nt' and os.environ.get('GITHUB_ACTIONS') == 'true'
            and os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted',
            'use a disposable GitHub-hosted Windows runner')
    free_port(4321)
    debug = free_port()
    out.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix='pl-native-') as temp:
        work = Path(temp)
        app = work / 'program'
        env = dict(os.environ, LV_DATA_DIR=str(app / 'data'), LV_HOST='127.0.0.1',
                   PAPERLIB_SKIP_MIGRATE='1', PAPERLIB_UPDATER_HOME=str(work / 'updater'),
                   PAPERLIB_WEBVIEW_DEBUG_PORT=str(debug), PYTHONUTF8='1')
        seed = os.urandom(32)
        record = seed_old(src, app, ed25519.public_key(seed))
        new = record['version']
        candidate = src
        if scenario == 'rollback':
            import native_update_rollback_case as rollback
            candidate = work / 'fault-fixture.zip'
            rollback.make_candidate(src, candidate)
        ready = prepare(candidate, app, record, seed)
        require(not (app / 'data/updates/apply.json').exists(), 'test must not pre-write apply')
        proc = subprocess.Popen([str(app / 'PaperLibrary.exe')], cwd=app, env=env)
        updates = app / 'data/updates'
        try:
            backend_before = verify_home(app, env, OLD)
            print(f'Before: launcher={proc.pid} backend={backend_before} version={OLD}', flush=True)
            subprocess.run(['node', ROOT / 'tools/update_install_cdp.mjs', '--out', out], env=env, check=True, timeout=45)
            require(proc.wait(timeout=85) == 0, 'old launcher did not exit cleanly')
            def terminal():
                state, journal = read_json(updates / 'state.json'), read_json(updates / 'journal.json')
                if state.get('phase') != journal.get('phase') or (updates / 'install.lock').exists():
                    return None
                if state['phase'] == 'failed' and scenario == 'rollback' and not state.get('oldLaunchedPid'):
                    return None
                if state['phase'] == 'success' and (updates / 'apply.json').exists():
                    return None
                return (state, journal) if state['phase'] in ('failed', 'success') else None
            state, journal = wait(terminal, 300)
            require(journal['launcherPid'] == proc.pid, 'journal not tied to original process')
            if scenario == 'success':
                pid = check_success(app, state, journal, new)
                final_version = new
            else:
                pid = rollback.check_result(app, state, journal, OLD, new)
                final_version = OLD
            require(pid > 0 and pid != proc.pid, 'no distinct replacement launcher PID')
            owned_launcher(pid, app)
            if scenario == 'rollback':
                rollback.dismiss_rollback_notice(app, pid, state)
            backend_after = verify_home(app, env, final_version)
            require(backend_after != backend_before, 'service did not actually restart')
            evidence = dict(scenario=scenario, startedLauncherPid=proc.pid, finalLauncherPid=pid,
                            oldBackendPid=backend_before, finalBackendPid=backend_after, ready=ready,
                            finalVersion=final_version, journal=journal, state=state, paperAndPdfPreserved=True)
            (out / 'result.json').write_text(json.dumps(evidence, indent=2), 'utf-8')
            print('PASS:', json.dumps(evidence, ensure_ascii=True), flush=True)
        finally:
            for path in (app / 'data/logs/launcher.log', updates / ('install-' + new + '.log'),
                         updates / 'state.json', updates / 'journal.json'):
                if path.is_file():
                    shutil.copyfile(path, out / path.name)
                    print(path.name, path.read_text('utf-8-sig', errors='replace')[-2800:])
            stop_fixture(work)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--zip', type=Path, required=True)
    parser.add_argument('--scenario', required=True, choices=('success', 'rollback'))
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    run(args.zip.resolve(), args.scenario, args.out.resolve())
