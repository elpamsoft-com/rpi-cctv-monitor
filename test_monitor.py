"""Offline checks. No camera, HDMI, root or network access required."""
from contextlib import redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import MagicMock, patch, call

import deploy
import install
import monitor


class MonitorTests(unittest.TestCase):
    def test_private_package_and_config(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "RTSP Streams.txt"
            path.write_text("".join(f'#Door {i}\n"rtsp://server/{i}"\n'
                                    for i in range(5)), encoding="utf-8-sig")
            self.assertEqual(monitor.read_streams(path)[3], ("Door 3", "rtsp://server/3"))
            for name in deploy.FILES[:-1]:
                (Path(folder) / name).write_bytes(b"# sample\r\n")
            with patch.object(deploy, "SOURCE", Path(folder)), redirect_stdout(StringIO()) as out:
                data = deploy.package()
            self.assertNotIn("rtsp://", out.getvalue())
            with tarfile.open(fileobj=BytesIO(data)) as files:
                self.assertEqual(files.getnames(), list(deploy.FILES))
                for item in files:
                    self.assertEqual(item.mode, 0o600)
                    self.assertNotIn(b"\r", files.extractfile(item).read())
            for bad in ["rtsp://server/one\n" * 5, "http://private/token", "rtsp://bad:xyz/"]:
                path.write_text(bad)
                with self.assertRaises(ValueError) as error:
                    monitor.read_streams(path)
                self.assertNotIn("://", str(error.exception))

    def test_layout(self):
        occupied = [0] * 1080
        for tile in monitor.TILES:
            x, y, w, h = tile
            self.assertEqual(monitor.fit(tile, 1920, 1080), tile)
            for line in range(y, y+h+52):
                self.assertEqual(occupied[line], x)
                occupied[line] += w
        self.assertEqual(occupied, [0]*76 + [1920]*1004)
        self.assertEqual(monitor.fit(monitor.TILES[0], 640, 480), (120, 76, 720, 540))

    def test_output(self):
        self.assertEqual(monitor.hdmi_output("HDMI-1 disconnected\nHDMI-2 connected primary"),
                         "HDMI-2")
        for invalid in ("HDMI-1 disconnected", "HDMI-1 connected x\nHDMI-2 connected x"):
            with self.assertRaises(RuntimeError):
                monitor.hdmi_output(invalid)

    def test_stale_video_hidden(self):
        camera = monitor.Camera("Test", "rtsp://server")
        camera.latest = (6, 100, "video")
        self.assertEqual(camera.snapshot(101), (6, "video"))
        self.assertEqual(camera.snapshot(106), (6, None))

    def test_reconnect_without_logging_url(self):
        camera = monitor.Camera("Front", "rtsp://private")
        av = MagicMock()
        source = MagicMock()
        source.__enter__.return_value = source
        av.open.side_effect = [OSError(camera.url), source]
        frame = MagicMock(width=640, height=360)
        frame.format.name = "yuv420p"
        packet = MagicMock()
        packet.decode.return_value = [frame]
        stop = MagicMock()
        stop.is_set.side_effect = [False, False, False, True]

        def packets(*args):
            yield packet
            self.assertEqual(camera.latest[0], 1)
            self.assertIs(camera.latest[2], frame)

        source.demux.side_effect = packets
        with patch.dict(sys.modules, av=av), redirect_stdout(StringIO()) as log:
            camera.read(stop)
        self.assertEqual(av.open.call_count, 2)
        self.assertNotIn(camera.url, log.getvalue())
        self.assertIn("connected", log.getvalue())


class InstallerTests(unittest.TestCase):
    def test_require_five_advancing_feeds(self):
        def report(t, n):
            return dict(output="HDMI-1", size=[1920, 1080], time=t,
                        cameras=[dict(live=True, frames=n) for _ in range(5)])
        old = report(10, 25)
        new = report(15, 50)
        self.assertTrue(install.advancing(old, new))
        new["cameras"][4]["frames"] = 25
        self.assertFalse(install.advancing(old, new))
        self.assertFalse(install.advancing(old, dict(report(15, 50), size=[1280, 720])))

    def test_failed_probe_leaves_old_display(self):
        with patch.object(install, "prepare", side_effect=RuntimeError), patch.object(install, "ctl") as ctl:
            with self.assertRaises(RuntimeError):
                install.install()
            ctl.assert_not_called()

    def test_automatic_restore_on_failed_display(self):
        state = dict(target="graphical.target", desktop=True, old=True, enabled="enabled")
        with tempfile.TemporaryDirectory() as folder, patch.multiple(
                install, ROOT=Path(folder), CURRENT=Path(folder)/"current",
                ORIGINAL=Path(folder)/"original.json", UNIT=Path(folder),
                prepare=MagicMock(), capture=MagicMock(return_value=state),
                select_release=MagicMock(), verify=MagicMock(side_effect=RuntimeError),
                ctl=MagicMock()), patch.object(install.subprocess, "run"), redirect_stdout(StringIO()):
            with self.assertRaises(RuntimeError):
                install.install()
            install.ctl.assert_has_calls([
                call("disable", "--now", install.APP), call("set-default", state["target"]),
                call("enable", install.OLD), call("start", install.DESKTOP), call("start", install.OLD)
            ])


if __name__ == "__main__":
    unittest.main()
