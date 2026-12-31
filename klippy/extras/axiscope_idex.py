# Axiscope for FlashForge Creator Pro 2. Independent of klipper-toolchanger.
# This file may be distributed under the terms of the GNU GPLv3 license.
import math


class AxiscopeIDEX:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.lookup = self.printer.lookup_object
        self.clock = self.printer.get_reactor().monotonic
        self.gcode = self.lookup('gcode')
        if config.has_section('axiscope'):
            raise config.error('Use only [axiscope_idex] on the FFCP2')
        self.switch = self.lookup('pins').setup_pin('endstop', config.get('pin'))
        self.depth = config.getfloat('max_travel', 0.8, above=0., maxval=1.)
        self.speed = config.getfloat('speed', 0.4, above=0., maxval=1.)
        if not all(math.isfinite(v) for v in (self.speed, self.depth)):
            raise config.error('CXC speed and travel must be finite')
        self.approach_speed = config.getfloat('approach_speed', 4., above=0., maxval=5.)
        self.slow_distance = config.getfloat('slow_distance', 4., minval=2., maxval=20.)
        if not all(math.isfinite(v) for v in (self.approach_speed, self.slow_distance)):
            raise config.error('Invalid CXC approach settings')
        self.stations = self.read_stations(config)
        self.level_points = []
        self.level_clearance = 5.
        if config.has_section('bed_screws'):
            screws = config.getsection('bed_screws')
            self.level_clearance = max(5., screws.getfloat('horizontal_move_z', 5.))
            for n in range(1, 100):
                key = 'screw%d' % n
                if screws.get(key, None) is None:
                    break
                x, y = screws.getfloatlist(key, count=2)
                name = screws.get(key + '_name', 'Screw %d' % n)
                self.level_points.append(dict(id=n, x=x, y=y, name=name))
        self.saved = [config.getfloat('left_' + a, None) for a in 'xyz']
        if any(v is not None for v in self.saved) and not self.valid(self.saved):
            raise config.error('Invalid saved FFCP2 offsets')
        self.connected = False
        self.clear()
        self.printer.register_event_handler('klippy:mcu_identify', self.identify)
        self.printer.register_event_handler('klippy:connect', self.connect)
        for event in ('homing:home_rails_begin', 'stepper_enable:motor_off',
                      'virtual_sdcard:reset_file'):
            self.printer.register_event_handler(event, self.clear)
        self.gcode.register_command('AXISCOPE_IDEX', self.command,
                                    desc='FFCP2 camera + CXC Z calibration')
        if self.level_points:
            self.gcode.register_command('FFCP2_LEVEL', self.level,
                                        desc='Position T0 above a bed screw or lift clear')
        self.gcode.register_command('CXC_STATUS', self.query,
                                    desc='Read the CXC V2 Z switch')

    @staticmethod
    def valid(values):
        return all(v is not None and math.isfinite(v) and abs(v) <= limit
                   for v, limit in zip(values, (5., 5., 1.)))

    def read_stations(self, config):
        names = 'camera_x camera_y camera_z switch_x switch_y switch_z safe_z'
        coords = [config.getfloat(k, None) for k in names.split()]
        save = config.getboolean('auto_save', False)
        if all(v is None for v in coords) and not save:
            return None
        if any(v is None or not math.isfinite(v) for v in coords):
            raise config.error('Set all finite CXC coordinates: ' + names)
        cx, cy, cz, sx, sy, sz, safe = coords
        if min(cz, sz - self.depth) <= 0 or safe < max(cz, sz + 1.):
            raise config.error('Keep camera and probe above Z0 and safe_z at '
                               'or above camera_z and 1 mm above switch_z')
        if math.hypot(sx-cx, sy-cy) < 1.:
            raise config.error('The camera and CXC switch need distinct positions')
        # FFCP2 parks T0 at the right endstop and T1 at the left.
        right = config.getsection('stepper_x')
        left = config.getsection('dual_carriage')
        distance = left.getfloat('safe_distance', 0.)
        if left.get('axis') != 'x' or not math.isfinite(distance) or distance <= 0:
            raise config.error('Expected FFCP2 X dual carriage with safe_distance')
        self.xmin = max(right.getfloat('position_min', 0.),
                        left.getfloat('position_min', 0.),
                        left.getfloat('position_endstop') + distance)
        self.xmax = min(right.getfloat('position_max'), left.getfloat('position_max'),
                        right.getfloat('position_endstop') - distance)
        return dict(camera=coords[:3], switch=coords[3:6], safe_z=safe,
                    auto_save=save)

    def identify(self):
        self.head = self.lookup('toolhead')
        for stepper in self.head.get_kinematics().get_steppers():
            if stepper.is_active_axis('z'):
                self.switch.add_stepper(stepper)
        if not self.switch.get_steppers():
            raise self.printer.config_error('No FFCP2 Z stepper found')

    def connect(self):
        self.dc = self.lookup('dual_carriage')
        self.macro = self.lookup('gcode_macro _FFCP2_CONFIG')
        for name in ('T0', 'T1', 'SET_LEFT_ADJUSTMENTS'):
            self.lookup('gcode_macro ' + name)
        # Load only before motion. Do not change the offset under an active T1.
        keys = ['left_nozzle_adjust_' + a for a in 'xyz']
        if not all(k in self.macro.variables for k in keys):
            raise self.printer.config_error('Expected FFCP2 left_nozzle_adjust variables')
        if self.saved[0] is not None:
            self.macro.variables = dict(self.macro.variables, **dict(zip(keys, self.saved)))
        self.connected = True

    def clear(self, *args):
        self.phase = 'idle'
        self.automatic = False
        self.safe = None
        self.test = 0
        self.last = None
        self.xy = []
        self.contacts = []
        self.result = None

    def tool(self, now):
        dc = self.dc.get_status(now)
        ext = self.head.get_status(now)['extruder']
        for t in (0, 1):
            if (dc.get('carriage_%d' % t) == 'PRIMARY'
                    and dc.get('carriage_%d' % (1-t)) == 'INACTIVE'
                    and ext == ('extruder1' if t else 'extruder')):
                return t
        return -1

    def get_status(self, eventtime):
        # Moonraker can subscribe before klippy:connect during MCU restarts.
        # Keep motion controls unavailable until the carriages and macro exist.
        return dict(phase=self.phase, tool=self.tool(eventtime) if self.connected else -1,
                    stations=self.stations, automatic=self.automatic,
                    approach_speed=self.approach_speed, slow_distance=self.slow_distance,
                    level_points=self.level_points,
                    clearance=self.safe, test=self.test, pressed=self.last,
                    camera=list(self.xy), contacts=list(self.contacts),
                    result=self.result, max_travel=self.depth,
                    current=[self.macro.variables['left_nozzle_adjust_' + a]
                             for a in 'xyz'] if self.connected else list(self.saved))

    def pressed(self):
        self.last = bool(self.switch.query_endstop(self.head.get_last_move_time()))
        return self.last

    def query(self, gcmd):
        pressed = self.pressed()
        if self.phase == 'test':
            if pressed == (False, True, False)[self.test]:
                self.test += 1
            if self.test == 3:
                self.phase = 'ready' if self.automatic else 'xy0'
        gcmd.respond_info('CXC %s | %s' % ('TRIGGERED' if pressed else 'open',
                                           self.phase))

    def guard(self, gcmd):
        self.head.wait_moves()
        now = self.clock()
        for obj, key, blocked in [('print_stats', 'state', ('printing', 'paused')),
                                  ('pause_resume', 'is_paused', (True,)),
                                  ('virtual_sdcard', 'is_active', (True,))]:
            module = self.lookup(obj, None)
            if module and module.get_status(now).get(key) in blocked:
                self.clear()
                raise gcmd.error('Finish the print before calibration')
        status = self.head.get_status(now)
        if set(status['homed_axes']) != set('xyz') or self.tool(now) < 0:
            self.clear()
            raise gcmd.error('Home XYZ and use independent carriages (no COPY/MIRROR)')
        mesh = self.lookup('bed_mesh', None)
        if mesh and any(mesh.get_status(now).get('mesh_matrix') or []):
            raise gcmd.error('Clear bed mesh first')
        return self.tool(now), self.head.get_position()[:3]

    def level(self, gcmd):
        # Use Klipper's existing points and raw bed coordinates. This is a
        # positioning command, never a probe and never an implicit home.
        if self.phase != 'idle':
            raise gcmd.error('Finish or discard Axiscope calibration first')
        t, p = self.guard(gcmd)
        if t != 0:
            raise gcmd.error('Select T0 for bed leveling')
        if self.lookup('bed_screws').get_status(self.clock()).get('is_active'):
            raise gcmd.error('Finish BED_SCREWS_ADJUST before individual moves')
        index = gcmd.get_int('POINT', minval=0, maxval=len(self.level_points))
        status = self.head.get_status(self.clock())
        lo, hi = status['axis_minimum'], status['axis_maximum']
        if not lo[2] <= self.level_clearance <= hi[2]:
            raise gcmd.error('Invalid bed leveling travel height')
        if index:
            if gcmd.get_int('CLEAR', 0) != 1 or self.pressed():
                raise gcmd.error('Remove the CXC and confirm the bed is clear with CLEAR=1')
            point = self.level_points[index-1]
            x, y = point['x'], point['y']
            z = gcmd.get_float('Z', 1., minval=.1, maxval=1.)
            if not (lo[0] <= x <= hi[0] and lo[1] <= y <= hi[1]
                    and lo[2] <= z <= hi[2] and .1 <= z <= 1.):
                raise gcmd.error('Invalid bed screw target')
        if p[2] < self.level_clearance:
            self.head.manual_move([None, None, self.level_clearance], 4.)
            self.head.wait_moves()
        if not index:
            return
        if self.head.get_position()[2] < self.level_clearance - .001:
            raise gcmd.error('Check leveling clearance')
        self.head.manual_move([x, y, None], 25.)
        self.head.wait_moves()
        tool, here = self.guard(gcmd)
        if (tool or self.pressed() or abs(here[0]-x) > .001 or abs(here[1]-y) > .001):
            raise gcmd.error('Check bed screw position')
        self.head.manual_move([None, None, z], 2.)
        self.head.wait_moves()
        gcmd.respond_info('%s at Z%.3f mm' % (point['name'], z))

    def approach_move(self, target):
        from .homing import HomingMove
        move = HomingMove(self.printer, [(self.switch, 'probe')])
        # No hit is expected during the fast stage. Keep the endstop active
        # and propagate communications, shutdown and motion errors.
        return move.homing_move(target, self.approach_speed, probe_pos=True,
                                check_triggered=False)

    def approach(self, gcmd, open_z):
        target = self.head.get_position()
        transition = open_z + self.slow_distance
        if target[2] <= transition + .01:
            return
        if self.pressed():
            raise gcmd.error('CXC pressed before fast approach')
        target[2] = transition
        hit = self.approach_move(list(target))
        self.head.wait_moves()
        # Allow step rounding only. Fail on a short move even if the switch
        # has already bounced open. Never treat an early hit as a sample.
        if (not abs(hit[2]-transition) <= .01 or
                not abs(self.head.get_position()[2]-transition) <= .01
                or self.pressed()):
            raise gcmd.error('Early CXC trigger or incomplete fast approach')

    def probe(self, gcmd, p):
        # Return to the same start Z between taps. Never change XY or switch
        # carriage here. Use trigger coordinates, not multi-MCU halt position.
        target = self.head.get_position()
        # Automatic first tap starts at clearance with the switch armed
        # throughout descent. Only a hit in the measured window is accepted.
        target[2] = p[2] - self.depth
        if target[2] < self.head.get_status(self.clock())['axis_minimum'][2]:
            raise gcmd.error('Probe travel would exceed the Z limit')
        if self.contacts:
            for i in (0, 1):
                predicted = self.contacts[0][i] + self.xy[1][i] - self.xy[0][i]
                if abs(p[i] - predicted) > 0.6:
                    raise gcmd.error('Recenter T1 over the same CXC switch location')
        readings = []
        try:
            if self.automatic:
                self.approach(gcmd, p[2])
            for _ in range(2):
                if self.pressed():
                    raise gcmd.error('CXC already triggered. Check clearance and wiring')
                hit = self.lookup('homing').probing_move(self.switch, list(target),
                                                        self.speed)
                if not target[2] <= hit[2] < p[2]:
                    raise gcmd.error('Unexpected Z trigger position. Inspect CXC height')
                self.head.manual_move([None, None, p[2]], 2.)
                self.head.wait_moves()
                if self.pressed():
                    raise gcmd.error('CXC did not release')
                readings.append(hit[2])
            if abs(readings[1] - readings[0]) > 0.03:
                raise gcmd.error('CXC readings differ by more than 0.03 mm')
        except Exception:
            self.clear()
            raise
        self.contacts.append(p[:2] + [sum(readings) / 2.])

    def check_targets(self, gcmd, positions):
        status = self.head.get_status(self.clock())
        lo, hi = status['axis_minimum'], status['axis_maximum']
        for x, y, z in positions:
            if not (self.xmin <= x <= self.xmax and lo[0] <= x <= hi[0]
                    and lo[1] <= y <= hi[1] and lo[2] <= z <= hi[2]):
                raise gcmd.error('CXC point outside shared FFCP2 travel: %s'
                                 % ([x, y, z],))
        if (self.stations['safe_z'] > hi[2] or
                self.stations['switch'][2] - self.depth < lo[2]):
            raise gcmd.error('CXC clearance or probe depth outside Z travel')

    def check_auto(self, gcmd):
        screws = self.lookup('bed_screws', None)
        if screws and screws.get_status(self.clock()).get('is_active'):
            raise gcmd.error('Finish BED_SCREWS_ADJUST first')
        if self.macro.variables.get('wipe_on_activate'):
            raise gcmd.error('Disable wipe_on_activate before calibration')
        if self.stations['auto_save']:
            self.check_pending(gcmd)

    def travel(self, gcmd, dest, point=None):
        # Klipper manual_move uses raw coordinates (independent of G92 and
        # SET_GCODE_OFFSET). Let the FFCP2 macros park and swap carriages.
        t, p = self.guard(gcmd)
        self.check_auto(gcmd)
        if point is not None:
            self.check_targets(gcmd, [point])
        if p[2] < self.safe:
            self.head.manual_move([None, None, self.safe], 4.)
        self.at_clearance(gcmd, t)
        if t != dest:
            self.gcode.run_script_from_command('T%d' % dest)
            self.at_clearance(gcmd, dest)
        if point is not None:
            self.head.manual_move([point[0], point[1], None], 25.)
            self.at_clearance(gcmd, dest)
            actual = self.head.get_position()
            if any(abs(actual[i]-point[i]) > .001 for i in (0, 1)):
                raise gcmd.error('Did not reach CXC station')

    def at_clearance(self, gcmd, expected):
        t, p = self.guard(gcmd)
        if (not self.automatic or t != expected or p[2] < self.safe - .001
                or self.pressed()):
            raise gcmd.error('Check carriage, clearance and CXC switch')

    def move_camera(self, gcmd, t):
        point = list(self.stations['camera'])
        if t:
            for i, a in enumerate('xy'):
                point[i] = self.xy[0][i] + self.macro.variables['left_nozzle_adjust_' + a]
        self.travel(gcmd, t, point)
        if abs(self.head.get_position()[2] - point[2]) > .001:
            self.head.manual_move([None, None, point[2]], 2.)
            self.head.wait_moves()
        self.phase = 'xy%d' % t

    def align(self, gcmd, t, p):
        camera = self.stations['camera']
        origin = self.xy[0] if t else camera
        if (abs(p[2] - camera[2]) > .001 or self.pressed() or
                any(abs(p[i] - origin[i]) > (5. if t else .6) for i in (0, 1))):
            raise gcmd.error('Check camera coordinates, nozzle alignment and height')
        self.check_targets(gcmd, [p])
        self.xy.append(p)
        if not t:
            self.move_camera(gcmd, 1)
            return
        # Both camera measurements must be complete before either Z tap.
        # Shift the T1 target by the NEW measured delta exactly once.
        right = self.stations['switch']
        left = list(right)
        for i in (0, 1):
            left[i] += self.xy[1][i] - self.xy[0][i]
        self.check_targets(gcmd, [right, left])
        for tool, point in enumerate((right, left)):
            self.phase = 'z%d' % tool
            self.travel(gcmd, tool, point)
            self.probe(gcmd, point)
        self.travel(gcmd, 0)
        self.finish(gcmd)
        if self.stations['auto_save']:
            self.save(gcmd)

    def finish(self, gcmd):
        delta = [self.xy[1][i]-self.xy[0][i] for i in (0, 1)]
        delta.append(self.contacts[1][2]-self.contacts[0][2])
        if not self.valid(delta):
            self.clear()
            raise gcmd.error('Offsets exceed XY +/-5 or Z +/-1 mm')
        self.result = [round(v, 5) for v in delta]
        self.phase = 'review'
        gcmd.respond_info('Proposed T1 offsets XYZ (mm): %s' % self.result)

    def check_pending(self, gcmd):
        cfg = self.lookup('configfile')
        if cfg.get_status(self.clock())['save_config_pending']:
            raise gcmd.error('Other SAVE_CONFIG changes pending. Resolve them first')
        return cfg

    def save(self, gcmd):
        t, p = self.guard(gcmd)
        if (self.phase != 'review' or t or p[2] < self.safe - .001
                or self.pressed() or not self.result or not self.valid(self.result)):
            raise gcmd.error('Raise to clearance and select T0 before saving')
        cfg = self.check_pending(gcmd)
        for a, value in zip('xyz', self.result):
            cfg.set('axiscope_idex', 'left_' + a, '%.5f' % value)
        self.gcode.run_script_from_command('SAVE_CONFIG')

    def command(self, gcmd):
        action = gcmd.get('ACTION', 'STATUS').upper()
        if action == 'DISCARD':
            self.clear()
            return
        if action == 'STATUS':
            gcmd.respond_info(str(self.get_status(self.clock())))
            return
        t, p = self.guard(gcmd)
        if action == 'POSITION':
            gcmd.respond_info('Raw T%d XYZ (mm): %.4f %.4f %.4f' % ((t,) + tuple(p)))
            return
        if action == 'BEGIN':
            if t or gcmd.get_int('CLEAR', 0) != 1 or p[2] <= 0:
                raise gcmd.error('Select T0 and confirm both nozzles clear the CXC with CLEAR=1')
            self.clear()
            auto = gcmd.get_int('AUTO', 0, minval=0, maxval=1)
            if auto:
                if not self.stations:
                    raise gcmd.error('Configure camera, switch and safe_z in cxc.cfg')
                if p[2] < self.stations['safe_z']:
                    raise gcmd.error('Raise Z to at least safe_z before starting')
                self.check_targets(gcmd, [self.stations['camera'], self.stations['switch']])
                self.check_auto(gcmd)
                self.automatic = True
            self.phase = 'test'
            self.safe = self.stations['safe_z'] if auto else p[2]
        elif self.safe is None:
            raise gcmd.error('Start a new calibration')
        elif self.automatic and action in ('CAMERA', 'ALIGN'):
            if action == 'CAMERA':
                if self.phase != 'ready' or t != 0 or p[2] < self.safe:
                    raise gcmd.error('Finish the switch test with T0 at clearance')
            elif self.phase != 'xy%d' % t or gcmd.get_int('T', -1) != t:
                raise gcmd.error('Wrong nozzle or stale capture')
            try:
                self.check_auto(gcmd)
                if action == 'CAMERA':
                    self.move_camera(gcmd, 0)
                else:
                    self.align(gcmd, t, p)
            except Exception:
                self.clear()
                raise
        elif self.automatic and action not in ('RAISE', 'JOG', 'SAVE'):
            raise gcmd.error('Use the configured camera workflow or discard')
        elif action == 'RAISE':
            # No XY travel, tool change or downward movement.
            if p[2] < self.safe:
                self.head.manual_move([None, None, self.safe], 4.)
                self.head.wait_moves()
        elif action == 'JOG':
            axis = gcmd.get('AXIS').lower()
            d = gcmd.get_float('D')
            if axis not in ('x', 'y', 'z') or not math.isfinite(d) or not 0 < abs(d) <= 10:
                raise gcmd.error('Choose one axis and a jog up to 10 mm')
            if self.automatic:
                if (self.phase != 'xy%d' % t or axis == 'z' or abs(d) > 1.
                        or abs(p[2]-self.stations['camera'][2]) > .001):
                    raise gcmd.error('Use fine XY steps at camera height')
                point = list(p)
                i = 'xy'.index(axis)
                point[i] += d
                self.check_targets(gcmd, [point])
                origin = self.xy[0] if t else self.stations['camera']
                if abs(point[i] - origin[i]) > (5. if t else .6):
                    raise gcmd.error('Jog outside camera alignment window')
            if axis != 'z' and p[2] < self.safe - 0.001 and abs(d) > 1:
                raise gcmd.error('Raise to recorded clearance for large XY moves')
            if axis == 'z' and d < -1 and p[2]+d < self.safe - 0.001:
                raise gcmd.error('Use small steps below clearance')
            if (axis != 'z' or d < 0) and self.pressed():
                raise gcmd.error('CXC pressed. Only Z+ allowed')
            i = 'xyz'.index(axis)
            dest = [None]*3
            dest[i] = p[i] + d
            self.head.manual_move(dest, 2. if i == 2 else 20.)
            self.head.wait_moves()
        elif action == 'SELECT':
            dest = gcmd.get_int('T', minval=0, maxval=1)
            if p[2] < self.safe - 0.001 or self.pressed():
                raise gcmd.error('Raise to clearance and release switch before parking')
            if self.macro.variables.get('wipe_on_activate'):
                raise gcmd.error('Disable wipe_on_activate before calibration')
            if t != dest:
                self.gcode.run_script_from_command('T%d' % dest)
                self.head.wait_moves()
        elif action == 'CAPTURE' and self.phase == 'xy%d' % t:
            if p[2] > self.safe:
                raise gcmd.error('Camera height exceeds recorded travel clearance')
            if self.pressed():
                raise gcmd.error('Release the switch first')
            if t and (abs(p[2]-self.xy[0][2]) > 0.1 or
                      any(abs(p[i]-self.xy[0][i]) > 5. for i in (0, 1))):
                raise gcmd.error('Use the same crosshair and raw camera Z as T0')
            self.xy.append(p)
            self.phase = 'z%d' % t
        elif action == 'PROBE' and self.phase == 'z%d' % t:
            if gcmd.get_int('T') != t or gcmd.get_int('CENTERED', 0) != 1:
                raise gcmd.error('Confirm the selected nozzle is above the switch')
            if p[2] >= self.safe:
                raise gcmd.error('Start below clearance, just above the switch')
            self.probe(gcmd, p)
            if t:
                self.finish(gcmd)
            else:
                self.phase = 'xy1'
        elif action == 'SAVE' and self.phase == 'review':
            if gcmd.get_int('CONFIRM', 0) != 1:
                raise gcmd.error('Review offsets and use CONFIRM=1')
            self.save(gcmd)
        else:
            raise gcmd.error('Invalid step for T%d in %s' % (t, self.phase))
        gcmd.respond_info('Axiscope: %s' % self.phase)


def load_config(config):
    return AxiscopeIDEX(config)
