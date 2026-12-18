"""Command-line interface for gitbloat."""

from __future__ import annotations

import argparse
import json
import sys
from typing import List, Optional, Sequence

from . import __version__
from .core import (
    Blob,
    GitError,
    Report,
    filter_blobs,
    format_size,
    group_by_directory,
    group_by_extension,
    group_by_path,
    parse_size,
    scan_repo,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gitbloat",
        description=(
            "Find what's bloating your .git -- the largest blobs in history, "
            "including files you deleted long ago."
        ),
        epilog=(
            "Sizes are uncompressed blob sizes; the .git directory on disk "
            "is smaller thanks to pack compression. Exit codes: 0 ok, "
            "1 --fail-over breached, 2 usage error / not a repository."
        ),
    )
    parser.add_argument("path", nargs="?", default=".",
                        help="repository to scan (default: current directory)")
    parser.add_argument("--top", type=int, default=20, metavar="N",
                        help="show the N largest blobs (default: 20; 0 = all)")
    parser.add_argument("--min-size", metavar="SIZE", default=None,
                        help="only show blobs at least this big (e.g. 1MB, 500KB)")
    parser.add_argument("--ext", metavar="EXTS", default=None,
                        help="only these extensions, comma-separated (e.g. zip,mp4)")
    parser.add_argument("--include", metavar="GLOB", action="append", default=[],
                        help="only paths matching this glob (repeatable)")
    parser.add_argument("--exclude", metavar="GLOB", action="append", default=[],
                        help="skip paths matching this glob (repeatable)")
    parser.add_argument("--history-only", action="store_true",
                        help="only blobs no longer in HEAD (deleted files)")
    parser.add_argument("--in-head", action="store_true",
                        help="only blobs present in HEAD right now")
    parser.add_argument("--include-unreachable", action="store_true",
                        help="also list dangling blobs no ref points to")
    parser.add_argument("--by-path", action="store_true",
                        help="aggregate all versions of each path")
    parser.add_argument("--by-ext", action="store_true",
                        help="aggregate by file extension")
    parser.add_argument("--by-dir", action="store_true",
                        help="aggregate by top-level directory")
    parser.add_argument("--fail-over", metavar="SIZE", default=None,
                        help="exit 1 if any blob is larger than SIZE (CI gate)")
    parser.add_argument("--bytes", action="store_true",
                        help="show raw byte counts instead of human sizes")
    parser.add_argument("--json", action="store_true",
                        help="machine-readable JSON on stdout")
    parser.add_argument("--quiet", action="store_true",
                        help="suppress the summary footer")
    parser.add_argument("--version", action="version",
                        version=f"gitbloat {__version__}")
    return parser


def _size(num: int, raw: bool) -> str:
    return str(num) if raw else format_size(num)


