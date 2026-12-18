# gitbloat

[![tests](https://github.com/someone-rs/gitbloat/actions/workflows/tests.yml/badge.svg)](https://github.com/someone-rs/gitbloat/actions/workflows/tests.yml)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

**Find what's bloating your `.git` — the largest blobs in history, including files you deleted long ago.**

You deleted that 400 MB video in 2023. It's still in every clone, forever,
because deleting a file only removes it from `HEAD` — the blob stays in
history. `gitbloat` lists the biggest blobs your repository is carrying,
marks which ones are still in `HEAD` and which are pure history bloat,
and aggregates by path, extension, or directory so you can see exactly
what to purge (with `git filter-repo` / BFG) or move to Git LFS.

Zero dependencies — Python 3.9+ stdlib only, plus the `git` binary you
already have. Works on bare repositories too.

## Install

```bash
pip install gitbloat
# or from source:
git clone https://github.com/someone-rs/gitbloat && cd gitbloat && pip install .
```

## Quickstart

```console
$ gitbloat ~/my-repo
SIZE       % OF BLOBS  WHERE    PATH                   BLOB
  4.6 MiB       56.3%  history  assets/intro.mp4       f6aa49aff7
  2.5 MiB       30.5%  history  data/training-set.zip  72cc39df0b
927.7 KiB       11.1%  HEAD     assets/hero.jpg        d15c2a7974
175.8 KiB        2.1%  HEAD     assets/logo.png        1ecd63a297
    600 B        0.0%  HEAD     src/app.py             49e5676259

5 blobs, 8.1 MiB uncompressed total
  in HEAD now:    1.1 MiB
  history only:   7.1 MiB  (deleted from HEAD, still in .git)
.git on disk: 8.2 MiB (pack 0 B, loose 8.2 MiB); blob sizes above are uncompressed
```

The two `history` rows are the story: 7.1 MiB of this repo is files that
no longer exist in the working tree. (Reproduce this exact repo with
[`demo/make-demo.sh`](demo/make-demo.sh).)

## Usage

```bash
gitbloat                      # top 20 blobs in the current repo
gitbloat ~/my-repo --top 50   # top 50 (--top 0 = all)
gitbloat --history-only       # only deleted-but-still-in-.git blobs
gitbloat --in-head            # only blobs in HEAD right now
gitbloat --min-size 1MB       # ignore anything smaller
gitbloat --ext zip,mp4,psd    # only these extensions
gitbloat --exclude 'vendor/*' --include 'assets/*'
gitbloat --by-path            # every version of each path, aggregated
gitbloat --by-ext             # totals per extension
gitbloat --by-dir             # totals per top-level directory
gitbloat --include-unreachable  # also dangling blobs no ref points to
gitbloat --json               # machine-readable (summary stays off stdout)
gitbloat --fail-over 50MB     # CI gate: exit 1 if any blob exceeds 50 MB
```

`--by-path` catches the other classic bloat: one file re-committed a
hundred times, each version a few MB. No single blob looks huge, but the
path total does:

```console
$ gitbloat --by-path
TOTAL      VERSIONS  LARGEST    WHERE    PATH
  4.6 MiB         1    4.6 MiB  history  assets/intro.mp4
  ...
```

### CI gate

Stop the next 200 MB accident before it lands:

```yaml
- run: pip install gitbloat && gitbloat --fail-over 25MB
```

(Use a full clone — `fetch-depth: 0` — or history blobs won't be there
to find.)

### Exit codes

| Code | Meaning |
|---|---|
| 0 | OK (or no blob over `--fail-over`) |
| 1 | `--fail-over` breached |
| 2 | Usage error, or not a git repository |

## Notes & honest limits

- **Sizes are uncompressed blob sizes.** On disk, packs compress and
  delta-encode, so `.git` is usually smaller than the blob total; the
  footer shows the real pack/loose sizes from `git count-objects -v`.
  Incompressible media (video, zip, jpg) barely shrinks, which is
  exactly the stuff that bloats repos.
- A blob's path is *a* path it had in history (from
  `git rev-list --objects --all`). If the same content lived at several
  paths, one of them is shown.
- By default only blobs reachable from some ref are listed.
  `--include-unreachable` adds dangling blobs (path unknown) — those are
  reclaimable with `git gc` alone, no history rewrite needed.
- gitbloat only *reports*. To actually purge, use
  [git-filter-repo](https://github.com/newren/git-filter-repo) or BFG,
  then force-push and have everyone re-clone. For big files you still
  need, Git LFS is the answer.

## Library API

```python
from gitbloat import scan_repo, group_by_path, format_size

report = scan_repo("~/my-repo")
print(format_size(report.history_only_bytes), "of deleted-file bloat")
for blob in report.blobs[:5]:
    print(format_size(blob.size), blob.where, blob.path)
for group in group_by_path(report.blobs)[:5]:
    print(group.path, group.versions, "versions")
```

## Development

```bash
pip install -e . pytest
pytest -q
```

## License

MIT © someone-rs
