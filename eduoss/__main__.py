"""Allow invoking the unified EduOSS CLI directly via ``python -m eduoss <command>``."""

from __future__ import annotations

import sys

from eduoss.cli import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
