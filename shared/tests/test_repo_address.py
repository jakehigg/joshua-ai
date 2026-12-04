"""The one spelling of a repository address."""

from __future__ import annotations

import pytest
from joshua_shared.repo_address import normalize_repo_address

SHORT = "github.com/owner/name"


@pytest.mark.parametrize(
    "raw",
    [
        SHORT,
        "GitHub.com/Owner/Name",
        "  github.com/owner/name/  ",
        "https://github.com/owner/name",
        "https://github.com/owner/name.git",
        "ssh://git@github.com/owner/name",
        "git@github.com:owner/name.git",
    ],
)
def test_every_way_to_name_one_repository_gives_the_short_form(raw: str) -> None:
    assert normalize_repo_address(raw) == SHORT


def test_a_subgroup_keeps_its_parts_and_a_host_keeps_its_port() -> None:
    assert (
        normalize_repo_address("https://gitlab.example.com/group/sub/name")
        == "gitlab.example.com/group/sub/name"
    )
    assert normalize_repo_address("https://git.example.org:8443/o/n") == "git.example.org:8443/o/n"


def test_text_that_is_no_address_comes_back_trimmed_and_in_lower_case() -> None:
    # Nothing raises: a check never fails a tool call.
    assert normalize_repo_address(" The Core Repo ") == "the core repo"
    assert normalize_repo_address("javascript:alert(1)") == "javascript:alert(1)"
    assert normalize_repo_address("github.com/owner") == "github.com/owner"
    assert normalize_repo_address("") == ""
    assert normalize_repo_address("   ") == ""
