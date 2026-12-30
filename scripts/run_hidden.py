"""Run a PowerShell script with no window at all (used by the scheduled tasks).

    pythonw.exe scripts\\run_hidden.py scripts\\local_collect.ps1 [-AllBars]

Task Scheduler opens a console window for powershell.exe even with -WindowStyle Hidden, so it flashes
on screen every run. pythonw.exe has no console, and it starts PowerShell with CREATE_NO_WINDOW: a
console that is never shown, which git and python started by the script share. The exit code of the
script is passed on, so Task Scheduler's "Last Run Result" still means something.
"""
import subprocess
import sys

CREATE_NO_WINDOW = 0x08000000


def main(argv: list[str]) -> int:
    if not argv:
        return 2
    cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", *argv]
    return subprocess.call(cmd, creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
