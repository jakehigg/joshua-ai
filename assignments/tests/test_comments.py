"""Comments on a definition: the routes, each auth outcome, the person scope,
stale detection, the counts, and the two tools."""

from __future__ import annotations

import httpx
import pytest
from conftest import ADDON, ALEX, LAPTOP, MIA, error, mcp_session, payload, spec
from joshua_assignments import comments as comments_mod
from joshua_assignments import definition
from joshua_assignments.server import get_manager
from joshua_assignments.store import Parent


async def request(
    app, method: str, path: str, token: str | None = "viewer-fleet-token", json=None, **params
) -> httpx.Response:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        return await client.request(method, path, params=params, headers=headers, json=json)


async def saved(person: str = "alex", name: str = "docs", **fields) -> dict:
    return await get_manager().save(person, name, spec(title="Docs", **fields))


async def run(store, person: str = "alex", status: str = "done") -> dict:
    return await store.create(
        person_id=person,
        conversation_id=None,
        spec={"goal": "Clean up the docs.", "model": "sonnet"},
        model="claude-sonnet-5",
        status=status,
    )


def lines_of(spec_: dict) -> list[str]:
    return definition.lines(spec_)


async def post(app, base: str, line_no: int, line_text: str, body: str = "Delete this line."):
    return await request(
        app,
        "POST",
        f"{base}/comments",
        json={"line_no": line_no, "line_text": line_text, "body": body},
        person="alex",
    )


@pytest.fixture
async def parents(app, store) -> dict[str, tuple[str, list[str]]]:
    """A saved assignment and a run of alex: the route base and the definition lines."""
    kept = await saved()
    row = await run(store)
    saved_spec = (await store.get_saved(kept["id"]))["spec"]
    return {
        "saved": (f"/v1/saved/{kept['id']}", lines_of(saved_spec)),
        "assignment": (f"/v1/assignments/{row['id']}", lines_of(row["spec"])),
    }


KINDS = ["saved", "assignment"]


@pytest.mark.parametrize("kind", KINDS)
async def test_a_comment_round_trip(app, parents, kind) -> None:
    base, lines = parents[kind]
    created = await post(app, base, 2, lines[1], "  Make this <b>shorter</b>.  ")
    assert created.status_code == 201
    body = created.json()
    assert set(body) == {
        "id",
        "target",
        "line_no",
        "line_text",
        "line_now",
        "body",
        "created_at",
        "edited_at",
        "sent_at",
        "resolved_at",
        "resolution",
        "applied",
        "stale",
    }
    assert body["body"] == "Make this <b>shorter</b>."
    assert (body["target"], body["line_no"], body["stale"]) == ("definition", 2, False)
    listed = (await request(app, "GET", f"{base}/comments", person="alex")).json()
    assert listed == {"items": [body]}
    detail = (await request(app, "GET", base, person="alex")).json()
    assert detail["comments"] == [body] and detail["open_comments"] == 1
    assert detail["definition"].split("\n") == lines


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("token", [None, "nope", ALEX, ADDON])
async def test_a_bearer_that_is_not_a_read_caller_cannot_comment(
    app, store, parents, kind, token
) -> None:
    base, lines = parents[kind]
    for method, path, json in (
        ("GET", f"{base}/comments", None),
        ("POST", f"{base}/comments", {"line_no": 1, "line_text": lines[0], "body": "x"}),
        ("DELETE", f"{base}/comments/1", None),
    ):
        response = await request(app, method, path, token=token, json=json, person="alex")
        assert response.status_code == 401
    assert store.comment_rows == {}


async def test_a_laptop_token_is_refused_by_the_default_read_callers(app, parents) -> None:
    base, lines = parents["saved"]
    response = await request(
        app,
        "POST",
        f"{base}/comments",
        token=LAPTOP,
        json={"line_no": 1, "line_text": lines[0], "body": "x"},
        person="alex",
    )
    assert response.status_code == 401


