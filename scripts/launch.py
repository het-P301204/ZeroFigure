"""Frozen-build entry point (PyInstaller)."""
import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from zerofigure.app.main import main
    sys.exit(main())
