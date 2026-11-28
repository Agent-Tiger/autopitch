"""autopitch harness — the frozen part of the loop.

The research agent may read anything in here but must not modify it. Human edits
belong in config.py, program.md and rubric.md.
"""

import sys as _sys

for _stream in (_sys.stdout, _sys.stderr):
    # Windows consoles default to cp1252; filings are full of characters it can't encode.
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, AttributeError):
            pass
