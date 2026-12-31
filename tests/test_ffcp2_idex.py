import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import TestCase, main
from unittest.mock import Mock
import tempfile
import shutil

ROOT = Path(__file__).resolve().parents[1]


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


axis = load(ROOT / 'klippy/extras/axiscope_idex.py')
installer = load(ROOT / 'install-ffcp2.py')


class Command(dict):
    error = ValueError
    def get_int(self, name, default=None, **kw):
        return int(self.get(name, default))
    def get_float(self, name):
        return float(self[name])
    def respond_info(self, msg):
        pass


class TestFFCP2(TestCase):
    def setUp(self):
        self.tool, self.button = 0, False
        self.modes = ['PRIMARY', 'INACTIVE']
        self.pos = [100., 80., 60., 0.]
        self.axes = 'xyz'
        self.state = 'standby'
        self.gcode = Mock()
        self.switch = Mock()
        self.switch.query_endstop.side_effect = lambda _: self.button
        self.head = Mock()
        self.head.get_kinematics().get_steppers.return_value = [NS(is_active_axis=lambda a: a == "z")]
        self.head.get_position.side_effect = lambda: self.pos[:]
        self.head.get_status.side_effect = lambda _: dict(
            extruder='extruder1' if self.tool else 'extruder',
            homed_axes=self.axes, axis_minimum=[-23, -3, -4])
        self.macro = NS(variables={'left_nozzle_adjust_'+a: .1 for a in 'xyz'})
        self.cfg = Mock()
        self.cfg.get_status.return_value = dict(save_config_pending=False)
        self.objects = {
            'gcode': self.gcode, 'toolhead': self.head, 'configfile': self.cfg,
            'homing': Mock(), 'pins': NS(setup_pin=lambda *args: self.switch),
            'gcode_macro _FFCP2_CONFIG': self.macro,
            'dual_carriage': NS(get_status=lambda _: dict(
                carriage_0=self.modes[0], carriage_1=self.modes[1])),
            'print_stats': NS(get_status=lambda _: dict(state=self.state)),
            'bed_mesh': NS(get_status=lambda _: dict(mesh_matrix=[[]]))}
        self.printer = Mock()
        self.printer.lookup_object.side_effect = self.objects.get
        config = Mock()
        config.has_section.return_value = False
        config.get_printer.return_value = self.printer
        config.getfloat.side_effect = lambda name, default, **kw: default
        self.start(config)

    def start(self, config):
        self.a = axis.load_config(config)
        self.a.identify()
        self.a.connect()

    def cmd(self, action, **params):
        self.a.command(Command(ACTION=action, **params))

    def begin(self):
        self.cmd('BEGIN', CLEAR=1)
        for self.button in (False, True, False):
            self.a.query(Command())

    def select(self, t):
        self.tool = t
        self.modes = ['INACTIVE', 'PRIMARY'] if t else ['PRIMARY', 'INACTIVE']

    def taps(self, *z):
        self.objects['homing'].probing_move.side_effect = [[0, 0, v, 0] for v in z]
        self.cmd('PROBE', T=self.tool, CENTERED=1)

    def t0(self):
        self.begin()
        self.pos[:3] = [100., 80., 38.]
        self.cmd('CAPTURE')
        self.pos[:3] = [120., 80., 40.]
        self.taps(39.5, 39.51)
        self.select(1)
        self.pos[:3] = [100.25, 79.6, 38.]
        self.cmd('CAPTURE')

    def review(self):
        self.t0()
        self.pos[:3] = [120.25, 79.6, 40.]
        self.taps(39.62, 39.63)
        self.assertEqual(self.a.result, [.25, -.4, .12])
        self.assertEqual(self.objects['homing'].probing_move.call_count, 4)
        for call in self.objects['homing'].probing_move.call_args_list:
            self.assertEqual(call.args[1][2], 39.2)
            self.assertEqual(call.args[2], .4)

    def test_relative_sign_and_save(self):
        self.review()
        self.cfg.set.assert_not_called()
        with self.assertRaises(ValueError):
            self.cmd('SAVE', CONFIRM=1)
        self.select(0)
        self.pos[2] = 60.
        self.cmd('SAVE', CONFIRM=1)
        self.assertEqual([c.args[2] for c in self.cfg.set.call_args_list],
                         ['0.25000', '-0.40000', '0.12000'])
        self.gcode.run_script_from_command.assert_called_once_with('SAVE_CONFIG')

    def test_pending_changes(self):
        self.review()
        self.select(0)
        self.pos[2] = 60.
        self.cfg.get_status.return_value = dict(save_config_pending=True)
        with self.assertRaises(ValueError):
            self.cmd('SAVE', CONFIRM=1)
        self.cfg.set.assert_not_called()

    def test_interlocks(self):
        self.cmd('BEGIN', CLEAR=1)
        self.a.query(Command())
        with self.assertRaises(ValueError):
            self.cmd('CAPTURE')
        for modes in (['PRIMARY', 'COPY'], ['PRIMARY', 'MIRROR'],
                      ['INACTIVE', 'PRIMARY']):
            self.modes = modes
            with self.assertRaises(ValueError):
                self.cmd('BEGIN', CLEAR=1)
        self.select(0)
        self.axes = 'xy'
        with self.assertRaises(ValueError):
            self.cmd('BEGIN', CLEAR=1)
        self.axes = 'xyz'
        for self.state in ('paused', 'printing'):
            with self.assertRaises(ValueError):
                self.cmd('BEGIN', CLEAR=1)

    def test_no_cross_travel(self):
        self.begin()
        self.pos[2] -= 1.
        with self.assertRaises(ValueError):
            self.cmd('SELECT', T=1)
        with self.assertRaises(ValueError):
            self.cmd('JOG', AXIS='X', D=10)
        self.gcode.run_script_from_command.assert_not_called()

    def test_raise_never_lowers(self):
        self.begin()
        self.pos[2] += 1.
        self.cmd('RAISE')
        self.head.manual_move.assert_not_called()
        self.pos[2] -= 15.
        self.cmd('RAISE')
        self.head.manual_move.assert_called_once_with([None, None, 60.], 4.)

    def test_bad_switch(self):
        self.begin()
        self.pos[2] = 59.9
        self.cmd('CAPTURE')
        self.button = True
        with self.assertRaises(ValueError):
            self.taps(59.7, 59.7)
        self.objects['homing'].probing_move.assert_not_called()
        self.assertEqual(self.a.phase, 'idle')

    def test_no_trigger(self):
        self.begin()
        self.pos[2] = 59.9
        self.cmd('CAPTURE')
        self.objects['homing'].probing_move.side_effect = ValueError('No trigger')
        with self.assertRaises(ValueError):
            self.cmd('PROBE', T=0, CENTERED=1)
        self.assertEqual(self.a.phase, 'idle')
        self.head.manual_move.assert_not_called()

    def test_inconsistent(self):
        self.begin()
        self.pos[2] = 59.9
        self.cmd('CAPTURE')
        with self.assertRaises(ValueError):
            self.taps(59.5, 59.6)
        self.assertIsNone(self.a.result)

    def test_switch_location(self):
        self.t0()
        with self.assertRaises(ValueError):
            self.taps(37.7, 37.7)
        self.assertIsNone(self.a.result)

    def test_reset(self):
        self.review()
        self.cmd('DISCARD')
        self.assertIsNone(self.a.result)
        self.cfg.set.assert_not_called()

    def test_klipper_install_and_save(self):
        # Set KLIPPY_DIR to .../klipper/klippy for a real config round trip.
        path = os.environ.get('KLIPPY_DIR')
        if not path:
            self.skipTest('set KLIPPY_DIR for real Klipper config test')
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            klippy = home / 'klipper/klippy'
            (klippy / 'extras').mkdir(parents=True)
            (home / 'mainsail').mkdir()
            shutil.copy(Path(path) / 'configfile.py', klippy)
            cf = load(klippy / 'configfile.py')
            root = home / 'printer_data/config'
            root.mkdir(parents=True)
            f = root / 'printer.cfg'
            f.write_text('[mcu rpi]\n[dual_carriage]\n[extruder]\n[extruder1]\n'
                         '[gcode_macro T0]\n[gcode_macro T1]\n'
                         '[gcode_macro SET_LEFT_ADJUSTMENTS]\n'
                         '[gcode_macro _FFCP2_CONFIG]\n'
                         + ''.join('variable_left_nozzle_adjust_'+k+': 0\n' for k in 'xyz')
                         + cf.AUTOSAVE_HEADER + '#*# [extruder]\n#*# pid_kp = 15\n')
            installer.install(home, dry=True)
            self.assertFalse((root / 'cxc.cfg').exists())
            installer.install(home)
            installer.install(home)
            self.assertEqual(f.read_text().count('[include cxc.cfg]'), 1)
            self.printer.get_start_args.return_value = dict(config_file=str(f))
            cfg = self.objects['configfile'] = cf.PrinterConfig(self.printer)
            self.start(cfg.read_main_config().getsection('axiscope_idex'))
            self.review()
            self.select(0)
            self.pos[2] = 60.
            self.gcode.run_script_from_command.side_effect = lambda cmd: cfg.autosave.cmd_SAVE_CONFIG(Command())
            self.cmd('SAVE', CONFIRM=1)
            reloaded = cf.PrinterConfig(self.printer).read_main_config()
            self.start(reloaded.getsection('axiscope_idex'))
            self.assertEqual(self.a.get_status(0)['current'], [.25, -.4, .12])
            self.assertEqual(reloaded.getsection('extruder').getfloat('pid_kp'), 15.)


if __name__ == '__main__':
    main()
