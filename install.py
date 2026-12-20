"""Run on the Pi using sudo. Keep the prior boot configuration for rollback."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

SOURCE = Path(__file__).resolve().parent
ROOT = Path("/opt/cctv-monitor")
CURRENT = ROOT / "current"
ORIGINAL = ROOT / "original.json"
APP = "cctv-monitor.service"
UNIT = Path("/etc/systemd/system") / APP
OLD = "displaycameras.service"
DESKTOP = "display-manager.service"
STATUS = Path("/run/cctv-monitor/status/live.json")
ACCOUNT = "cctv-monitor"


def run(*args, **kwargs):
    subprocess.run(args, check=True, **kwargs)


def query(*args):
    return subprocess.run(args, text=True, capture_output=True).stdout.strip()


def ctl(*args):
    run("systemctl", *args)


def active(unit):
    return query("systemctl", "is-active", unit) in ("active", "activating", "reloading")


def capture():
    target = query("systemctl", "get-default")
    if not target.endswith(".target"):
        raise RuntimeError("Cannot identify current systemd boot target")
    return dict(target=target, desktop=active(DESKTOP), old=active(OLD),
                enabled=query("systemctl", "is-enabled", OLD))


def select_release(release):
    link = ROOT / "next"
    link.unlink(missing_ok=True)
    link.symlink_to(release)
    link.replace(CURRENT)
    shutil.copyfile(CURRENT / APP, UNIT)
    UNIT.chmod(0o644)
    ctl("daemon-reload")


def restore(state):
    if UNIT.exists():
        ctl("disable", "--now", APP)
    ctl("set-default", state["target"])
    if state["enabled"] == "enabled":
        ctl("enable", OLD)
    elif state["enabled"] == "enabled-runtime":
        ctl("enable", "--runtime", OLD)
    if state["desktop"]:
        ctl("start", DESKTOP)
    if state["old"]:
        ctl("start", OLD)
    print("Restored prior startup and display services")


def advancing(previous, current):
    return (current["size"] == [1920, 1080] and current["output"].startswith("HDMI")
            and len(current["cameras"]) == len(previous["cameras"]) == 5
            and current["time"] - previous["time"] >= 4
            and all(new["live"] and old["live"] and new["frames"] > old["frames"]
                    for old, new in zip(previous["cameras"], current["cameras"])))


def verify():
    start = time.monotonic()
    previous = None
    while time.monotonic() - start < 60:
        time.sleep(1)
        try:
            current = json.loads(STATUS.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            continue
        if current["time"] < start or time.monotonic() - current["time"] > 3:
            continue
        if not all(c["live"] for c in current["cameras"]):
            previous = None
        elif previous is None:
            previous = current
        elif advancing(previous, current) and active(APP):
            print(f'{current["output"]} at 1920x1080. All five video counters advanced.')
            return
    raise RuntimeError("No healthy five-camera HDMI output within 60 seconds")


def prepare():
    if not Path("/run/systemd/system").is_dir() or not shutil.which("apt-get"):
        raise RuntimeError("Requires Raspberry Pi OS or Debian with systemd and APT")
    screens = [p for p in Path("/sys/class/drm").glob("card*-HDMI-A-*")
               if (p / "status").read_text().strip() == "connected"]
    if len(screens) != 1 or "1920x1080" not in (screens[0] / "modes").read_text().splitlines():
        raise RuntimeError("Connect one powered HDMI display supporting 1920x1080")
    if (UNIT.exists() or UNIT.is_symlink()) and not ORIGINAL.exists():
        raise RuntimeError(f"Unmanaged unit already present at {UNIT}")
    run("apt-get", "update")
    run("apt-get", "install", "-y", "--no-install-recommends",
        "python3-av", "python3-sdl2", "python3-pil", "fonts-dejavu-core",
        "xserver-xorg-core", "xinit", "xauth", "x11-xserver-utils",
        "libsdl2-2.0-0", "libgl1-mesa-dri", "libglx-mesa0", "libgles2", "util-linux")
    if not query("getent", "passwd", ACCOUNT):
        run("useradd", "--system", "--user-group", "--no-create-home",
            "--home-dir", "/nonexistent", "--shell", "/usr/sbin/nologin", ACCOUNT)
    if query("getent", "group", "render"):
        run("usermod", "-aG", "render", ACCOUNT)
    ROOT.mkdir(mode=0o755, parents=True, exist_ok=True)
    release = Path(tempfile.mkdtemp(prefix="release-", dir=ROOT))
    try:
        for name in ("monitor.py", "start.sh", APP, "streams.txt", "install.py"):
            file = release / name
            shutil.copyfile(SOURCE / name, file)
            shutil.chown(file, user="root", group=ACCOUNT)
            file.chmod(0o640)
        release.chmod(0o755)
        print("Checking five live streams and the off-screen renderer before switching")
        run("runuser", "-u", ACCOUNT, "--", "env", "SDL_VIDEODRIVER=dummy",
            "SDL_RENDER_DRIVER=software", "/usr/bin/python3", "-I", "-u",
            str(release / "monitor.py"), "--probe", timeout=60)
    except BaseException:
        shutil.rmtree(release)
        raise
    return release


def install():
    release = prepare()
    prior = None
    if CURRENT.is_dir() and ORIGINAL.exists() and (
            active(APP) or query("systemctl", "is-enabled", APP) == "enabled"):
        prior = CURRENT.resolve()
    state = capture()
    if not prior:
        ORIGINAL.write_text(json.dumps(state) + "\n")
    try:
        if prior:
            ctl("stop", APP)
        select_release(release)
        if state["enabled"] in ("enabled", "enabled-runtime"):
            ctl("disable", OLD)
        if state["old"]:
            ctl("stop", OLD)
        if state["desktop"]:
            ctl("stop", DESKTOP)
        ctl("set-default", "multi-user.target")
        ctl("enable", "--now", APP)
        verify()
    except BaseException:
        print("Switch failed. Restoring previous display.")
        subprocess.run(["journalctl", "-u", APP, "-n", "35", "--no-pager"])
        if prior:
            ctl("stop", APP)
            select_release(prior)
            ctl("enable", "--now", APP)
        else:
            restore(state)
        raise
    print("Monitor installed and enabled for boot")


if __name__ == "__main__":
    if os.geteuid() != 0:
        sys.exit("Run with sudo")
    if sys.argv[1:] == ["--rollback"]:
        restore(json.loads(ORIGINAL.read_text()))
    elif sys.argv[1:]:
        sys.exit("Usage: install.py [--rollback]")
    else:
        install()
