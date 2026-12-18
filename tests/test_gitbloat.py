import json
import os
import random
import subprocess
import sys

import pytest

from gitbloat import (
    GitError,
    filter_blobs,
    format_size,
    group_by_directory,
    group_by_extension,
    group_by_path,
    parse_size,
    scan_repo,
)
from gitbloat.cli import main


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True,
                   capture_output=True, text=True)


def write(repo, relpath, size, seed=1):
    path = repo / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    path.write_bytes(rng.randbytes(size))
    return path


@pytest.fixture()
def repo(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.email", "test@example.com")
    git(tmp_path, "config", "user.name", "Test")
    write(tmp_path, "src/app.py", 200, seed=1)
    write(tmp_path, "assets/logo.png", 5_000, seed=2)
    write(tmp_path, "assets/intro.mp4", 60_000, seed=3)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "initial")
    # Delete the big video: gone from HEAD, still in history.
    git(tmp_path, "rm", "-q", "assets/intro.mp4")
    write(tmp_path, "data/dataset.csv", 30_000, seed=4)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "drop video, add dataset")
    return tmp_path


# --- size parsing / formatting -------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("500", 500),
    ("10KB", 10_000),
    ("10KiB", 10_240),
    ("1.5MB", 1_500_000),
    ("2M", 2 * 1024**2),
    ("1GiB", 1024**3),
    (" 3 gb ", 3 * 1000**3),
])
def test_parse_size(text, expected):
    assert parse_size(text) == expected


@pytest.mark.parametrize("text", ["", "abc", "10XB", "-5MB", "MB"])
def test_parse_size_invalid(text):
    with pytest.raises(ValueError):
        parse_size(text)


@pytest.mark.parametrize("num,expected", [
    (0, "0 B"), (812, "812 B"), (1024, "1.0 KiB"),
    (1536, "1.5 KiB"), (5 * 1024**2, "5.0 MiB"), (3 * 1024**3, "3.0 GiB"),
])
def test_format_size(num, expected):
    assert format_size(num) == expected


# --- scanning -------------------------------------------------------------

def test_scan_finds_deleted_blob_in_history(repo):
    report = scan_repo(str(repo))
    by_path = {b.path: b for b in report.blobs}
    assert by_path["assets/intro.mp4"].size == 60_000
    assert by_path["assets/intro.mp4"].in_head is False
    assert by_path["assets/intro.mp4"].where == "history"
    assert by_path["data/dataset.csv"].in_head is True
    assert report.blobs[0].path == "assets/intro.mp4"  # largest first
    assert report.history_only_bytes == 60_000
    assert report.head_blob_bytes == 200 + 5_000 + 30_000
    assert report.total_blob_bytes == 95_200


def test_scan_empty_repo(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    report = scan_repo(str(tmp_path))
    assert report.blobs == []
    assert report.total_blob_bytes == 0


def test_scan_not_a_repo(tmp_path):
    with pytest.raises(GitError):
        scan_repo(str(tmp_path))


def test_scan_path_with_spaces(repo):
    write(repo, "my files/big file.bin", 7_000, seed=9)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "spaces")
    report = scan_repo(str(repo))
    assert any(b.path == "my files/big file.bin" and b.size == 7_000
               for b in report.blobs)


def test_include_unreachable(repo):
    orphan = write(repo, "orphan.bin", 9_000, seed=10)
    git(repo, "hash-object", "-w", str(orphan))
    orphan.unlink()

    plain = scan_repo(str(repo))
    assert all(b.size != 9_000 for b in plain.blobs)

    full = scan_repo(str(repo), include_unreachable=True)
    dangling = [b for b in full.blobs if not b.reachable]
    assert len(dangling) == 1
    assert dangling[0].size == 9_000
    assert dangling[0].where == "unreachable"
    assert full.unreachable_bytes == 9_000


def test_bare_repo(repo, tmp_path):
    bare = tmp_path.parent / (tmp_path.name + "-bare.git")
    # file:// forces a real pack transfer (a plain local clone hardlinks
    # loose objects instead, leaving pack_bytes at 0).
    subprocess.run(["git", "clone", "-q", "--bare", f"file://{repo}", str(bare)],
                   check=True, capture_output=True)
    report = scan_repo(str(bare))
    assert report.blobs[0].path == "assets/intro.mp4"
    assert report.pack_bytes > 0


