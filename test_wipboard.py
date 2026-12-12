"""Tests for wipboard. Standard library plus pytest, no fixtures beyond tmp_path."""

from __future__ import annotations

import os
import subprocess
from datetime import datetime, timedelta
import codecs
import json
from pathlib import Path

import pytest

import wipboard


def make_repo(path: Path, when: datetime | None = None, message: str = "work") -> None:
    """Create a git repo at path with one commit, optionally dated and messaged."""
    path.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    if when is not None:
        stamp = when.isoformat() + " +0000"
        env["GIT_AUTHOR_DATE"] = stamp
        env["GIT_COMMITTER_DATE"] = stamp
    subprocess.run(
        ["git", "init", "-b", "main"],
        cwd=path,
        check=True,
        capture_output=True,
        env=env,
    )
    subprocess.run(
        [
            "git",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "user.email=t@e.com",
            "-c",
            "user.name=T",
            "commit",
            "--allow-empty",
            # Git refuses an empty message without this, and an empty subject is
            # exactly the case the %cI%x1f%s split has to survive.
            "--allow-empty-message",
            "-m",
            message,
        ],
        cwd=path,
        check=True,
        capture_output=True,
        env=env,
    )


def commit(repo: Path, when: datetime, message: str = "work") -> None:
    """Add one empty commit to an existing repo, dated and messaged."""
    stamp = when.isoformat() + " +0000"
    env = dict(os.environ)
    env["GIT_AUTHOR_DATE"] = stamp
    env["GIT_COMMITTER_DATE"] = stamp
    subprocess.run(
        [
            "git",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "user.email=t@e.com",
            "-c",
            "user.name=T",
            "commit",
            "--allow-empty",
            "--allow-empty-message",
            "-m",
            message,
        ],
        cwd=repo,
        check=True,
        capture_output=True,
        env=env,
    )


def _store(root: Path, projects: dict) -> dict:
    return {"roots": [root.as_posix()], "projects": projects}


def test_bang_fires_when_commit_is_newer_than_stage(tmp_path: Path) -> None:
    """Catches the ! flag silently stopping: it is the entire value of the tool."""
    now = wipboard.utc_now()
    root = tmp_path / "root"
    root.mkdir()
    make_repo(root / "Suspect", when=now - timedelta(hours=1))
    make_repo(root / "Quiet", when=now - timedelta(days=10))

    store = _store(
        root,
        {
            "Suspect": {
                "stage": "building",
                "note": "",
                "stage_set_at": (now - timedelta(days=2)).isoformat(),
            },
            "Quiet": {
                "stage": "building",
                "note": "",
                "stage_set_at": (now - timedelta(days=1)).isoformat(),
            },
        },
    )
    rows = {row.name: row for row in wipboard.build_rows(store, now)}

    assert "!" in rows["Suspect"].flags
    assert "!" not in rows["Quiet"].flags


def test_folder_with_no_git_degrades(tmp_path: Path) -> None:
    """Catches a git call raising on a plain folder instead of degrading to no git."""
    now = wipboard.utc_now()
    root = tmp_path / "root"
    (root / "Plain").mkdir(parents=True)

    rows = wipboard.build_rows(_store(root, {}), now)
    plain = {row.name: row for row in rows}["Plain"]

    assert "no git" in plain.flags
    assert "!" not in plain.flags
    assert plain.has_git is False
    assert plain.last_commit is None


def test_suspect_row_sorts_above_older_quiet_row(tmp_path: Path) -> None:
    """Catches the sort losing the hoist: a suspect row must outrank an older quiet one."""
    now = wipboard.utc_now()
    root = tmp_path / "root"
    root.mkdir()
    make_repo(root / "Suspect", when=now - timedelta(hours=1))
    make_repo(root / "Quiet", when=now - timedelta(days=40))

    store = _store(
        root,
        {
            "Suspect": {
                "stage": "building",
                "note": "",
                "stage_set_at": (now - timedelta(days=2)).isoformat(),
            },
            # Quiet's stage was set AFTER its last commit, so it carries no "!".
            # If this were older than the commit it would be suspect too, and the
            # staler-first rule inside the suspect group would correctly put it first.
            "Quiet": {
                "stage": "building",
                "note": "",
                "stage_set_at": (now - timedelta(days=30)).isoformat(),
            },
        },
    )
    # ParkedNoGit matches both the parked and the no-git group. No git has to
    # win: while it was grouped as parked, its absent commit date read as oldest
    # and hoisted it above the real parked repo.
    (root / "ParkedNoGit").mkdir()
    make_repo(root / "ParkedRepo", when=now - timedelta(days=5))
    store["projects"]["ParkedNoGit"] = {
        "stage": "parked",
        "note": "",
        "stage_set_at": (now - timedelta(days=90)).isoformat(),
    }
    # Stage set AFTER its last commit, so ParkedRepo carries no "!" and the
    # grouping rule is what this assertion actually exercises.
    store["projects"]["ParkedRepo"] = {
        "stage": "parked",
        "note": "",
        "stage_set_at": (now - timedelta(days=1)).isoformat(),
    }
    names = [row.name for row in wipboard.build_rows(store, now)]

    assert names.index("Suspect") < names.index("Quiet")
    assert names.index("ParkedRepo") < names.index("ParkedNoGit")


def test_invalid_stage_exits_two_without_writing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a rejected stage still rewriting the store."""
    store_file = tmp_path / "projects.json"
    monkeypatch.setattr(wipboard, "store_path", lambda: store_file)
    store_file.write_text('{"roots": [], "projects": {"X": {"stage": "idea"}}}')
    before = store_file.read_bytes()

    code = wipboard.main(["set", "X", "nonsense"])

    assert code == 2
    assert store_file.read_bytes() == before


def test_set_stamps_stage_set_at(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a write path forgetting stage_set_at, which silently kills every flag."""
    store_file = tmp_path / "projects.json"
    monkeypatch.setattr(wipboard, "store_path", lambda: store_file)
    store_file.write_text('{"roots": [], "projects": {"X": {"stage": "idea"}}}')

    code = wipboard.main(["set", "X", "building"])

    assert code == 0
    stored = wipboard.load_store(store_file)["projects"]["X"]
    stamped = datetime.fromisoformat(stored["stage_set_at"])
    assert abs((wipboard.utc_now() - stamped).total_seconds()) < 60


