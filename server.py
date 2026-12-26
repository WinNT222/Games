#!/usr/bin/env python3
"""Entry point delegating to games_backend (Railway / local / Flask)."""

from games_backend import app, bp, main

__all__ = ["app", "bp", "main"]

if __name__ == "__main__":
    main()
