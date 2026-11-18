"""Deterministic sharded stages: plan, run one shard, merge, verify.

A stage is CPU work whose answer does not depend on how it is split.  The driver
freezes the work list once (``plan``), hashes one deterministic slice per shard
(``run_shard``), concatenates the slices back into stable-key order (``merge``)
and re-derives the result from the inputs rather than from the receipts
(``verify``).

Two properties matter more than speed, and the tests pin both:

* ``shards`` never changes the bytes of the merged output.  One shard and
  thirty-two shards produce the same file, so an old single-process result stays
  comparable with a new parallel one.
* A single unsettled shard makes the whole stage unsettled.  There is no partial
  merge: a reader never sees a document that silently lacks a slice.

Shards are independent: each has its own dispatch id, receipt and output
directory, and every write goes through :class:`~tools.experiments.state.Store`,
which refuses any path outside the run root.
"""
from __future__ import annotations

import functools
import hashlib
import heapq
import json
import os
import resource
import stat
import time
import uuid
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from json.decoder import scanstring
from pathlib import Path

from .config import ConfigError, canonical, digest
from . import leak_scan
from .local_runtime_storage import mount_for
from .state import Store, read_json, now


SCHEMA = "omni-stage-v1"
CHUNK = 1024 * 1024

# Filesystems where stage output is never acceptable.  The set names shared and
# network filesystems rather than an allowlist of local ones: a stage result is
# derived, reproducible data, so the invariant worth enforcing is "shards write
# only to local storage" -- which is what the affected hosts must never violate
# by writing Ceph -- not "the operator's disk is one of three types".  A
# container's own rootfs is overlay, and refusing it would break the fixed image.
SHARED_FILESYSTEMS = frozenset({
    "ceph", "nfs", "nfs4", "cifs", "smb3", "smbfs", "glusterfs", "lustre",
    "gpfs", "beegfs", "9p", "fuse.ceph", "fuse.glusterfs", "fuse.sshfs", "afs",
})


class StageError(ConfigError):
    """A plan, shard or merged result violated the stage contract."""


# -- resource quota ----------------------------------------------------------------------------