@pytest.mark.parametrize("kind", KINDS)
async def test_a_missing_person_is_400(app, parents, kind) -> None:
    base, _ = parents[kind]
    assert (await request(app, "GET", f"{base}/comments")).status_code == 400
    assert (await request(app, "POST", f"{base}/comments", json={})).status_code == 400


@pytest.mark.parametrize("kind", KINDS)
async def test_another_person_cannot_read_or_write_the_comments(app, store, parents, kind) -> None:
    base, lines = parents[kind]
    await post(app, base, 1, lines[0])
    for method, path, json in (
        ("GET", base, None),
        ("GET", f"{base}/comments", None),
        ("POST", f"{base}/comments", {"line_no": 1, "line_text": lines[0], "body": "x"}),
        ("DELETE", f"{base}/comments/1", None),
    ):
        response = await request(app, method, path, json=json, person="mia")
        assert response.status_code == 404, (method, path)
    assert len(store.comment_rows) == 1
    assert all(row["person_id"] == "alex" for row in store.comment_rows.values())


async def test_an_unknown_parent_is_404(app) -> None:
    for path in ("/v1/saved/99/comments", "/v1/assignments/99/comments"):
        assert (await request(app, "GET", path, person="alex")).status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        "not json",
        [],
        {"line_no": 0, "line_text": "x", "body": "x"},
        {"line_no": 999, "line_text": "x", "body": "x"},
        {"line_no": True, "line_text": "x", "body": "x"},
        {"line_no": "1", "line_text": "x", "body": "x"},
        {"line_no": 1, "body": "x"},
        {"line_no": 1, "line_text": "x", "body": "   "},
        {"line_no": 1, "line_text": "x", "body": "x" * 2001},
        {"line_no": 1, "line_text": "x" * 20101, "body": "x"},
        {"line_no": 1, "line_text": "x", "body": "x", "target": "report"},
    ],
)
async def test_a_bad_comment_is_400(app, store, parents, body) -> None:
    base, _ = parents["saved"]
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        kwargs = {"content": body} if isinstance(body, str) else {"json": body}
        response = await client.post(
            f"{base}/comments",
            params={"person": "alex"},
            headers={"Authorization": "Bearer viewer-fleet-token"},
            **kwargs,
        )
    assert response.status_code == 400
    assert store.comment_rows == {}


async def test_the_open_comments_of_a_definition_are_capped(app, parents, monkeypatch) -> None:
    from joshua_assignments import read_api

    monkeypatch.setattr(read_api, "MAX_OPEN_COMMENTS", 2)
    base, lines = parents["saved"]
    assert (await post(app, base, 1, lines[0])).status_code == 201
    assert (await post(app, base, 1, lines[0])).status_code == 201
    assert (await post(app, base, 1, lines[0])).status_code == 409


async def test_a_comment_is_stale_when_its_line_changes(app, store, parents) -> None:
    base, lines = parents["saved"]
    title_line = lines.index("title: Docs") + 1
    await post(app, base, title_line, "title: Docs")
    assert (await request(app, "GET", f"{base}/comments", person="alex")).json()["items"][0][
        "stale"
    ] is False
    await get_manager().save("alex", "docs", spec(title="Docs, renamed"))
    [item] = (await request(app, "GET", f"{base}/comments", person="alex")).json()["items"]
    assert item["stale"] is True and item["line_text"] == "title: Docs"


async def test_a_comment_whose_line_is_gone_is_stale(app, store) -> None:
    kept = await saved(repos=["gitlab.example.net/infra/docs"])
    base = f"/v1/saved/{kept['id']}"
    lines = lines_of((await store.get_saved(kept["id"]))["spec"])
    await post(app, base, len(lines), lines[-1])
    await get_manager().save("alex", "docs", {"goal": "Short."})
    [item] = (await request(app, "GET", f"{base}/comments", person="alex")).json()["items"]
    assert item["stale"] is True


