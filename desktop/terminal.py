"""Console entry point for agent stdio and interactive commands."""
from multiprocessing import freeze_support

if __name__ == "__main__":
    freeze_support()
    from taset_neo.cli import main
    raise SystemExit(main())