def available_cpus():
    """The CPU count this process may actually use, honouring cgroup limits.

    ``os.cpu_count()`` and ``nproc`` report the host's cores; inside a container
    that is routinely wrong in the expensive direction.  The affinity mask is
    authoritative, and a cgroup quota can be stricter still.
    """
    count = len(os.sched_getaffinity(0))
    for path, scale in (("/sys/fs/cgroup/cpu.max", 0), ("/sys/fs/cgroup/cpu/cpu.cfs_quota_us", 1)):
        try:
            if scale == 0:
                quota, period = Path(path).read_text().split()[:2]
                if quota != "max":
                    count = min(count, max(1, -(-int(quota) // int(period))))
            else:
                quota = int(Path(path).read_text())
                period = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_period_us").read_text())
                if quota > 0:
                    count = min(count, max(1, -(-quota // period)))
        except (OSError, ValueError, IndexError):
            continue
    return max(1, count)


def peak_rss_bytes():
    """Peak resident set of this process.

    ``ru_maxrss`` is kilobytes on Linux and bytes on macOS; the platform check
    keeps a receipt from silently reporting a 1024x-wrong figure.  A shard's
    memory has to stay flat in the size of the stage, so this is recorded next
    to its timing rather than measured separately.
    """
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if os.uname().sysname == "Darwin" else peak * 1024


def peak_rss_bytes_including_children():
    """Peak of this process plus the largest child it reaped, in bytes.

    A process-mapped shard spends its memory in the workers, so reporting only
    the parent would understate it by the number of workers.  ``ru_maxrss`` for
    children is the maximum any one child reached, which is the right figure for
    a per-shard receipt: the shard's footprint is the parent plus the workers it
    ran, not the sum of every worker that ever existed.
    """
    self_peak = peak_rss_bytes()
    children = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    children = children if os.uname().sysname == "Darwin" else children * 1024
    return self_peak + children


# -- the stage contract ------------------------------------------------------------------------

class Stage:
    """Four methods, no state.  A subclass names itself and nothing else.

    ``worker_kind`` says how one shard spends its extra CPUs: ``"thread"`` for a
    stage whose per-key work really does wait on the kernel, and ``"process"``
    for one whose per-key work holds the GIL.  The distinction is narrower than
    "reads a file": opening, stat-ing and slicing paths all hold the lock, so a
    stage that reads many small files is GIL-bound despite the I/O, and threads
    make it slower rather than faster.  Declare it from a measurement on the real
    tree, not from the shape of the code.  Either way the merged bytes are the
    same: both paths emit records in key order.

    ``folds`` says whether ``report`` needs to see every record at once.  A
    stage that leaves it False never has the merged records materialised, which
    is what lets a multi-million-key audit merge in bounded memory; a stage that
    folds into a report declares it, and the merge hands it the records as they
    are written instead of re-reading the file afterwards.
    """

    name = ""
    worker_kind = "process"
    folds = False

    def params(self, root, scopes=None):
        """How a CLI ``--root`` becomes this stage's frozen parameters."""
        return root

    def keys(self, params):
        """Yield stable string keys for every unit of work.  Order is irrelevant."""
        raise NotImplementedError

    def record(self, key, params):
        """Return one JSON-serialisable record.  Must contain ``key``."""
        raise NotImplementedError

    def verify_record(self, key, record, params):
        """Return True when ``record`` still matches the input.  Never trusts the record."""
        raise NotImplementedError

    def report(self, records, params):
        """Fold the merged records into the stage's answer, or None if the stream is it."""
        return None


class HashAudit(Stage):
    """Every file beneath one root, with content digest and identity metadata.

    This is the ``data.audit`` component: the answer is a manifest, the work is
    I/O plus sha256, and the natural split is by file.  Symbolic links are
    recorded by target and never followed, so an audit cannot escape its tree.
    """

    name = "hash-audit"
    # Measured, not assumed: hashing looks like I/O, but at 93% of the delivery
    # tree under 2 KiB the record is dominated by path handling and syscalls that
    # hold the interpreter lock.  One thread hashes 215k files in 10.8s, two to
    # twenty-four threads take 20.8-21.1s, and twenty-four processes take 1.48s:
    # threads cost 1.9x and processes gain 7.3x, so this stage is process-mapped.
    worker_kind = "process"

    def keys(self, root):
        root = Path(root)
        if not root.is_dir():
            raise StageError(f"hash-audit root is not a directory: {root}")
        found = []
        # ``os.walk`` already hands back paths built from this root, so the
        # relative key is a slice.  Going through ``Path.relative_to`` per file
        # allocates a Path pair for every name in the tree and cost 3.5s of a
        # 3.9s walk over 215k files -- the strings are identical, so the walk is
        # the only thing that was slow.
        prefix = str(root).rstrip("/") + "/"

        def relative(directory, name):
            joined = directory.rstrip("/") + "/" + name
            if joined.startswith(prefix):
                return joined[len(prefix):]
            # A root spelled in a form ``os.walk`` did not echo back: fall back
            # to the slow path rather than guess at the key.
            return str(Path(directory, name).relative_to(root))

        def refused(error):
            # An unreadable directory cannot be enumerated, and ``os.walk`` would
            # skip it without a word.  It becomes a key of its own: the manifest
            # then names the gap instead of claiming the tree was covered, and one
            # root-owned subdirectory does not stop a multi-million-file audit.
            found.append(str(Path(error.filename).relative_to(root)))

        for directory, subdirectories, files in os.walk(root, followlinks=False, onerror=refused):
            subdirectories.sort()
            for name in files:
                key = relative(directory, name)
                if "\n" in key or "\0" in key:
                    raise StageError(f"path is not representable in the key file: {key!r}")
                found.append(key)
        # Sorting here is the point: directory enumeration order differs between
        # filesystems and between hosts, and the plan digest must not.
        return sorted(found)

    def record(self, key, root):
        # One ``lstat`` decides the kind.  The obvious spelling -- ``is_symlink``,
        # ``isdir``, ``isfile`` -- re-stats the same inode up to four times, and at
        # 93% of this tree's files under 2 KiB those syscalls are the record, not
        # the digest: they cost 7.3s of a 15.0s single-threaded pass over 215k
        # files.  The mode is already in hand, so the branch takes it instead.
        path = os.path.join(root, key)
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            # The plan froze a key that no longer exists.  Recording the gap, not
            # raising, is what keeps one vanished file from destroying a run over
            # millions of others; the plan digest still reports the drift.
            return {"key": key, "kind": "missing"}
        mode = info.st_mode
        if stat.S_ISLNK(mode):
            return {"key": key, "kind": "symlink", "target": os.readlink(path)}
        if stat.S_ISDIR(mode):
            # Only an unreadable directory is a key, so this either confirms the
            # gap the plan found or reports that it has since been opened up --
            # which is drift, and verification is what notices it.
            try:
                with os.scandir(path) as entries:
                    next(entries, None)
            except OSError as error:
                return {"key": key, "kind": "unreadable", "error": error.strerror}
            return {"key": key, "kind": "directory"}
        if not stat.S_ISREG(mode):
            return {"key": key, "kind": "special"}
        checksum = hashlib.sha256()
        try:
            with open(path, "rb") as stream:
                for chunk in iter(lambda: stream.read(CHUNK), b""):
                    checksum.update(chunk)
        except OSError as error:
            # Same rule as an unreadable directory: the manifest names the gap
            # instead of claiming a digest it could not compute.  A tree holding
            # a few root-owned files must not abort an audit of fourteen million,
            # and a run that reached this key 2h40m in cannot be repeated cheaply.
            return {"key": key, "kind": "unreadable", "error": error.strerror,
                    "size": info.st_size, "mtime_ns": info.st_mtime_ns,
                    "mode": mode & 0o777}
        return {"key": key, "kind": "file", "sha256": checksum.hexdigest(),
                "size": info.st_size, "mtime_ns": info.st_mtime_ns,
                "mode": mode & 0o777}

    def verify_record(self, key, record, root):
        return self.record(key, root) == record


class LeakScan(Stage):
    """The local-fact scan, one record per tracked file.

    The per-file answer is independent of every other file, so the split is
    trivially safe -- and it is the scan that has to get faster: it reads the
    whole base, and at one process it dominates the pre-release check.
    """

    name = "leak-scan"
    # Each file's record is a regexp sweep of its bytes: pure Python, GIL-bound.
    worker_kind = "process"
    # The answer is a fold over all records, not the record stream itself.
    folds = True

    def params(self, root, scopes=None):
        return {"root": str(root), "scopes": list(scopes or leak_scan.DEFAULT_SCOPES)}

    def keys(self, params):
        return sorted(leak_scan.tracked_files(params["root"], tuple(params["scopes"])))

    def record(self, key, params):
        return leak_scan.record_file(params["root"], key)

    def verify_record(self, key, record, params):
        # Re-reads the file rather than believing the record, like the hash audit.
        return self.record(key, params) == record

    def report(self, records, params):
        # The merged records are per-file; the answer a reader wants is the folded
        # report, which is the same fold the serial scan performs.
        return leak_scan.summarize(params["root"], records)


STAGES = {stage.name: stage for stage in (HashAudit(), LeakScan())}


def stage_params(name, root, scopes=None):
    """Build a stage's frozen parameters from a CLI root."""
    return stage_for(name).params(root, scopes)


def stage_for(name):
    if name not in STAGES:
        raise StageError(f"unknown stage: {name}; known: {sorted(STAGES)}")
    return STAGES[name]


def local_run_root(path):
    """Refuse a run root that is shared, networked or read-only.

    Shard output is hot state: on a shared mount every shard's writes contend for
    the same network round trips, and on the affected hosts it is a policy
    violation outright.  The check happens before the first byte rather than
    after a long run.  Persistence of hot state is a separate gate
    (``local_runtime_storage.require_training_storage``), which training calls.
    Every entry point that writes stage state calls this, so the rule holds for
    the CLI and for the benchmark, not just the one they remember.
    """
    resolved = Path(path).resolve()
    record = mount_for(resolved, Path("/proc/self/mountinfo").read_text())
    if record["filesystem"] in SHARED_FILESYSTEMS:
        raise StageError(
            f"run root must be local storage, found {record['filesystem']} at {record['mount']}: "
            f"{resolved}; pass a local --run-root and keep shared mounts read-only")
    if "ro" in record["options"].split(","):
        raise StageError(f"run root is read-only: {resolved}")
    resolved.mkdir(parents=True, exist_ok=True)
    return str(resolved)


# -- plan --------------------------------------------------------------------------------------

def _stream_write(store, filename, chunks):
    """Write an arbitrarily large artifact atomically and return its sha256."""
    filename = store.checked(filename)
    store.mkdir(filename.parent)
    temporary = filename.parent / f".{filename.name}.{uuid.uuid4().hex}.tmp"
    checksum = hashlib.sha256()
    try:
        fd = os.open(store.checked(temporary), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            try:
                for chunk in chunks:
                    checksum.update(chunk)
                    stream.write(chunk)
            finally:
                # A source generator holds a thread pool; close it deterministically
                # instead of waiting for the collector, or a failed stage keeps
                # worker threads alive after the error has already been raised.
                close = getattr(chunks, "close", None)
                if close is not None:
                    close()
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, filename)
        directory = os.open(filename.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)
    return checksum.hexdigest()


def stage_dir(run_root, name):
    return Store(run_root).checked(Path(run_root) / "stages" / name)


def key_file(run_root, name, index):
    return stage_dir(run_root, name) / "shards" / f"{index:03d}" / "KEYS.txt"


def read_keys(filename):
    with open(filename, "r", encoding="utf-8", errors="surrogateescape") as stream:
        for line in stream:
            yield line[:-1] if line.endswith("\n") else line


def plan(name, params, shards, run_root):
    """Freeze the work list once and hand every shard its own key file.

    ``shards`` is recorded in the plan, so a later ``run`` cannot silently use a
    different split than the one that was audited.
    """
    stage = stage_for(name)
    if type(shards) is not int or shards < 1:
        raise StageError("shards must be a positive integer")
    store, directory = Store(run_root), stage_dir(run_root, name)
    if (directory / "PLAN.json").exists():
        raise StageError(f"stage {name} is already planned at {directory}; a plan is immutable")
    keys = stage.keys(params)
    # Sorted-key modulo: each shard takes every ``shards``-th key, which is
    # balanced for a uniform tree and, unlike contiguous blocks, does not put one
    # directory's cost on one shard.  Keys are appended to each shard file in
    # ascending order, so a shard's own output is already sorted and the merge
    # only has to interleave the shard streams.
    digests, counts = hashlib.sha256(), [0] * shards
    handles = []
    try:
        for index in range(shards):
            path = key_file(run_root, name, index)
            store.mkdir(path.parent)
            fd = os.open(store.checked(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            handles.append(os.fdopen(fd, "wb", buffering=CHUNK))
        for position, key in enumerate(keys):
            data = (key + "\n").encode("utf-8", "surrogateescape")
            digests.update(data)
            handles[position % shards].write(data)
            counts[position % shards] += 1
        for handle in handles:
            handle.flush()
            os.fsync(handle.fileno())
    finally:
        for handle in handles:
            handle.close()
    manifest = {
        "schema": SCHEMA,
        "stage": name,
        "params": params,
        "parallelism": {"shards": shards},
        "determinism": {"order": "stable-key", "assignment": "sorted-index-modulo-shards",
                        "keys_sha256": digests.hexdigest(), "keys": len(keys)},
        "shards": [{"index": index, "items": counts[index],
                    "keys_sha256": _file_digest(key_file(run_root, name, index))}
                   for index in range(shards)],
        "planned_at": now(),
    }
    store.write(directory / "PLAN.json", manifest, exclusive=True)
    return manifest


def _file_digest(filename):
    checksum = hashlib.sha256()
    with open(filename, "rb") as stream:
        for chunk in iter(lambda: stream.read(CHUNK), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


# -- run one shard -----------------------------------------------------------------------------

def _ordered_map(function, items, workers, window):
    """Map with bounded in-flight work, yielding results in input order.

    ``ThreadPoolExecutor.map`` submits every item at once, which for a million
    small files means a million futures in memory before the first byte is
    written.  This keeps at most ``window`` results pending.
    """
    if workers <= 1:
        for item in items:
            yield function(item)
        return
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = []
        iterator = iter(items)
        for item in iterator:
            pending.append(pool.submit(function, item))
            if len(pending) >= window:
                break
        while pending:
            yield pending.pop(0).result()
            item = next(iterator, None)
            if item is not None:
                pending.append(pool.submit(function, item))


def _record_bytes(name, params, key):
    """One record as a line of canonical JSON, with the key checked.

    Module level so a process pool can reach it: the work has to be picklable,
    and a closure over a stage object would drag the whole stage across the pipe.
    """
    stage = stage_for(name)
    item = stage.record(key, params)
    if item.get("key") != key:
        raise StageError(f"record key mismatch for {key!r}")
    return canonical(item) + b"\n"


def _record_batch(args):
    """Records for a contiguous run of keys, in key order."""
    name, params, keys = args
    return b"".join(_record_bytes(name, params, key) for key in keys)


def _batches(keys, size):
    batch = []
    for key in keys:
        batch.append(key)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def _batch_size(items, workers, ceiling=256, per_worker=8):
    """Keys per task for a process-mapped shard.

    Sized so every worker gets several tasks: a shard of few large files is the
    case a fixed batch breaks, because the whole shard becomes one task and the
    pool degenerates to serial.  ``ceiling`` keeps a large shard from holding
    more finished records in memory than it needs to ship in one piece.
    """
    return max(1, min(ceiling, items // (workers * per_worker)))


def _process_map(name, params, keys, workers, batch, window):
    """Map records over processes, yielding bytes in input order.

    A thread pool cannot speed up a stage whose ``record`` is pure Python: the
    interpreter lock serialises it, and the measurement says so -- the local-fact
    scan at eight threads takes the same 19s as at one.  The batch is the unit of
    transport, not the key, so a million-key stage does not ship a million
    pickles; ``window`` bounds how many batches are in flight, so the merged
    output is written as it arrives rather than after the whole shard.
    """
    pool = ProcessPoolExecutor(max_workers=workers)
    try:
        pending = []
        iterator = iter(_batches(keys, batch))
        for item in iterator:
            pending.append(pool.submit(_record_batch, (name, params, item)))
            if len(pending) >= window:
                break
        while pending:
            yield pending.pop(0).result()
            item = next(iterator, None)
            if item is not None:
                pending.append(pool.submit(_record_batch, (name, params, item)))
    finally:
        # A failed stage must not leave worker processes behind: the caller has
        # already raised and would otherwise wait for them at interpreter exit.
        pool.shutdown(wait=True, cancel_futures=True)


def _verify_batch(args):
    """Verdicts for a batch of ``(key, line)``, in the order given.

    Every stage's ``verify_record`` re-derives the record from the input, which is
    the same work ``record`` does and the same reason to map it over processes.
    The line crosses the pipe as bytes and is decoded in the worker: the parent
    only needs the key to keep the ordering check, and parsing 215k records there
    costs 1.25s of a 3.6s verification that the pool could be doing instead.
    """
    name, params, items = args
    stage = stage_for(name)
    return [stage.verify_record(key, json.loads(line), params) for key, line in items]


def _verify_map(name, params, batches, workers, window, kind):
    """``(batch, verdicts)`` in input order, from a process or thread pool.

    Bounded like ``_process_map``: verification of a multi-million-key stage must
    not queue every record before the first verdict comes back.  ``kind`` is the
    stage's own ``worker_kind`` -- verification is ``record`` by another route, so
    it is bound by whatever bounds the record.  A batch travels as ``(key, line)``
    pairs so the parent can order and count without decoding the record.
    """
    pool = (ProcessPoolExecutor if kind == "process" else ThreadPoolExecutor)(max_workers=workers)
    try:
        pending = []
        iterator = iter(batches)
        for item in iterator:
            pending.append((item, pool.submit(_verify_batch, (name, params, item))))
            if len(pending) >= window:
                break
        while pending:
            item, future = pending.pop(0)
            yield item, future.result()
            item = next(iterator, None)
            if item is not None:
                pending.append((item, pool.submit(_verify_batch, (name, params, item))))
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def run_shard(name, run_root, index, threads=None):
    """Hash one shard's key file.  A shard that does not finish stays unsettled."""
    stage = stage_for(name)
    store = Store(run_root)
    manifest = read_json(stage_dir(run_root, name) / "PLAN.json")
    if manifest is None:
        raise StageError(f"stage {name} has no plan; run plan first")
    if not 0 <= index < manifest["parallelism"]["shards"]:
        raise StageError(f"shard {index} is outside the planned {manifest['parallelism']['shards']}")
    expected = manifest["shards"][index]
    directory = stage_dir(run_root, name) / "shards" / f"{index:03d}"
    if (directory / "RECEIPT.json").exists():
        raise StageError(f"shard {index} already ran; a shard is not silently re-run")
    source = directory / "KEYS.txt"
    if _file_digest(source) != expected["keys_sha256"]:
        raise StageError(f"shard {index}: key file differs from the plan")
    dispatch = uuid.uuid4().hex
    store.write(directory / "DISPATCH.json",
                {"at": now(), "dispatch_id": dispatch, "shard": index, "threads": threads or 1},
                exclusive=True)
    started, written = time.monotonic(), 0
    threads = threads or available_cpus()
    params = manifest["params"]

    if stage.worker_kind == "process" and threads > 1:
        # Keys are consumed lazily: a shard of a multi-million-key stage has a
        # key file measured in gigabytes, and materialising it would put the
        # whole work list in memory before the first record was written.
        #
        # The batch must leave the pool something to hand out.  A fixed 256 is
        # right for a million small files and wrong for the same bytes in a few
        # hundred large ones: a 240-key shard became a single task, so eight
        # workers hashed it one after another (0.875s versus 0.138s at batch 3).
        # Deriving it from the planned item count keeps both shapes whole, and
        # the ceiling stops a huge shard from buffering records it cannot ship.
        batch = _batch_size(expected["items"], threads)
        chunks = _process_map(name, params, read_keys(source), threads, batch, threads * 4)
    else:
        chunks = _ordered_map(functools.partial(_record_bytes, name, params),
                              read_keys(source), threads, max(8, threads * 32))

    try:
        checksum = _stream_write(store, directory / "records.jsonl", chunks)
        written = expected["items"]
        # A process-mapped shard holds its memory in its workers, so the figure
        # that describes it has to include them; a threaded shard's workers share
        # this process and are already counted.
        peak = (peak_rss_bytes_including_children() if stage.worker_kind == "process"
                else peak_rss_bytes())
        receipt = {"schema": SCHEMA, "stage": name, "shard": index,
                   "shards": manifest["parallelism"]["shards"], "dispatch_id": dispatch,
                   "state": "SUCCEEDED", "items": written, "threads": threads,
                   "workers": stage.worker_kind,
                   "records_sha256": checksum, "seconds": round(time.monotonic() - started, 3),
                   "peak_rss_bytes": peak, "finished_at": now()}
    except BaseException as error:
        # The shard's outcome is unknown, not failed: partial output on disk is
        # not evidence about the files it never reached.  No retry is automatic.
        store.write(directory / "RECEIPT.json",
                    {"schema": SCHEMA, "stage": name, "shard": index, "dispatch_id": dispatch,
                     "state": "UNKNOWN", "reason": repr(error),
                     "seconds": round(time.monotonic() - started, 3), "finished_at": now()})
        raise
    store.write(directory / "RECEIPT.json", receipt, exclusive=True)
    return receipt


# -- run every shard of a plan -----------------------------------------------------------------

def _shard_task(args):
    """Module-level so a process pool can pickle it.  Returns a small summary."""
    name, run_root, index, threads = args
    started = time.monotonic()
    receipt = run_shard(name, run_root, index, threads)
    return {"shard": index, "state": receipt["state"], "items": receipt["items"],
            "seconds": round(time.monotonic() - started, 3), "threads": receipt["threads"],
            "peak_rss_bytes": receipt["peak_rss_bytes"]}


def run_stage(name, run_root, jobs=None, threads=None):
    """Run every planned shard, one process each, and summarise the whole stage.

    Shards are separate processes rather than threads because the work is CPU
    bound: sha256 releases the GIL, but path resolution and JSON do not, and a
    process pool also means one shard's crash cannot take the others' state with
    it.  ``jobs`` defaults to one process per shard; ``threads`` defaults to an
    even split of the CPUs this process may use, so ``jobs * threads`` stays
    within the quota instead of each shard assuming it owns the machine.
    """
    manifest = read_json(Path(run_root) / "stages" / name / "PLAN.json")
    if manifest is None:
        raise StageError(f"stage {name} has no plan; run plan first")
    indexes = [shard["index"] for shard in manifest["shards"]]
    jobs = max(1, min(jobs or len(indexes), len(indexes)))
    threads = threads or max(1, available_cpus() // jobs)
    work = [(name, run_root, index, threads) for index in indexes]
    started = time.monotonic()
    if jobs <= 1:
        results = [_shard_task(item) for item in work]
    else:
        with ProcessPoolExecutor(max_workers=jobs) as pool:
            results = list(pool.map(_shard_task, work))
    elapsed = round(time.monotonic() - started, 3)
    return {"stage": name, "run_root": run_root, "shards": len(results), "jobs": jobs,
            "threads_per_shard": threads, "workers": stage_for(name).worker_kind,
            "items": sum(r["items"] for r in results),
            "state": "SUCCEEDED" if all(r["state"] == "SUCCEEDED" for r in results) else "UNKNOWN",
            "wall_seconds": elapsed,
            # Per-shard service time over wall time: >1 means the shards really
            # overlapped, and the ceiling is the slowest shard, not the sum.
            "cpu_parallelism": round(sum(r["seconds"] for r in results) / elapsed, 2) if elapsed else 0,
            "slowest_shard_seconds": max((r["seconds"] for r in results), default=0),
            # Sum, not max: each shard is its own process, so the peak of the
            # stage is roughly what the whole set held at once.  A shard that
            # mapped its keys over workers already reports them, so this is an
            # upper bound on the stage's footprint, not an understatement.
            "peak_rss_bytes": sum(r["peak_rss_bytes"] for r in results),
            "receipts": results}


# -- merge -------------------------------------------------------------------------------------

def _iter_records(filename):
    with open(filename, "rb") as stream:
        for line in stream:
            if line.strip():                yield json.loads(line)


def _iter_lines(filename, parse=False):
    """Yield ``(key, line)`` for each record of a shard, line kept as bytes.

    The merge orders and checks on the key and hands the line back untouched, so
    decoding the rest of the record is work nobody reads: ``json.loads`` of all
    215k lines of the audit cost 1.14s against 0.22s for the key alone.  Canonical
    JSON sorts its keys, so a record whose key sorts second is parsed the whole
    way -- the fast path is taken only when the line literally opens with it, and
    ``parse`` forces the full decode for a stage that folds over records.
    """
    with open(filename, "rb") as stream:
        for line in stream:
            if not line.strip():
                continue
            line = line if line.endswith(b"\n") else line + b"\n"
            if parse or not line.startswith(b'{"key":"'):
                yield json.loads(line)["key"], line
            else:
                yield scanstring(line.decode("utf-8", "surrogateescape"), 8)[0], line


def merge(name, run_root):
    """Concatenate settled shards back into one stable-key document.

    The k-way merge restores global key order without loading the stage into
    memory, so the merged bytes -- and therefore the digest -- depend only on the
    shard contents, never on the order the shards happened to finish.  What it
    writes is the shards' own bytes in key order, not a re-encoding of them: with
    one shard the merged file is that shard's file exactly, and with many it is
    the same lines interleaved.
    """
    store, directory = Store(run_root), stage_dir(run_root, name)
    manifest = read_json(directory / "PLAN.json")
    if manifest is None:
        raise StageError(f"stage {name} has no plan; run plan first")
    sources, receipts = [], []
    for shard in manifest["shards"]:
        index = shard["index"]
        shard_dir = directory / "shards" / f"{index:03d}"
        receipt = read_json(shard_dir / "RECEIPT.json")
        if not receipt or receipt.get("state") != "SUCCEEDED":
            state = (receipt or {}).get("state", "MISSING")
            raise StageError(f"shard {index} is {state}; no partial merge")
        if receipt.get("items") != shard["items"]:
            raise StageError(f"shard {index} has {receipt.get('items')} records, plan says {shard['items']}")
        if _file_digest(shard_dir / "records.jsonl") != receipt["records_sha256"]:
            raise StageError(f"shard {index}: records changed after the receipt was written")
        sources.append(shard_dir / "records.jsonl")
        receipts.append({"index": index, "dispatch_id": receipt["dispatch_id"],
                         "records_sha256": receipt["records_sha256"]})

    # A stage whose answer is a folded report gets it from the merged records, not
    # from per-shard partials: folding shard-local answers would make the result
    # depend on the split, which is the one thing the split must never change.
    # The records are collected as the merge streams past, so a report stage pays
    # for the parse it already does instead of a second read of the whole file.
    stage = stage_for(name)
    collected = [] if stage.folds else None
    merged = _stream_write(store, directory / "merged.jsonl",
                           _merged_records(sources, collected))
    result = {"schema": SCHEMA, "stage": name, "merged_sha256": merged,
              "ordering": "stable-key", "shards": receipts,
              "parallelism": manifest["parallelism"],
              "planned_keys_sha256": manifest["determinism"]["keys_sha256"],
              "merged_at": now()}
    folded = stage.report(collected, manifest["params"]) if stage.folds else None
    if folded is not None:
        store.write(directory / "REPORT.json", folded)
        result["report_sha256"] = digest(folded)
    store.write(directory / "MERGE.json", result)
    return result


def _merged_records(sources, collected=None):
    # Only a folding stage needs the record itself; the others are a byte move
    # with an ordering check, so the parse stops at the key.
    streams = [_iter_lines(source, parse=collected is not None) for source in sources]
    try:
        previous = None
        for key, line in heapq.merge(*streams, key=lambda item: item[0]):
            if previous is not None and key <= previous:
                raise StageError(f"merged keys are not strictly increasing at {key!r}")
            previous = key
            if collected is not None:
                collected.append(json.loads(line))
            yield line
    finally:
        for stream in streams:
            stream.close()


# -- verify ------------------------------------------------------------------------------------

def verify(name, run_root, threads=None):
    """Re-derive the stage from its inputs and compare.  No receipt is trusted.

    A shard receipt says what a process believed when it exited.  Verification
    asks the filesystem again: every key re-enumerated, every file re-hashed, and
    the plan digest re-derived from scratch.  Anything that moved since the run
    is a mismatch, which is exactly what an audit is for.

    Re-hashing every input is the same work the run did, so it is mapped over
    workers the same way; the parent still walks the merged file in key order to
    keep the ordering check, the mismatch list and its cap deterministic.
    """
    stage = stage_for(name)
    store, directory = Store(run_root), stage_dir(run_root, name)
    manifest = read_json(directory / "PLAN.json")
    result = read_json(directory / "MERGE.json")
    if manifest is None or result is None:
        raise StageError(f"stage {name} has no plan/merge to verify")
    if _file_digest(directory / "merged.jsonl") != result["merged_sha256"]:
        raise StageError("merged output changed after the merge receipt")
    keys = stage.keys(manifest["params"])
    digests = hashlib.sha256()
    for key in keys:
        digests.update((key + "\n").encode("utf-8", "surrogateescape"))
    drift = None
    if digests.hexdigest() != manifest["determinism"]["keys_sha256"]:
        drift = "the input tree changed since the plan was frozen"
    mismatches, checked, previous = [], 0, None
    collected = [] if stage.folds else None
    complete = True
    # Spreading five records over twenty-four processes costs more in forks than
    # it saves in work, so the default width follows the plan; an explicit
    # ``threads`` wins, which is also how the tests reach the parallel path on a
    # tree small enough to compare against the serial one.
    planned = manifest["determinism"]["keys"]
    workers = threads or min(available_cpus(), max(1, planned // 8))

    # The one case a pool cannot help: a drifted tree short-circuits before any
    # record is re-derived, so this pass only counts and orders what was merged.
    if drift is not None or workers <= 1:
        for record in _iter_records(directory / "merged.jsonl"):
            checked += 1
            if previous is not None and record["key"] <= previous:
                mismatches.append({"key": record["key"], "reason": "ordering"})
            previous = record["key"]
            if collected is not None:
                collected.append(record)
            if drift is None and not stage.verify_record(record["key"], record, manifest["params"]):
                mismatches.append({"key": record["key"], "reason": "record differs from the input"})
            if len(mismatches) > 20:
                # The mismatch list is capped, so this pass saw a prefix of the file
                # and cannot stand in for the fold below.
                complete = False
                break
    else:
        batch = _batch_size(manifest["determinism"]["keys"], workers)
        verdicts = _verify_map(name, manifest["params"],
                               _batches(_iter_lines(directory / "merged.jsonl"), batch),
                               workers, workers * 4, stage.worker_kind)
        try:
            for group, answers in verdicts:
                for (key, line), answer in zip(group, answers):
                    checked += 1
                    if previous is not None and key <= previous:
                        mismatches.append({"key": key, "reason": "ordering"})
                    previous = key
                    # Only a folding stage reads the record in the parent; the
                    # verdicts already came back and the bytes have been checked.
                    if collected is not None:
                        collected.append(json.loads(line))
                    if not answer:
                        mismatches.append({"key": key,
                                           "reason": "record differs from the input"})
                    if len(mismatches) > 20:
                        complete = False
                        break
                if not complete:
                    break
        finally:
            # A capped pass stops early; batches already dispatched must not
            # outlive the call that no longer wants them.
            verdicts.close()
    report = {"schema": SCHEMA, "stage": name, "ok": drift is None and not mismatches and
              checked == manifest["determinism"]["keys"], "checked": checked,
              "planned": manifest["determinism"]["keys"], "keys_sha256": digests.hexdigest(),
              "drift": drift, "mismatches": mismatches, "verified_at": now()}
    # A folded report is derived from the merged stream, so verification re-folds it
    # rather than trusting the copy written at merge time.  When the pass above ran
    # to the end its records are already in hand and the fold costs nothing; a pass
    # that stopped early re-reads, because a partial fold is not the answer.
    expected = read_json(directory / "MERGE.json")
    if expected is not None and "report_sha256" in expected:
        records = collected if complete and collected is not None \
            else list(_iter_records(directory / "merged.jsonl"))
        folded = digest(stage.report(records, manifest["params"]))
        report["report_sha256"] = folded
        if folded != expected["report_sha256"]:
            report["ok"] = False
            report["report_drift"] = "the folded report differs from the merged records"
    store.write(directory / "VERIFY.json", report)
    return report
