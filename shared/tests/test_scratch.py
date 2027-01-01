"""The scratch space of one conversation: every path check, every cap, the
four operations, and the sweep that deletes an old file.

A tmp `/data` comes from the `root` argument, so no test touches the volume.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path

import pytest
from joshua_shared import config, layout, scratch

KEY = "c1"
OTHER = "c2"

# The least a config needs, so a test can add a `scratch` section to it.
BASE = "name: Test\ntimezone: UTC\npeople:\n  - id: alex\n    name: Alex\n    role: member\n"


def _space(
    root: Path,
    key: str = KEY,
    *,
    file_bytes: int = 4096,
    space_bytes: int = 16_384,
    files: int = 20,
    answer_bytes: int = 4096,
    expire_days: int = 7,
) -> scratch.Space:
    """A space with small caps, so a cap is reached by a short test."""
    return scratch.Space(
        key=layout.scratch_key(key),
        dir=layout.scratch_dir(key, root),
        caps=scratch.Caps(
            file_bytes=file_bytes,
            space_bytes=space_bytes,
            files=files,
            answer_bytes=answer_bytes,
            expire_days=expire_days,
        ),
    )


# --- the space and its caps -------------------------------------------------


def test_the_space_is_one_folder_per_conversation(tmp_path: Path) -> None:
    space = scratch.space(KEY, root=tmp_path)
    assert space.dir == tmp_path / "scratch" / KEY
    assert space.key == KEY
    assert scratch.space(OTHER, root=tmp_path).dir != space.dir


@pytest.mark.parametrize("key", ["", "..", "../etc", "a/b", "/abs", "Alex", "a" * 65, "x y"])
def test_a_key_that_is_not_a_conversation_id_reaches_no_folder(tmp_path: Path, key: str) -> None:
    with pytest.raises(ValueError):
        scratch.space(key, root=tmp_path)


def test_the_caps_come_from_the_config_section() -> None:
    settings = config.parse(
        BASE + "scratch:\n  max_file_mb: 2\n  max_space_mb: 3\n  max_files: 4\n"
        "  max_answer_bytes: 2048\n  expire_days: 5\n",
        env={},
        source="<test>",
    )
    caps = scratch.caps(settings)
    assert caps.file_bytes == 2 * 1024 * 1024
    assert caps.space_bytes == 3 * 1024 * 1024
    assert caps.files == 4
    assert caps.answer_bytes == 2048
    assert caps.expire_days == 5


def test_the_default_caps_are_safe() -> None:
    caps = scratch.caps(config.parse(BASE, env={}, source="<test>"))
    assert caps.file_bytes == 50 * 1024 * 1024
    assert caps.space_bytes == 500 * 1024 * 1024
    assert caps.files == 1_000
    assert caps.answer_bytes == 16_384
    assert caps.expire_days == 7


@pytest.mark.parametrize(
    "block",
    [
        "scratch:\n  max_file_mb: 0\n",
        "scratch:\n  max_space_mb: 100000\n",
        "scratch:\n  max_answer_bytes: 10\n",
        "scratch:\n  expire_days: 0\n",
        "scratch:\n  cleanup_every_s: 1\n",
        "scratch:\n  max_file_gb: 1\n",
    ],
)
def test_a_cap_outside_its_range_is_refused(block: str) -> None:
    with pytest.raises(config.ConfigError):
        config.parse(BASE + block, env={}, source="<test>")


def test_an_unreadable_config_gives_the_default_caps(monkeypatch) -> None:
    def boom() -> config.JoshuaConfig:
        raise RuntimeError("no config here")

    monkeypatch.setattr(config, "load", boom)
    assert scratch.caps() == scratch.caps(config.parse(BASE, env={}, source="<test>"))


# --- the path checks --------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "",
        "   ",
        "..",
        "../c2/note.txt",
        "tool-results/../../c2/note.txt",
        "/etc/passwd",
        "~/.ssh/id_rsa",
        "a\\b.txt",
        "note\0.txt",
        ".hidden.txt",
        "a/" * 9 + "note.txt",
        "n" * 121 + ".txt",
    ],
)
def test_a_path_that_is_not_a_scratch_path_is_refused(tmp_path: Path, path: str) -> None:
    space = _space(tmp_path)
    with pytest.raises(scratch.ScratchError):
        space.relative(path)


def test_a_plain_relative_path_is_taken(tmp_path: Path) -> None:
    space = _space(tmp_path)
    assert str(space.relative("tool-results/github-get_file_contents-1.txt")) == (
        "tool-results/github-get_file_contents-1.txt"
    )


def test_a_symlink_to_a_file_outside_is_refused(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.dir.mkdir(parents=True)
    secret = tmp_path / "secret.txt"
    secret.write_text("the key\n")
    (space.dir / "link.txt").symlink_to(secret)
    with pytest.raises(scratch.ScratchError) as caught:
        space.read("link.txt")
    assert "link" in str(caught.value)


def test_a_symlink_to_a_directory_is_refused(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.dir.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "note.txt").write_text("the key\n")
    (space.dir / "out").symlink_to(outside, target_is_directory=True)
    with pytest.raises(scratch.ScratchError):
        space.read("out/note.txt")
    with pytest.raises(scratch.ScratchError):
        space.write("out/new.txt", "x")


def test_a_symlink_is_never_listed(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.dir.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "note.txt").write_text("the key\n")
    (space.dir / "out").symlink_to(outside, target_is_directory=True)
    (space.dir / "link.txt").symlink_to(outside / "note.txt")
    space.write("mine.txt", "mine\n")
    assert [entry.path for entry in space.entries()] == ["mine.txt"]


def test_another_conversation_is_out_of_reach(tmp_path: Path) -> None:
    mine = _space(tmp_path, KEY)
    theirs = _space(tmp_path, OTHER)
    theirs.write("note.txt", "their text\n")
    with pytest.raises(scratch.ScratchError):
        mine.read(f"../{OTHER}/note.txt")
    assert mine.entries() == []
    assert "no file" in mine.listing().lower()


def test_a_directory_is_not_a_file(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.write("tool-results/one.txt", "x\n")
    with pytest.raises(scratch.ScratchError):
        space.read("tool-results")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="the OS has no FIFO")
def test_a_fifo_is_not_a_file(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.dir.mkdir(parents=True)
    os.mkfifo(space.dir / "pipe")
    with pytest.raises(scratch.ScratchError):
        space.read("pipe")
    with pytest.raises(scratch.ScratchError):
        space.write("pipe", "x")


def test_a_device_is_not_a_file(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.dir.mkdir(parents=True)
    device = Path("/dev/null")
    if not device.exists():
        pytest.skip("the OS has no /dev/null")
    (space.dir / "null").symlink_to(device)
    with pytest.raises(scratch.ScratchError):
        space.read("null")


# --- write ------------------------------------------------------------------


def test_a_write_is_read_back(tmp_path: Path) -> None:
    space = _space(tmp_path)
    entry = space.write("notes/plan.txt", "one\ntwo\n")
    assert entry.path == "notes/plan.txt"
    assert entry.size == 8
    assert entry.expires > entry.modified
    assert "one" in space.read("notes/plan.txt")
    assert (space.dir / "notes" / "plan.txt").stat().st_mode & 0o777 == 0o600


def test_create_refuses_a_file_that_is_there_and_the_other_modes_do_not(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.write("note.txt", "one\n")
    with pytest.raises(scratch.ScratchError) as caught:
        space.write("note.txt", "two\n")
    assert "overwrite" in str(caught.value)
    assert space.write("note.txt", "two\n", scratch.APPEND).size == 8
    assert space.write("note.txt", "three\n", scratch.OVERWRITE).size == 6


def test_a_mode_that_is_not_a_mode_is_refused(tmp_path: Path) -> None:
    space = _space(tmp_path)
    with pytest.raises(scratch.ScratchError):
        space.write("note.txt", "one\n", "patch")


def test_a_file_over_the_file_cap_is_refused(tmp_path: Path) -> None:
    space = _space(tmp_path, file_bytes=64)
    with pytest.raises(scratch.ScratchError) as caught:
        space.write("big.txt", "x" * 65)
    assert "64" in str(caught.value)
    assert not (space.dir / "big.txt").exists()


def test_an_append_over_the_file_cap_is_refused(tmp_path: Path) -> None:
    space = _space(tmp_path, file_bytes=64)
    space.write("big.txt", "x" * 60)
    with pytest.raises(scratch.ScratchError):
        space.write("big.txt", "y" * 10, scratch.APPEND)
    assert "y" not in space.read("big.txt").splitlines()[1]


def test_a_folder_over_the_space_cap_is_refused(tmp_path: Path) -> None:
    space = _space(tmp_path, file_bytes=128, space_bytes=200)
    space.write("one.txt", "x" * 120)
    with pytest.raises(scratch.ScratchError) as caught:
        space.write("two.txt", "y" * 120)
    assert "200" in str(caught.value)
    assert [entry.path for entry in space.entries()] == ["one.txt"]


def test_an_overwrite_counts_only_the_new_size_against_the_space_cap(tmp_path: Path) -> None:
    space = _space(tmp_path, file_bytes=128, space_bytes=200)
    space.write("one.txt", "x" * 120)
    assert space.write("one.txt", "y" * 120, scratch.OVERWRITE).size == 120


def test_a_space_over_the_file_count_is_refused(tmp_path: Path) -> None:
    space = _space(tmp_path, files=2)
    space.write("one.txt", "1\n")
    space.write("two.txt", "2\n")
    with pytest.raises(scratch.ScratchError) as caught:
        space.write("three.txt", "3\n")
    assert "2 files" in str(caught.value)
    assert space.write("two.txt", "2\n", scratch.OVERWRITE).size == 2


# --- a saved tool result ----------------------------------------------------


def test_a_saved_result_is_a_numbered_file_under_tool_results(tmp_path: Path) -> None:
    space = _space(tmp_path)
    first = space.save_result("github-get_file_contents", "one\n")
    second = space.save_result("github-get_file_contents", "two\n")
    assert first.path == "tool-results/github-get_file_contents-1.txt"
    assert second.path == "tool-results/github-get_file_contents-2.txt"
    assert "two" in space.read(second.path)


def test_a_result_name_becomes_one_plain_file_name(tmp_path: Path) -> None:
    space = _space(tmp_path)
    entry = space.save_result("../weird name/../x", "one\n")
    assert entry.path.startswith("tool-results/")
    assert ".." not in entry.path


# --- read -------------------------------------------------------------------


def test_a_line_window_says_the_total_and_the_next_offset(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.write("lines.txt", "".join(f"line {n}\n" for n in range(100)))
    answer = space.read("lines.txt", offset=10, limit=5)
    assert "lines 11-15 of 100" in answer
    assert "line 10" in answer and "line 14" in answer
    assert "line 15" not in answer
    assert "offset 15" in answer


def test_the_last_window_says_it_is_the_end(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.write("lines.txt", "one\ntwo\n")
    assert scratch.END_OF_FILE in space.read("lines.txt")


def test_a_byte_window_says_the_total_and_the_next_offset(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.write("bytes.txt", "abcdefghij")
    answer = space.read("bytes.txt", offset=2, limit=3, unit=scratch.BYTES)
    assert "bytes 2-5 of 10" in answer
    assert "cde" in answer
    assert "offset 5" in answer


def test_a_window_over_the_answer_cap_is_cut(tmp_path: Path) -> None:
    space = _space(tmp_path, file_bytes=40_000, space_bytes=80_000, answer_bytes=1024)
    space.write("lines.txt", "".join(f"line {n} {'x' * 50}\n" for n in range(200)))
    answer = space.read("lines.txt", limit=200)
    assert len(answer.encode("utf-8")) < 2048
    assert "The answer stops here" in answer
    assert "offset" in answer.splitlines()[-1]


def test_a_byte_window_is_never_over_the_answer_cap(tmp_path: Path) -> None:
    space = _space(tmp_path, answer_bytes=1024)
    space.write("bytes.txt", "x" * 4000)
    answer = space.read("bytes.txt", limit=4000, unit=scratch.BYTES)
    assert len(answer.splitlines()[1]) == 1024


def test_a_unit_that_is_not_a_unit_is_refused(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.write("note.txt", "one\n")
    with pytest.raises(scratch.ScratchError):
        space.read("note.txt", unit="words")


def test_a_file_that_is_not_there_says_so(tmp_path: Path) -> None:
    space = _space(tmp_path)
    with pytest.raises(scratch.ScratchError) as caught:
        space.read("nothing.txt")
    assert "no nothing.txt" in str(caught.value)


# --- search -----------------------------------------------------------------


def test_a_literal_search_gives_the_line_numbers_and_the_lines_around(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.write("lines.txt", "".join(f"line {n}\n" for n in range(20)))
    answer = space.search("lines.txt", "line 7", context=1)
    assert "8: line 7" in answer
    assert "7: line 6" in answer
    assert "9: line 8" in answer
    assert "10: line 9" not in answer


def test_a_literal_search_takes_a_regex_character_as_itself(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.write("lines.txt", "a+b\naxb\n")
    answer = space.search("lines.txt", "a+b", context=0)
    assert "1: a+b" in answer
    assert "axb" not in answer


def test_a_regex_search_finds_the_pattern(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.write("lines.txt", "alpha\nbeta\ngamma\n")
    answer = space.search("lines.txt", r"^b.ta$", literal=False, context=0)
    assert "2: beta" in answer


def test_a_regex_that_is_not_a_regex_is_refused(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.write("lines.txt", "alpha\n")
    with pytest.raises(scratch.ScratchError) as caught:
        space.search("lines.txt", "alpha(", literal=False)
    assert "not a regular expression" in str(caught.value)


def test_a_repeat_inside_a_repeat_is_refused(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.write("lines.txt", "a" * 500 + "\n")
    with pytest.raises(scratch.ScratchError) as caught:
        space.search("lines.txt", "(a+)+$", literal=False)
    assert "for ever" in str(caught.value)


def test_a_pattern_over_the_length_cap_is_refused(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.write("lines.txt", "alpha\n")
    with pytest.raises(scratch.ScratchError):
        space.search("lines.txt", "a" * (scratch.PATTERN_MAX_CHARS + 1))


def test_an_empty_pattern_is_refused(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.write("lines.txt", "alpha\n")
    with pytest.raises(scratch.ScratchError):
        space.search("lines.txt", "  ")


def test_a_regex_reads_only_the_head_of_a_long_line(tmp_path: Path) -> None:
    space = _space(tmp_path, file_bytes=40_000, space_bytes=80_000)
    space.write("lines.txt", "x" * 3000 + "needle\n")
    assert "No line" in space.search("lines.txt", "needle$", literal=False)
    assert "1: " in space.search("lines.txt", "needle", context=0)


def test_a_slow_search_stops(tmp_path: Path, monkeypatch) -> None:
    space = _space(tmp_path, file_bytes=40_000, space_bytes=80_000)
    space.write("lines.txt", "".join(f"line {n}\n" for n in range(400)))
    clock = iter([0.0] + [scratch.SEARCH_SECONDS + 10.0] * 20)
    monkeypatch.setattr(time, "monotonic", lambda: next(clock))
    with pytest.raises(scratch.ScratchError) as caught:
        space.search("lines.txt", "line", context=0, max_matches=400)
    assert "stopped" in str(caught.value)


def test_more_matches_than_the_cap_say_so(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.write("lines.txt", "".join(f"line {n}\n" for n in range(50)))
    answer = space.search("lines.txt", "line", context=0, max_matches=3)
    assert answer.count("line") >= 3
    assert "Narrow the pattern" in answer


def test_a_search_answer_over_the_cap_is_cut(tmp_path: Path) -> None:
    space = _space(tmp_path, file_bytes=40_000, space_bytes=80_000, answer_bytes=512)
    space.write("lines.txt", "".join(f"line {n} {'x' * 50}\n" for n in range(200)))
    answer = space.search("lines.txt", "line", context=0, max_matches=200)
    assert len(answer.encode("utf-8")) < 1024
    assert "The answer stops here" in answer


def test_a_search_with_no_match_says_how_much_it_read(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.write("lines.txt", "alpha\nbeta\n")
    assert (
        space.search("lines.txt", "gamma") == "No line of lines.txt matches 'gamma' (2 lines read)."
    )


# --- list -------------------------------------------------------------------


def test_the_listing_gives_the_size_and_the_expiry_of_each_file(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.write("tool-results/one.txt", "one\n")
    space.write("note.txt", "two\n")
    answer = space.listing()
    assert "2 file(s)" in answer
    assert "tool-results/one.txt  4 bytes" in answer
    assert "expires" in answer
    assert "7 days" in answer


def test_the_listing_takes_a_prefix(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.write("tool-results/one.txt", "one\n")
    space.write("note.txt", "two\n")
    answer = space.listing("tool-results/")
    assert "tool-results/one.txt" in answer
    assert "note.txt  4 bytes" not in answer
    assert "holds no file under 'bad/'" in space.listing("bad/")


def test_a_prefix_that_is_not_a_scratch_path_is_refused(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.write("note.txt", "two\n")
    with pytest.raises(scratch.ScratchError):
        space.listing("../c2")


def test_a_listing_over_the_cap_is_cut(tmp_path: Path) -> None:
    space = _space(tmp_path, files=200, answer_bytes=512)
    for number in range(60):
        space.write(f"note-{number}.txt", "x\n")
    answer = space.listing()
    assert len(answer.encode("utf-8")) < 1024
    assert "Narrow it with 'prefix'" in answer


# --- delete and expire ------------------------------------------------------


def _aged(path: Path, days: float) -> None:
    """Stamp ``path`` as written ``days`` ago, by the clock the sweep reads.

    The kernel stamps a new file from the system clock, and the sweep compares
    an mtime with ``time.time()``. A run whose clock is moved reads two clocks
    then, so a test stamps every file it cares about, the new one too.
    """
    when = time.time() - days * 86_400
    os.utime(path, (when, when))


def test_remove_deletes_the_whole_folder_of_one_conversation(tmp_path: Path) -> None:
    mine = _space(tmp_path, KEY)
    theirs = _space(tmp_path, OTHER)
    mine.write("note.txt", "one\n")
    theirs.write("note.txt", "two\n")
    assert scratch.remove(KEY, tmp_path) is True
    assert not mine.dir.exists()
    assert theirs.dir.exists()
    assert scratch.remove(KEY, tmp_path) is False
    assert scratch.remove("../etc", tmp_path) is False


def test_expire_deletes_an_old_file_and_keeps_a_new_one(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.write("old.txt", "old\n")
    space.write("new.txt", "new\n")
    old = space.dir / "old.txt"
    _aged(old, 8)
    _aged(space.dir / "new.txt", 0)
    assert scratch.expire(tmp_path, days=7) == 1
    assert not old.exists()
    assert (space.dir / "new.txt").exists()


def test_expire_takes_the_folder_of_a_conversation_that_is_quiet(tmp_path: Path) -> None:
    space = _space(tmp_path)
    space.write("tool-results/old.txt", "old\n")
    _aged(space.dir / "tool-results" / "old.txt", 30)
    assert scratch.expire(tmp_path, days=7) == 1
    assert not space.dir.exists()
    assert layout.scratch_root(tmp_path).is_dir()


def test_expire_on_no_scratch_root_does_nothing(tmp_path: Path) -> None:
    assert scratch.expire(tmp_path, days=7) == 0


def test_expire_reads_the_days_of_the_config(tmp_path: Path) -> None:
    settings = config.parse(
        BASE + "scratch:\n  expire_days: 1\n",
        env={},
        source="<test>",
    )
    space = _space(tmp_path)
    space.write("note.txt", "one\n")
    _aged(space.dir / "note.txt", 2)
    assert scratch.expire(tmp_path, settings=settings) == 1


# --- the messages the agent reads -------------------------------------------


def test_every_refusal_is_a_sentence_the_agent_can_act_on() -> None:
    messages = [
        scratch.NO_PATH,
        scratch.ABSOLUTE_PATH,
        scratch.BAD_PATH,
        scratch.NOT_A_FILE,
        scratch.NO_FILE,
        scratch.SYMLINK,
        scratch.OUTSIDE,
        scratch.FILE_EXISTS,
        scratch.NOT_TEXT,
        scratch.FILE_CAP,
        scratch.SPACE_CAP,
        scratch.COUNT_CAP,
        scratch.BAD_MODE,
        scratch.BAD_UNIT,
        scratch.BAD_PATTERN,
        scratch.LONG_PATTERN,
        scratch.RISKY_PATTERN,
        scratch.SLOW_PATTERN,
    ]
    for message in messages:
        assert message.endswith(".")
        assert not re.search(r"/data|/tmp", message)
