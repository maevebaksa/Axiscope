# FlashForge Creator Pro 2 · Axiscope IDEX

This mode is for the [FFCP2 macros](https://github.com/maevebaksa/ffcp2config) with T0 on the right and T1 on the left. The CXC V2 camera provides a crosshair. Configure automatic travel and fine center each nozzle using the live camera. Manual travel remains available. Klipper measures Z with the switch and calculates all three corrections. The stock Z homing endstop stays in place. No SexBall, toolchanger plugin, extra service, firmware flash or port 3000.

## Install

Use the normal printer account while idle with heaters off. Leave the CXC off the bed for homing. The Pi must run the Klipper Linux MCU. The installer uses the existing [mcu rpi] or adds it if /tmp/klipper_host_mcu exists. It reads your Klipper config with its includes, backs up changed files under ~/axiscope-backups, creates or migrates cxc.cfg, and links the module and web page. The previous CXC monitor is replaced since only one component can own GPIO27. Do not add [axiscope], a second Z probe or a second cxc.cfg include.

```bash
cd ~ && git clone https://github.com/maevebaksa/Axiscope.git axiscope-ffcp2 &&
cd axiscope-ffcp2 && python3 install-ffcp2.py --dry-run &&
python3 install-ffcp2.py && sudo systemctl restart klipper
```

If the checkout already exists, update while idle with

```bash
cd ~/axiscope-ffcp2 && git pull --ff-only &&
python3 install-ffcp2.py && sudo systemctl restart klipper
```

### Mainsail Tool calibration

With [Filament Sync 2.0.7 or newer](https://github.com/maevebaksa/Klipper-Filament-Sync#axiscope-calibration-through-octoeverywhere), open **Tool calibration** in the regular Mainsail sidebar. For configured travel, update both the backend and Mainsail. Hard-refresh the browser after the update. Mainsail selects the FFCP2 workflow for `[axiscope_idex]` and the SexBall workflow for `[axiscope]`. Only one backend should be configured per printer.

Add your CXC as an enabled camera under **Settings → Webcams** and select it before recording clearance. Use the same Mainsail address through OctoEverywhere and a relative camera stream URL. The controls and commands use the existing Moonraker connection. Keep the Axiscope checkout in place for Klipper.

The standalone **/axiscope-idex.html** page remains a local fallback for older frontends. Rerun the installer if a Mainsail update removed that link. Use only one calibration interface during a session.

## Camera and wiring

Keep the CXC connected over USB for power and video. Power down before changing the auxiliary wiring. These settings match the existing FFCP2 cxc.cfg on gpiochip0.

| Lead | Pi physical pin | Use |
| --- | --- | --- |
| Green | 13, GPIO27 | Active-low CXC switch, !rpi:gpio27 |
| White | 11, GPIO17 | LED control, rpi:gpio17 |
| Black | 14 | Ground |

Leave Pi power pins disconnected. The [Ember CXC V2](https://www.emberprototypes.com/products/cxc) provides its own pull-ups. See [Klipper multi-MCU probing](https://www.klipper3d.org/Multi_MCU_Homing.html) for communication and overtravel considerations.

The standalone fallback defaults to the second MJPEG camera at /webcam2/?action=stream. Select the correct camera before starting. If Crowsnest already streams the CXC, skip setup. Otherwise run `ls -l /dev/v4l/by-id/` and identify the CXC video-index0 path. For the original FFCP2 setup with the Pi camera on port 8080 and 8081 unused, add this section once to ~/printer_data/config/crowsnest.conf using the actual USB device and a supported video mode.

```ini
[cam CXC]
mode: ustreamer
port: 8081
device: /dev/v4l/by-id/REPLACE-WITH-CXC-video-index0
resolution: 640x480
max_fps: 15
```

Run `sudo systemctl restart crowsnest` and verify the live image. The installer leaves Crowsnest unchanged.

## Configured travel, XY first and automatic Z

On an existing FFCP2 with the custom Mainsail 2.20 frontend, run this as the printer user with Klipper ready, the printer idle and heaters off.

```bash
cd ~/axiscope-ffcp2 && git pull --ff-only &&
python3 update-ffcp2.py && sudo systemctl restart klipper
```

The updater checks the local Moonraker state, verifies the frontend archive against the release checksum, backs up the web directory before upgrading, preserves config.json and adds a commented template to an existing cxc.cfg. It leaves a current or newer custom 2.20 frontend in place. The separate Filament Sync daemon needs no change. Refresh Mainsail after the update.

### Measure the fixture once

1. Home with the CXC removed. Select T0 (right), use independent mode and clear any bed mesh. Keep both nozzles clean and cold. Raise Z before fitting the CXC in a repeatable mount reachable by both tools. Check the clearance of both nozzles over the device, cables and parking paths.
2. Use the Mainsail motion controls and small steps. **Jogging and camera approach do not stop on switch contact.** At each point use `AXISCOPE_IDEX ACTION=POSITION` in the console to read raw T0 coordinates. Record safe travel Z, then the camera center at a noncontact focus height safe for **both** nozzles, then the center of the switch with a small visible gap. Raise to clearance before any cross travel. Use `CXC_STATUS` to check the switch is open.
3. In `~/printer_data/config/cxc.cfg` find the existing `[axiscope_idex]` section. Replace the commented fields below with measured numbers in mm and uncomment them together. Do not copy placeholders into an active config.

```ini
# camera_x: <T0 at crosshair>
# camera_y: <T0 at crosshair>
# camera_z: <noncontact focus height>
# switch_x: <T0 centered on button>
# switch_y: <T0 centered on button>
# switch_z: <open height just above button>
# safe_z: <clearance for travel and parking>
# auto_save: True
```

- Both switch trigger positions must lie from `switch_z - max_travel` up to but below `switch_z`. The default window is 0.8 mm. This is a raw Z window for both tools. Both stages monitor the switch. The first descent uses `approach_speed: 4.0` mm/s down to `switch_z + slow_distance` (default 4 mm above switch_z), then `speed: 0.4` mm/s through the measurement window. The second tap uses only the slow speed. A trigger above the window aborts. The second tap starts at switch_z. Never use a measured pressed position as switch_z.
- safe_z may equal camera_z when that height clears both parking paths. It must still be at least 1 mm above switch_z. The actual fixture and cables may require more clearance. Both X targets must fit the shared range including the carriage safe distance. Corrected targets are checked again before probing.
- Omit the coordinates and leave auto_save off for the original manual workflow. Set all seven and use `auto_save: False` to review before saving. Leave left_x, left_y and left_z out of cxc.cfg. They belong to Klipper's SAVE_CONFIG block.

### Run

Remove the CXC before restarting and homing. Home XYZ, select T0, raise to at least safe_z and reinstall the CXC at the measured position. Confirm all paths are clear. Open **Tool calibration → Use configured positions**. Check the displayed coordinates and save mode.

1. Read the switch open, pressed by hand and open again. A status read never initiates motion. Clear your hands and choose **Move T0 to camera**.
2. Fine center T0 on the crosshair with XY jogs. **Capture T0 and move T1** raises to clearance, parks T0 and places T1 at the same focus Z using its existing XY correction as a starting point. T0 must be within 0.6 mm per axis of the configured camera. Remeasure the fixture if it has shifted.
3. Fine center T1. **Capture T1 and probe both** confirms the two XY measurements and starts the rest of the sequence. Klipper raises and parks between tools, probes T0 twice, then probes T1 twice using the newly measured XY delta at the same switch. No browser motion loop is involved. Closing the page does not stop Klipper. Stay with the machine.
4. After the final lift and return to T0, auto_save writes all three valid offsets and restarts Klipper. With auto_save off, review and save manually. Remove the CXC before rehoming. Check the resulting T1 offsets and verify first layers with both nozzles.

A missed or early trigger, failure to release, tap mismatch over 0.03 mm, invalid offset or pending config change prevents automatic saving. Inspect the carriage and switch before moving after a failure. Never resume an interrupted calibration from a guessed position. Discard and repeat. For Pi MCU probes, allow for [multi-MCU stopping distance](https://www.klipper3d.org/Multi_MCU_Homing.html).

## Move to individual bed screws

Remove the CXC and clear the bed before homing XYZ. Use independent T0, with
mesh compensation off and no calibration or print in progress. From the idle
**Tool calibration** page, choose **Bed leveling · T0**. Start at 1 mm and
verify the actual clearance before selecting a smaller raw Z (0.2 or 0.1 mm).
The tool rises to at least 5 mm before XY travel, then lowers without probing.
Adjust the screws by hand. The virtual center is a reference. Use **Lift clear**
when done. Individual moves do not start Klipper's BED_SCREWS_ADJUST session.

The console equivalent is `FFCP2_LEVEL POINT=2 CLEAR=1 Z=1`. The point number
comes from [bed_screws] in the printer config. The FFCP2 defaults are 1 for
virtual center, 2 for center front, 3 for left back, and 4 for right back.
`FFCP2_LEVEL POINT=0` lifts without moving XY or lowering the nozzle.

## Manual calibration with no positions configured

1. With the device off the bed, home XYZ as usual and leave T0 active. Disable COPY, MIRROR, wipe-on-activation and any bed mesh. Use clean, cold nozzles. Verify both nozzles have clearance over the entire device, cable and path before placing it on the bed. Secure it within reach of both nozzles. Record that travel height on the page.
2. Follow the switch test. Read it released, held by hand, then released. Expect open, TRIGGERED, open. You can also query it in the console with `CXC_STATUS`. Remove your hands before any moves. If the sequence fails, stop and check the wiring.
3. Jog T0 to the camera at clearance, lower cautiously, center the nozzle on the crosshair without touching and capture. **Ordinary jog moves have no switch stop.** Keep both nozzles in view. A turn of the mouse wheel or changing the step selector does not command a move.
4. Use **Raise to clearance** before moving across to the switch. Center T0 over the switch and approach to a small visible gap. The switch must still be open and able to trigger within 0.8 mm of downward motion. Press **Probe T0 twice** only after verifying alignment. The two taps run at 0.4 mm/s and return to their starting Z after each successful contact. The module rejects readings differing by more than 0.03 mm. On probe failure stop and inspect the nozzle position before retreating. There is no automatic retry after a failed tap.
5. Raise to clearance and select T1. The printer parks T0 using its own macro. Repeat the camera step at the same raw Z, then the switch step at the same physical point. Keep the device fixed throughout.
6. Raise to clearance, select T0 and review. Discard leaves current offsets untouched. Save writes only the new left_x, left_y and left_z values in the [axiscope_idex] part of Klipper's SAVE_CONFIG block and restarts Klipper. Remove the CXC before rehoming. Check the first layer and clearance of each nozzle before an unattended print.

The calculation is raw T1 minus raw T0 for each camera XY coordinate and mean Z trigger height. This replaces existing corrections rather than adding them a second time. At connection the module initializes _FFCP2_CONFIG's left_nozzle_adjust_x/y/z variables from the saved values. SET_LEFT_ADJUSTMENTS handles application and reversal as usual. To revert, restore the printer.cfg backup created by Klipper before the calibration save, or restore your prior configuration and restart. Remove the CXC before homing. Rehoming, motor-off and Klipper restart clear pending measurements.

## Checks

```bash
KLIPPY_DIR=~/klipper/klippy python3 tests/test_ffcp2_idex.py -v
node tests/ffcp2-ui.js
```

The tests use simulated hardware and a simulated Moonraker interface. Node is only used for testing. Verify the physical trigger, clearances and travel on each machine.