def test_md_only_limits_rows_and_refuses_unknown_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches the public export leaking a private project, or a typo silently dropping one."""
    store_file = tmp_path / "projects.json"
    monkeypatch.setattr(wipboard, "store_path", lambda: store_file)
    root = tmp_path / "root"
    (root / "Public").mkdir(parents=True)
    (root / "Private").mkdir()
    store_file.write_text(json.dumps(_store(root, {"Public": {"stage": "shipped"}, "Private": {"stage": "idea"}})))
    out = tmp_path / "board.md"

    assert wipboard.main(["md", str(out), "--only", "Public"]) == 0
    text = out.read_text(encoding="utf-8")
    assert "| Public |" in text and "Private" not in text

    out.unlink()
    assert wipboard.main(["md", str(out), "--only", "Public", "--only", "Pubic"]) == 2
    assert not out.exists()


def test_init_persists_the_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a mutating command printing success without writing the store."""
    store_file = tmp_path / "projects.json"
    monkeypatch.setattr(wipboard, "store_path", lambda: store_file)
    root = tmp_path / "root"
    (root / "Alpha").mkdir(parents=True)
    (root / ".hidden").mkdir()

    assert wipboard.main(["init", str(root)]) == 0

    saved = json.loads(store_file.read_text(encoding="utf-8"))
    assert root.resolve().as_posix() in saved["roots"]
    assert "Alpha" in saved["projects"]
    assert ".hidden" not in saved["projects"]


def test_git_info_returns_subject_and_changed_count(tmp_path: Path) -> None:
    """Catches a second git process per repo, and a crash on an empty subject."""
    repo = tmp_path / "r"
    make_repo(repo, message="Add the thing")
    info = wipboard.git_info(repo)
    assert info["subject"] == "Add the thing"
    assert info["changed"] == 0


def test_empty_commit_subject_does_not_raise(tmp_path: Path) -> None:
    """Review Focus 2: --format=%cI%x1f%s%x1e yields one field when the subject is empty."""
    repo = tmp_path / "r"
    make_repo(repo, message="")
    info = wipboard.git_info(repo)
    assert info["subject"] == ""


def test_recent_holds_up_to_twenty_commits_newest_first(tmp_path: Path) -> None:
    """Catches the log call going back to -5 or -1, or records arriving oldest first.

    It was -5 until 2026-11-08, when the project page grew a drawer that shows
    the depth behind the five it prints openly. The board still slices what it
    has room for; this is the one place the number is set.
    """
    repo = tmp_path / "r"
    base = datetime(2026, 1, 1, 12, 0)
    make_repo(repo, when=base, message="c0")
    for i in range(1, 7):
        commit(repo, base + timedelta(hours=i), message=f"c{i}")

    info = wipboard.git_info(repo)

    # Seven commits exist, so all seven arrive: twenty is a cap, not a target.
    assert len(info["recent"]) == 7
    assert [entry["subject"] for entry in info["recent"]][:5] == ["c6", "c5", "c4", "c3", "c2"]
    # last_commit and subject keep their old meaning: the first record's.
    assert info["recent"][0]["at"] == info["last_commit"]
    assert info["recent"][0]["subject"] == info["subject"] == "c6"
    assert info["last_commit"] == base + timedelta(hours=6)


def test_recent_holds_the_single_commit_of_a_new_repo(tmp_path: Path) -> None:
    """Catches an off-by-one that drops the only record a fresh repo has."""
    repo = tmp_path / "r"
    make_repo(repo, when=datetime(2026, 1, 1, 12, 0), message="only")

    info = wipboard.git_info(repo)

    assert len(info["recent"]) == 1
    assert info["recent"][0]["subject"] == "only"
    assert info["recent"][0]["at"] == info["last_commit"]


def test_multiline_subject_does_not_split_into_extra_records(tmp_path: Path) -> None:
    """Catches %n as the record separator: a subject can contain newlines."""
    repo = tmp_path / "r"
    base = datetime(2026, 1, 1, 12, 0)
    make_repo(repo, when=base, message="first line\nsecond line\nthird line")
    commit(repo, base + timedelta(hours=1), message="later")

    info = wipboard.git_info(repo)

    assert len(info["recent"]) == 2
    assert info["recent"][0]["subject"] == "later"
    # %s is git's *subject*, which is everything up to the first blank line with
    # newlines collapsed to spaces. The point of this test is that the newlines
    # produce no extra records, not that they survive.
    assert info["recent"][1]["subject"] == "first line second line third line"
    assert info["subject"] == "later"


def test_paths_caps_at_eight_but_changed_counts_every_line(tmp_path: Path) -> None:
    """Catches paths truncating the count, or the count truncating paths."""
    repo = tmp_path / "r"
    make_repo(repo)
    for i in range(11):
        (repo / f"file{i:02d}.txt").write_text("x", encoding="utf-8")

    info = wipboard.git_info(repo)

    assert len(info["paths"]) == 8
    assert info["changed"] == 11
    assert info["paths"][0] == "file00.txt"


def test_folder_with_no_git_returns_none(tmp_path: Path) -> None:
    """Catches git_info inventing a dict for a folder that is not a repo."""
    plain = tmp_path / "plain"
    plain.mkdir()

    assert wipboard.git_info(plain) is None


def test_rows_carry_stage_set_at_and_branch(tmp_path: Path) -> None:
    """Catches build_rows dropping the fields the dashboard renders."""
    now = wipboard.utc_now()
    root = tmp_path / "root"
    root.mkdir()
    make_repo(root / "Alpha")
    store = _store(
        root,
        {
            "Alpha": {
                "stage": "building",
                "note": "",
                "stage_set_at": (now - timedelta(days=2)).isoformat(),
            },
        },
    )

    row = {row.name: row for row in wipboard.build_rows(store, now)}["Alpha"]

    assert row.branch == "main"
    assert isinstance(row.stage_set_at, datetime)


def test_board_payload_shape():
    # This dict is the contract the Worker parses. A silent key rename breaks the
    # dashboard with no local failure, so the shape is asserted exactly.
    rows = [
        wipboard.Row(name="alpha", stage="building", note="n",
                     last_commit=datetime(2026, 10, 20, 12, 0), flags=["!"],
                     has_git=True, branch="main", subject="s", changed=2,
                     stage_set_at=datetime(2026, 10, 1, 9, 0)),
        wipboard.Row(name="beta", stage="idea", note="", last_commit=None,
                     flags=["no git"], has_git=False),
    ]
    p = wipboard.board_payload(rows, datetime(2026, 10, 20, 12, 5), "HOST")
    assert p["version"] == 3
    assert p["generated_at"] == "2026-10-20T12:05:00"
    assert p["host"] == "HOST"
    assert p["projects"][0] == {
        "name": "alpha", "stage": "building", "note": "n",
        "last_commit": "2026-10-20T12:00:00", "stage_set_at": "2026-10-01T09:00:00",
        "flags": ["!"], "has_git": True, "branch": "main", "subject": "s", "changed": 2,
        "recent": [], "uncommitted": [], "next": {"items": [], "source": ""},
        # Version 3. A row built by hand carries no weeks and no first commit,
        # and that stays empty rather than flooring to 8 zero buckets: the floor
        # is for a young project with real git behind it, not for a row with
        # none. Empty weeks is what tells the page to draw no chart at all, so
        # inventing buckets here would put an all-zero chart on every project
        # that has no git, which is the opposite of the intended degradation.
        # stage_set_at stands in for the trail on a project that predates
        # it, so a board built before 2026-11-08 still draws one honest
        # segment rather than none.
        "stage_history": [{"stage": "building", "at": "2026-10-01T09:00:00"}],
        "first_commit": None,
        "weeks": [], "week_start": None,
    }
    assert p["projects"][1]["last_commit"] is None
    assert p["projects"][1]["stage_set_at"] is None


