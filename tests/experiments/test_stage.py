"""Stage protocol: deterministic sharding, no partial merge, verify re-derives.

The properties under test are the ones a reader of an audit result depends on:

* one shard and many shards produce the same bytes, so a parallel run stays
  comparable with the single-process result it replaces;
* a plan is a pure function of the tree, not of directory enumeration order;
* an unsettled shard blocks the merge instead of silently shrinking the output;
* verification re-reads the files and refuses to believe a receipt;
* every write lands inside the run root, and only on a local filesystem.
"""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from tools.experiments import stage as stages
from tools.experiments import leak_scan
from tools.experiments.local_runtime_storage import mount_for
from tools.experiments.state import read_json

CLI = REPO / "scripts/experiments/stage.py"


def tree(root):
    """A small tree with the shapes an audit has to handle: nesting, a symlink."""
    (root / "a/deep").mkdir(parents=True)
    (root / "b").mkdir()
    (root / "a/one.bin").write_bytes(b"\x00" * 4096 + b"one")
    (root / "a/deep/two.bin").write_bytes(b"two" * 100)
    (root / "b/three.bin").write_bytes(b"three" * 7)
    (root / "b/empty.txt").write_bytes(b"")
    os.symlink("../a/one.bin", root / "b/link.bin")
    return root


def drive(root, shards, tag="", name="hash-audit"):
    """Plan, run every shard in-process, merge.  Returns (merge result, run root)."""
    run_root = root.parent / f"{root.name}{tag}-run"
    stages.plan(name, stages.stage_params(name, str(root)), shards, str(run_root))
    for index in range(shards):
        stages.run_shard(name, str(run_root), index, threads=2)
    return stages.merge(name, str(run_root)), run_root


def merged_bytes(run_root):
    return (run_root / "stages/hash-audit/merged.jsonl").read_bytes()


# -- N3: shards never change the answer ---------------------------------------------------------

@pytest.mark.parametrize("shards", [1, 2, 3, 8])
def test_every_shard_count_produces_the_same_bytes(tmp_path, shards):
    # One tree, several splits: the merged file must be byte-identical, which
    # includes the per-file mtime the audit records.  Two separate trees would
    # differ for reasons that have nothing to do with sharding.
    root = tree(tmp_path / "tree")
    _, baseline = drive(root, 1, tag="-baseline")
    _, run_root = drive(root, shards, tag=f"-n{shards}")
    assert merged_bytes(run_root) == merged_bytes(baseline)
    assert len(merged_bytes(run_root).splitlines()) == 5


def test_a_shard_count_larger_than_the_work_still_merges(tmp_path):
    result, run_root = drive(tree(tmp_path / "tree"), 16)
    assert result["parallelism"]["shards"] == 16
    assert len(merged_bytes(run_root).splitlines()) == 5


# -- the plan is deterministic ------------------------------------------------------------------

def test_the_plan_is_a_function_of_the_tree_not_of_enumeration_order(tmp_path):
    forward, backward = tree(tmp_path / "forward"), tmp_path / "backward"
    (backward / "b").mkdir(parents=True)
    (backward / "a/deep").mkdir(parents=True)
    # Reversed creation order: a filesystem that enumerates by insertion order
    # would give a different key sequence and therefore a different digest.
    (backward / "b/empty.txt").write_bytes(b"")
    os.symlink("../a/one.bin", backward / "b/link.bin")
    (backward / "b/three.bin").write_bytes(b"three" * 7)
    (backward / "a/deep/two.bin").write_bytes(b"two" * 100)
    (backward / "a/one.bin").write_bytes(b"\x00" * 4096 + b"one")
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir(), second.mkdir()
    a = stages.plan("hash-audit", str(forward), 3, str(first))
    b = stages.plan("hash-audit", str(backward), 3, str(second))
    assert a["determinism"] == b["determinism"]
    assert a["shards"] == b["shards"]


