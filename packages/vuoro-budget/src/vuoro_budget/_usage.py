"""Command-line usage errors use fixed text.

The packages whose commands use a database keep identical copies;
tests/test_database_connect_guard.py compares them.
"""

from __future__ import annotations

import argparse
import re
from typing import Any, NoReturn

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


# The options that take a connection string; every other one refuses it.
_CONNECTION_OPTIONS = {"--dsn", "--pg-url"}
_CONNECTION_STRING = re.compile(
    r"postgres\w*(?:\+\w+)?:/|(?:^|\s)(?:\w*password|host|hostaddr|user|dbname)\s*=", re.IGNORECASE)


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        super().error(usage_message(message))

    def _get_value(self, action: argparse.Action, arg_string: str) -> Any:
        # argparse calls this for each value. A subcommand's own arguments also
        # pass here as one group; its parser checks them.
        if (action.nargs not in (argparse.PARSER, argparse.REMAINDER)
                and not _CONNECTION_OPTIONS.intersection(action.option_strings)
                and _CONNECTION_STRING.search(arg_string)):
            raise argparse.ArgumentError(action, "a connection string is not accepted here")
        return super()._get_value(action, arg_string)  # type: ignore[misc]
