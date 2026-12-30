"""Install the settlement trigger or, with --forecast, the morning trigger."""
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import zipfile


def install(forecast=False):
    operation = "forecast" if forecast else "settle"
    hour, minute = (9, 2) if forecast else (16, 16)
    home = Path.home()
    label = f"com.ljding.nextclose.{operation}"
    domain = f"gui/{os.getuid()}"
    target = home / "Library/Application Support/NextClose/settle_trigger.py"
    if forecast:
        target = target.with_name("forecast_trigger.pyz")
    plist = home / f"Library/LaunchAgents/{label}.plist"
    log = str(home / f"Library/Logs/NextClose-{operation}.log")
    for path in (target, plist, Path(log)):
        path.parent.mkdir(parents=True, exist_ok=True)
    if forecast:
        root = Path(__file__).resolve().parents[1]
        with zipfile.ZipFile(target, "w") as bundle:
            bundle.write(root / "ops/forecast_trigger.py", "__main__.py")
            for module in ("arena/calendar_utils.py", "ops/settle_trigger.py"):
                bundle.writestr(module.split("/")[0] + "/__init__.py", "")
                bundle.write(root / module, module)
    else:
        target.write_bytes(Path(__file__).with_name(target.name).read_bytes())
    plist.write_bytes(plistlib.dumps({
        "Label": label,
        "ProgramArguments": [sys.executable, "-I", str(target)],
        "StartCalendarInterval": [
            {"Weekday": day, "Hour": hour, "Minute": minute} for day in range(1, 6)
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
    install(forecast="--forecast" in sys.argv)
