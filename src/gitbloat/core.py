"""Core scanning logic for gitbloat.

Finds the largest blobs in a repository's history -- including files that
were deleted long ago but still live in ``.git`` -- using only plumbing
commands (``rev-list``, ``cat-file``, ``ls-tree``, ``count-objects``).
No third-party dependencies; the ``git`` binary is the only requirement.
"""

from __future__ import annotations

import fnmatch
import os
import re
import subprocess
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Set

__all__ = [
    "Blob",
    "PathGroup",
    "Report",
    "GitError",
    "scan_repo",
    "filter_blobs",
    "group_by_path",
    "group_by_extension",
    "group_by_directory",
    "parse_size",
    "format_size",
]

_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([kmgtp]?i?b?)?\s*$", re.IGNORECASE)
_SIZE_MULTIPLIERS = {
    "": 1,
    "b": 1,
    "k": 1024,
    "kb": 1000,
    "kib": 1024,
    "m": 1024**2,
    "mb": 1000**2,
    "mib": 1024**2,
    "g": 1024**3,
    "gb": 1000**3,
    "gib": 1024**3,
    "t": 1024**4,
    "tb": 1000**4,
    "tib": 1024**4,
    "p": 1024**5,
    "pb": 1000**5,
    "pib": 1024**5,
}


def parse_size(text: str) -> int:
    """Parse a human size like ``500``, ``10KB``, ``1.5MB`` or ``2GiB`` to bytes.

    Bare numbers are bytes. ``KB``/``MB``/... are decimal (1000-based);
    ``K``/``M``/... and ``KiB``/``MiB``/... are binary (1024-based).
    Raises ``ValueError`` on anything unparseable.
    """
    match = _SIZE_RE.match(text or "")
    if not match:
        raise ValueError(f"invalid size: {text!r} (try 500, 10KB, 1.5MB, 2GiB)")
    number, suffix = match.groups()
    suffix = (suffix or "").lower()
    if suffix not in _SIZE_MULTIPLIERS:
        raise ValueError(f"invalid size suffix in {text!r}")
    return int(float(number) * _SIZE_MULTIPLIERS[suffix])


def format_size(num_bytes: int) -> str:
    """Format bytes as a compact human size, e.g. ``812 B``, ``1.4 MiB``."""
    value = float(num_bytes)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if abs(value) < 1024 or unit == "PiB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} PiB"  # pragma: no cover


class GitError(RuntimeError):
    """Raised when git cannot be run or the path is not a repository."""


@dataclass(frozen=True)
class Blob:
    """One blob object found in the repository."""

    oid: str
    size: int  # uncompressed size in bytes
    path: str = ""  # a path this blob had in history ("" if unknown)
    in_head: bool = False  # present in HEAD's tree right now
    reachable: bool = True  # reachable from some ref

    @property
    def where(self) -> str:
        if not self.reachable:
            return "unreachable"
        return "HEAD" if self.in_head else "history"

    @property
    def extension(self) -> str:
        name = os.path.basename(self.path)
        if "." not in name or name.startswith(".") and name.count(".") == 1:
            return "(none)"
        return "." + name.rsplit(".", 1)[1].lower()

    def to_dict(self) -> dict:
        return {
            "oid": self.oid,
            "size": self.size,
            "size_human": format_size(self.size),
            "path": self.path,
            "in_head": self.in_head,
            "reachable": self.reachable,
            "where": self.where,
        }


