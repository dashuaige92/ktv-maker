"""Keep the Windows dashboard connection in the background without opening a console."""
import subprocess
import sys

if __name__ == "__main__":
    sys.exit(subprocess.call(sys.argv[1:], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW))