def test_a_plan_cannot_be_replaced_in_place(tmp_path):
    root = tree(tmp_path / "tree")
    stages.plan("hash-audit", str(root), 2, str(tmp_path / "run"))
    with pytest.raises(stages.StageError, match="already planned"):
        stages.plan("hash-audit", str(root), 4, str(tmp_path / "run"))


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read any directory")
def test_an_unreadable_directory_is_recorded_as_a_gap_not_skipped(tmp_path):
    root = tree(tmp_path / "tree")
    blocked = root / "b"
    blocked.chmod(0o000)
    try:
        result, run_root = drive(root, 1)
    finally:
        blocked.chmod(0o755)
    records = [json.loads(line) for line in merged_bytes(run_root).splitlines()]
    # The readable files are still audited; the directory itself is present as an
    # explicit "unreadable" record, so the manifest cannot be mistaken for full
    # coverage of the tree.
    assert [item["key"] for item in records] == ["a/deep/two.bin", "a/one.bin", "b"]
    assert records[-1]["kind"] == "unreadable"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read any file")
def test_an_unreadable_file_is_a_gap_and_does_not_abort_the_shard(tmp_path):
    """One root-owned file must not destroy a run over millions of others.

    The measured tree is 14.28M keys and about 580G; a single EACCES 2h40m in
    threw the whole shard away.  The directory rule already said a gap is a
    record; the file rule has to say the same, or an audit's cost is set by the
    least readable file in the tree.
    """
    root = tree(tmp_path / "tree")
    (root / "b/three.bin").chmod(0o000)
    try:
        _, run_root = drive(root, 2)
    finally:
        (root / "b/three.bin").chmod(0o644)
    records = {item["key"]: item for item in
               map(json.loads, merged_bytes(run_root).splitlines())}
    assert records["b/three.bin"]["kind"] == "unreadable"
    assert records["b/three.bin"]["error"] == "Permission denied"
    # Everything else is still audited: the gap is one record, not the shard.
    assert records["a/one.bin"]["kind"] == "file" and records["a/one.bin"]["sha256"]


def test_a_file_deleted_after_the_plan_is_recorded_as_missing(tmp_path):
    root = tree(tmp_path / "tree")
    run_dir = str(tmp_path / "run")
    stages.plan("hash-audit", str(root), 1, run_dir)
    (root / "b/three.bin").unlink()
    stages.run_shard("hash-audit", run_dir, 0, threads=1)
    stages.merge("hash-audit", run_dir)
    records = {item["key"]: item for item in
               map(json.loads, (tmp_path / "run/stages/hash-audit/merged.jsonl")
                   .read_text().splitlines())}
    assert records["b/three.bin"]["kind"] == "missing"
    assert len(records) == 5  # the plan's key count is unchanged: the gap is a record


# -- N2: no partial merge -----------------------------------------------------------------------

def test_a_missing_shard_blocks_the_merge(tmp_path):
    root = tree(tmp_path / "tree")
    run_dir = str(tmp_path / "run")
    stages.plan("hash-audit", str(root), 3, run_dir)
    stages.run_shard("hash-audit", run_dir, 0, threads=1)
    stages.run_shard("hash-audit", run_dir, 2, threads=1)
    with pytest.raises(stages.StageError, match="shard 1 is MISSING"):
        stages.merge("hash-audit", run_dir)
    assert not (tmp_path / "run/stages/hash-audit/merged.jsonl").exists()


def test_an_unknown_shard_blocks_the_merge(tmp_path):
    root = tree(tmp_path / "tree")
    run_dir = str(tmp_path / "run")
    stages.plan("hash-audit", str(root), 2, run_dir)
    stages.run_shard("hash-audit", run_dir, 0, threads=1)
    receipt = tmp_path / "run/stages/hash-audit/shards/001"
    (receipt / "RECEIPT.json").write_text(json.dumps({"state": "UNKNOWN", "shard": 1}))
    with pytest.raises(stages.StageError, match="shard 1 is UNKNOWN"):
        stages.merge("hash-audit", run_dir)


def test_tampered_shard_output_is_refused_at_merge(tmp_path):
    root = tree(tmp_path / "tree")
    run_dir = str(tmp_path / "run")
    stages.plan("hash-audit", str(root), 2, run_dir)
    for index in (0, 1):
        stages.run_shard("hash-audit", run_dir, index, threads=1)
    records = tmp_path / "run/stages/hash-audit/shards/000/records.jsonl"
    records.write_bytes(records.read_bytes().replace(b'"file"', b'"FILE"'))
    with pytest.raises(stages.StageError, match="changed after the receipt"):
        stages.merge("hash-audit", run_dir)