async def test_a_comment_goes_on_the_line_that_holds_its_text(app, store, parents) -> None:
    """Joshua wrote three lines above the line, so the number of the page is
    old. The text of the line says where the comment belongs."""
    base, lines = parents["saved"]
    created = await post(app, base, len(lines) - 3, lines[-1])
    assert created.status_code == 201
    body = created.json()
    assert (body["line_no"], body["line_text"], body["stale"]) == (len(lines), lines[-1], False)
    assert store.comment_rows[body["id"]]["line_no"] == len(lines)


async def test_a_comment_whose_line_text_is_on_no_line_is_refused(app, store, parents) -> None:
    """The text changed under the page: the person reads it again and comments
    on the line of the text they see."""
    base, _ = parents["saved"]
    refused = await post(app, base, 1, "goal: Something else")
    assert refused.status_code == 409
    assert refused.json() == {"error": comments_mod.LINE_GONE}
    assert store.comment_rows == {}


async def test_a_comment_takes_the_occurrence_nearest_to_its_line(app, store) -> None:
    """Two lines hold the text: the comment goes to the nearer one."""
    kept = await saved(goal="milk\neggs\nmilk")
    base = f"/v1/saved/{kept['id']}"
    lines = lines_of((await store.get_saved(kept["id"]))["spec"])
    assert [n for n, text in enumerate(lines, 1) if text == "  milk"] == [3, 5]
    assert (await post(app, base, 8, "  milk")).json()["line_no"] == 5
    assert (await post(app, base, 1, "  milk")).json()["line_no"] == 3


async def _commented(app, store, name: str = "list") -> tuple[str, list[str], list[int]]:
    """A saved assignment with one open comment on each line of its definition."""
    kept = await get_manager().save("alex", name, spec())
    base = f"/v1/saved/{kept['id']}"
    lines = lines_of((await store.get_saved(kept["id"]))["spec"])
    assert len(lines) == 3
    ids = [(await post(app, base, n, text)).json()["id"] for n, text in enumerate(lines, 1)]
    return base, lines, ids


async def _found(app, base: str) -> dict[int, tuple[int, bool]]:
    items = (await request(app, "GET", f"{base}/comments", person="alex")).json()["items"]
    return {item["id"]: (item["line_no"], item["stale"]) for item in items}


async def test_a_write_moves_every_open_comment_onto_its_line(app, store) -> None:
    """Five lines at the top of the goal move each open comment of the goal
    down five lines, and no open comment is stale. The resolved one keeps its
    line, and the text of another line is there now."""
    base, lines, ids = await _commented(app, store)
    await store.resolve_comment("alex", ids[1], "Done.")
    await get_manager().save("alex", "list", spec(goal="a\nb\nc\nd\ne\n" + spec()["goal"]))
    assert await _found(app, base) == {ids[0]: (1, False), ids[1]: (2, True), ids[2]: (8, False)}
    assert store.comment_rows[ids[2]]["line_text"] == lines[2]


async def test_a_write_that_changes_a_line_makes_that_comment_alone_stale(app, store) -> None:
    base, lines, ids = await _commented(app, store)
    await get_manager().save("alex", "list", spec(goal=lines[1][2:] + "\nand say what it costs."))
    assert await _found(app, base) == {ids[0]: (1, False), ids[1]: (2, False), ids[2]: (3, True)}


async def test_the_saved_list_counts_the_open_comments(app, store, parents) -> None:
    base, lines = parents["saved"]
    await post(app, base, 1, lines[0])
    await post(app, base, 2, lines[1])
    await saved(name="other")
    await saved(person="mia", name="docs")
    items = (await request(app, "GET", "/v1/saved", person="alex")).json()["items"]
    assert {i["name"]: i["open_comments"] for i in items} == {"docs": 2, "other": 0}
    [first, _] = sorted(store.comment_rows)
    await store.resolve_comment("alex", first, "Done.")
    items = (await request(app, "GET", "/v1/saved", person="alex")).json()["items"]
    assert {i["name"]: i["open_comments"] for i in items}["docs"] == 1
    detail = (await request(app, "GET", base, person="alex")).json()
    assert detail["open_comments"] == 1 and len(detail["comments"]) == 2
    assert detail["comments"][0]["resolution"] == "Done."


