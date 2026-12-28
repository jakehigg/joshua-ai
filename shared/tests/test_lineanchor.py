"""Where a comment goes when the lines of its text change."""

from __future__ import annotations

from joshua_shared import lineanchor

BODY = ["# Party plan", "", "Food and music.", "", "- Order the food", "- Book the music"]


def test_a_line_that_kept_its_text_is_the_anchor() -> None:
    assert lineanchor.anchor(BODY, 5, "- Order the food") == 5
    assert lineanchor.holds(BODY, 5, "- Order the food") is True


def test_the_text_of_the_line_decides_when_the_number_is_old() -> None:
    """Three lines above the comment move its line, and the text finds it."""
    after = ["a", "b", "c", *BODY]
    assert lineanchor.anchor(after, 5, "- Order the food") == 8


def test_the_nearest_line_with_the_text_wins() -> None:
    lines = ["- Order the food", "x", "y", "- Order the food"]
    assert lineanchor.anchor(lines, 3, "- Order the food") == 4
    assert lineanchor.anchor(lines, 2, "- Order the food") == 1
    # A tie goes to the lower number, so the answer never depends on the order.
    lines = ["- Order the food", "x", "- Order the food"]
    assert lineanchor.anchor(lines, 2, "- Order the food") == 1


def test_a_text_that_is_gone_has_no_anchor() -> None:
    assert lineanchor.anchor(BODY, 5, "- Order the oysters") is None
    assert lineanchor.nearest(BODY, 5, "- Order the oysters") is None


def test_the_text_as_a_whole_never_moves() -> None:
    assert lineanchor.anchor(BODY, 0, "title: Party plan") == 0
    assert lineanchor.moved(BODY, ["x"], 0, "title: Party plan") == 0


def test_the_map_of_a_write_that_inserts_lines_at_the_top() -> None:
    after = ["a", "b", "c", "d", "e", *BODY]
    assert lineanchor.line_map(BODY, after) == {n: n + 5 for n in range(1, len(BODY) + 1)}


def test_a_write_moves_a_comment_with_its_line() -> None:
    after = ["a", "b", "c", "d", "e", *BODY]
    assert lineanchor.moved(BODY, after, 5, "- Order the food") == 10
    assert lineanchor.moved(BODY, after, 6, "- Book the music") == 11


def test_a_write_that_changed_the_line_leaves_the_comment_in_its_place() -> None:
    after = [*BODY[:4], "- Order the oysters", "- Book the music"]
    assert lineanchor.moved(BODY, after, 5, "- Order the food") == 5


def test_a_write_that_removed_the_line_leaves_the_comment_in_its_place() -> None:
    after = BODY[:4]
    assert lineanchor.moved(BODY, after, 5, "- Order the food") == 4
    assert lineanchor.moved(BODY, after, 6, "- Book the music") == 4


def test_the_diff_picks_the_occurrence_of_a_line_that_comes_two_times() -> None:
    """Two lines hold the text: the comment goes to the one the diff maps."""
    old = ["- Call the baker", "a", "b", "- Call the baker"]
    new = ["- Call the baker", "a", "new", "b", "- Call the baker"]
    assert lineanchor.moved(old, new, 4, "- Call the baker") == 5
    assert lineanchor.moved(old, new, 1, "- Call the baker") == 1
