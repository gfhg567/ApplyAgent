"""Frozen entry point for the ApplyAgent local backend (PyInstaller)."""

from backend.app.api.server import main

if __name__ == "__main__":
    main()
