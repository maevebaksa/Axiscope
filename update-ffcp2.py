#!/usr/bin/env python3
"""Upgrade an existing FFCP2 Axiscope + Filament Sync Mainsail 2.20 install."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.request import urlopen
import zipfile

ROOT = Path(__file__).resolve().parent
RELEASE = 'v2.20.0+fs.2.0.7'
URL = ('https://github.com/maevebaksa/Klipper-Filament-Sync/releases/download/'
       + RELEASE.replace('+', '%2B') + '/')


def check_idle():
    query = ('http://127.0.0.1:7125/printer/objects/query?print_stats&'
             'idle_timeout&pause_resume&extruder&extruder1&heater_bed&'
             'configfile=save_config_pending&axiscope_idex=phase')
    with urlopen(query, timeout=5) as r:
        status = json.load(r)['result']['status']
    if (status['print_stats']['state'] not in ('standby', 'complete', 'cancelled')
            or status['idle_timeout']['state'] == 'Printing'
            or status.get('pause_resume', {}).get('is_paused')
            or status['axiscope_idex']['phase'] != 'idle'
            or status['configfile']['save_config_pending']
            or any(status[k]['target'] for k in ('extruder', 'extruder1', 'heater_bed'))):
        raise SystemExit('Finish any print or calibration, turn off heaters and resolve pending config first.')


def fetch(name, dest):
    subprocess.run(['curl', '-fsSL', '--retry', '2', '--proto', '=https',
                    URL + name, '-o', str(dest)], check=True)


def upgrade(home):
    web = home / 'mainsail'
    current = (web / '.version').read_text().strip()
    match = re.fullmatch(r'v2\.20\.0\+fs\.(\d+)\.(\d+)\.(\d+)', current)
    if not match:
        raise SystemExit('Expected an existing custom Mainsail v2.20.0+fs build.')
    install = ['python3', str(ROOT / 'install-ffcp2.py')]
    check_idle()
    subprocess.run(install + ['--dry-run'], check=True)
    if tuple(map(int, match.groups())) < (2, 0, 7):
        with tempfile.TemporaryDirectory() as tmp:
            archive, sums = Path(tmp) / '00-mainsail.zip', Path(tmp) / 'SHA256SUMS'
            print('Downloading', RELEASE, flush=True)
            fetch(archive.name, archive)
            fetch(sums.name, sums)
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            if [digest, archive.name] not in [line.split() for line in sums.read_text().splitlines()]:
                raise SystemExit('Mainsail checksum mismatch. No files installed.')
            with zipfile.ZipFile(archive) as z:
                if (z.testzip() or z.read('.version').decode().strip() != RELEASE
                        or json.loads(z.read('filament-sync-build.json'))['release'] != RELEASE
                        or 'index.html' not in z.namelist()):
                    raise SystemExit('Unexpected Mainsail archive')
                stage = Path(tmp) / 'web'
                z.extractall(stage)
            files = []
            for source in stage.rglob('*'):
                rel = source.relative_to(stage)
                if not source.is_file() or str(rel) in ('config.json', 'axiscope-idex.html'):
                    continue
                target = web / rel
                if target.is_symlink() or web.resolve() not in target.resolve().parents:
                    raise SystemExit('Check symlink before updating ' + str(target))
                files.append((source, target))
            check_idle()
            backups = home / 'axiscope-backups'
            backups.mkdir(exist_ok=True)
            backup = Path(tempfile.mkdtemp(prefix='web-', dir=backups)) / 'mainsail'
            shutil.copytree(web, backup, symlinks=True)
            print('Frontend backup:', backup)
            # Publish new assets before the entry point and version stamp.
            for source, target in sorted(files, key=lambda item:
                    {'index.html': 1, '.version': 2}.get(item[1].name, 0)):
                target.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as f:
                    with source.open('rb') as src:
                        shutil.copyfileobj(src, f)
                temp = Path(f.name)
                temp.chmod(0o644)
                temp.replace(target)
    else:
        print('Retaining', current)
    check_idle()
    subprocess.run(install, check=True)
    print('Restart Klipper while idle. Edit ~/printer_data/config/cxc.cfg after measuring T0.')


if __name__ == '__main__':
    if os.geteuid() == 0:
        raise SystemExit('Run as the printer user without sudo')
    upgrade(Path.home())
