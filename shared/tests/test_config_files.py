"""Validation of `files`: how much of a file one `read_file` gives back."""

from __future__ import annotations

import pytest
from joshua_shared import config
from joshua_shared.config import ConfigError

BASE = """
name: Home
timezone: America/New_York
people:
  - id: alex
    name: Alex
"""


def parse(extra: str = "") -> config.JoshuaConfig:
    return config.parse(BASE + extra, {}, source="t.yaml")


def test_no_section_reads_five_hundred_lines() -> None:
    assert parse().files.read_default_lines == 500


def test_an_empty_section_takes_the_default() -> None:
    assert parse("files:\n").files.read_default_lines == 500


def test_the_window_is_read() -> None:
    assert parse("files:\n  read_default_lines: 120\n").files.read_default_lines == 120


def test_zero_turns_the_window_off() -> None:
    assert parse("files:\n  read_default_lines: 0\n").files.read_default_lines == 0


@pytest.mark.parametrize("section", ["files:\n  read_default_lines: -1\n", "files:\n  lines: 10\n"])
def test_bad_values_are_refused(section: str) -> None:
    with pytest.raises(ConfigError):
        parse(section)
