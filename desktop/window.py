"""Windowed entry point. Multiprocessing children must never open another window."""
from multiprocessing import freeze_support

if __name__ == "__main__":
    freeze_support()
    from taset_neo.desktop import main
    raise SystemExit(main())
