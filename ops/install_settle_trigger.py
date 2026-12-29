"""Install the weekday settlement trigger for the logged-in macOS user."""
import os
from pathlib import Path
import plistlib
import subprocess
import sys


def install():
    home = Path.home()
    label = "com.ljding.nextclose.settle"
    domain = f"gui/{os.getuid()}"
    target = home / "Library/Application Support/NextClose/settle_trigger.py"
    plist = home / f"Library/LaunchAgents/{label}.plist"
    log = str(home / "Library/Logs/NextClose-settle.log")
    for path in (target, plist, Path(log)):
        path.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(Path(__file__).with_name(target.name).read_bytes())
    plist.write_bytes(plistlib.dumps({
        "Label": label,
        "ProgramArguments": [sys.executable, "-I", str(target)],
        "StartCalendarInterval": [
            {"Weekday": day, "Hour": 16, "Minute": 16} for day in range(1, 6)
        ],
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }))
    subprocess.run(["plutil", "-lint", str(plist)], check=True)
    service = f"{domain}/{label}"
    if subprocess.run(["launchctl", "print", service], capture_output=True).returncode == 0:
        subprocess.run(["launchctl", "bootout", service], check=True)
    subprocess.run(["launchctl", "bootstrap", domain, str(plist)], check=True)


if __name__ == "__main__":
    install()
