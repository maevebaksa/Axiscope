#!/usr/bin/env python3
"""Install only Axiscope's FFCP2 module and same-origin calibration page."""
import argparse
import importlib.util
import os
import re
from pathlib import Path
import shutil
import tempfile

ROOT = Path(__file__).resolve().parent


def require(ok, reason):
    if not ok:
        raise SystemExit(reason)


def replace(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
    temp = Path(f.name)
    temp.chmod(path.stat().st_mode & 0o777 if path.exists() else 0o644)
    temp.replace(path)


def install(home, dry=False):
    config = home / 'printer_data/config'
    printer, cxc = config / 'printer.cfg', config / 'cxc.cfg'
    klippy = home / 'klipper/klippy'
    module = klippy / 'extras/axiscope_idex.py'
    page = home / 'mainsail/axiscope-idex.html'
    links = {module: ROOT / 'klippy/extras/axiscope_idex.py',
             page: ROOT / 'axiscope-idex.html'}
    require(printer.is_file() and (klippy / 'configfile.py').is_file()
            and page.parent.is_dir(), 'Expected ~/klipper, ~/mainsail and ~/printer_data/config')
    require(not printer.is_symlink() and not cxc.is_symlink(),
            'Review symlinked printer.cfg or cxc.cfg before installing')
    for link, source in links.items():
        require(source.is_file() and link.parent.is_dir(), 'Missing ' + str(source))
        require(not os.path.lexists(link) or
                (link.is_symlink() and link.resolve() == source.resolve()),
                'Refusing to replace unrelated ' + str(link))
    compile(links[module].read_text(), str(module), 'exec')
    spec = importlib.util.spec_from_file_location('configfile', klippy / 'configfile.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    class Reader(mod.ConfigFileReader):
        def _resolve_include(self, source_filename, include_spec, fileconfig, visited):
            # Validate the generated config in memory, including a first install
            # where Klipper's normal glob would not find cxc.cfg yet.
            target = Path(source_filename).parent / include_spec.strip()
            if not cxc.exists() and target.resolve() == cxc.resolve():
                self._parse_config(self.read_config_file(cxc), str(cxc), fileconfig, visited)
                return [str(cxc)]
            return super()._resolve_include(source_filename, include_spec, fileconfig, visited)

        def read_config_file(self, filename):
            if Path(filename).resolve() == cxc.resolve():
                self.seen += 1
                return self.proposed
            return super().read_config_file(filename)

    reader = Reader()
    reader.seen = 0
    template = (ROOT / 'examples/ffcp2-cxc.cfg').read_text()
    reader.proposed = template
    if cxc.exists():
        original = cxc.read_text()
        old = reader.build_fileconfig(original, str(cxc))
        if old.has_section('axiscope_idex'):
            reader.proposed = original
            if not re.search(r'(?im)^\s*#?\s*(camera_[xyz]|switch_[xyz]|safe_z|auto_save)\s*[:=]', original):
                # Add setup hints only. Keep all live values and macros unchanged.
                start = template.index('# Optional automatic travel')
                hints = template[start:template.index('[output_pin')].rstrip()
                reader.proposed = re.sub(r'(?im)^\[axiscope_idex\].*$',
                                         lambda m: m.group()+'\n'+hints+'\n',
                                         original, count=1)
        else:
            require(set(old.sections()) == {'gcode_button cxc_z', 'output_pin cxc_led',
                    'gcode_macro CXC_ON', 'gcode_macro CXC_OFF', 'gcode_macro CXC_STATUS'}
                    and old.get('gcode_button cxc_z', 'pin') == '!rpi:gpio27'
                    and old.get('output_pin cxc_led', 'pin') == 'rpi:gpio17',
                    'Unexpected cxc.cfg. Back it up and reconcile with examples/ffcp2-cxc.cfg.')
            # Preserve custom LED settings and macros when retiring the button.
            reader.proposed = template.split('[output_pin')[0] + ''.join(
                block for block in re.split(r'(?m)(?=^\[)', original)
                if block.startswith(('[output_pin ', '[gcode_macro CXC_ON]',
                                     '[gcode_macro CXC_OFF]')))
    data = printer.read_text()
    cfg = reader.build_fileconfig_with_includes(data, str(printer))
    additions = ''
    if not cfg.has_section('mcu rpi'):
        require(Path('/tmp/klipper_host_mcu').exists(),
                'Start the Klipper Linux host MCU first. Missing [mcu rpi] and /tmp/klipper_host_mcu.')
        additions += '[mcu rpi]\nserial: /tmp/klipper_host_mcu\n\n'
    if not reader.seen:
        additions += '[include cxc.cfg]\n\n'
    # Prepend so the original SAVE_CONFIG boundary and contents stay intact.
    updated = additions + data
    reader.seen = 0
    cfg = reader.build_fileconfig_with_includes(updated, str(printer))
    require(reader.seen == 1, 'Include cxc.cfg exactly once')
    for name in ('dual_carriage', 'extruder', 'extruder1', 'gcode_macro T0',
                 'gcode_macro T1', 'gcode_macro SET_LEFT_ADJUSTMENTS',
                 'gcode_macro _FFCP2_CONFIG', 'axiscope_idex', 'mcu rpi'):
        require(cfg.has_section(name), 'Missing [' + name + ']')
    for a in 'xyz':
        require(cfg.has_option('gcode_macro _FFCP2_CONFIG', 'variable_left_nozzle_adjust_' + a),
                'Missing FFCP2 left nozzle adjustments')
    for name in ('axiscope', 'gcode_button cxc_z', 'gcode_macro CXC_STATUS'):
        require(not cfg.has_section(name), 'Conflicting [' + name + ']')
    for gpio in ('gpio17', 'gpio27'):
        uses = [(s, k) for s in cfg for k, v in cfg.items(s)
                if v.strip().lstrip('!^~') in ('rpi:'+gpio, 'rpi:gpiochip0/'+gpio)]
        require(len(uses) == 1, 'Check duplicate or missing rpi:' + gpio + ' ' + str(uses))
    changes = {p: s.encode() for p, s in ((cxc, reader.proposed), (printer, updated))
               if not p.exists() or p.read_bytes() != s.encode()}
    links = {p: src for p, src in links.items() if not p.exists()}
    for path in [*changes, *links]:
        print('Install', path)
    if dry or not (changes or links):
        print('Preflight OK' if dry else 'Already installed')
        return
    backups = home / 'axiscope-backups'
    backups.mkdir(exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix='ffcp2-', dir=backups))
    print('Backup:', backup)
    for path in changes:
        if path.exists():
            shutil.copy2(path, backup / path.name)
    done = []
    try:
        for path, source in links.items():
            path.symlink_to(source)
            done.append(path)
        for path, content in changes.items():
            replace(path, content)
            done.append(path)
    except BaseException:
        for path in reversed(done):
            old = backup / path.name
            if old.exists():
                replace(path, old.read_bytes())
            else:
                path.unlink()
        raise
    print('Installed. Restart Klipper while idle, then open /axiscope-idex.html')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true')
    options = parser.parse_args()
    require(os.geteuid() != 0, 'Run as the printer user without sudo')
    install(Path.home(), options.dry_run)
