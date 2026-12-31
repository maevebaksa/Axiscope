# FlashForge Creator Pro 2 · Axiscope IDEX

This mode is for the [FFCP2 macros](https://github.com/maevebaksa/ffcp2config) with T0 on the right and T1 on the left. The CXC V2 camera provides a crosshair. You center each nozzle and position it over the switch. Klipper measures Z with the switch and calculates all three corrections. The stock Z homing endstop stays in place. No SexBall, toolchanger plugin, extra service, firmware flash or port 3000.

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

With [Filament Sync 2.0.5 or newer](https://github.com/maevebaksa/Klipper-Filament-Sync#axiscope-calibration-through-octoeverywhere), open **Tool calibration** in the regular Mainsail sidebar. If you already installed this FFCP2 backend, you only need to update the Mainsail frontend. Hard-refresh the browser after the update. Mainsail selects the FFCP2 workflow for `[axiscope_idex]` and the SexBall workflow for `[axiscope]`. Only one backend should be configured per printer.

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

## First calibration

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
