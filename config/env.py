"""Loading the project's ``.env`` file."""

import io
import logging
import re
from pathlib import Path

import environ

logger = logging.getLogger(__name__)

_ASSIGNMENT = re.compile(r"\A(?:export )?[A-Za-z_0-9]+=")


def load_env_file(path: Path) -> None:
    """
    Add the file's settings to the environment; variables that are already set win.

    Indented lines are accepted (editors and copy-paste add indentation, and django-environ
    would silently skip every such line). A line that is not an assignment is reported by its
    number only: django-environ would print the whole line, which may hold a password.
    """
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return
    accepted = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if _ASSIGNMENT.match(line):
            accepted.append(line)
        elif line and not line.startswith("#"):
            logger.warning("%s line %s is not a NAME=value line and was ignored.", path.name, number)
    environ.Env.read_env(io.StringIO("\n".join(accepted)))