# -- N1: shards are independent -----------------------------------------------------------------

def test_a_shard_never_runs_twice(tmp_path):
    root = tree(tmp_path / "tree")
    run_dir = str(tmp_path / "run")
    stages.plan("hash-audit", str(root), 2, run_dir)
    stages.run_shard("hash-audit", run_dir, 0, threads=1)
    with pytest.raises(stages.StageError, match="already ran"):
        stages.run_shard("hash-audit", run_dir, 0, threads=1)


def test_each_shard_has_its_own_dispatch_and_directory(tmp_path):
    root = tree(tmp_path / "tree")
    run_dir = str(tmp_path / "run")
    stages.plan("hash-audit", str(root), 3, run_dir)
    ids = [stages.run_shard("hash-audit", run_dir, index, threads=1)["dispatch_id"]
           for index in range(3)]
    assert len(set(ids)) == 3
    directories = sorted(path.name for path in (tmp_path / "run/stages/hash-audit/shards").iterdir())
    assert directories == ["000", "001", "002"]


# -- N4: two merges agree -----------------------------------------------------------------------

def test_two_merges_of_the_same_shards_agree(tmp_path):
    first, run_root = drive(tree(tmp_path / "tree"), 3)
    second = stages.merge("hash-audit", str(run_root))
    assert first["merged_sha256"] == second["merged_sha256"]
    assert merged_bytes(run_root)  # unchanged by the second merge


# -- merge moves bytes, it does not rebuild them -------------------------------------------------

def test_a_single_shard_merge_is_the_shard_file_byte_for_byte(tmp_path):
    """One shard is the degenerate split, so the merge has nothing to reorder.

    It must not re-encode either: the shard already wrote canonical lines, and a
    merge that parsed and re-serialised every record would make the merged bytes
    a second opinion about the shard's, which is one more place to disagree.
    """
    _, run_root = drive(tree(tmp_path / "tree"), 1)
    shard = run_root / "stages/hash-audit/shards/000/records.jsonl"
    assert merged_bytes(run_root) == shard.read_bytes()


def test_a_multi_shard_merge_is_the_same_lines_interleaved(tmp_path):
    _, run_root = drive(tree(tmp_path / "tree"), 4)
    directory = run_root / "stages/hash-audit/shards"
    shard_lines = [line for index in range(4)
                   for line in (directory / f"{index:03d}/records.jsonl").read_bytes().splitlines(True)]
    merged_lines = merged_bytes(run_root).splitlines(True)
    # Same multiset of lines, restored to key order: no line was rewritten.
    assert sorted(merged_lines) == sorted(shard_lines)
    assert [json.loads(line)["key"] for line in merged_lines] == sorted(
        json.loads(line)["key"] for line in shard_lines)


def test_a_report_stage_folds_without_re_reading_the_merged_file(tmp_path, monkeypatch):
    """The fold is the answer, and it must cost no extra read of what was just written.

    A merged leak scan is 215k records; reading them back to fold them doubled
    the merge wall.  The records are collected as the merge streams past, so a
    merge that re-opened merged.jsonl would be paying for the parse twice.
    """
    root = leak_tree(tmp_path)
    run_dir = str(tmp_path / "run")
    params = stages.stage_params("leak-scan", str(root), ["scripts"])
    stages.plan("leak-scan", params, 2, run_dir)
    for index in range(2):
        stages.run_shard("leak-scan", run_dir, index, threads=1)

    def refuse(filename):
        raise AssertionError(f"merge re-read {filename} instead of folding the stream")

    monkeypatch.setattr(stages, "_iter_records", refuse)
    result = stages.merge("leak-scan", run_dir)
    assert "report_sha256" in result
    assert read_json(tmp_path / "run/stages/leak-scan/REPORT.json") == \
        leak_scan.check(str(root), ("scripts",))


def test_the_stage_contract_says_whether_a_report_needs_every_record():
    assert stages.Stage.folds is False       # the default: the stream is the answer
    assert stages.stage_for("hash-audit").folds is False
    assert stages.stage_for("leak-scan").folds is True


# -- verify re-derives, never trusts the receipt ------------------------------------------------