@pytest.mark.parametrize("kind", KINDS)
async def test_the_author_deletes_an_open_comment(app, store, parents, kind) -> None:
    base, lines = parents[kind]
    cid = (await post(app, base, 1, lines[0])).json()["id"]
    response = await request(app, "DELETE", f"{base}/comments/{cid}", person="alex")
    assert response.status_code == 204
    assert store.comment_rows == {}
    again = await request(app, "DELETE", f"{base}/comments/{cid}", person="alex")
    assert again.status_code == 404


async def test_a_resolved_comment_is_deleted_with_its_resolution(app, store, parents) -> None:
    base, lines = parents["saved"]
    cid = (await post(app, base, 1, lines[0])).json()["id"]
    await store.resolve_comment("alex", cid, "Done.")
    response = await request(app, "DELETE", f"{base}/comments/{cid}", person="alex")
    assert response.status_code == 204
    assert store.comment_rows == {}


@pytest.mark.parametrize("kind", KINDS)
async def test_the_author_writes_the_body_of_a_comment_again(app, store, parents, kind) -> None:
    base, lines = parents[kind]
    created = (await post(app, base, 2, lines[1])).json()
    response = await request(
        app,
        "PATCH",
        f"{base}/comments/{created['id']}",
        json={"body": "  Say it shorter.  "},
        person="alex",
    )
    assert response.status_code == 200
    body = response.json()
    # The comment keeps its place: its id, its target, its line and its text.
    assert body["id"] == created["id"] and body["target"] == created["target"]
    assert body["line_no"] == created["line_no"] and body["line_text"] == created["line_text"]
    assert body["created_at"] == created["created_at"]
    assert body["body"] == "Say it shorter." and body["edited_at"] is not None
    [item] = (await request(app, "GET", f"{base}/comments", person="alex")).json()["items"]
    assert item == body


async def test_a_resolved_comment_takes_no_edit(app, store, parents) -> None:
    base, lines = parents["saved"]
    cid = (await post(app, base, 1, lines[0])).json()["id"]
    await store.resolve_comment("alex", cid, "Done.")
    response = await request(
        app, "PATCH", f"{base}/comments/{cid}", json={"body": "x"}, person="alex"
    )
    assert response.status_code == 409
    assert response.json()["error"] == "a resolved comment takes no edit"
    assert store.comment_rows[cid]["body"] == "Delete this line."


@pytest.mark.parametrize(
    ("json_body", "text"),
    [
        ({"body": "   "}, "body is the text of the comment"),
        ({}, "body is the text of the comment"),
        ({"body": "x" * 2001}, "body is at most 2000 characters"),
        ([], "the body is an object with body"),
    ],
)
async def test_a_bad_edit_is_refused(app, store, parents, json_body, text) -> None:
    base, lines = parents["saved"]
    cid = (await post(app, base, 1, lines[0])).json()["id"]
    response = await request(app, "PATCH", f"{base}/comments/{cid}", json=json_body, person="alex")
    assert response.status_code == 400
    assert response.json()["error"] == text
    assert store.comment_rows[cid]["edited_at"] is None


async def test_a_comment_is_edited_only_through_its_own_parent(app, store, parents) -> None:
    base, lines = parents["saved"]
    cid = (await post(app, base, 1, lines[0])).json()["id"]
    other, _ = parents["assignment"]
    response = await request(
        app, "PATCH", f"{other}/comments/{cid}", json={"body": "x"}, person="alex"
    )
    assert response.status_code == 404
    assert store.comment_rows[cid]["body"] == "Delete this line."


