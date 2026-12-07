"""Run unchanged in-process HTTP tests when the sandbox denies socketpair.send.

Opt in explicitly; never imported by product code or the benchmark. Bounded selector waits
let asyncio process its cross-thread queue without a self-socket wakeup. No network access,
assertions, app functions, timeouts, fixtures or pytest selection are changed.
"""

from __future__ import annotations

import os
import selectors
import sys
from pathlib import Path
from unittest.mock import patch

os.environ["PYTHON_DOTENV_DISABLED"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pytest  # noqa: E402


class PollingSelector(selectors.EpollSelector):
    def select(self, timeout: float | None = None) -> list[tuple[selectors.SelectorKey, int]]:
        return super().select(0.01 if timeout is None else min(timeout, 0.01))


def main() -> int:
    with patch("selectors.DefaultSelector", PollingSelector):
        return int(pytest.main(sys.argv[1:]))


if __name__ == "__main__":
    raise SystemExit(main())