def test_project_next_reads_the_handover_next_section(tmp_path: Path) -> None:
    """Catches the handover source not being read, or its markers surviving."""
    (tmp_path / "HANDOVER.md").write_text(
        "# State\n\n- not this one\n\n## Next\n\n- Ship the thing\n1. Then the other\n",
        encoding="utf-8",
    )

    items, source = wipboard.project_next(tmp_path)

    assert source == "handover"
    assert items == ["Ship the thing", "Then the other"]


def test_project_next_stops_at_the_next_same_or_shallower_heading(tmp_path: Path) -> None:
    """Catches the section swallowing the rest of the file."""
    (tmp_path / "HANDOVER.md").write_text(
        "## Next\n\n- one\n\n## Later\n\n- two\n\n# Appendix\n\n- three\n",
        encoding="utf-8",
    )

    items, source = wipboard.project_next(tmp_path)

    assert source == "handover"
    assert items == ["one"]


def test_project_next_keeps_a_deeper_heading_inside_the_section(tmp_path: Path) -> None:
    """Catches a deeper heading ending the section early."""
    (tmp_path / "HANDOVER.md").write_text(
        "## Next\n\n- one\n\n### detail\n\n- two\n\n## Later\n\n- three\n",
        encoding="utf-8",
    )

    items, source = wipboard.project_next(tmp_path)

    assert source == "handover"
    assert items == ["one", "two"]


def test_project_next_falls_through_to_unchecked_todo_items(tmp_path: Path) -> None:
    """Catches TODO being ignored, or a checked item being offered as next work."""
    (tmp_path / "TODO.md").write_text(
        "- [x] done already\n- [ ] still to do\n- [ ] also to do\n",
        encoding="utf-8",
    )

    items, source = wipboard.project_next(tmp_path)

    assert source == "todo"
    assert items == ["still to do", "also to do"]


def test_project_next_returns_nothing_when_nothing_answers(tmp_path: Path) -> None:
    """Catches an empty folder inventing a source."""
    assert wipboard.project_next(tmp_path) == ([], "")


def test_project_next_on_a_missing_folder_returns_nothing(tmp_path: Path) -> None:
    """Catches a missing folder raising instead of answering nothing."""
    assert wipboard.project_next(tmp_path / "nope") == ([], "")


def test_project_next_caps_items_and_truncates_long_ones(tmp_path: Path) -> None:
    """Catches the caps being dropped: they are a budget for the push body."""
    # The long item goes FIRST. Written seventh it never survives the cap of
    # four, so the truncation half of this test could never have run.
    long_item = "x" * 200
    (tmp_path / "HANDOVER.md").write_text(
        "## Next\n\n"
        + f"- {long_item}\n"
        + "\n".join(f"- item{i}" for i in range(6))
        + "\n",
        encoding="utf-8",
    )

    items, source = wipboard.project_next(tmp_path)

    assert source == "handover"
    assert len(items) == 4
    # One unbroken run of x has no space to back up to, so it cuts at the cap
    # and says so. The ellipsis is the point: a reader cannot otherwise tell a
    # truncated item from a genuinely terse one.
    assert items[0] == "x" * 160 + "…"
    assert items[1] == "item0"


def test_board_payload_carries_recent_uncommitted_and_next() -> None:
    """Catches the v2 keys going missing or arriving in the wrong shape."""
    rows = [
        wipboard.Row(
            name="alpha", stage="building", note="", last_commit=datetime(2026, 10, 20, 12, 0),
            has_git=True,
            recent=[{"at": datetime(2026, 10, 20, 12, 0), "subject": "s" * 200}],
            uncommitted=["p" * 200],
            next_items=["do the thing"],
            next_source="handover",
        ),
    ]

    p = wipboard.board_payload(rows, datetime(2026, 10, 20, 12, 5), "HOST")
    project = p["projects"][0]

    assert p["version"] == 3
    assert project["recent"] == [{"at": "2026-10-20T12:00:00", "subject": "s" * 120}]
    assert project["uncommitted"] == ["p" * 120]
    assert project["next"] == {"items": ["do the thing"], "source": "handover"}


def test_rows_carry_next_items_end_to_end(tmp_path: Path) -> None:
    """Catches build_rows reading the handover but dropping what it found."""
    now = wipboard.utc_now()
    root = tmp_path / "root"
    (root / "Alpha").mkdir(parents=True)
    (root / "Alpha" / "HANDOVER.md").write_text("## Next\n\n- ship it\n", encoding="utf-8")

    row = {row.name: row for row in wipboard.build_rows(_store(root, {}), now)}["Alpha"]

    assert row.next_items == ["ship it"]
    assert row.next_source == "handover"


def test_push_without_config_exits_two_and_leaves_store_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches push rewriting or clearing the store on a failure path."""
    store_file = tmp_path / "projects.json"
    monkeypatch.setattr(wipboard, "store_path", lambda: store_file)
    # HOME decides where the config file is looked for, so point it at an empty
    # directory rather than trusting the machine running the tests.
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.delenv("WIPBOARD_ENDPOINT", raising=False)
    monkeypatch.delenv("WIPBOARD_TOKEN", raising=False)
    store_file.write_text('{"roots": [], "projects": {"X": {"stage": "idea"}}}')
    before = store_file.read_bytes()

    # No network: _post is replaced, so a push that got this far would fail loudly
    # rather than reach out.
    def explode(url: str, token: str, body: bytes) -> int:
        raise AssertionError("push made a network call with no configuration")

    monkeypatch.setattr(wipboard, "_post", explode)

    assert wipboard.main(["push"]) == 2
    assert store_file.read_bytes() == before


def test_env_overrides_config_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The scheduled task passes env vars and has no config file."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("WIPBOARD_ENDPOINT", "https://e.example/api/board")
    monkeypatch.setenv("WIPBOARD_TOKEN", "t")
    assert wipboard.push_config() == ("https://e.example/api/board", "t")


def test_config_with_a_utf8_bom_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a BOM making a valid config look absent.

    PowerShell's Set-Content -Encoding utf8 writes one, so this is the normal
    way the file gets created on Windows, not an exotic case.
    """
    cfg = tmp_path / "config.json"
    cfg.write_bytes(
        codecs.BOM_UTF8 + json.dumps({"endpoint": "https://e/api", "token": "t"}).encode()
    )
    monkeypatch.setattr(wipboard, "config_path", lambda: cfg)
    monkeypatch.delenv("WIPBOARD_ENDPOINT", raising=False)
    monkeypatch.delenv("WIPBOARD_TOKEN", raising=False)
    assert wipboard.push_config() == ("https://e/api", "t")


