"""Launcher used for development and as the PyInstaller entry script."""
import sys

from blinkit_intel.app import main

if __name__ == "__main__":
    sys.exit(main())
