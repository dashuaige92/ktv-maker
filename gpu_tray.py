"""Windows sign-in entry point for the KTV GPU helper."""
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading


def run(host):
    import pystray
    from PIL import Image, ImageDraw
    from filelock import FileLock, Timeout
    import gpu_bridge as gpu

    lock = FileLock(str(gpu.WORK / "gpu-tray.lock"))
    try:
        lock.acquire(timeout=0)
    except Timeout:
        return
    log = gpu.WORK / "gpu-client.log"
    logging.basicConfig(filename=log, level=logging.INFO, format="%(asctime)s %(message)s")
    stop = threading.Event()

    def badge(color):
        image = Image.new("RGBA", (64, 64))
        pen = ImageDraw.Draw(image)
        pen.rounded_rectangle((1, 1, 62, 62), 15, fill="#13213b")
        for x, h in zip(range(12, 53, 10), (8, 16, 23, 13, 7)):
            pen.rounded_rectangle((x-3, 32-h, x+3, 32+h), 3, fill=color)
        return image

    idle, busy, error = map(badge, ("#58e7bc", "#ffd366", "#ff786e"))

    def finish(icon):
        stop.set()
        icon.title = "KTV GPU - stopping after current exchange"
        icon.update_menu()

    item = pystray.MenuItem
    icon = pystray.Icon("KTV GPU", idle, "KTV GPU - waiting for Oracle",
                        pystray.Menu(item(lambda _: icon.title, None, enabled=False),
                                     item("Open log", lambda: os.startfile(log), default=True),
                                     item("Quit after current exchange", finish, enabled=lambda _: not stop.is_set())))

    class Status(logging.Handler):
        def emit(self, record):
            if stop.is_set():
                return
            if record.msg == "Starting %s":
                icon.title, icon.icon = "KTV GPU - separating " + str(record.args[0]), busy
            elif record.msg == "Returned %s" or record.msg == "Connected":
                icon.title, icon.icon = "KTV GPU - waiting for Oracle", idle
            elif record.levelno >= logging.ERROR:
                icon.title, icon.icon = "KTV GPU - retrying, see log", error
            else:
                return
            icon.update_menu()

    def start(icon):
        icon.visible = True
        logging.info("GPU tray ready")
        logging.getLogger().addHandler(Status())
        try:
            gpu.listen(host, stop)
        finally:
            icon.stop()

    try:
        icon.run(setup=start)
    finally:
        lock.release()


if __name__ == "__main__":
    # Give console descendants (FFmpeg, CUDA Python and its helpers) a console
    # with no window to inherit, including processes spawned by libraries.
    if Path(sys.executable).stem.lower() == "pythonw":
        subprocess.Popen([Path(sys.executable).with_name("python.exe"), __file__, sys.argv[1]],
                         creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        run(sys.argv[1])
