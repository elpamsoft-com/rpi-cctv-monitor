# Raspberry Pi 5 CCTV monitor

This project displays five RTSP feeds on one 1920 × 1080 HDMI screen. The first two feeds in `RTSP Streams.txt` get the larger tiles. Each tile keeps the camera's aspect ratio. The remaining space holds the camera names, connection indicators and Pi clock.

| Position | Camera | Video area |
| --- | --- | --- |
| Top left | Front Door | 960 × 540 |
| Top right | Driveway | 960 × 540 |
| Bottom left | SouthWest | 640 × 360 |
| Bottom centre | Patio | 640 × 360 |
| Bottom right | Backyard | 640 × 360 |

## Deploy from Windows

Use a computer with Python 3.10 or newer, OpenSSH and network access to the Pi. The installer targets Raspberry Pi OS Bookworm or Trixie with systemd, the standard KMS display driver, APT access and a sudo-capable SSH account. Power on and connect **one** 1080p-capable HDMI screen before deploying. Save any work in the Pi desktop first. The switch stops the local graphical session and makes the camera display start at boot.

In PowerShell, run

```powershell
Set-Location 'C:\Users\Ashley\source\repos\rpi-cctv-monitor'
python .\deploy.py --check
python .\deploy.py
```

The first command after changing directory checks the five URLs and builds the upload in memory. The second uses SSH to reach `ashley@192.168.3.76`. Verify the Pi's SSH host key on first use. Enter the temporary password when prompted. Upload and installation use separate SSH connections, and sudo may prompt again. No password is saved by the scripts. Rotate the temporary password after setup.

For a different address, use `python .\deploy.py --host ashley@NEW_ADDRESS`. Keep the terminal connected until installation or automatic recovery finishes. No reboot is needed for the initial switch.

## What the installer checks and changes

1. It uploads only the monitor, installer, X startup script, service unit and private stream list to a randomly named, owner-only staging directory. The installer checks the HDMI connector and resolution, installs the Debian packages listed in `install.py` and creates the unprivileged `cctv-monitor` service account.
2. It opens all five feeds over RTSP/TCP using PyAV and FFmpeg. Each must deliver at least three decoded frames, and SDL must render a 1080p frame off-screen. The old display stays running during this check. The recorder needs enough connections for the existing display and the test feeds at the same time.
3. It saves the boot target and service states in `/opt/cctv-monitor/original.json`. It stops and disables `displaycameras.service` if active and enabled, preserving `/etc/systemd/system/displaycameras.service`. It stops the desktop display manager if running and sets the boot target to `multi-user.target`.
4. It enables `cctv-monitor.service`, which starts a dedicated X server on VT8, display `:1`, with screen blanking disabled. The video client runs as `cctv-monitor` and selects 1920 × 1080 on the connected HDMI output.
5. It checks the renderer size and compares decoded frame counts reported after presentation at least four seconds apart. All five must advance within 60 seconds. On failure it attempts to restore the original display or the prior monitor release. A successful deployment prints **All five video counters advanced**. Check the physical screen for correct camera order, motion and delay.

## Changing feeds

Keep `RTSP Streams.txt` beside `deploy.py`. Use five unique URLs, each optionally preceded by a short name on a line starting with `#`. Blank lines and double quotes around addresses are accepted. For example, one entry looks like this.

```text
#Front Door
"rtsp://recorder.example:7447/example-stream"
```

Reorder whole entries to move cameras. Run `python .\deploy.py` again to apply changes. The original list is ignored by Git. Treat the URLs as private access credentials. Each installed release keeps its own copy in `/opt/cctv-monitor/release-*/streams.txt` with mode 0640 and group `cctv-monitor`. The active release is linked at `/opt/cctv-monitor/current`. Rollback preserves the installed packages, account and release files.

## Operation and troubleshooting

From Windows, connect using `ssh ashley@192.168.3.76`. On the Pi, use

```sh
systemctl is-enabled cctv-monitor.service
systemctl status cctv-monitor.service --no-pager
sudo journalctl -u cctv-monitor.service -b -n 60 --no-pager
watch -n 2 cat /run/cctv-monitor/status/live.json
```

Press Ctrl+C to leave `watch`. The file updates approximately once a second. Check for size `[1920, 1080]`, five true live flags and increasing frame counts. The time field uses seconds since boot. A stopped counter can indicate an interrupted stream. The app hides a frame after five seconds without an update and retries failed connections independently. The live indicator measures frame arrival. It cannot tell if the recorder keeps transmitting the same picture.

- **SSH fails before login.** Run `Test-NetConnection 192.168.3.76 -Port 22` in PowerShell from a machine with access to the Pi LAN. Confirm the Pi's address and SSH service. A local permission error can mean the calling environment blocks outbound connections.
- **Video check fails.** Check the named camera and its RTSP sharing settings, the recorder's connection limit and network access from the Pi. The camera addresses are omitted from normal status logs.
- **HDMI check fails.** Verify the display is powered on, only one HDMI cable is connected and `cat /sys/class/drm/card*-HDMI-A-*/modes` lists 1920x1080. After reconnecting a screen, run `sudo systemctl restart cctv-monitor.service`.
- **Video lags or the Pi runs hot.** Check `top` and `vcgencmd get_throttled`. This viewer uses software decoding and caps presentation at 20 frames per second. High-resolution inputs still require full decoding. Prefer lower-resolution recorder substreams, starting around 640 × 360 for the bottom row and 960 × 540 for the top row at 10–15 fps. The HDMI output remains 1080p. No audio is played and no footage is recorded.
- **Boot check.** When convenient, reboot the Pi and repeat the status checks. Confirm that all cameras return without a desktop login.

## Restore the original display

From the project directory in Windows PowerShell, run

```powershell
python .\deploy.py --rollback
```

Or run this directly on the Pi over SSH.

```sh
sudo /usr/bin/python3 -I /opt/cctv-monitor/current/install.py --rollback
```

This disables the new monitor, restores the saved boot target and reactivates the original services according to their saved states. Check `systemctl status displaycameras.service` if it was running before installation.

## Offline tests

Run `python -m unittest -v` in the project folder. These tests cover parsing, package contents, display geometry, connection recovery, stale frames, HDMI selection and installer rollback using simulated inputs. Only a deployment can check the actual feeds, Linux packages and connected HDMI screen.
