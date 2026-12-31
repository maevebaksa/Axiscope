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
        self.saved = [config.getfloat('left_' + a, None) for a in 'xyz']
        if any(v is not None for v in self.saved) and not self.valid(self.saved):
            raise config.error('Invalid saved FFCP2 offsets')
        self.clear()
        self.printer.register_event_handler('klippy:mcu_identify', self.identify)
        self.printer.register_event_handler('klippy:connect', self.connect)
        for event in ('homing:home_rails_begin', 'stepper_enable:motor_off',
                      'virtual_sdcard:reset_file'):
            self.printer.register_event_handler(event, self.clear)
        self.gcode.register_command('AXISCOPE_IDEX', self.command,
                                    desc='FFCP2 manual camera + CXC Z calibration')
        self.gcode.register_command('CXC_STATUS', self.query,
                                    desc='Read the CXC V2 Z switch')

    @staticmethod
    def valid(values):
        return all(v is not None and math.isfinite(v) and abs(v) <= limit
                   for v, limit in zip(values, (5., 5., 1.)))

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

    def clear(self, *args):
        self.phase = 'idle'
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
        return dict(phase=self.phase, tool=self.tool(eventtime),
                    clearance=self.safe, test=self.test, pressed=self.last,
                    camera=list(self.xy), contacts=list(self.contacts),
                    result=self.result, max_travel=self.depth,
                    current=[self.macro.variables['left_nozzle_adjust_' + a]
                             for a in 'xyz'])

    def pressed(self):
        self.last = bool(self.switch.query_endstop(self.head.get_last_move_time()))
        return self.last

    def query(self, gcmd):
        pressed = self.pressed()
        if self.phase == 'test':
            if pressed == (False, True, False)[self.test]:
                self.test += 1
            if self.test == 3:
                self.phase = 'xy0'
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

    def probe(self, gcmd, p):
        # Return to the same start Z between taps. Never change XY or switch
        # carriage here. Use trigger coordinates, not multi-MCU halt position.
        target = self.head.get_position()
        target[2] -= self.depth
        if target[2] < self.head.get_status(self.clock())['axis_minimum'][2]:
            raise gcmd.error('Probe travel would exceed the Z limit')
        if self.contacts:
            for i in (0, 1):
                predicted = self.contacts[0][i] + self.xy[1][i] - self.xy[0][i]
                if abs(p[i] - predicted) > 0.6:
                    raise gcmd.error('Recenter T1 over the same CXC switch location')
        readings = []
        try:
            for _ in range(2):
                if self.pressed():
                    raise gcmd.error('CXC already triggered. Check clearance and wiring')
                hit = self.lookup('homing').probing_move(self.switch, list(target),
                                                        self.speed)
                self.head.manual_move([None, None, p[2]], 2.)
                self.head.wait_moves()
                if self.pressed():
                    raise gcmd.error('CXC did not release')
                if not target[2] <= hit[2] < p[2]:
                    raise gcmd.error('Unexpected Z trigger position')
                readings.append(hit[2])
            if abs(readings[1] - readings[0]) > 0.03:
                raise gcmd.error('CXC readings differ by more than 0.03 mm')
        except Exception:
            self.clear()
            raise
        self.contacts.append(p[:2] + [sum(readings) / 2.])

    def command(self, gcmd):
        action = gcmd.get('ACTION', 'STATUS').upper()
        if action == 'DISCARD':
            self.clear()
            return
        if action == 'STATUS':
            gcmd.respond_info(str(self.get_status(self.clock())))
            return
        t, p = self.guard(gcmd)
        if action == 'BEGIN':
            if t or gcmd.get_int('CLEAR', 0) != 1 or p[2] <= 0:
                raise gcmd.error('Select T0 and confirm both nozzles clear the CXC with CLEAR=1')
            self.clear()
            self.phase = 'test'
            self.safe = p[2]
        elif self.safe is None:
            raise gcmd.error('Start a new calibration')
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
            self.phase = 'xy1' if not t else 'review'
            if t:
                delta = [self.xy[1][i]-self.xy[0][i] for i in (0, 1)]
                delta.append(self.contacts[1][2]-self.contacts[0][2])
                if not self.valid(delta):
                    self.clear()
                    raise gcmd.error('Offsets exceed XY +/-5 or Z +/-1 mm')
                self.result = [round(v, 5) for v in delta]
                gcmd.respond_info('Proposed T1 offsets XYZ (mm): %s' % self.result)
        elif action == 'SAVE' and self.phase == 'review':
            if t or p[2] < self.safe - 0.001 or self.pressed():
                raise gcmd.error('Raise to clearance and select T0 before saving')
            if gcmd.get_int('CONFIRM', 0) != 1:
                raise gcmd.error('Review offsets and use CONFIRM=1')
            cfg = self.lookup('configfile')
            if cfg.get_status(self.clock())['save_config_pending']:
                raise gcmd.error('Other SAVE_CONFIG changes pending. Resolve them first')
            for a, value in zip('xyz', self.result):
                cfg.set('axiscope_idex', 'left_' + a, '%.5f' % value)
            self.gcode.run_script_from_command('SAVE_CONFIG')
        else:
            raise gcmd.error('Invalid step for T%d in %s' % (t, self.phase))
        gcmd.respond_info('Axiscope: %s' % self.phase)


def load_config(config):
    return AxiscopeIDEX(config)
