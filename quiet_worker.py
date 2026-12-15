"""Launch the scheduled Windows worker with a hidden console for its tools."""

from pathlib import Path
import subprocess
import sys


def run_hidden(command):
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
    return subprocess.call(command, startupinfo=startup, creationflags=subprocess.CREATE_NEW_CONSOLE)


if __name__ == "__main__":
    python = Path(sys.executable).with_name("python.exe")
    worker = Path(__file__).with_name("playlist_worker.py")
    raise SystemExit(run_hidden([str(python), "-X", "utf8", "-u", str(worker), *sys.argv[1:]]))
