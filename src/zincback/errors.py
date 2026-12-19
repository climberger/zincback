"""Exception types shared by all commands."""


class ZincbackError(Exception):
    """An expected error that stops a run; the CLI shows it as one line, exit code 1."""
