"""PyInstaller entry point for ZeroFigure_Setup.exe."""
import sys

if __name__ == "__main__":
    from setup_app import main
    sys.exit(main())