def _render_blobs(blobs: Sequence[Blob], report: Report, raw: bool) -> List[str]:
    total = report.total_blob_bytes or 1
    rows = []
    for blob in blobs:
        pct = 100.0 * blob.size / total
        path = blob.path or "(unknown path)"
        rows.append((_size(blob.size, raw), f"{pct:.1f}%", blob.where,
                     path, blob.oid[:10]))
    headers = ("SIZE", "% OF BLOBS", "WHERE", "PATH", "BLOB")
    widths = [max(len(headers[i]), *(len(r[i]) for r in rows)) if rows
              else len(headers[i]) for i in range(len(headers))]
    lines = ["  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)).rstrip()]
    for row in rows:
        cells = [row[0].rjust(widths[0]), row[1].rjust(widths[1]),
                 row[2].ljust(widths[2]), row[3].ljust(widths[3]), row[4]]
        lines.append("  ".join(cells).rstrip())
    return lines


def _render_groups(groups: Sequence[dict], raw: bool, label: str) -> List[str]:
    rows = [(_size(g["total_size"], raw), str(g["blobs"]), g["name"])
            for g in groups]
    headers = ("TOTAL", "BLOBS", label)
    widths = [max(len(headers[i]), *(len(r[i]) for r in rows)) if rows
              else len(headers[i]) for i in range(len(headers))]
    lines = ["  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)).rstrip()]
    for row in rows:
        lines.append("  ".join(
            [row[0].rjust(widths[0]), row[1].rjust(widths[1]), row[2]]
        ).rstrip())
    return lines


def _render_path_groups(groups, raw: bool) -> List[str]:
    rows = [(_size(g.total_size, raw), str(g.versions),
             _size(g.largest_size, raw),
             "HEAD" if g.in_head else "history", g.path) for g in groups]
    headers = ("TOTAL", "VERSIONS", "LARGEST", "WHERE", "PATH")
    widths = [max(len(headers[i]), *(len(r[i]) for r in rows)) if rows
              else len(headers[i]) for i in range(len(headers))]
    lines = ["  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)).rstrip()]
    for row in rows:
        cells = [row[0].rjust(widths[0]), row[1].rjust(widths[1]),
                 row[2].rjust(widths[2]), row[3].ljust(widths[3]), row[4]]
        lines.append("  ".join(cells).rstrip())
    return lines


def _summary(report: Report, raw: bool) -> List[str]:
    lines = [
        "",
        f"{len(report.blobs)} blobs, {_size(report.total_blob_bytes, raw)} "
        f"uncompressed total",
        f"  in HEAD now:    {_size(report.head_blob_bytes, raw)}",
        f"  history only:   {_size(report.history_only_bytes, raw)}"
        "  (deleted from HEAD, still in .git)",
    ]
    if report.unreachable_bytes:
        lines.append(
            f"  unreachable:    {_size(report.unreachable_bytes, raw)}"
            "  (no ref points here; git gc can reclaim)"
        )
    if report.git_dir_bytes:
        lines.append(
            f".git on disk: {_size(report.git_dir_bytes, raw)} "
            f"(pack {_size(report.pack_bytes, raw)}, "
            f"loose {_size(report.loose_bytes, raw)}); "
            "blob sizes above are uncompressed"
        )
    return lines


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.top < 0:
        parser.error("--top must be 0 or greater")
    if args.history_only and args.in_head:
        parser.error("--history-only and --in-head cannot be combined")
    modes = sum([args.by_path, args.by_ext, args.by_dir])
    if modes > 1:
        parser.error("pick at most one of --by-path / --by-ext / --by-dir")

    try:
        min_size = parse_size(args.min_size) if args.min_size else 0
        fail_over = parse_size(args.fail_over) if args.fail_over else None
    except ValueError as exc:
        parser.error(str(exc))

    try:
        report = scan_repo(args.path,
                           include_unreachable=args.include_unreachable)
    except GitError as exc:
        print(f"gitbloat: {exc}", file=sys.stderr)
        return 2

    extensions = None
    if args.ext:
        extensions = [e.strip() for e in args.ext.split(",") if e.strip()]
    blobs = filter_blobs(
        report.blobs,
        min_size=min_size,
        extensions=extensions,
        exclude_globs=args.exclude,
        include_globs=args.include,
        history_only=args.history_only,
        in_head_only=args.in_head,
    )
    shown = blobs if args.top == 0 else blobs[: args.top]

    breached = [b for b in report.blobs
                if fail_over is not None and b.size > fail_over]

    if args.json:
        payload = report.to_dict(shown)
        if args.by_path:
            payload["by_path"] = [g.to_dict()
                                  for g in group_by_path(blobs)[: args.top or None]]
        elif args.by_ext:
            payload["by_ext"] = group_by_extension(blobs)
        elif args.by_dir:
            payload["by_dir"] = group_by_directory(blobs)
        if fail_over is not None:
            payload["fail_over"] = fail_over
            payload["fail_over_breaches"] = [b.to_dict() for b in breached]
        print(json.dumps(payload, indent=2))
    else:
        if args.by_path:
            groups = group_by_path(blobs)
            groups = groups if args.top == 0 else groups[: args.top]
            lines = _render_path_groups(groups, args.bytes)
        elif args.by_ext:
            lines = _render_groups(group_by_extension(blobs), args.bytes,
                                   "EXTENSION")
        elif args.by_dir:
            lines = _render_groups(group_by_directory(blobs), args.bytes,
                                   "DIRECTORY")
        else:
            lines = _render_blobs(shown, report, args.bytes)
        if not blobs:
            lines = ["No blobs match."]
        print("\n".join(lines))
        if not args.quiet:
            print("\n".join(_summary(report, args.bytes)), file=sys.stderr)

    if breached:
        if not args.json:
            print(
                f"gitbloat: {len(breached)} blob(s) over "
                f"{format_size(fail_over)}: "
                + ", ".join(
                    f"{b.path or b.oid[:10]} ({format_size(b.size)})"
                    for b in breached[:5]
                ),
                file=sys.stderr,
            )
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