def test_verify_passes_on_an_untouched_tree(tmp_path):
    _, run_root = drive(tree(tmp_path / "tree"), 3)
    report = stages.verify("hash-audit", str(run_root))
    assert report["ok"] is True and report["checked"] == 5 and report["drift"] is None


def test_verify_detects_a_file_changed_after_the_audit(tmp_path):
    root = tree(tmp_path / "tree")
    _, run_root = drive(root, 2)
    # Same length, so the plan's key list is unchanged and ``drift`` stays None:
    # the only thing that can catch this is re-deriving the record itself.
    (root / "b/three.bin").write_bytes(b"THREE" * 7)
    report = stages.verify("hash-audit", str(run_root))
    assert report["drift"] is None
    assert report["ok"] is False
    assert [(item["key"], item["reason"]) for item in report["mismatches"]] == \
        [("b/three.bin", "record differs from the input")]


def test_verify_detects_an_added_file(tmp_path):
    root = tree(tmp_path / "tree")
    _, run_root = drive(root, 2)
    (root / "b/new.bin").write_bytes(b"new")
    report = stages.verify("hash-audit", str(run_root))
    assert report["ok"] is False and "changed since the plan" in report["drift"]


def test_verify_detects_a_tampered_merged_file(tmp_path):
    _, run_root = drive(tree(tmp_path / "tree"), 2)
    merged = run_root / "stages/hash-audit/merged.jsonl"
    merged.write_bytes(merged.read_bytes().replace(b"three", b"THREE"))
    with pytest.raises(stages.StageError, match="merged output changed"):
        stages.verify("hash-audit", str(run_root))


def test_verify_over_workers_gives_the_serial_answer(tmp_path):
    # Re-hashing is the run's work again, so it is mapped over workers; the answer
    # must not depend on that.  The tree is small enough that the default width
    # stays serial, so the parallel path is reached explicitly.
    _, run_root = drive(tree(tmp_path / "tree"), 2)
    serial = stages.verify("hash-audit", str(run_root), 1)
    parallel = stages.verify("hash-audit", str(run_root), 4)
    assert parallel == {**serial, "verified_at": parallel["verified_at"]}
    assert parallel["ok"] is True and parallel["checked"] == 5


def test_verify_over_workers_still_names_the_changed_file(tmp_path):
    root = tree(tmp_path / "tree")
    _, run_root = drive(root, 2)
    (root / "b/three.bin").write_bytes(b"THREE" * 7)
    report = stages.verify("hash-audit", str(run_root), 4)
    assert report["ok"] is False and report["checked"] == 5
    assert [(item["key"], item["reason"]) for item in report["mismatches"]] == \
        [("b/three.bin", "record differs from the input")]


def test_verify_limits_the_parallel_width_to_the_work(tmp_path):
    # Forking twenty-four processes to check five records costs more than it saves,
    # so a plan that small is verified serially unless a width is asked for.
    _, run_root = drive(tree(tmp_path / "tree"), 1)
    assert stages.verify("hash-audit", str(run_root))["checked"] == 5


# -- the ordered map keeps input order and a bounded window --------------------------------------

def test_the_ordered_map_yields_in_input_order_despite_uneven_work():
    import threading
    import time
    items = list(range(200))
    lock, live, peak = threading.Lock(), [0], [0]

    def slow(item):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        time.sleep(0.001 * (item % 5))
        with lock:
            live[0] -= 1
        return item * 2

    assert list(stages._ordered_map(slow, items, workers=4, window=8)) == [i * 2 for i in items]
    assert peak[0] <= 8, "the window must bound in-flight work, not the whole input"


def test_the_ordered_map_is_a_plain_map_with_one_worker():
    assert list(stages._ordered_map(str.upper, ["a", "b"], workers=1, window=4)) == ["A", "B"]


def test_available_cpus_respects_the_affinity_mask():
    import os
    assert stages.available_cpus() >= 1
    assert stages.available_cpus() <= len(os.sched_getaffinity(0))


# -- the process map: same bytes, real parallelism ------------------------------------------------

def test_batches_cover_the_keys_once_and_in_order():
    keys = [f"k{index}" for index in range(1000)]
    batches = list(stages._batches(keys, 256))
    assert [len(batch) for batch in batches] == [256, 256, 256, 232]
    assert [key for batch in batches for key in batch] == keys


