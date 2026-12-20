"""Five independent RTSP readers and one HDMI renderer. No recording or audio."""
import ctypes
from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

CONFIG = Path(__file__).with_name("streams.txt")
STATUS = Path("/run/cctv-monitor/status/live.json")
WIDTH, HEIGHT = 1920, 1080
TILES = [(0, 76, 960, 540), (960, 76, 960, 540),
         (0, 668, 640, 360), (640, 668, 640, 360), (1280, 668, 640, 360)]
STALE = 5
FPS = 20


def read_streams(path):
    cameras = []
    name = None
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        if line.startswith("#"):
            name = line[1:].strip()
            if not name or len(name) > 36 or "://" in name or not name.isprintable():
                raise ValueError(f"Check camera name on line {number}")
            continue
        url = line[1:-1] if line.startswith(('"', "'")) and line[-1] == line[0] else line
        try:
            parts = urlsplit(url)
            valid = (parts.scheme in ("rtsp", "rtsps") and parts.hostname
                     and parts.port != 0 and url.isprintable() and " " not in url
                     and '"' not in url)
        except ValueError:
            valid = False
        if not valid:
            raise ValueError(f"Check RTSP address on line {number}")
        cameras.append((name or f"Camera {len(cameras) + 1}", url))
        name = None
    if len(cameras) != 5 or len({u for _, u in cameras}) != 5 or name:
        raise ValueError("Expected exactly five different camera addresses")
    return cameras


def fit(tile, width, height):
    x, y, w, h = tile
    scale = min(w / width, h / height)
    dw, dh = round(width * scale), round(height * scale)
    return x + (w - dw) // 2, y + (h - dh) // 2, dw, dh


def hdmi_output(query):
    outputs = [line.split()[0] for line in query.splitlines()
               if " connected " in line and not line.startswith(" ")]
    if len(outputs) != 1 or not outputs[0].startswith("HDMI"):
        raise RuntimeError("Connect one HDMI screen to the Pi")
    return outputs[0]


def configure_display():
    output = hdmi_output(subprocess.check_output(["xrandr", "--query"], text=True))
    subprocess.run(["xrandr", "--output", output, "--primary", "--mode", "1920x1080"],
                   check=True)
    print(f"{output} configured for 1920x1080")
    return output


class Camera:
    def __init__(self, name, url):
        self.name, self.url = name, url
        # Atomically replace this tuple. Never queue old frames behind the display.
        self.latest = (0, 0, None)
        self.error = "Connecting"

    def read(self, stop):
        import av
        count = 0
        while not stop.is_set():
            try:
                with av.open(self.url, format="rtsp", timeout=(10.0, 6.0),
                             options={"rtsp_transport": "tcp", "allowed_media_types": "video",
                                      "analyzeduration": "1000000"}) as source:
                    video = source.streams.video[0]
                    video.codec_context.thread_count = 1
                    last = time.monotonic()
                    for packet in source.demux(video):
                        if stop.is_set():
                            return
                        if time.monotonic() - last > 10:
                            raise TimeoutError()
                        for frame in packet.decode():
                            if frame.format.name not in ("yuv420p", "yuvj420p"):
                                frame = frame.reformat(format="yuv420p")
                            if self.error:
                                print(f"{self.name} connected ({video.codec_context.name}, "
                                      f"{frame.width}x{frame.height})")
                            self.error = ""
                            count += 1
                            last = time.monotonic()
                            self.latest = count, last, frame
            except Exception as exc:
                # Exception text may contain credentials or a private stream path.
                if self.error != "Reconnecting":
                    print(f"{self.name} retrying ({type(exc).__name__})")
            self.error = "Reconnecting"
            self.latest = (count, 0, None)
            stop.wait(2)

    def snapshot(self, now):
        count, stamp, frame = self.latest
        if frame is None or now - stamp > STALE:
            return count, None
        return count, frame


def probe(cameras):
    deadline = time.monotonic() + 35
    first = [c.latest[0] for c in cameras]
    while time.monotonic() < deadline:
        snapshots = [c.snapshot(time.monotonic()) for c in cameras]
        if all(frame is not None and count >= start + 3
               for (count, frame), start in zip(snapshots, first)):
            display = Display(offscreen=True)
            display.render(cameras, snapshots)
            display.check_size()
            print("All five cameras decoded and rendered off-screen")
            return 0
        time.sleep(0.25)
    for cam, start in zip(cameras, first):
        count, frame = cam.snapshot(time.monotonic())
        if frame is None or count < start + 3:
            print(f"{cam.name} failed the video check")
    return 1


def checked(result):
    if (isinstance(result, int) and result < 0) or (not isinstance(result, int) and not result):
        raise RuntimeError(sdl.SDL_GetError().decode(errors="replace"))
    return result


