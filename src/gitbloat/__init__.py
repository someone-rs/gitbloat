"""gitbloat -- find what's bloating your .git."""

from .core import (
    Blob,
    GitError,
    PathGroup,
    Report,
    filter_blobs,
    format_size,
    group_by_directory,
    group_by_extension,
    group_by_path,
    parse_size,
    scan_repo,
)

__version__ = "1.0.0"

__all__ = [
    "Blob",
    "GitError",
    "PathGroup",
    "Report",
    "filter_blobs",
    "format_size",
    "group_by_directory",
    "group_by_extension",
    "group_by_path",
    "parse_size",
    "scan_repo",
    "__version__",
]