async def test_a_comment_of_another_person_cannot_be_edited(app, store, parents) -> None:
    theirs = await saved(person="mia", name="docs")
    row = await store.add_comment(
        "mia",
        Parent("saved", theirs["id"]),
        target="definition",
        line_no=1,
        line_text="x",
        body="y",
    )
    base, _ = parents["saved"]
    for path in (f"/v1/saved/{theirs['id']}/comments/{row['id']}", f"{base}/comments/{row['id']}"):
        response = await request(app, "PATCH", path, json={"body": "mine now"}, person="alex")
        assert response.status_code == 404
    assert store.comment_rows[row["id"]]["body"] == "y"


async def test_a_comment_is_deleted_only_through_its_own_parent(app, store, parents) -> None:
    base, lines = parents["saved"]
    cid = (await post(app, base, 1, lines[0])).json()["id"]
    other, _ = parents["assignment"]
    response = await request(app, "DELETE", f"{other}/comments/{cid}", person="alex")
    assert response.status_code == 404
    assert cid in store.comment_rows


async def test_a_comment_of_another_person_cannot_be_deleted(app, store, parents) -> None:
    theirs = await saved(person="mia", name="docs")
    row = await store.add_comment(
        "mia",
        Parent("saved", theirs["id"]),
        target="definition",
        line_no=1,
        line_text="x",
        body="y",
    )
    base, _ = parents["saved"]
    for path in (f"/v1/saved/{theirs['id']}/comments/{row['id']}", f"{base}/comments/{row['id']}"):
        assert (await request(app, "DELETE", path, person="alex")).status_code == 404
    assert row["id"] in store.comment_rows


# --- the tools ---------------------------------------------------------------


async def test_assignment_comments_and_resolve_comment(app, store, parents) -> None:
    base, lines = parents["saved"]
    title_line = lines.index("title: Docs") + 1
    first = (await post(app, base, title_line, "title: Docs", "Rename it.")).json()
    # A stale comment: the route refuses a new comment whose line text is on
    # no line, so this one is written as a write of an earlier version was.
    second = await store.add_comment(
        "alex",
        Parent("saved", int(base.rsplit("/", 1)[1])),
        target="definition",
        line_no=1,
        line_text="not the line",
        body="Keep it.",
    )
    async with mcp_session(app) as session:
        got = payload(await session.call_tool("assignment_comments", {"saved": "docs"}))
        assert got["saved"]["name"] == "docs" and got["id"] is None
        assert got["definition"].split("\n") == lines
        assert got["spec"]["title"] == "Docs"
        assert [c["id"] for c in got["comments"]] == [first["id"], second["id"]]
        one, two = got["comments"]
        assert (one["body"], one["line_now"], one["stale"]) == ("Rename it.", "title: Docs", False)
        assert two["stale"] is True and two["line_now"] == lines[0]
        assert "save_assignment('docs', spec)" in got["message"]
        assert "request of the person" in got["message"]
        done = payload(
            await session.call_tool(
                "resolve_comment",
                {
                    "comment_id": first["id"],
                    "resolution": "Renamed\nit.",
                    "applied": ["saved docs"],
                },
            )
        )
        assert done["status"] == "resolved" and done["resolution"] == "Renamed it."
        assert done["applied"] == ["saved docs"]
        again = payload(
            await session.call_tool(
                "resolve_comment", {"comment_id": first["id"], "resolution": "x"}
            )
        )
        assert again["reason"] == "resolved"
        left = payload(await session.call_tool("assignment_comments", {"saved": "docs"}))
    assert [c["id"] for c in left["comments"]] == [second["id"]]
    assert store.comment_rows[first["id"]]["resolution"] == "Renamed it."


async def _three(app, base: str, lines: list[str]) -> list[int]:
    """Three open comments of alex on the first line of ``base``."""
    return [(await post(app, base, 1, lines[0], f"Change {n}.")).json()["id"] for n in (1, 2, 3)]


