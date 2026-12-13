"""
Build a standalone, click-to-run executable with PyInstaller.

Bundles ``gui.py`` (and everything it imports) plus the Python runtime and the
third-party dependencies (requests, beautifulsoup4) into a single executable, so
the app can be launched by double-clicking — no virtual environment or console
needed.

Usage:
    python build.py

Output appears in ``dist/``:
    - Windows:  dist/ProductScraper.exe
    - macOS:    dist/ProductScraper.app
    - Linux:    dist/ProductScraper
"""

import subprocess
import sys


def main() -> None:
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",   # overwrite previous build without asking
        "--clean",       # clean the build cache for a fresh build
        "--windowed",    # GUI app: no terminal/console window
        "--onefile",     # bundle into a single executable file
        "--name", "ProductScraper",
        "gui.py",
    ]
    print("Running:", " ".join(cmd))
    subprocess.check_call(cmd)
    print("\nBuild complete. The executable is in the 'dist' folder.")


if __name__ == "__main__":
    main()