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
    def get_float(self, name, default=None, **kw):
        return float(self.get(name, default))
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
            homed_axes=self.axes, axis_minimum=[-23, -3, -4], axis_maximum=[251, 152, 150])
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
        config.getboolean.side_effect = lambda name, default: default
        config.error = ValueError
        self.config = config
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

    def test_status_during_mcu_reconnect(self):
        a = axis.load_config(self.config)
        self.assertEqual(a.get_status(0)['tool'], -1)
        self.assertEqual(a.get_status(0)['current'], [None, None, None])
        a.identify()
        self.assertEqual(a.get_status(1)['tool'], -1)
        self.head.get_status.assert_not_called()
        a.connect()
        self.assertEqual(a.get_status(2)['tool'], 0)
        self.assertEqual(a.get_status(2)['current'], [.1, .1, .1])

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

    def automatic(self, save=True, **changes):
        settings = dict(camera_x=100., camera_y=80., camera_z=38.,
                        switch_x=120., switch_y=80., switch_z=40., safe_z=45.)
        settings.update(changes)
        self.config.getfloat.side_effect = lambda k, default, **kw: settings.get(k, default)
        self.config.getboolean.side_effect = lambda k, default: save
        def section(name):
            left = name == 'dual_carriage'
            cfg = dict(axis='x', safe_distance=38., position_min=-23.,
                       position_max=213. if left else 251.,
                       position_endstop=-23. if left else 251.)
            return NS(get=cfg.get, getfloat=cfg.get)
        self.config.getsection.side_effect = section
        self.start(self.config)
        self.motion()

    def motion(self):
        self.trace = []
        def move(dest, speed):
            if dest[0] is not None or dest[1] is not None:
                if self.pos[2] < self.a.safe:
                    self.assertIn(self.a.phase, ('xy0', 'xy1'))
            for i, v in enumerate(dest):
                if v is not None:
                    self.pos[i] = v
            self.trace.append(('move', self.tool, *self.pos[:3]))
        def script(cmd):
            self.assertGreaterEqual(self.pos[2], self.a.safe)
            if cmd == 'SAVE_CONFIG':
                self.assertEqual(self.tool, 0)
            else:
                self.assertIn(cmd, ('T0', 'T1'))
                self.select(int(cmd[1]))
                self.pos[0] = -23. if self.tool else 251.
            self.trace.append((cmd, self.tool, *self.pos[:3]))
        self.hits = iter([39.50, 39.51, 39.62, 39.63])
        def probe(pin, target, speed):
            self.assertEqual(len(self.a.xy), 2)
            self.assertAlmostEqual(target[2], 39.2)
            self.assertEqual(target[:2], self.pos[:2])
            self.assertEqual(speed, .4)
            self.trace.append(('probe', self.tool, *self.pos[:3]))
            self.pos[2] = next(self.hits)
            return self.pos[:]
        def fast(target):
            self.assertEqual(target[:2], self.pos[:2])
            self.trace.append(('approach', self.tool, self.pos[2], target[2]))
            self.pos[2] = target[2]
            return self.pos[:]
        self.a.approach_move = Mock(side_effect=fast)
        self.head.manual_move.side_effect = move
        self.gcode.run_script_from_command.side_effect = script
        self.objects['homing'].probing_move.side_effect = probe

    def auto_ready(self):
        self.cmd('BEGIN', CLEAR=1, AUTO=1)
        for self.button in (False, True, False):
            self.a.query(Command())
        self.assertEqual(self.a.phase, 'ready')
        self.assertFalse(self.trace)
        self.cmd('CAMERA')
        self.assertEqual(self.pos[:3], [100., 80., 38.])

    def auto_xy(self):
        self.auto_ready()
        self.cmd('JOG', AXIS='X', D=.05)
        self.cmd('ALIGN', T=0)
        self.assertEqual(self.tool, 1)
        self.assertAlmostEqual(self.pos[0], 100.15)
        self.assertAlmostEqual(self.pos[1], 80.1)
        self.assertEqual(self.pos[2], 38.)
        self.assertFalse(self.a.contacts)
        self.cmd('JOG', AXIS='X', D=.15)
        self.cmd('JOG', AXIS='Y', D=-.5)

    def test_auto_xy_first_and_save(self):
        self.automatic()
        self.auto_xy()
        self.cmd('ALIGN', T=1)
        self.assertEqual(self.a.result, [.25, -.4, .12])
        self.assertEqual([row for row in self.trace if row[0]=='probe'], [
            ('probe', 0, 120., 80., 44.), ('probe', 0, 120., 80., 40.),
            ('probe', 1, 120.25, 79.6, 44.), ('probe', 1, 120.25, 79.6, 40.)])
        self.assertEqual([c.args[0] for c in self.gcode.run_script_from_command.call_args_list],
                         ['T1', 'T0', 'T1', 'T0', 'SAVE_CONFIG'])
        self.assertEqual([c.args[2] for c in self.cfg.set.call_args_list],
                         ['0.25000', '-0.40000', '0.12000'])

    def test_auto_review(self):
        self.automatic(save=False)
        self.auto_xy()
        self.cmd('ALIGN', T=1)
        self.assertEqual(self.a.phase, 'review')
        self.assertEqual(self.tool, 0)
        self.cfg.set.assert_not_called()
        self.cmd('SAVE', CONFIRM=1)
        self.assertEqual(self.cfg.set.call_count, 3)

    def test_auto_rejects_unsafe_settings(self):
        for changes in [dict(safe_z=40.), dict(camera_x=None), dict(camera_y=float('nan')),
                        dict(switch_z=.2), dict(switch_x=100.)]:
            with self.assertRaises(ValueError):
                self.automatic(**changes)
        for changes in [dict(camera_x=14.), dict(switch_x=213.1), dict(camera_y=153.)]:
            self.automatic(**changes)
            with self.assertRaises(ValueError):
                self.cmd('BEGIN', CLEAR=1, AUTO=1)
            self.assertFalse(self.trace)

    def test_auto_refuses_unverified_moves(self):
        self.automatic()
        self.pos[2] = 44.
        with self.assertRaises(ValueError):
            self.cmd('BEGIN', CLEAR=1, AUTO=1)
        self.pos[2] = 45.
        self.cmd('BEGIN', CLEAR=1, AUTO=1)
        for action in ['CAMERA', 'CAPTURE', 'SELECT', 'ALIGN', 'PROBE']:
            with self.assertRaises(ValueError):
                self.cmd(action, T=0)
        self.auto_ready()
        with self.assertRaises(ValueError):
            self.cmd('JOG', AXIS='Z', D=-.5)
        self.cmd('ALIGN', T=0)
        with self.assertRaises(ValueError):
            self.cmd('ALIGN', T=0)
        self.assertFalse(self.a.contacts)
        self.assertEqual(self.tool, 1)
        self.cmd('DISCARD')
        with self.assertRaises(ValueError):
            self.cmd('ALIGN', T=1)

    def test_auto_rejects_corrected_target_before_probing(self):
        self.automatic(switch_x=212.9)
        self.auto_xy()
        with self.assertRaises(ValueError):
            self.cmd('ALIGN', T=1)
        self.objects['homing'].probing_move.assert_not_called()
        self.cfg.set.assert_not_called()

    def test_auto_probe_failures_never_save(self):
        for hits in ([40.1], [39.8, 39.7], [39.5,39.5,39.51,39.7], [39.5,39.5,39.1]):
            with self.subTest(hits=hits):
                self.select(0)
                self.pos[2] = 60.
                self.automatic()
                self.auto_xy()
                self.hits = iter(hits)
                with self.assertRaises(ValueError):
                    self.cmd('ALIGN', T=1)
                self.assertEqual(self.a.phase, 'idle')
                self.cfg.set.assert_not_called()

    def test_auto_lost_trigger(self):
        self.automatic()
        self.auto_xy()
        self.objects['homing'].probing_move.side_effect = ValueError('No trigger')
        with self.assertRaises(ValueError):
            self.cmd('ALIGN', T=1)
        self.assertEqual(self.tool, 0)
        self.cfg.set.assert_not_called()
        self.assertEqual(self.a.phase, 'idle')

    def test_auto_pending_and_wipe(self):
        self.automatic()
        self.macro.variables['wipe_on_activate'] = True
        with self.assertRaises(ValueError):
            self.cmd('BEGIN', CLEAR=1, AUTO=1)
        self.macro.variables['wipe_on_activate'] = False
        self.auto_xy()
        self.cfg.get_status.return_value = dict(save_config_pending=True)
        with self.assertRaises(ValueError):
            self.cmd('ALIGN', T=1)
        self.objects['homing'].probing_move.assert_not_called()
        self.cfg.set.assert_not_called()

    def test_shared_height_and_stepped_approach(self):
        self.automatic(camera_z=38., safe_z=38., switch_z=20., camera_x=116.,
                       camera_y=134., switch_x=89., switch_y=132.)
        self.pos[2] = 38.
        self.cmd('BEGIN', AUTO=1, CLEAR=1)
        for self.button in (False, True, False):
            self.a.query(Command())
        self.cmd('CAMERA')
        self.assertEqual(self.pos[:3], [116., 134., 38.])
        self.cmd('ALIGN', T=0)
        self.assertAlmostEqual(self.pos[2], 38.)
        self.cmd('JOG', AXIS='X', D=.35)
        self.cmd('JOG', AXIS='Y', D=.4)
        taps = iter([19.7, 19.7, 19.5775, 19.5775])
        def measure(pin, target, speed):
            self.trace.append(('tap', self.tool, *(round(v, 6) for v in self.pos[:3])))
            self.assertEqual(speed, .4)
            self.assertEqual(target[2], 19.2)
            self.pos[2] = next(taps)
            return self.pos[:]
        self.objects['homing'].probing_move.side_effect = measure
        self.cmd('ALIGN', T=1)
        self.assertEqual(self.a.result, [.45, .5, -.1225])
        self.assertEqual(self.pos[2], 38.)
        self.assertEqual(self.tool, 0)
        self.assertEqual([v for v in self.trace if v[0]=='approach'],
                         [('approach', 0, 38., 24.), ('approach', 1, 38., 24.)])
        self.assertEqual([v for v in self.trace if v[0]=='tap'],
                         [('tap', 0, 89., 132., 24.), ('tap', 0, 89., 132., 20.),
                          ('tap', 1, 89.45, 132.5, 24.), ('tap', 1, 89.45, 132.5, 20.)])

    def test_early_fast_stop(self):
        self.automatic()
        self.auto_xy()
        self.a.approach_move.side_effect = lambda target: [120., 80., 44.8, 0.]
        with self.assertRaises(ValueError):
            self.cmd('ALIGN', T=1)
        self.assertEqual(self.a.phase, 'idle')
        self.objects['homing'].probing_move.assert_not_called()
        self.cfg.set.assert_not_called()

    def test_no_fast_stage_inside_slow_zone(self):
        self.automatic()
        self.pos[2] = 43.
        self.a.approach(Command(), 40.)
        self.a.approach_move.assert_not_called()

    def setup_level(self):
        self.a.level_points = [dict(id=1,name='Virtual Center',x=112.,y=80.),
                               dict(id=2,name='Center Front',x=112.,y=8.),
                               dict(id=3,name='Left Back',x=52.,y=143.),
                               dict(id=4,name='Right Back',x=162.,y=143.)]
        self.objects['bed_screws'] = NS(get_status=lambda _: dict(is_active=False))
        self.pos[2] = .2
        self.moves = []
        def move(dest, speed):
            if dest[0] is not None:
                self.assertGreaterEqual(self.pos[2], 5.)
            for i, v in enumerate(dest):
                if v is not None:
                    self.pos[i] = v
            self.moves.append(self.pos[:3])
        self.head.manual_move.side_effect = move

    def test_screw_positions_and_lift(self):
        self.setup_level()
        for point in self.a.level_points:
            self.a.level(Command(POINT=point['id'], CLEAR=1, Z=.2))
            self.assertEqual(self.pos[:3], [point['x'], point['y'], .2])
        self.a.level(Command(POINT=0))
        self.assertEqual(self.pos, [162., 143., 5., 0.])
        self.assertEqual(len(self.moves), 13)
        self.gcode.run_script_from_command.assert_not_called()
        self.objects['homing'].probing_move.assert_not_called()

    def test_screw_interlocks(self):
        self.setup_level()
        for cmd in [Command(POINT=2), Command(POINT=2, CLEAR=1, Z=-1)]:
            with self.assertRaises(ValueError):
                self.a.level(cmd)
        cmd = Command(POINT=3, CLEAR=1)
        self.select(1)
        with self.assertRaises(ValueError): self.a.level(cmd)
        self.select(0)
        self.axes = 'xy'
        with self.assertRaises(ValueError): self.a.level(cmd)
        self.axes = 'xyz'
        self.state = 'printing'
        with self.assertRaises(ValueError): self.a.level(cmd)
        self.state = 'standby'
        self.button = True
        with self.assertRaises(ValueError): self.a.level(cmd)
        self.button = False
        self.begin()
        with self.assertRaises(ValueError): self.a.level(cmd)
        self.assertFalse(self.moves)

    def test_auto_config_reload(self):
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
            f, cxc = root / 'printer.cfg', root / 'cxc.cfg'
            f.write_text('[include cxc.cfg]\n[mcu rpi]\n[extruder]\n[extruder1]\n'
                         '[stepper_x]\nposition_min: -23\nposition_max: 251\nposition_endstop: 251\n'
                         '[dual_carriage]\naxis: x\nsafe_distance: 38\nposition_min: -23\n'
                         'position_max: 213\nposition_endstop: -23\n'
                         '[gcode_macro T0]\n[gcode_macro T1]\n'
                         '[gcode_macro SET_LEFT_ADJUSTMENTS]\n[gcode_macro _FFCP2_CONFIG]\n'
                         + ''.join('variable_left_nozzle_adjust_'+k+': 0\n' for k in 'xyz')
                         + cf.AUTOSAVE_HEADER + '#*# [extruder]\n#*# pid_kp = 15\n')
            cxc.write_text('[axiscope_idex]\npin: !rpi:gpio27\nspeed: 0.35\n'
                           '[output_pin cxc_led]\npin: rpi:gpio17\nvalue: 1\n')
            installer.install(home)
            installer.install(home)
            setup = cxc.read_text()
            self.assertEqual(setup.count('# camera_x:'), 1)
            self.assertIn('value: 1', setup)
            self.assertIn('speed: 0.35', setup)
            setup = setup.replace('0.35', '0.4')
            for k, v in zip(('camera_x','camera_y','camera_z','switch_x','switch_y',
                             'switch_z','safe_z'), (100,80,38,120,80,40,45)):
                setup = setup.replace('# '+k+':', k+': '+str(v))
            setup = setup.replace('# auto_save: True','auto_save: True')
            cxc.write_text(setup)
            installer.install(home)
            self.printer.get_start_args.return_value = dict(config_file=str(f))
            cfg = self.objects['configfile'] = cf.PrinterConfig(self.printer)
            self.start(cfg.read_main_config().getsection('axiscope_idex'))
            self.motion()
            script = self.gcode.run_script_from_command.side_effect
            def dispatch(cmd):
                script(cmd)
                if cmd == 'SAVE_CONFIG':
                    cfg.autosave.cmd_SAVE_CONFIG(Command())
            self.gcode.run_script_from_command.side_effect = dispatch
            self.auto_xy()
            self.cmd('ALIGN', T=1)
            reloaded = cf.PrinterConfig(self.printer).read_main_config()
            self.start(reloaded.getsection('axiscope_idex'))
            self.assertEqual(self.a.get_status(0)['current'], [.25, -.4, .12])
            self.assertTrue(self.a.stations['auto_save'])
            self.assertEqual(self.a.stations['camera'], [100.,80.,38.])
            self.assertEqual(reloaded.getsection('extruder').getfloat('pid_kp'), 15.)
            self.assertEqual(cxc.read_text(), setup)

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
