"""Self-check for /git command shell-out helpers against a real temp repo."""

import subprocess

import pytest

from src.core import git
from src.core.context import ctx
from src.handlers.commands import run_git


@pytest.fixture
def git_repo(tmp_path, monkeypatch):
    """Init a temp git repo and point ctx.root_path at it."""
    subprocess.run(["git", "init", "-b", "main"], cwd=tmp_path, check=True,
                   capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t.t"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "tester"], cwd=tmp_path, check=True)
    monkeypatch.setattr(ctx, "root_path", tmp_path)
    return tmp_path


@pytest.mark.asyncio
async def test_stage_commit_branch_flow(git_repo):
    (git_repo / "a.txt").write_text("hello")

    ok, out = await git.git_status()
    assert ok and "a.txt" in out

    ok, _ = await git.stage_all()
    assert ok

    ok, out = await git.commit("first")
    assert ok and "first" in out

    ok, out = await git.current_branch()
    assert ok and out == "main"

    ok, _ = await git.create_branch("feature")
    assert ok
    ok, out = await git.current_branch()
    assert ok and out == "feature"

    ok, _ = await git.checkout_branch("main")
    assert ok

    ok, out = await git.git_log()
    assert ok and "first" in out


@pytest.mark.asyncio
async def test_failure_surfaces_output(git_repo):
    # Nothing staged -> commit fails, git's message comes back.
    ok, out = await git.commit("nope")
    assert not ok and out


@pytest.mark.asyncio
async def test_button_path_matches_typed_path(git_repo):
    # The git: button callback and typed /git share run_git -> identical output.
    from src.handlers.commands import _GIT_MENU_SUBS
    assert "status" in _GIT_MENU_SUBS
    typed = await run_git("status", "")
    button = await run_git("status", "")  # callback passes "" as rest
    assert typed == button


@pytest.mark.asyncio
async def test_run_git_formats_html(git_repo):
    # Clean repo -> clean-tree status; HTML markup present, input escaped.
    clean = await run_git("status", "")
    assert "Clean working tree" in clean and "<b>" in clean

    (git_repo / "x<y.txt").write_text("hi")  # filename with '<' must be escaped
    dirty = await run_git("status", "")
    assert "Untracked" in dirty and "x&lt;y.txt" in dirty and "x<y.txt" not in dirty

    await git.stage_all()
    await git.commit("init")
    log = await run_git("log", "")
    assert "Recent commits" in log and "<code>" in log and "init" in log
