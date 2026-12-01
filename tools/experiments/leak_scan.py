"""Find local machine facts that leaked into the engineering base.

The base must be usable from any deployment: hosts, home directories, shared
mounts, loopback service addresses and machine labels belong in the local
deployment profile (``configs/local/deployment.json``), referenced through
``${local.<dotted.key>}``.

The scan is one pure function per file (:func:`record_file`), which is what makes
it a shardable stage: the answer for a file does not depend on which other files
were scanned, so the sharded run in :mod:`tools.experiments.stage` produces the
same bytes as the serial one.

Files that still carry such literals are listed, with a reason, in
``configs/quality/local-leak-allowlist.json``.  That list may only shrink: an
entry with no remaining finding is itself an error, so cleared files must be
removed from it in the same change.

An allowlist entry is either one file (``files``) or a whole imported tree
(``trees``).  The tree form exists for exactly one kind of thing: a study tree
imported verbatim at a pinned upstream commit, whose own history is sealed
evidence and is not rewritten here.  A tree entry is stale by the same rule --
if nothing beneath it is flagged any more, the entry must go.

A single line may opt out in place with ``local-leak: allow <reason>``.  That is
for the narrow case the allowlist cannot express -- a hermetic fixture whose
loopback address is its own ephemeral test server, not a deployment endpoint --
and the reason is mandatory: every inline exemption is reported under
``inline`` so a reader can audit the whole set in one scan.
"""
from __future__ import annotations

import json
import re
from pathlib import Path


ALLOWLIST = "configs/quality/local-leak-allowlist.json"
SUFFIXES = {".py", ".sh", ".bash", ".json", ".yaml", ".yml", ".toml", ".md", ".cfg", ".ini", ".txt"}
# Extension-less files that are still part of the base and carry machine facts
# (an image ENV pinning a shared mount, for one).
NAMED_FILES = {"Dockerfile", "Containerfile", "Makefile"}
SKIP_DIRECTORIES = {"__pycache__", ".git", ".pytest_cache", "node_modules"}
# The scanner necessarily contains the literals it looks for: it is the one place
# where a shared mount inside a string is a rule, not a leak.  The CLI that fronts
# it is listed for the same reason.
SKIP_FILES = {"tools/experiments/leak_scan.py", "scripts/experiments/check_local_leak.py"}

DEFAULT_SCOPES = ("tools", "scripts", "configs", "tests", "docker", "adapters",
                  "studies/speech-aware-evidence-acquisition/configs",
                  "studies/speech-aware-evidence-acquisition/scripts")

# Each rule names the local fact it detects.  A match is reported as
# file:line:rule with the value that should have come from the profile.
RULES = (
    ("shared-mount", re.compile(r"/mnt/[A-Za-z0-9_.\-]+"), "storage.shared_root / storage.archive_root"),
    ("home-path", re.compile(r"/home/[A-Za-z0-9_.\-]+"), "storage.hot_root or roots.*"),
    ("hot-state-root", re.compile(r"/var/lib/omni-local-state"), "storage.hot_root"),
    ("machine-label", re.compile(r"\bA800I(?:-[A-Za-z0-9]+)?\b"), "hosts.*"),
    ("loopback", re.compile(r"\b127\.0\.0\.1\b"), "services.<name>.host"),
    # A host alias is only a local fact where it names a machine: as an ssh/scp
    # target, an ``@host`` suffix, or a host field.  A bare ``"npu"`` is this
    # codebase's resource kind (``cpu`` vs ``npu``) and is not host information.
    ("host-alias", re.compile(r"\bssh\s+(?:-\S+\s+)*(?:[a-z0-9_.\-]+@)?(?:npu2?|npu-[0-9]+)\b"
                              r"|\bscp\b[^\n]*\b(?:npu2?|npu-[0-9]+):"
                              r"|['\"]host['\"]\s*:\s*['\"](?:npu2?|npu-[0-9]+)['\"]"
                              r"|@(?:npu2|npu-[0-9]+)\b"),
     "hosts.training / hosts.rollout"),
)

# A line that already defers to configuration is not a leak: the placeholder and
# macro forms are exactly the correct spelling.
EXEMPT = ("${local.", "${shared_root}", "${run_root}", "${config_dir}", "/REPLACE_WITH_",
          "$HOME", "${HOME}", "%(home)s")

# ``local-leak: allow <reason>`` exempts one line: a hermetic fixture that owns
# its own ephemeral loopback server rather than naming a deployment endpoint.
# The reason must be non-empty, and every such line is reported for audit.
INLINE = re.compile(r"local-leak:\s*allow\s+(\S.*?)\s*$")


