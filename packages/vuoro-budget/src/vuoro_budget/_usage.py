"""Command-line usage errors use fixed text.

The packages with a --dsn option keep identical copies;
tests/test_database_connect_guard.py compares them.
"""

from __future__ import annotations

import argparse
import re
from typing import NoReturn

# argparse message forms: pattern -> the part that is kept.
_ECHOES = (
    (r"^(unrecognized arguments|ambiguous option):.*", r"\1"),
    (r"invalid choice: .*(?=\(choose from )", "invalid choice "),
    (r"(invalid \S+ value):.*", r"\1"),
    (r"(ignored explicit argument) .*", r"\1"),
)


def usage_message(message: str) -> str:
    for pattern, kept in _ECHOES:
        message = re.sub(pattern, kept, message, flags=re.DOTALL)
    return message


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        super().error(usage_message(message))