def test_unreadable_config_reports_itself(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a broken config being reported as a missing key."""
    cfg = tmp_path / "config.json"
    cfg.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(wipboard, "config_path", lambda: cfg)
    monkeypatch.delenv("WIPBOARD_ENDPOINT", raising=False)
    monkeypatch.delenv("WIPBOARD_TOKEN", raising=False)
    with pytest.raises(wipboard.ConfigError, match="Cannot read"):
        wipboard.push_config()


def test_post_sends_a_descriptive_user_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches the push falling back to urllib's default agent.

    Cloudflare's browser integrity check bans Python-urllib by signature and
    returns 403 error 1010 from the edge, so the bearer token never gets looked
    at and the failure looks like an auth problem instead of a user-agent one.
    """
    seen: dict[str, str] = {}

    class _Response:
        status = 204
        url = "https://e/api"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(request, timeout=None):
        seen.update(request.headers)
        return _Response()

    monkeypatch.setattr(wipboard.urllib.request, "urlopen", fake_urlopen)
    assert wipboard._post("https://e/api", "t", b"{}") == 204
    agent = seen.get("User-agent", "")
    assert agent.startswith("wipboard/")
    assert "Python-urllib" not in agent


class _FakeResponse:
    """A urlopen result. `url` is the URL after redirects, as urllib sets it."""

    def __init__(self, url: str, status: int = 204) -> None:
        self.url = url
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_post_sends_the_access_service_token_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches the service token being dropped on the way to the edge.

    Cloudflare Access reads exactly these two header names. A typo in either is
    indistinguishable from sending nothing, and the symptom is a redirect to the
    login page rather than an error that names the header.
    """
    seen: dict[str, str] = {}

    def fake_urlopen(request, timeout=None):
        seen.update(request.headers)
        return _FakeResponse("https://e/api")

    monkeypatch.setattr(wipboard.urllib.request, "urlopen", fake_urlopen)
    assert wipboard._post("https://e/api", "t", b"{}", ("id", "secret")) == 204
    # urllib title-cases header names as it stores them.
    assert seen.get("Cf-access-client-id") == "id"
    assert seen.get("Cf-access-client-secret") == "secret"
    # The bearer is not replaced by the service token. Access answers whether
    # this client may knock; the bearer answers whether the body may be written.
    assert seen.get("Authorization") == "Bearer t"


def test_post_without_a_service_token_sends_no_access_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An endpoint behind no Access policy must not receive empty credentials."""
    seen: dict[str, str] = {}

    def fake_urlopen(request, timeout=None):
        seen.update(request.headers)
        return _FakeResponse("https://e/api")

    monkeypatch.setattr(wipboard.urllib.request, "urlopen", fake_urlopen)
    wipboard._post("https://e/api", "t", b"{}")
    assert not [key for key in seen if key.lower().startswith("cf-access")]


def test_a_redirected_push_fails_instead_of_reporting_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The whole reason this change is not just two extra headers.

    urllib installs HTTPRedirectHandler by default and it rewrites a redirected
    POST into a GET, so without this guard the push follows the redirect,
    fetches HTML, sees 200, and prints "Pushed 19 project(s)" with the board
    never delivered. Unattended every 15 minutes, that is a dashboard going
    stale while every signal says it is fine.

    Measured on 2026-11-08: a wrong service token is a 401 and a missing one
    under a Service Auth policy is a 403, neither of which needs this. The
    redirect is what an *identity* policy does, which the ingest endpoint is
    one deleted Access application away from being behind.
    """

    landed = "https://login.cloudflareaccess.com/cdn-cgi/access/login?meta=eyJhbGciOi.tokenpayload"

    def fake_urlopen(request, timeout=None):
        return _FakeResponse(landed, status=200)

    monkeypatch.setattr(wipboard.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(wipboard.ConfigError, match="redirected") as caught:
        wipboard._post("https://e/api/board", "t", b"{}")
    # The origin is the diagnosis; the query string is a per-request JWT that
    # would land in the scheduled task's log file every 15 minutes.
    message = str(caught.value)
    assert "https://login.cloudflareaccess.com" in message
    assert "tokenpayload" not in message
    assert "meta=" not in message


def test_push_exits_two_when_the_endpoint_redirects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard has to reach the exit code, not just raise inside _post."""
    store_file = tmp_path / "projects.json"
    store_file.write_text('{"roots": [], "projects": {"X": {"stage": "idea"}}}')
    monkeypatch.setattr(wipboard, "store_path", lambda: store_file)
    monkeypatch.setenv("WIPBOARD_ENDPOINT", "https://e.example/api/board")
    monkeypatch.setenv("WIPBOARD_TOKEN", "t")
    monkeypatch.delenv("WIPBOARD_ACCESS_CLIENT_ID", raising=False)
    monkeypatch.delenv("WIPBOARD_ACCESS_CLIENT_SECRET", raising=False)

    def fake_urlopen(request, timeout=None):
        return _FakeResponse("https://login.cloudflareaccess.com/x", status=200)

    monkeypatch.setattr(wipboard.urllib.request, "urlopen", fake_urlopen)
    assert wipboard.main(["push"]) == 2


def test_half_a_service_token_is_an_error_naming_the_missing_half(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Half a service token authenticates nothing and fails as a login redirect.

    Refusing it here names the missing half; letting it through makes the user
    debug an Access redirect instead.
    """
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("WIPBOARD_ACCESS_CLIENT_ID", "id")
    monkeypatch.delenv("WIPBOARD_ACCESS_CLIENT_SECRET", raising=False)
    with pytest.raises(wipboard.ConfigError, match="access_client_secret"):
        wipboard.access_config()


def test_no_service_token_configured_is_not_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Access is optional: the endpoint may be behind Bypass, or behind nothing."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.delenv("WIPBOARD_ACCESS_CLIENT_ID", raising=False)
    monkeypatch.delenv("WIPBOARD_ACCESS_CLIENT_SECRET", raising=False)
    assert wipboard.access_config() is None


def test_readme_links_are_absolute() -> None:
    """Catches a relative link in the README, which is also the PyPI page.

    A relative docs/ link renders on pypi.org and then 404s. 0.1.0 nearly shipped
    with three of them.
    """
    import re

    readme = (Path(__file__).resolve().parent / "README.md").read_text(encoding="utf-8")
    relative = re.findall(r"\]\((?!https?://|#)([^)]+)\)", readme)
    assert not relative, f"README links must be absolute for PyPI: {relative}"


def test_documented_test_counts_match_reality() -> None:
    """Catches the docs stating a test count that stopped being true.

    Every sweep of this repo has found a stale count in docs/OPERATIONS.md: it
    said 12 Python tests when there were 15, and 17 Worker tests when there were
    25. A number in prose rots silently because nothing recounts it. This recounts
    it. If it fails, fix the document rather than the number here.
    """
    import re

    root = Path(__file__).resolve().parent
    ops = (root / "docs" / "OPERATIONS.md").read_text(encoding="utf-8")

    actual_py = len(re.findall(r"^def test_", (root / "test_wipboard.py").read_text(encoding="utf-8"), re.M))
    stated_py = int(re.search(r"# (\d+) tests, the whole suite", ops).group(1))
    assert stated_py == actual_py, f"OPERATIONS.md says {stated_py} Python tests, there are {actual_py}"

    worker_tests = sorted((root / "worker" / "test").glob("*.test.ts"))
    assert worker_tests, "no Worker tests found; the glob or the layout changed"
    actual_worker = sum(
        len(re.findall(r"^\s*it\(", f.read_text(encoding="utf-8"), re.M)) for f in worker_tests
    )
    stated_worker = int(re.search(r"^(\d+) tests plus `tsc", ops, re.M).group(1))
    assert stated_worker == actual_worker, (
        f"OPERATIONS.md says {stated_worker} Worker tests, there are {actual_worker}"
    )


def test_design_doc_numbers_match_the_stylesheet() -> None:
    """Catches DESIGN.md describing a visual system the code stopped having.

    DESIGN.md exists because the Worker's whole design system is one inline
    STYLE constant that is too easy to extend inconsistently. That only works
    while the document is true. The numbers it quotes live in two places by
    necessity (the rule at the code, the system in the doc), and two copies of
    a number drift. These are the ones a reader would act on.

    If it fails, decide which is right and change the other. Do not change the
    number here.
    """
    import re

    root = Path(__file__).resolve().parent
    design = (root / "DESIGN.md").read_text(encoding="utf-8")
    css = (root / "worker" / "src" / "render.ts").read_text(encoding="utf-8")

    # The floor that keeps a week with work taller than a week without.
    stated = re.search(r"[Nn]on-zero buckets floor at \**(\d+)px", design)
    assert stated, "DESIGN.md no longer states the non-zero bar floor"
    actual = re.search(r"\.hist-bar \{[^}]*min-height:\s*(\d+)px", css, re.S)
    assert actual, "the .hist-bar rule no longer sets a min-height"
    assert stated.group(1) == actual.group(1), (
        f"DESIGN.md says the bar floor is {stated.group(1)}px, the stylesheet sets {actual.group(1)}px"
    )

    # The chart's span, which the CLI trims to and the doc describes.
    assert f"capped at {wipboard.WEEK_BUCKETS}" in design, (
        "DESIGN.md's stated cap no longer matches wipboard.WEEK_BUCKETS"
    )
    assert f"floored at {wipboard.WEEK_MIN_BUCKETS} buckets" in design, (
        "DESIGN.md's stated floor no longer matches wipboard.WEEK_MIN_BUCKETS"
    )


def test_handover_stays_a_current_state_note() -> None:
    """Catches HANDOVER.md turning from a current-state note into a log.

    The same file on a sibling project (FamilyRecipes) reached 1,365 lines by
    accumulating everything, began contradicting itself, and a session then acted
    on a superseded line and re-proposed a change that same file recorded as
    already tried and rejected. A doc asking for brevity does not get it.

    When this fails, MOVE the content to its home (README / PRODUCT /
    docs/OPERATIONS / the vault). Never raise MAX_LINES.

    HANDOVER.md is gitignored, so it is absent on a fresh clone and in CI, and
    the test must pass when it is.
    """
    import re

    max_lines = 200
    handover = Path(__file__).resolve().parent / "HANDOVER.md"
    if not handover.exists():
        return

    lines = handover.read_text(encoding="utf-8").splitlines()
    assert len(lines) <= max_lines, (
        f"HANDOVER.md is {len(lines)} lines (max {max_lines}); move content to its home"
    )

    dated = [l for l in lines if re.match(r"^#{1,4} .*\d{4}-\d{2}-\d{2}", l)]
    assert not dated, f"dated headings belong in git log, not the handover: {dated}"


def _cell_row(**kwargs) -> wipboard.Row:
    """A row with the fields the NEXT column reads, overridable per test."""
    fields = {
        "name": "alpha",
        "stage": "building",
        "note": "the curated note",
        "last_commit": datetime(2026, 10, 20, 12, 0),
        "flags": ["!"],
        "has_git": True,
        "branch": "main",
    }
    fields.update(kwargs)
    return wipboard.Row(**fields)


def test_next_column_shows_the_first_next_item_when_it_fits() -> None:
    """Catches the column still printing the note when a next item is in hand."""
    row = _cell_row(next_items=["ship the thing", "then the other"], next_source="handover")

    assert wipboard._note_cell(row) == "!  ship the thing"


def test_next_column_falls_back_to_the_note_when_the_item_is_too_long() -> None:
    """Catches a truncated paragraph: past the cap the author's note wins."""
    long_item = "x" * (wipboard.NEXT_CELL_MAX_CHARS + 1)
    row = _cell_row(next_items=[long_item], next_source="handover")

    assert wipboard._note_cell(row) == "!  the curated note"


def test_next_column_falls_back_to_the_note_with_no_next_items() -> None:
    """Catches an empty next list blanking the column."""
    row = _cell_row(next_items=[], next_source="")

    assert wipboard._note_cell(row) == "!  the curated note"


def test_next_column_keeps_the_flags_first_in_every_case() -> None:
    """Catches the flags being dropped or moved behind the text."""
    fits = _cell_row(next_items=["ship it"], next_source="handover")
    too_long = _cell_row(next_items=["x" * 61], next_source="handover")
    none = _cell_row(next_items=[], next_source="")
    bare = _cell_row(note="", next_items=[], next_source="")

    for row in (fits, too_long, none):
        assert wipboard._note_cell(row).startswith("!  ")
    # No next item and no note leaves just the flags, as before.
    assert wipboard._note_cell(bare) == "!"


def test_both_views_head_the_last_column_next() -> None:
    """Catches the table and the markdown disagreeing about the column."""
    rows = [_cell_row()]

    assert wipboard.render_table(rows, datetime(2026, 10, 20, 14, 0)).splitlines()[0].split()[-1] == "NEXT"
    assert "| PROJECT | STAGE | TOUCHED | NEXT |" in wipboard.render_md(rows).splitlines()


def test_render_project_shows_every_section() -> None:
    """Catches a section going missing from the single-project view."""
    now = datetime(2026, 10, 20, 14, 0)
    row = _cell_row(
        note="CLI and tests done, not published",
        next_items=["Dashboard redesign", "Register the push task"],
        next_source="handover",
        recent=[
            {"at": now - timedelta(hours=2), "subject": "feat(worker): split the sheet"},
            {"at": now - timedelta(hours=3), "subject": "feat(cli): read what is next"},
        ],
        uncommitted=["docs/OPERATIONS.md", "wipboard.py"],
        changed=2,
    )

    out = wipboard.render_project(row, now)

    assert out.splitlines()[0] == "alpha  building  2h"
    assert "main  !" in out
    assert "CLI and tests done, not published" in out
    assert "NEXT  (from HANDOVER.md)" in out
    assert "  - Dashboard redesign" in out
    assert "  - Register the push task" in out
    assert "RECENT" in out
    assert "  2h  feat(worker): split the sheet" in out
    assert "  3h  feat(cli): read what is next" in out
    assert "UNCOMMITTED  (2)" in out
    assert "  docs/OPERATIONS.md" in out
    assert "  wipboard.py" in out


def test_render_project_omits_empty_sections() -> None:
    """Catches a stray heading printed over nothing."""
    now = datetime(2026, 10, 20, 14, 0)
    row = _cell_row(note="", next_items=[], next_source="", recent=[], uncommitted=[], changed=0)

    out = wipboard.render_project(row, now)

    assert "NEXT" not in out
    assert "RECENT" not in out
    assert "UNCOMMITTED" not in out
    assert out.splitlines() == ["alpha  building  2h", "main  !"]


def test_render_project_counts_the_paths_it_did_not_list() -> None:
    """Catches the cap of 8 paths hiding the true total."""
    now = datetime(2026, 10, 20, 14, 0)
    row = _cell_row(uncommitted=[f"file{i}.py" for i in range(8)], changed=11)

    out = wipboard.render_project(row, now)

    assert "UNCOMMITTED  (11)" in out
    assert out.splitlines()[-1] == "  and 3 more"


def test_show_project_returns_one_for_an_unknown_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Catches an unknown name printing an empty block and exiting 0."""
    store_file = tmp_path / "projects.json"
    monkeypatch.setattr(wipboard, "store_path", lambda: store_file)
    store_file.write_text('{"roots": [], "projects": {"Alpha": {"stage": "idea"}}}')

    assert wipboard.main(["show", "Nope"]) == 1
    assert "No project called Nope." in capsys.readouterr().err


def test_show_project_matches_a_name_case_insensitively(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Catches a typed name in the wrong case failing to find the project."""
    store_file = tmp_path / "projects.json"
    monkeypatch.setattr(wipboard, "store_path", lambda: store_file)
    store_file.write_text('{"roots": [], "projects": {"Alpha": {"stage": "building"}}}')

    assert wipboard.main(["show", "alpha"]) == 0
    assert capsys.readouterr().out.splitlines()[0].startswith("Alpha  building")


def test_uncommitted_keeps_the_whole_first_path(tmp_path: Path) -> None:
    """Catches the fixed line[3:] slice eating a character off the first path.

    _git strips the whole status output, so a " M path" line arrives without its
    leading space and a fixed slice turns wipboard.py into ipboard.py. It is
    only ever wrong on the first line, which is why it survived a review.
    """
    repo = tmp_path / "r"
    make_repo(repo, when=datetime(2026, 1, 1, 12, 0))
    (repo / "wipboard.py").write_text("x\n", encoding="utf-8")
    (repo / "second.py").write_text("y\n", encoding="utf-8")

    info = wipboard.git_info(repo)

    assert "wipboard.py" in info["paths"]
    assert "second.py" in info["paths"]
    assert not any(path.startswith("ipboard") for path in info["paths"])


def test_next_item_cut_lands_on_a_word_boundary(tmp_path: Path) -> None:
    """Catches a cut landing mid-word, which reads as a bug and not as a cut."""
    words = ("alpha " * 60).strip()
    (tmp_path / "HANDOVER.md").write_text(f"## Next\n\n- {words}\n", encoding="utf-8")

    items, _ = wipboard.project_next(tmp_path)

    assert items[0].endswith("…")
    assert items[0][:-1].endswith("alpha")
    assert len(items[0]) <= wipboard.NEXT_MAX_CHARS + 1


def test_project_git_info_merges_child_repositories(tmp_path: Path) -> None:
    """Catches a folder of repos still reporting no git, which is the whole bug.

    One real project is three child repositories with 157 commits between them
    and the board showed it as dead because git_info answers None for a folder
    that only contains repos.
    """
    base = datetime(2026, 1, 1, 12, 0)
    project = tmp_path / "project"
    make_repo(project / "app", when=base, message="app work")
    make_repo(project / "api", when=base + timedelta(hours=5), message="api work")
    make_repo(project / "docs", when=base + timedelta(hours=2), message="docs work")
    # One dirty child is enough to make the whole project dirty.
    (project / "docs" / "notes.md").write_text("x\n", encoding="utf-8")

    info = wipboard.project_git_info(project)

    assert info is not None
    # The newest child decides the commit, the branch and the subject.
    assert info["last_commit"] == base + timedelta(hours=5)
    assert info["branch"] == "main"
    assert info["subject"] == "api work"
    assert info["dirty"] is True
    # No upstream anywhere, so ahead sums to zero; changed sums the one file.
    assert info["ahead"] == 0
    assert info["changed"] == 1


def test_project_git_info_prefixes_child_paths_with_the_child_name(tmp_path: Path) -> None:
    """Catches a child path shown under the parent without its folder prefix.

    "src/app.ts" inside budgerr-app must read "budgerr-app/src/app.ts", because
    the path is displayed under the parent project and has to resolve from there.
    """
    project = tmp_path / "project"
    child = project / "budgerr-app"
    make_repo(child, when=datetime(2026, 1, 1, 12, 0))
    (child / "src").mkdir()
    (child / "src" / "app.ts").write_text("x\n", encoding="utf-8")
    # Staged, not merely created. `git status --porcelain` collapses a wholly
    # untracked directory to "src/" and never names the file inside it, so an
    # unstaged file here would test the prefix against "src/" and prove nothing
    # about joining a path that itself contains a slash. That collapsing is
    # git_info's long-standing behaviour and is not this function's business.
    subprocess.run(["git", "add", "src/app.ts"], cwd=child, check=True, capture_output=True)

    info = wipboard.project_git_info(project)

    assert info["paths"] == ["budgerr-app/src/app.ts"]


def test_project_git_info_on_a_repo_matches_git_info(tmp_path: Path) -> None:
    """Catches the common path drifting: a repo folder must answer exactly as before."""
    repo = tmp_path / "repo"
    make_repo(repo, when=datetime(2026, 1, 1, 12, 0), message="only")
    (repo / "wipboard.py").write_text("x\n", encoding="utf-8")

    assert wipboard.project_git_info(repo) == wipboard.git_info(repo)


def test_project_git_info_returns_none_when_no_child_is_a_repo(tmp_path: Path) -> None:
    """Catches a plain folder of plain folders inventing git state."""
    project = tmp_path / "project"
    (project / "one").mkdir(parents=True)
    (project / "two").mkdir()

    assert wipboard.project_git_info(project) is None


def test_project_git_info_recent_is_newest_first_across_children_and_capped(
    tmp_path: Path,
) -> None:
    """Catches recent concatenated in child order, or the cap dropped."""
    base = datetime(2026, 1, 1, 12, 0)
    project = tmp_path / "project"
    # Interleaved in time on purpose: child order and time order disagree, so a
    # merge that forgot to sort cannot pass by accident.
    make_repo(project / "a", when=base, message="a0")
    commit(project / "a", base + timedelta(hours=4), message="a1")
    commit(project / "a", base + timedelta(hours=8), message="a2")
    make_repo(project / "b", when=base + timedelta(hours=1), message="b0")
    commit(project / "b", base + timedelta(hours=5), message="b1")
    commit(project / "b", base + timedelta(hours=9), message="b2")

    info = wipboard.project_git_info(project)

    # Six commits across the two children, all inside the cap of 20.
    assert [entry["subject"] for entry in info["recent"]] == ["b2", "a2", "b1", "a1", "b0", "a0"]
    assert len(info["recent"]) == 6
    assert info["recent"][0]["at"] == info["last_commit"]


def test_weeks_are_oldest_first_and_a_commit_lands_in_its_own_bucket(tmp_path: Path) -> None:
    """Catches the buckets reversed, or a commit counted one bucket off its age."""
    now = datetime(2026, 10, 20, 12, 0)
    repo = tmp_path / "r"
    # 3 days old is the newest bucket, 10 days old is the second newest, and
    # 100 days old is bucket 25 - 14 = 11.
    make_repo(repo, when=now - timedelta(days=100), message="old")
    commit(repo, now - timedelta(days=10), message="middle")
    commit(repo, now - timedelta(days=3), message="recent")

    weeks = wipboard.git_info(repo, now)["weeks"]

    assert len(weeks) == 26
    assert weeks[25] == 1
    assert weeks[24] == 1
    assert weeks[11] == 1
    assert sum(weeks) == 3


def test_git_info_returns_26_buckets_whatever_the_repository_age(tmp_path: Path) -> None:
    """Catches the span being trimmed in git_info, which would break the merge sum."""
    now = datetime(2026, 10, 20, 12, 0)
    young = tmp_path / "young"
    make_repo(young, when=now - timedelta(days=2))
    old = tmp_path / "old"
    make_repo(old, when=now - timedelta(days=400))

    assert len(wipboard.git_info(young, now)["weeks"]) == 26
    assert len(wipboard.git_info(old, now)["weeks"]) == 26
    # A commit older than the 182-day window falls in no bucket at all.
    assert sum(wipboard.git_info(old, now)["weeks"]) == 0
    assert wipboard.git_info(old, now)["first_commit"] == now - timedelta(days=400)


def test_multi_repo_weeks_sum_and_first_commit_is_the_earliest(tmp_path: Path) -> None:
    """Catches a merged project charting one child, or dating itself from the newest."""
    now = datetime(2026, 10, 20, 12, 0)
    project = tmp_path / "project"
    make_repo(project / "a", when=now - timedelta(days=30), message="a0")
    commit(project / "a", now - timedelta(days=3), message="a1")
    make_repo(project / "b", when=now - timedelta(days=60), message="b0")
    commit(project / "b", now - timedelta(days=3), message="b1")

    info = wipboard.project_git_info(project, now)

    a = wipboard.git_info(project / "a", now)["weeks"]
    b = wipboard.git_info(project / "b", now)["weeks"]
    assert info["weeks"] == [left + right for left, right in zip(a, b)]
    assert info["weeks"][25] == 2
    assert info["first_commit"] == now - timedelta(days=60)


def test_payload_weeks_start_at_the_first_commit_and_floor_at_eight() -> None:
    """Catches a fixed 26-week axis, which draws a young project as a long flat run."""
    now = datetime(2026, 10, 20, 12, 0)
    # 70 days old: the first commit is in bucket 25 - 10 = 15, so 11 buckets
    # remain, above the floor of 8.
    weeks = [0] * 26
    weeks[15] = 4
    weeks[25] = 2
    row = wipboard.Row(
        name="alpha", stage="building", note="", last_commit=now,
        has_git=True, weeks=weeks, first_commit=now - timedelta(days=70, hours=1),
    )
    # 10 days old: only 2 buckets remain, so the floor keeps the last 8.
    young = wipboard.Row(
        name="beta", stage="idea", note="", last_commit=now,
        has_git=True, weeks=[0] * 25 + [3], first_commit=now - timedelta(days=10),
    )

    p = wipboard.board_payload([row, young], now, "HOST")

    assert p["projects"][0]["weeks"] == weeks[15:]
    assert p["projects"][0]["week_start"] == (now - timedelta(days=11 * 7)).isoformat()
    assert p["projects"][1]["weeks"] == [0] * 7 + [3]
    assert p["projects"][1]["week_start"] == (now - timedelta(days=8 * 7)).isoformat()


def test_set_appends_to_stage_history_and_never_rewrites_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches the trail being replaced by the latest stage, which is not a trail."""
    store_file = tmp_path / "projects.json"
    monkeypatch.setattr(wipboard, "store_path", lambda: store_file)
    store_file.write_text('{"roots": [], "projects": {"X": {"stage": "idea"}}}')

    assert wipboard.main(["set", "X", "building"]) == 0
    first = wipboard.load_store(store_file)["projects"]["X"]["stage_history"]
    assert wipboard.main(["set", "X", "testing"]) == 0
    stored = wipboard.load_store(store_file)["projects"]["X"]

    assert [entry["stage"] for entry in stored["stage_history"]] == ["building", "testing"]
    # The earlier entry is byte-identical: an append, not a rewrite.
    assert stored["stage_history"][0] == first[0]
    # Each entry is stamped with the same instant as stage_set_at.
    assert stored["stage_history"][-1]["at"] == stored["stage_set_at"]


def test_payload_prepends_an_inferred_entry_and_never_stores_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches the inferred entry being written to the store, or not marked."""
    store_file = tmp_path / "projects.json"
    monkeypatch.setattr(wipboard, "store_path", lambda: store_file)
    store_file.write_text('{"roots": [], "projects": {"X": {"stage": "idea"}}}')
    assert wipboard.main(["set", "X", "building"]) == 0
    before = store_file.read_bytes()

    now = datetime(2026, 10, 20, 12, 0)
    row = wipboard.Row(
        name="X", stage="building", note="", last_commit=now, has_git=True,
        first_commit=now - timedelta(days=40),
        stage_history=wipboard.load_store(store_file)["projects"]["X"]["stage_history"],
    )
    project = wipboard.board_payload([row], now, "HOST")["projects"][0]

    assert project["stage_history"][0] == {
        "stage": "building",
        "at": (now - timedelta(days=40)).isoformat(),
        "inferred": True,
    }
    assert len(project["stage_history"]) == 2
    assert project["first_commit"] == (now - timedelta(days=40)).isoformat()
    # Nothing was written: the payload is derived, and the store is untouched.
    assert store_file.read_bytes() == before
    assert "inferred" not in store_file.read_text(encoding="utf-8")


def test_inferred_entry_carries_the_current_stage_with_no_history() -> None:
    """Catches an empty trail producing no entry, or the wrong stage in it."""
    now = datetime(2026, 10, 20, 12, 0)
    row = wipboard.Row(
        name="alpha", stage="testing", note="", last_commit=now,
        has_git=True, first_commit=now - timedelta(days=20),
    )

    project = wipboard.board_payload([row], now, "HOST")["projects"][0]

    assert project["stage_history"] == [
        {"stage": "testing", "at": (now - timedelta(days=20)).isoformat(), "inferred": True}
    ]


def test_stage_set_at_seeds_the_trail_when_there_is_no_history() -> None:
    """Catches the band claiming the current stage has held since the first commit.

    Every project that existed before the trail did has a stage_set_at and an
    empty stage_history. Ignoring it put "building since 61 weeks ago" in the
    band under a card reading "36d in stage".
    """
    now = datetime(2026, 10, 20, 12, 0)
    set_at = now - timedelta(days=36)
    row = wipboard.Row(
        name="alpha", stage="building", note="", last_commit=now,
        has_git=True, first_commit=now - timedelta(days=400),
        stage_set_at=set_at,
    )

    trail = wipboard.board_payload([row], now, "HOST")["projects"][0]["stage_history"]

    assert trail == [
        {"stage": "building", "at": (now - timedelta(days=400)).isoformat(), "inferred": True},
        {"stage": "building", "at": set_at.isoformat()},
    ]


def test_a_recorded_trail_wins_over_stage_set_at() -> None:
    """Catches the seed being prepended to a real trail instead of standing in for it."""
    now = datetime(2026, 10, 20, 12, 0)
    row = wipboard.Row(
        name="alpha", stage="shipped", note="", last_commit=now,
        has_git=True, first_commit=now - timedelta(days=40),
        stage_set_at=now - timedelta(days=1),
        stage_history=[{"stage": "building", "at": (now - timedelta(days=10)).isoformat()}],
    )

    trail = wipboard.board_payload([row], now, "HOST")["projects"][0]["stage_history"]

    assert [e["stage"] for e in trail] == ["building", "building"]
    assert trail[0]["inferred"] is True


def test_payload_version_is_three() -> None:
    """Catches the CLI shipping v3 fields under a version the Worker refuses."""
    assert wipboard.PAYLOAD_VERSION == 3


def test_recent_can_carry_more_than_five_commits(tmp_path: Path) -> None:
    """Catches the log call going back to -5, which truncates the project page."""
    repo = tmp_path / "r"
    base = datetime(2026, 1, 1, 12, 0)
    make_repo(repo, when=base, message="c0")
    for i in range(1, 8):
        commit(repo, base + timedelta(hours=i), message=f"c{i}")

    info = wipboard.git_info(repo)

    assert len(info["recent"]) == 8
    assert info["recent"][0]["subject"] == "c7"


def test_phase_contract_lines() -> None:
    """Catches the ## Phase grammar drifting from the contract it shares.

    delegation-pipeline's `delegate advise` owns this grammar. wipboard parses
    it separately on purpose, so these are the same lines both sides test.
    """
    assert wipboard.parse_phase_line(
        "building (since 2026-11-20): kitchen sign-off flow"
    ) == ("building", datetime(2026, 11, 20))
    assert wipboard.parse_phase_line("shipped (since 2026-10-01)") is not None
    assert wipboard.parse_phase_line("Building (since 2026-11-20)")[0] == "building"
    # A word outside STAGES is no phase, and so is a line with no date at all.
    assert wipboard.parse_phase_line("deploying (since 2026-11-20)") is None
    assert wipboard.parse_phase_line("building") is None


def test_phase_line_overrides_store(tmp_path: Path) -> None:
    """Catches the stored stage winning over a phase the folder declares."""
    now = wipboard.utc_now()
    root = tmp_path / "root"
    make_repo(root / "Alpha")
    (root / "Alpha" / "CLAUDE.md").write_text(
        "# P\n\n## Phase\ntesting (since 2026-11-20)\n", encoding="utf-8"
    )
    store = _store(
        root,
        {
            "Alpha": {
                "stage": "idea",
                "note": "",
                "stage_set_at": (now - timedelta(days=2)).isoformat(),
            },
        },
    )

    row = {row.name: row for row in wipboard.build_rows(store, now)}["Alpha"]

    assert row.stage == "testing"
    assert row.stage_set_at == datetime(2026, 11, 20)
    assert row.stage_source == "CLAUDE.md"


def test_invalid_phase_line_falls_back_to_store(tmp_path: Path) -> None:
    """Catches an unknown phase word being taken as a stage anyway."""
    now = wipboard.utc_now()
    root = tmp_path / "root"
    make_repo(root / "Alpha")
    (root / "Alpha" / "CLAUDE.md").write_text(
        "# P\n\n## Phase\ndeploying (since 2026-11-20)\n", encoding="utf-8"
    )
    store = _store(
        root,
        {
            "Alpha": {
                "stage": "idea",
                "note": "",
                "stage_set_at": (now - timedelta(days=2)).isoformat(),
            },
        },
    )

    row = {row.name: row for row in wipboard.build_rows(store, now)}["Alpha"]

    assert row.stage == "idea"
    assert row.stage_source == "store"


def test_set_warns_when_claude_md_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Catches a set that looks like it worked while the folder overrides it."""
    store_file = tmp_path / "projects.json"
    monkeypatch.setattr(wipboard, "store_path", lambda: store_file)
    root = tmp_path / "root"
    (root / "Alpha").mkdir(parents=True)
    (root / "Alpha" / "CLAUDE.md").write_text(
        "# P\n\n## Phase\nbuilding (since 2026-11-20)\n", encoding="utf-8"
    )
    store = _store(root, {"Alpha": {"stage": "idea", "note": "", "stage_set_at": None}})
    store_file.write_text(json.dumps(store), encoding="utf-8")

    assert wipboard.cmd_set(store, "Alpha", "shipped", None) == 0
    assert "CLAUDE.md declares a phase, and it wins" in capsys.readouterr().err