class Display:
    def __init__(self, offscreen=False):
        from PIL import ImageFont
        checked(sdl.SDL_Init(sdl.SDL_INIT_VIDEO))
        sdl.SDL_SetHint(b"SDL_RENDER_SCALE_QUALITY", b"linear")
        sdl.SDL_ShowCursor(0)
        sdl.SDL_DisableScreenSaver()
        flags = 0 if offscreen else sdl.SDL_WINDOW_FULLSCREEN_DESKTOP
        self.window = checked(sdl.SDL_CreateWindow(b"CCTV", 0, 0, WIDTH, HEIGHT, flags))
        self.renderer = checked(sdl.SDL_CreateRenderer(self.window, -1, 0))
        info = sdl.SDL_RendererInfo()
        checked(sdl.SDL_GetRendererInfo(self.renderer, ctypes.byref(info)))
        print("SDL renderer", info.name.decode())
        self.font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 23)
        self.bold = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 25)
        self.textures = [None] * 5
        self.sizes = [None] * 5
        self.counts = [0] * 5
        self.banners = {}

    def check_size(self):
        w, h = ctypes.c_int(), ctypes.c_int()
        checked(sdl.SDL_GetRendererOutputSize(self.renderer, ctypes.byref(w), ctypes.byref(h)))
        if (w.value, h.value) != (WIDTH, HEIGHT):
            raise RuntimeError("Renderer output is not 1920x1080")

    def banner(self, rect, left, right="", live=None):
        from PIL import Image, ImageDraw
        x, y, w, h = rect
        key = left, right, live
        if rect not in self.banners or self.banners[rect][0] != key:
            img = Image.new("RGBA", (w, h), "#101a25" if h <= 76 else "#070d14")
            draw = ImageDraw.Draw(img)
            center = h // 2
            if live is not None:
                color = "#49dfac" if live else "#ffa56c"
                draw.ellipse((20, center-6, 32, center+6), fill=color)
            draw.text((46 if live is not None else 20, center), left, font=self.bold,
                      anchor="lm", fill="#f2f6fb")
            draw.text((w-20, center), right, font=self.font, anchor="rm", fill="#adc2d5")
            if rect in self.banners:
                texture = self.banners[rect][1]
            else:
                texture = checked(sdl.SDL_CreateTexture(self.renderer, sdl.SDL_PIXELFORMAT_RGBA32,
                                                        sdl.SDL_TEXTUREACCESS_STATIC, w, h))
            checked(sdl.SDL_UpdateTexture(texture, None, img.tobytes(), w * 4))
            self.banners[rect] = key, texture
        checked(sdl.SDL_RenderCopy(self.renderer, self.banners[rect][1], None, sdl.SDL_Rect(*rect)))

    def video(self, index, count, frame):
        size = frame.width, frame.height
        if self.sizes[index] != size:
            if self.textures[index]:
                sdl.SDL_DestroyTexture(self.textures[index])
            self.textures[index] = checked(sdl.SDL_CreateTexture(
                self.renderer, sdl.SDL_PIXELFORMAT_IYUV, sdl.SDL_TEXTUREACCESS_STREAMING, *size))
            self.sizes[index] = size
        texture = self.textures[index]
        if self.counts[index] != count:
            args = []
            for plane in frame.planes:
                args.extend([ctypes.cast(plane.buffer_ptr, ctypes.POINTER(ctypes.c_uint8)),
                             plane.line_size])
            checked(sdl.SDL_UpdateYUVTexture(texture, None, *args))
            self.counts[index] = count
        target = sdl.SDL_Rect(*fit(TILES[index], *size))
        checked(sdl.SDL_RenderCopy(self.renderer, texture, None, target))

    def render(self, cameras, snapshots):
        checked(sdl.SDL_RenderClear(self.renderer))
        online = sum(frame is not None for _, frame in snapshots)
        self.banner((0, 0, WIDTH, 76), "CCTV    /    " + str(online) + " of 5 live",
                    datetime.now().strftime("%a  %d %b %Y     %H:%M:%S"))
        for i, (camera, (count, frame)) in enumerate(zip(cameras, snapshots)):
            x, y, w, h = TILES[i]
            if frame is None:
                self.banner(TILES[i], camera.error or "Waiting for video")
            else:
                self.video(i, count, frame)
            self.banner((x, y+h, w, 52), camera.name, "LIVE" if frame is not None else "OFFLINE",
                        frame is not None)
        sdl.SDL_RenderPresent(self.renderer)


def show(cameras, output):
    display = Display()
    event = sdl.SDL_Event()
    report_at = 0
    while True:
        start = time.monotonic()
        while sdl.SDL_PollEvent(ctypes.byref(event)):
            if event.type == sdl.SDL_QUIT:
                return
        snapshots = [cam.snapshot(start) for cam in cameras]
        display.render(cameras, snapshots)
        if start >= report_at:
            display.check_size()
            state = {"output": output, "size": [WIDTH, HEIGHT], "time": start,
                     "cameras": [{"name": cam.name, "frames": count, "live": frame is not None}
                                 for cam, (count, frame) in zip(cameras, snapshots)]}
            tmp = STATUS.with_suffix(".tmp")
            tmp.write_text(json.dumps(state) + "\n")
            tmp.replace(STATUS)
            report_at = start + 1
        time.sleep(max(0, 1 / FPS - (time.monotonic() - start)))


if __name__ == "__main__":
    import av
    import sdl2 as sdl
    from PIL import Image, ImageDraw, ImageFont

    av.logging.set_level(av.logging.PANIC)
    sources = [Camera(*entry) for entry in read_streams(CONFIG)]
    checking = sys.argv[1:] == ["--probe"]
    if not checking:
        connector = configure_display()
    stop = threading.Event()
    readers = [threading.Thread(target=camera.read, args=(stop,), daemon=True) for camera in sources]
    for reader in readers:
        reader.start()
    try:
        if checking:
            sys.exit(probe(sources))
        show(sources, connector)
    finally:
        stop.set()
        for reader in readers:
            reader.join(timeout=3)
        sdl.SDL_Quit()
