"""Package only the required files and deploy using the local OpenSSH client."""
import argparse
import io
from pathlib import Path
import secrets
import subprocess
import tarfile

from monitor import read_streams

SOURCE = Path(__file__).resolve().parent
FILES = ("monitor.py", "install.py", "start.sh", "cctv-monitor.service", "streams.txt")


def package():
    streams = SOURCE / "RTSP Streams.txt"
    cameras = read_streams(streams)
    print("Camera order:", ", ".join(name for name, url in cameras), flush=True)
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        for name in FILES:
            path = streams if name == "streams.txt" else SOURCE / name
            content = path.read_text(encoding="utf-8-sig").encode("utf-8")
            if name.endswith(".py"):
                compile(content, name, "exec")
            info = tarfile.TarInfo(name)
            info.mode = 0o600
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return data.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="ashley@192.168.3.76")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="validate locally without connecting")
    group.add_argument("--rollback", action="store_true", help="restore the original Pi display")
    args = parser.parse_args()
    ssh = ["ssh", "-o", "ConnectTimeout=10"]
    if args.rollback:
        subprocess.run([*ssh, "-t", "--", args.host,
                        "sudo /usr/bin/python3 -I /opt/cctv-monitor/current/install.py --rollback"],
                       check=True)
        return
    payload = package()
    if args.check:
        print("Local package validated. No network connection attempted.")
        return
    stage = "/tmp/cctv-" + secrets.token_hex(16)
    upload = f"umask 077 && mkdir {stage} && cd {stage} && tar -xf -"
    subprocess.run([*ssh, "--", args.host, upload], input=payload, check=True)
    print("Uploaded to", stage, flush=True)
    cleanup = "rm -f -- " + " ".join(FILES) + f"; rmdir {stage}"
    command = (f"cd {stage} || exit 1; trap '{cleanup}' EXIT; "
               "sudo /usr/bin/python3 -I -u install.py")
    subprocess.run([*ssh, "-t", "--", args.host, command], check=True)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        raise SystemExit(f"SSH or installation failed (exit {exc.returncode})") from None