async def test_resolve_comments_resolves_a_batch_in_one_call(app, store, parents) -> None:
    base, lines = parents["saved"]
    ids = await _three(app, base, lines)
    later = (await post(app, base, 1, lines[0], "Later.")).json()["id"]
    async with mcp_session(app) as session:
        done = payload(
            await session.call_tool(
                "resolve_comments",
                {
                    "resolutions": [
                        {
                            "comment_id": cid,
                            "resolution": f"Did  {cid}.",
                            "applied": ["saved docs"],
                        }
                        for cid in ids
                    ]
                },
            )
        )
        left = payload(await session.call_tool("assignment_comments", {"saved": "docs"}))
    assert done["resolved"] == ids and done["open"] == 1
    assert done["status"] == "resolved" and done["message"] == "3 comments are resolved."
    assert [c["id"] for c in left["comments"]] == [later]
    assert [store.comment_rows[cid]["resolution"] for cid in ids] == [f"Did {cid}." for cid in ids]
    assert [store.comment_rows[cid]["applied"] for cid in ids] == [["saved docs"]] * 3
    assert "resolve_comments([{comment_id, resolution, applied}])" in left["message"]


@pytest.mark.parametrize(
    ("bad", "reason", "says"),
    [
        ("unknown", "not_found", "there is no comment {id}"),
        ("done", "resolved", "comment {id} is already resolved"),
    ],
)
async def test_a_batch_with_one_bad_id_resolves_nothing(
    app, store, parents, bad, reason, says
) -> None:
    base, lines = parents["saved"]
    ids = await _three(app, base, lines)
    if bad == "unknown":
        bad_id = max(store.comment_rows) + 10
    else:
        bad_id = ids[1]
        await get_manager().resolve_comment("alex", bad_id, "Done.", ["task 1"])
    async with mcp_session(app) as session:
        got = payload(
            await session.call_tool(
                "resolve_comments",
                {
                    "resolutions": [
                        {"comment_id": cid, "resolution": "Did it.", "applied": ["saved docs"]}
                        for cid in (ids[0], bad_id, ids[2])
                    ]
                },
            )
        )
    assert got["reason"] == reason
    assert got["message"] == f"nothing is resolved: {says.format(id=bad_id)}"
    assert store.comment_rows[ids[0]]["resolved_at"] is None
    assert store.comment_rows[ids[2]]["resolved_at"] is None


@pytest.mark.parametrize(
    "resolutions",
    [
        [],
        [{"resolution": "Did it.", "applied": ["task 1"]}],
        [{"comment_id": 1, "applied": ["task 1"]}],
        [{"comment_id": 1, "resolution": "Did it."}],
        [{"comment_id": 1, "resolution": "Did it.", "applied": []}],
        [{"comment_id": 1, "resolution": "Did it.", "applied": ["nothing"]}],
    ],
)
async def test_a_batch_refuses_resolutions_that_are_not_a_list_of_id_and_line(
    app, store, parents, resolutions
) -> None:
    base, lines = parents["saved"]
    cid = (await post(app, base, 1, lines[0])).json()["id"]
    items = [{**item, "comment_id": cid} if "comment_id" in item else item for item in resolutions]
    async with mcp_session(app) as session:
        got = payload(await session.call_tool("resolve_comments", {"resolutions": items}))
    assert got["status"] == "rejected"
    assert got["reason"] in ("invalid_arguments", "nothing_applied")
    # The tool schema refuses resolutions that are no list at all.
    not_a_list = await get_manager().resolve_comments("alex", "x")
    assert not_a_list["reason"] == "invalid_arguments"
    assert store.comment_rows[cid]["resolved_at"] is None


async def test_a_batch_names_a_comment_once(app, store, parents) -> None:
    base, lines = parents["saved"]
    cid = (await post(app, base, 1, lines[0])).json()["id"]
    twice = [{"comment_id": cid, "resolution": "Did it.", "applied": ["saved docs"]}] * 2
    async with mcp_session(app) as session:
        got = payload(await session.call_tool("resolve_comments", {"resolutions": twice}))
    assert got["reason"] == "invalid_arguments"
    assert got["message"] == f"comment {cid} is in resolutions two times"
    assert store.comment_rows[cid]["resolved_at"] is None


