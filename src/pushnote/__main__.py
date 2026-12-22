"""Allow ``python -m pushnote`` (used by the packaged /usr/bin wrapper)."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