# --- filters and grouping ---------------------------------------------------

def test_filters(repo):
    report = scan_repo(str(repo))
    assert [b.path for b in filter_blobs(report.blobs, min_size=10_000)] == [
        "assets/intro.mp4", "data/dataset.csv"]
    assert [b.path for b in filter_blobs(report.blobs, extensions=["mp4"])] == [
        "assets/intro.mp4"]
    assert [b.path for b in filter_blobs(report.blobs, history_only=True)] == [
        "assets/intro.mp4"]
    assert all(b.in_head for b in filter_blobs(report.blobs, in_head_only=True))
    assert [b.path for b in filter_blobs(
        report.blobs, exclude_globs=["assets/*"], min_size=1_000)] == [
        "data/dataset.csv"]
    assert [b.path for b in filter_blobs(
        report.blobs, include_globs=["data/*"])] == ["data/dataset.csv"]


def test_group_by_path_counts_versions(repo):
    for seed, size in [(20, 4_000), (21, 6_000)]:
        write(repo, "assets/logo.png", size, seed=seed)
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", f"logo {size}")
    groups = group_by_path(scan_repo(str(repo)).blobs)
    logo = next(g for g in groups if g.path == "assets/logo.png")
    assert logo.versions == 3
    assert logo.total_size == 5_000 + 4_000 + 6_000
    assert logo.largest_size == 6_000
    assert logo.in_head is True
    assert groups[0].path == "assets/intro.mp4"


def test_group_by_extension_and_directory(repo):
    report = scan_repo(str(repo))
    by_ext = {g["name"]: g for g in group_by_extension(report.blobs)}
    assert by_ext[".mp4"]["total_size"] == 60_000
    assert by_ext[".png"]["blobs"] == 1
    by_dir = {g["name"]: g for g in group_by_directory(report.blobs)}
    assert by_dir["assets/"]["total_size"] == 65_000
    assert by_dir["data/"]["total_size"] == 30_000


# --- CLI --------------------------------------------------------------------

def test_cli_table(repo, capsys):
    assert main([str(repo)]) == 0
    out = capsys.readouterr()
    assert "assets/intro.mp4" in out.out
    assert "history" in out.out
    assert "history only" in out.err  # summary stays off stdout


def test_cli_json(repo, capsys):
    assert main([str(repo), "--json", "--top", "2"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["blob_count"] == 4
    assert payload["history_only_bytes"] == 60_000
    assert [b["path"] for b in payload["blobs"]] == [
        "assets/intro.mp4", "data/dataset.csv"]
    assert payload["blobs"][0]["where"] == "history"


def test_cli_by_path_json(repo, capsys):
    assert main([str(repo), "--json", "--by-path"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["by_path"][0]["path"] == "assets/intro.mp4"


def test_cli_fail_over(repo, capsys):
    assert main([str(repo), "--fail-over", "50KB"]) == 1
    assert "over" in capsys.readouterr().err
    assert main([str(repo), "--fail-over", "1MB", "--quiet"]) == 0


def test_cli_not_a_repo(tmp_path, capsys):
    assert main([str(tmp_path)]) == 2
    assert "not a git repository" in capsys.readouterr().err


def test_cli_conflicting_flags(repo):
    with pytest.raises(SystemExit):
        main([str(repo), "--history-only", "--in-head"])


def test_cli_bad_size(repo):
    with pytest.raises(SystemExit):
        main([str(repo), "--min-size", "lots"])


def test_cli_subprocess(repo):
    env = dict(os.environ)
    src = os.path.join(os.path.dirname(__file__), "..", "src")
    env["PYTHONPATH"] = os.path.abspath(src)
    proc = subprocess.run(
        [sys.executable, "-m", "gitbloat", str(repo), "--history-only"],
        capture_output=True, text=True, env=env)
    assert proc.returncode == 0
    assert "assets/intro.mp4" in proc.stdout
    assert "dataset.csv" not in proc.stdout
