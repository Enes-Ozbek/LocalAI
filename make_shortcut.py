"""Puts Folder Assistant in the Start menu and on the desktop, like an installed app (Windows only).

    .venv\\Scripts\\python.exe make_shortcut.py              # Start menu and desktop
    .venv\\Scripts\\python.exe make_shortcut.py --no-desktop # Start menu only

Two icons: "Folder Assistant" works on your real folders, "Folder Assistant (test sandbox)" on the sandbox.
Each opens the app in its own window with no black console window; closing it quits the app and stops the
model. Right-click one in the Start menu to pin it to Start or the taskbar. Run this again after moving the
project folder; delete the icons to remove them.
"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ICON = ROOT / "assistant" / "icon.ico"

# PowerShell makes the .lnk files: Windows has no shortcut API in Python's standard library.
# Values come in through environment variables, so paths with spaces or quotes need no escaping.
SCRIPT = r"""
$shell = New-Object -ComObject WScript.Shell
$made = @()
foreach ($where in $env:FA_PLACES.Split(';')) {
    $dir = [Environment]::GetFolderPath($where)
    foreach ($item in ($env:FA_ITEMS | ConvertFrom-Json)) {
        $path = Join-Path $dir ($item.name + '.lnk')
        $s = $shell.CreateShortcut($path)
        $s.TargetPath = $env:FA_TARGET
        $s.Arguments = $item.args
        $s.WorkingDirectory = $env:FA_ROOT
        $s.IconLocation = $env:FA_ICON + ',0'
        $s.Description = $item.about
        $s.Save()
        $made += $path
    }
}
$made
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--no-desktop", action="store_true", help="only the Start menu")
    args = ap.parse_args()
    if os.name != "nt":
        sys.exit("Shortcuts are for Windows. Elsewhere run: python app.py")
    target = Path(sys.executable).with_name("pythonw.exe")  # pythonw: no console window
    if not target.exists():
        sys.exit(f"{target} is missing. Run this with the project's Python:\n"
                 ".venv\\Scripts\\python.exe make_shortcut.py")
    try:
        import webview  # noqa: F401  the app's own window (in requirements.txt)
    except ImportError:
        print("Installing pywebview for the app window...")
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "pywebview"], check=True)
    sandbox = ROOT / "sandbox"
    if not sandbox.exists():
        subprocess.run([sys.executable, str(ROOT / "make_sandbox.py")], cwd=ROOT, check=True)
    app = ROOT / "app.py"
    items = [{"name": "Folder Assistant", "args": f'"{app}" --base "{Path.home()}"',
              "about": "Organize, clean up and find files with a model that runs on this PC"},
             {"name": "Folder Assistant (test sandbox)", "args": f'"{app}" --base "{sandbox}"',
              "about": "Folder Assistant on the test sandbox: 'Downloads' means sandbox\\Downloads"}]
    places = ["Programs"] if args.no_desktop else ["Programs", "Desktop"]
    env = os.environ | {"FA_PLACES": ";".join(places), "FA_ITEMS": json.dumps(items), "FA_TARGET": str(target),
                        "FA_ROOT": str(ROOT), "FA_ICON": str(ICON)}
    out = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", SCRIPT], env=env,
                         capture_output=True, text=True)
    if out.returncode != 0:
        sys.exit(f"Couldn't make the shortcuts:\n{out.stderr.strip()}")
    for line in out.stdout.split("\n"):
        if line.strip():
            print("Made", line.strip())
    print("Open Folder Assistant from the Start menu or the desktop. Closing its window quits it.")


if __name__ == "__main__":
    main()