@dataclass
class Report:
    """Result of scanning one repository."""

    repo: str
    blobs: List[Blob] = field(default_factory=list)  # sorted largest-first
    pack_bytes: int = 0  # size of pack files on disk (compressed)
    loose_bytes: int = 0  # size of loose objects on disk (compressed)
    object_count: int = 0  # total objects git reports (all types)

    @property
    def total_blob_bytes(self) -> int:
        return sum(b.size for b in self.blobs)

    @property
    def head_blob_bytes(self) -> int:
        return sum(b.size for b in self.blobs if b.in_head)

    @property
    def history_only_bytes(self) -> int:
        """Bytes in blobs that no longer exist in HEAD -- pure bloat."""
        return sum(b.size for b in self.blobs if b.reachable and not b.in_head)

    @property
    def unreachable_bytes(self) -> int:
        return sum(b.size for b in self.blobs if not b.reachable)

    @property
    def git_dir_bytes(self) -> int:
        return self.pack_bytes + self.loose_bytes

    def to_dict(self, blobs: Optional[Sequence[Blob]] = None) -> dict:
        shown = self.blobs if blobs is None else blobs
        return {
            "repo": self.repo,
            "blob_count": len(self.blobs),
            "total_blob_bytes": self.total_blob_bytes,
            "head_blob_bytes": self.head_blob_bytes,
            "history_only_bytes": self.history_only_bytes,
            "unreachable_bytes": self.unreachable_bytes,
            "pack_bytes": self.pack_bytes,
            "loose_bytes": self.loose_bytes,
            "git_dir_bytes": self.git_dir_bytes,
            "object_count": self.object_count,
            "blobs": [b.to_dict() for b in shown],
        }


@dataclass(frozen=True)
class PathGroup:
    """All versions of one path, aggregated."""

    path: str
    versions: int
    total_size: int
    largest_size: int
    in_head: bool

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "versions": self.versions,
            "total_size": self.total_size,
            "total_size_human": format_size(self.total_size),
            "largest_size": self.largest_size,
            "in_head": self.in_head,
        }


def _git(repo: str, args: Sequence[str], input_text: Optional[str] = None,
         check: bool = True) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run(
            ["git", "-c", "core.quotepath=false", "-C", repo, *args],
            input=input_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="surrogateescape",
        )
    except FileNotFoundError as exc:
        raise GitError("git executable not found on PATH") from exc
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip().splitlines()
        raise GitError(detail[0] if detail else f"git {' '.join(args)} failed")
    return proc


def _head_blob_oids(repo: str) -> Set[str]:
    proc = _git(repo, ["ls-tree", "-r", "-z", "HEAD"], check=False)
    if proc.returncode != 0:
        return set()  # unborn HEAD / empty repo
    oids: Set[str] = set()
    for entry in proc.stdout.split("\0"):
        if "\t" not in entry:
            continue
        meta = entry.split("\t", 1)[0].split()
        if len(meta) == 3 and meta[1] == "blob":
            oids.add(meta[2])
    return oids


def _count_objects(repo: str) -> Dict[str, int]:
    proc = _git(repo, ["count-objects", "-v"], check=False)
    values: Dict[str, int] = {}
    if proc.returncode == 0:
        for line in proc.stdout.splitlines():
            if ": " in line:
                key, _, raw = line.partition(": ")
                try:
                    values[key.strip()] = int(raw.strip())
                except ValueError:
                    pass
    return values


def scan_repo(path: str = ".", include_unreachable: bool = False) -> Report:
    """Scan the repository at *path* and return a :class:`Report`.

    By default only blobs reachable from some ref (``--all``) are listed.
    With ``include_unreachable=True``, dangling blobs that no ref points
    to are included too (their path is unknown).
    """
    repo = os.path.abspath(path)
    probe = _git(repo, ["rev-parse", "--git-dir"], check=False)
    if probe.returncode != 0:
        raise GitError(f"not a git repository: {path}")

    # oid -> a path it had in history
    paths: Dict[str, str] = {}
    rev = _git(repo, ["rev-list", "--objects", "--all"], check=False)
    if rev.returncode == 0:
        for line in rev.stdout.splitlines():
            if not line:
                continue
            oid, _, blob_path = line.partition(" ")
            if oid not in paths or (blob_path and not paths[oid]):
                paths[oid] = blob_path

    head_oids = _head_blob_oids(repo)

    # Sizes for every reachable object, in one batch.
    sizes: Dict[str, int] = {}
    if paths:
        batch = _git(
            repo,
            ["cat-file", "--batch-check=%(objecttype) %(objectname) %(objectsize)"],
            input_text="\n".join(paths) + "\n",
            check=False,
        )
        for line in batch.stdout.splitlines():
            parts = line.split()
            if len(parts) == 3 and parts[0] == "blob":
                try:
                    sizes[parts[1]] = int(parts[2])
                except ValueError:
                    pass

    blobs = [
        Blob(oid=oid, size=size, path=paths.get(oid, ""),
             in_head=oid in head_oids, reachable=True)
        for oid, size in sizes.items()
    ]

    if include_unreachable:
        all_objects = _git(
            repo,
            ["cat-file", "--batch-all-objects",
             "--batch-check=%(objecttype) %(objectname) %(objectsize)"],
            check=False,
        )
        known = {b.oid for b in blobs}
        for line in all_objects.stdout.splitlines():
            parts = line.split()
            if len(parts) == 3 and parts[0] == "blob" and parts[1] not in known:
                try:
                    size = int(parts[2])
                except ValueError:
                    continue
                # An unreachable blob cannot be in HEAD (HEAD is a ref),
                # but keep the check honest anyway.
                blobs.append(Blob(oid=parts[1], size=size, path="",
                                  in_head=parts[1] in head_oids,
                                  reachable=False))

    blobs.sort(key=lambda b: (-b.size, b.path, b.oid))

    counts = _count_objects(repo)
    return Report(
        repo=repo,
        blobs=blobs,
        pack_bytes=counts.get("size-pack", 0) * 1024,
        loose_bytes=counts.get("size", 0) * 1024,
        object_count=counts.get("count", 0) + counts.get("in-pack", 0),
    )