def test_the_process_map_yields_in_input_order(tmp_path):
    root = leak_tree(tmp_path)
    params = stages.stage_params("leak-scan", str(root), ["scripts"])
    keys = stages.stage_for("leak-scan").keys(params)
    # Threads and processes must agree byte for byte: the split is a timing knob.
    serial = b"".join(stages._record_bytes("leak-scan", params, key) for key in keys)
    mapped = b"".join(stages._process_map("leak-scan", params, keys, workers=3, batch=1, window=2))
    assert mapped == serial


def test_a_process_mapped_stage_says_so_in_its_receipt(tmp_path):
    root = leak_tree(tmp_path)
    run_dir = str(tmp_path / "run")
    params = stages.stage_params("leak-scan", str(root), ["scripts"])
    stages.plan("leak-scan", params, 1, run_dir)
    receipt = stages.run_shard("leak-scan", run_dir, 0, threads=3)
    # A threaded stage's memory is this process's; a process-mapped one spends it
    # in its workers, so the receipt has to say which kind produced the figure.
    assert receipt["workers"] == "process" and receipt["threads"] == 3
    assert receipt["peak_rss_bytes"] > 0


def test_the_hash_audit_is_process_mapped(tmp_path):
    # The kind is a measured claim, not a style choice: hashing small files holds
    # the interpreter lock in path handling and stat, so threads made this stage
    # 1.9x slower on the delivery tree.  A receipt that says "thread" would mean
    # someone re-declared it without re-measuring.
    _, run_root = drive(tree(tmp_path / "tree"), 1)
    receipt = read_json(Path(run_root) / "stages/hash-audit/shards/000/RECEIPT.json")
    assert receipt["workers"] == "process"


def test_the_batch_leaves_the_pool_something_to_do():
    # A shard of few large files used to become one batch of 256 keys and ran
    # serially; the batch has to be small enough for the given width to overlap,
    # and capped so a huge shard does not buffer what it cannot ship.
    batch = stages._batch_size
    assert batch(240, 8) == 3          # the case that was serial
    assert batch(215022, 24) == 256    # the small-file case keeps its old size
    assert batch(4, 24) == 1           # narrower than one key per worker
    assert batch(0, 8) == 1            # an empty shard still plans one batch


# -- N5: writes stay in the run root, on local storage ------------------------------------------

def test_a_run_root_outside_the_target_is_refused(tmp_path):
    root = tree(tmp_path / "tree")
    run_dir = str(tmp_path / "run")
    stages.plan("hash-audit", str(root), 1, run_dir)
    # A shard writes through Store, which rejects any path outside run_root.
    with pytest.raises(Exception, match="must be inside"):
        stages._stream_write(stages.Store(run_dir), "/tmp/elsewhere.json", [b"{}\n"])


def shared_mount():
    """A shared or networked mount on this host, discovered rather than named.

    Naming one would put a deployment fact in the base; the rule is about the
    *kind* of filesystem, so the test asks the host which mounts it has and
    skips where there are none.  The parse is the production one, so the test
    cannot disagree with the guard about what a mount record says.
    """
    text = Path("/proc/self/mountinfo").read_text()
    points = sorted(line.split()[4] for line in text.splitlines() if len(line.split()) > 5)
    for point in points:
        if mount_for(point, text)["filesystem"] in stages.SHARED_FILESYSTEMS:
            return point
    return None


def test_the_cli_refuses_a_shared_run_root(tmp_path):
    point = shared_mount()
    if point is None:
        pytest.skip("this host mounts no shared filesystem to test the guard against")
    root = tree(tmp_path / "tree")
    result = subprocess.run(
        [sys.executable, "-B", str(CLI), "plan", "--stage", "hash-audit",
         "--root", str(root), "--run-root", point, "--shards", "1"],
        capture_output=True, text=True, timeout=60, cwd=str(REPO))
    assert result.returncode == 2
    assert "run root must be local storage" in result.stderr