def record_file(root, name):
    """Scan one file.  The unit of work, and therefore the unit of a shard.

    Returns ``{"key": name, "findings": [...], "inline": [...]}``.  The key is
    the repo-relative path, which is also the stable order the merge restores.
    """
    path = Path(root) / name
    findings, inline = [], []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as error:
        findings.append({"path": name, "line": 0, "rule": "unreadable", "match": str(error)})
        return {"key": name, "findings": findings, "inline": inline}
    for number, line in enumerate(lines, 1):
        allowed = INLINE.search(line)
        if allowed:
            inline.append({"path": name, "line": number, "reason": allowed.group(1)})
        if any(marker in line for marker in EXEMPT):
            continue
        for rule, pattern, hint in RULES:
            # The inline marker may only retire a loopback finding: a fixture's
            # own ephemeral server is not an endpoint, but a shared mount or a
            # home directory never becomes correct by annotating it.
            if allowed and rule == "loopback":
                continue
            for match in pattern.finditer(line):
                findings.append({"path": name, "line": number, "rule": rule,
                                 "match": match.group(0), "hint": f"move to {hint} in the local profile"})
    return {"key": name, "findings": findings, "inline": inline}


def tracked_files(root, scopes=DEFAULT_SCOPES):
    """Repo-relative paths in the scanned scopes, deduplicated; never follows symlinks out."""
    root = Path(root).resolve()
    seen = {}
    for scope in scopes:
        base = root / scope
        candidates = [base] if base.is_file() else sorted(base.rglob("*")) if base.is_dir() else []
        for path in candidates:
            if not path.is_file():
                continue
            if path.suffix not in SUFFIXES and path.name not in NAMED_FILES:
                continue
            name = str(path.relative_to(root))
            if name in SKIP_FILES or SKIP_DIRECTORIES & set(path.relative_to(root).parts):
                continue
            # Overlapping scopes must not scan a file twice: the stage's keys have
            # to be unique, and the count a report quotes is files, not scope hits.
            seen[name] = None
    return list(seen)


def load_allowlist(root):
    """Return (files, trees); both validated, so a bare path is never silently accepted."""
    path = Path(root) / ALLOWLIST
    if not path.is_file():
        return {}, {}
    data = json.loads(path.read_text(encoding="utf-8"))
    files = data.get("files", {})
    trees = data.get("trees", {})
    for kind, entries in (("files", files), ("trees", trees)):
        for name, entry in entries.items():
            for field in ("reason", "owner", "date"):
                if not isinstance(entry, dict) or not entry.get(field):
                    raise ValueError(f"{ALLOWLIST}: {kind}: {name} needs reason, owner and date")
    return files, trees


def under(name, prefix):
    """A tree entry covers the directory itself and everything beneath it, nothing else."""
    return name == prefix or name.startswith(prefix.rstrip("/") + "/")


def summarize(root, records):
    """Fold per-file records into the report.  Same code for serial and sharded runs."""
    root = Path(root).resolve()
    files, trees = load_allowlist(root)
    found = [item for record in records for item in record["findings"]]
    inline = [item for record in records for item in record["inline"]]
    reported = [item for item in found
                if item["path"] not in files and not any(under(item["path"], t) for t in trees)]
    by_path = {}
    for item in found:
        by_path.setdefault(item["path"], []).append(item)
    # Both forms shrink the same way: an entry earns its place only while it still
    # covers a finding, so clearing a file or a whole tree says so in the same change.
    stale = sorted(set(files) - set(by_path))
    stale += sorted(t for t in trees if not any(under(name, t) for name in by_path))
    # Report a live tree once, with its file count, rather than one line per file:
    # what a reader has to audit is the exception, and for a sealed import that is
    # the tree, not its 2,000-odd paths.
    live_trees = {}
    for name in by_path:
        for t in trees:
            if under(name, t):
                live_trees[t] = live_trees.get(t, 0) + 1
    return {"clean": not reported and not stale, "violations": reported, "stale_allowlist": stale,
            "allowed": sorted(n for n in by_path if n in files),
            "allowed_trees": live_trees, "inline": inline, "scanned": len(records)}


def check(root, scopes=DEFAULT_SCOPES):
    """The serial scan: one record per tracked file, folded in stable path order."""
    root = Path(root).resolve()
    tracked = sorted(tracked_files(root, scopes))
    return summarize(root, [record_file(root, name) for name in tracked])