async def test_a_batch_does_not_reach_the_comments_of_another_person(app, store, parents) -> None:
    base, lines = parents["saved"]
    cid = (await post(app, base, 1, lines[0])).json()["id"]
    async with mcp_session(app, token=MIA) as session:
        got = payload(
            await session.call_tool(
                "resolve_comments",
                {
                    "resolutions": [
                        {"comment_id": cid, "resolution": "Did it.", "applied": ["saved docs"]}
                    ]
                },
            )
        )
    assert got["reason"] == "not_found"
    assert store.comment_rows[cid]["resolved_at"] is None


async def test_assignment_comments_of_a_run(app, store, parents) -> None:
    base, lines = parents["assignment"]
    await post(app, base, 1, lines[0])
    run_id = int(base.rsplit("/", 1)[1])
    async with mcp_session(app) as session:
        got = payload(await session.call_tool("assignment_comments", {"id": run_id}))
    assert got["id"] == run_id and got["saved"] is None
    assert len(got["comments"]) == 1
    assert "start a new run" in got["message"]


@pytest.mark.parametrize("args", [{}, {"saved": "docs", "id": 1}])
async def test_assignment_comments_needs_one_of_saved_and_id(app, parents, args) -> None:
    async with mcp_session(app) as session:
        got = payload(await session.call_tool("assignment_comments", args))
    assert got["reason"] == "invalid_arguments"


async def test_the_tools_do_not_reach_the_comments_of_another_person(app, store, parents) -> None:
    base, lines = parents["saved"]
    cid = (await post(app, base, 1, lines[0])).json()["id"]
    run_id = int(parents["assignment"][0].rsplit("/", 1)[1])
    async with mcp_session(app, token=MIA) as session:
        none = payload(await session.call_tool("assignment_comments", {"saved": "docs"}))
        refused = payload(
            await session.call_tool("resolve_comment", {"comment_id": cid, "resolution": "x"})
        )
        theirs = await session.call_tool("assignment_comments", {"id": run_id})
    assert none["reason"] == "not_found"
    assert refused["reason"] == "not_found"
    assert error(theirs).endswith(f"404 not found: no assignment {run_id}")
    assert store.comment_rows[cid]["resolved_at"] is None


@pytest.mark.parametrize("resolution", ["", "   ", "x" * 301, 5])
async def test_a_bad_resolution_is_refused(app, store, parents, resolution) -> None:
    base, lines = parents["saved"]
    cid = (await post(app, base, 1, lines[0])).json()["id"]
    got = await get_manager().resolve_comment("alex", cid, resolution, ["task 1"])
    assert got["reason"] == "invalid_arguments"
    assert (await get_manager().resolve_comment("alex", "1", "x"))["reason"] == "invalid_arguments"
    assert store.comment_rows[cid]["resolved_at"] is None


async def test_assignment_comments_with_a_bad_or_unknown_name(app) -> None:
    manager = get_manager()
    assert (await manager.open_comments("alex", saved="Bad Name"))["reason"] == "invalid_arguments"
    assert (await manager.open_comments("alex", saved="nothing"))["reason"] == "not_found"
    empty = await manager.save("alex", "empty", spec())
    got = await manager.open_comments("alex", saved="empty")
    assert got["comments"] == [] and got["message"] == "No open comment."
    assert got["saved"] == {"id": empty["id"], "name": "empty"}


def test_a_new_comment_is_checked() -> None:
    lines = {"definition": ["a", "b"]}
    assert comments_mod.new_comment(
        {"line_no": 2, "line_text": "b", "body": " x\r\ny "}, lines
    ) == {
        "target": "definition",
        "line_no": 2,
        "line_text": "b",
        "body": "x\ny",
    }
    with pytest.raises(comments_mod.CommentRefused):
        comments_mod.new_comment("x", lines)