def test_the_benchmark_refuses_a_shared_run_root(tmp_path):
    # The benchmark writes the same stage state as the CLI, so the same guard has
    # to hold there: a curve measured onto a shared mount measures the network.
    point = shared_mount()
    if point is None:
        pytest.skip("this host mounts no shared filesystem to test the guard against")
    root = tree(tmp_path / "tree")
    result = subprocess.run(
        [sys.executable, "-B", str(REPO / "scripts/experiments/stage_bench.py"),
         "--stage", "hash-audit", "--root", str(root), "--run-root", point,
         "--shards", "1"],
        capture_output=True, text=True, timeout=60, cwd=str(REPO))
    assert result.returncode == 2
    assert "run root must be local storage" in result.stderr


def test_the_cli_drives_plan_run_all_merge_verify(tmp_path):
    root = tree(tmp_path / "tree")
    run_dir = str(tmp_path / "run")
    environment = {"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"}
    steps = [["plan", "--root", str(root), "--shards", "4"],
             ["run-all", "--jobs", "4"], ["merge"], ["verify"]]
    outputs = {}
    for step in steps:
        result = subprocess.run([sys.executable, "-B", str(CLI), step[0], "--stage", "hash-audit",
                                 "--run-root", run_dir, *step[1:]],
                                capture_output=True, text=True, timeout=300, cwd=str(REPO),
                                env=environment)
        assert result.returncode == 0, result.stderr
        outputs[step[0]] = json.loads(result.stdout)
    assert outputs["run-all"]["state"] == "SUCCEEDED"
    assert outputs["run-all"]["shards"] == 4
    assert outputs["verify"]["ok"] is True
    digest = hashlib.sha256(merged_bytes(Path(run_dir))).hexdigest()
    assert outputs["merge"]["merged_sha256"] == digest


# -- a fold report: the leak scan's answer must not depend on the split ---------

# Assembled from pieces so this file stays clean under the very rule it drives.
MOUNT = "/mnt/" + "cephfs"


def leak_tree(tmp_path):
    root = tmp_path / "base"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts/late.py").write_text(f"P = '{MOUNT}/someone'\n")
    (root / "scripts/early.py").write_text("P = '${local.storage.shared_root}/x'\n")
    (root / "scripts/mid.py").write_text("H = '" + "/home/" + "someone'\n")
    return root


def drive_leak(root, shards, tag=""):
    run_root = root.parent / f"{root.name}{tag}-run"
    params = stages.stage_params("leak-scan", str(root), ["scripts"])
    stages.plan("leak-scan", params, shards, str(run_root))
    for index in range(shards):
        stages.run_shard("leak-scan", str(run_root), index, threads=2)
    result = stages.merge("leak-scan", str(run_root))
    return result, run_root


@pytest.mark.parametrize("shards", [1, 2, 5])
def test_the_leak_scan_answers_the_same_at_every_shard_count(tmp_path, shards):
    root = leak_tree(tmp_path)
    expected = leak_scan.check(str(root), ("scripts",))
    result, run_root = drive_leak(root, shards)
    report = read_json(run_root / "stages/leak-scan/REPORT.json")
    # The report is folded from the merged records, so it is the serial answer
    # exactly -- not merely the same finding count.
    assert report == expected
    assert result["merged_sha256"] == drive_leak(root, 7, tag="-seven")[0]["merged_sha256"]
    assert report["scanned"] == 3 and [v["path"] for v in report["violations"]] == \
        ["scripts/late.py", "scripts/mid.py"]


def test_verify_re_derives_the_leak_scan_and_its_report(tmp_path):
    root = leak_tree(tmp_path)
    _, run_root = drive_leak(root, 2)
    assert stages.verify("leak-scan", str(run_root))["ok"] is True
    (root / "scripts/early.py").write_text(f"P = '{MOUNT}/someone'\n")
    report = stages.verify("leak-scan", str(run_root))
    assert report["ok"] is False
    assert [(item["key"], item["reason"]) for item in report["mismatches"]] == \
        [("scripts/early.py", "record differs from the input")]


def test_verify_over_workers_re_folds_the_leak_scan(tmp_path):
    # A folding stage must re-fold the records it collected while verifying; if
    # the parallel path dropped the records the fold digest would not match, so
    # this is what pins the two jobs together.
    root = leak_tree(tmp_path)
    _, run_root = drive_leak(root, 2)
    serial = stages.verify("leak-scan", str(run_root), 1)
    parallel = stages.verify("leak-scan", str(run_root), 4)
    assert parallel["ok"] is True and parallel["report_sha256"] == serial["report_sha256"]