def filter_blobs(
    blobs: Iterable[Blob],
    min_size: int = 0,
    extensions: Optional[Iterable[str]] = None,
    exclude_globs: Optional[Iterable[str]] = None,
    include_globs: Optional[Iterable[str]] = None,
    history_only: bool = False,
    in_head_only: bool = False,
) -> List[Blob]:
    """Apply the CLI's filters, preserving largest-first order."""
    exts = None
    if extensions:
        exts = {e.lower() if e.startswith(".") else "." + e.lower()
                for e in extensions}
    excludes = list(exclude_globs or [])
    includes = list(include_globs or [])
    result = []
    for blob in blobs:
        if blob.size < min_size:
            continue
        if exts is not None and blob.extension not in exts:
            continue
        if history_only and (blob.in_head or not blob.reachable):
            continue
        if in_head_only and not blob.in_head:
            continue
        if includes and not any(fnmatch.fnmatch(blob.path, g) for g in includes):
            continue
        if any(fnmatch.fnmatch(blob.path, g) for g in excludes):
            continue
        result.append(blob)
    return result


def group_by_path(blobs: Iterable[Blob]) -> List[PathGroup]:
    """Aggregate every version of each path, largest total first."""
    groups: Dict[str, dict] = {}
    for blob in blobs:
        if not blob.path:
            continue
        entry = groups.setdefault(
            blob.path,
            {"versions": 0, "total": 0, "largest": 0, "in_head": False},
        )
        entry["versions"] += 1
        entry["total"] += blob.size
        entry["largest"] = max(entry["largest"], blob.size)
        entry["in_head"] = entry["in_head"] or blob.in_head
    result = [
        PathGroup(path=path, versions=e["versions"], total_size=e["total"],
                  largest_size=e["largest"], in_head=e["in_head"])
        for path, e in groups.items()
    ]
    result.sort(key=lambda g: (-g.total_size, g.path))
    return result


def _group_totals(blobs: Iterable[Blob], key) -> List[dict]:
    totals: Dict[str, dict] = {}
    for blob in blobs:
        name = key(blob)
        entry = totals.setdefault(name, {"name": name, "blobs": 0, "total_size": 0})
        entry["blobs"] += 1
        entry["total_size"] += blob.size
    result = sorted(totals.values(), key=lambda e: (-e["total_size"], e["name"]))
    for entry in result:
        entry["total_size_human"] = format_size(entry["total_size"])
    return result


def group_by_extension(blobs: Iterable[Blob]) -> List[dict]:
    """Total blob bytes per file extension, largest first."""
    return _group_totals(blobs, lambda b: b.extension)


def group_by_directory(blobs: Iterable[Blob]) -> List[dict]:
    """Total blob bytes per top-level directory, largest first."""
    def top(blob: Blob) -> str:
        if "/" not in blob.path:
            return "(root)" if blob.path else "(unknown)"
        return blob.path.split("/", 1)[0] + "/"

    return _group_totals(blobs, top)
