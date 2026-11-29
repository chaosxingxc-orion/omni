"""Transactionally stage one finite actor bundle on its local hot-state filesystem."""
import argparse
import ast
import hashlib
import json
import os
import re
import shutil
import sys
import subprocess
import tempfile
from pathlib import Path

from finite_initial import initial_anchor
from finite_groups import identity
from package_flow import read, put
from finite_launch import preflight
from reward_kernel import check


RESERVE_BYTES = 20 << 30


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fsync_dir(path):
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def check_capacity(parent, storage_budget_bytes):
    """Use only the staging host's local filesystem; never import the remote trainer."""
    parent = Path(parent)
    check(parent.is_absolute() and parent == parent.resolve() and parent.is_dir(),
          "staging parent must be an existing real local directory")
    filesystem = subprocess.check_output(["findmnt", "-n", "-o", "FSTYPE", "--target", str(parent)], text=True).strip()
    check(filesystem in {"ext4", "xfs", "btrfs"}, "hot bundle requires a local writable filesystem")
    stat = os.statvfs(parent)
    free = stat.f_bavail * stat.f_frsize
    total = stat.f_blocks * stat.f_frsize
    inodes_free = getattr(stat, "f_favail", stat.f_ffree)
    inodes_total = stat.f_files
    check(type(storage_budget_bytes) is int and storage_budget_bytes >= 0,
          "invalid configured storage budget")
    check(free >= RESERVE_BYTES + storage_budget_bytes and total > 0
          and free / total >= 0.10 and inodes_total > 0
          and inodes_free / inodes_total >= 0.05,
          "local hot filesystem is below configured free-space/inode reserve")


def copy_verified(source, target, expected, expected_bytes=None):
    source, target = Path(source), Path(target)
    check(source.is_file() and not source.is_symlink() and source == source.resolve(),
          "input is not a regular immutable file: " + source.name)
    check(isinstance(expected, str) and re.fullmatch(r"[0-9a-f]{64}", expected),
          "invalid expected sha256")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    digest = hashlib.sha256()
    size = 0
    try:
        with source.open("rb") as src, os.fdopen(fd, "wb", closefd=False) as dst:
            while chunk := src.read(8 << 20):
                dst.write(chunk)
                digest.update(chunk)
                size += len(chunk)
            dst.flush()
            os.fsync(fd)
    except BaseException:
        os.close(fd)
        target.unlink(missing_ok=True)
        raise
    else:
        os.close(fd)
    check(digest.hexdigest() == expected and
          (expected_bytes is None or size == expected_bytes),
          "staged input hash/size mismatch: " + source.name)
    fsync_dir(target.parent)
    return size


def stage(config):
    config = Path(config)
    check(config.is_file() and not config.is_symlink() and config == config.resolve(),
          "invalid staging configuration")
    cfg = read(config)
    kit = config.parent
    pred = Path(cfg["trainer"])
    bundle = Path(cfg["bundle"])
    name = bundle.name
    check(bundle.is_absolute() and bundle == bundle.resolve() and pred.is_absolute()
          and pred == pred.resolve() and pred.is_dir() and bundle.parent == pred.parent
          and bundle != pred and re.fullmatch(r"[a-z0-9][a-z0-9.-]+", name)
          and not bundle.exists(), "invalid or used destination")
    source = pred / "TRAIN.local.json"
    check(source.is_file() and not source.is_symlink()
          and sha(source) == cfg["trainer_sha256"], "changed trainer")
    old = read(source)
    tree = pred / "tree"
    from package_flow import Flow
    historical = cfg["purpose"] == "historical_offline_diagnostic_only"
    if historical:
        diag = read(kit / "DIAGNOSTIC.json")
        generation, manifest = diag["generation_document"], diag["manifest"]
        check(generation["purpose"] == "historical_offline_diagnostic"
              and diag["generation"] == identity(generation) and len(generation["slots"]) == 1
              and old['generation']['generation_inventory_ref']['sha256'] == generation['source_inventory_sha256']
              and cfg['diagnostic_sha256'] == sha(kit/'DIAGNOSTIC.json'), 'foreign diagnostic kit')
    else:
        check(cfg['purpose']=='fresh_generation' and 'diagnostic_sha256' not in cfg,'unknown staging purpose')
        generation=read(kit/'GENERATION.json')
        check(generation['purpose']=='fresh_generation' and generation['generation']==0 and
              generation['anchor']==cfg['behavior_policy_ref']['sha256'] and
              'source_inventory_sha256' not in generation, 'expected newly registered producer generation')
    check(cfg["run"] == generation["run"], "foreign run")
    flow = Flow(generation)
    if historical: flow._check_manifest(manifest,0)
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    check(boot == cfg["boot_id"] and old["existing_guard"] == cfg["guard"],
          "wrong deployment")
    check_capacity(bundle.parent, old["storage_budget_bytes"])

    temp = Path(tempfile.mkdtemp(prefix="." + name + ".stage-", dir=bundle.parent))
    os.chmod(temp, 0o700)
    committed = False
    try:
        spec = {key: old[key] for key in (
            "image", "training", "devices", "existing_guard", "communication", "shared_root",
            "source_pins", "initial_actor", "lineage", "deterministic_backward",
            "training_memory_gib", "timeout_seconds", "storage_budget_bytes",
            "publication_norm_atol", "actor_batch", "formal_sampled", "lora_row_geometry")}
        files = {}
        spec.update(
            name=name,
            hot=str(bundle / "hot"),
            boot_id=boot,
            files=files,
            continuation={"prior_step": 0},
            continuous_actor=dict(protocol="finite-package-resident-v1", run_id=generation["run"],
                                  **cfg["owner"]),
        )

        def add(source_path, member_name, expected, expected_bytes=None):
            check(Path(member_name).name == member_name and member_name not in files,
                  "duplicate or foreign bundle member")
            target = temp / member_name
            size = copy_verified(source_path, target, expected, expected_bytes)
            files[member_name] = expected
            return {"path": "/sealed/" + member_name, "bytes": size, "sha256": expected}

        overlay = cfg["overlay"]
        for member_name, digest in old["files"].items():
            if member_name != "finalized_generation" and member_name not in overlay:
                add(pred / member_name, member_name, digest)
        for member_name, digest in overlay.items():
            add(kit / member_name, member_name, digest)
        check("retained_hf_fsdp_control.py" in files, "missing native control file")
        spec["source_pins"] = dict(
            spec["source_pins"], **{"retained_hf_fsdp_control.py": files["retained_hf_fsdp_control.py"]})
        stream = dict(transport="local_diagnostic" if historical else "shared_archive",
                      tail=True if historical else cfg['tail'],
                      archive_root="/sealed/local-package" if historical else cfg['archive_root'], trainer_tree=str(tree),
                      phase=cfg["phase"], logical_source_roots=cfg["logical_roots"])
        for role, (member_name, digest) in cfg["documents"].items():
            stream[role + "_ref"] = add(kit / member_name, member_name, digest)
        stream["initial_source_ref"] = add(source, "INITIAL-SOURCE.json", cfg["trainer_sha256"])
        runtime = tree / "parents/jev-system-rl/implementation/runtime.json"
        stream["runtime_ref"] = add(runtime, "runtime.json", sha(runtime))
        spec["finite_stream"] = stream

        initial = spec["initial_actor"]

        def project(ref):
            logical = Path(ref["path"])
            roots = [Path(root) for root in cfg["logical_roots"] if logical.is_relative_to(root)]
            check(len(roots) == 1 and ".." not in logical.parts, "unexpected policy asset")
            root, = roots
            mapping = Path(cfg["source_map"][str(root)])
            physical_root = mapping if mapping.is_absolute() else kit / mapping
            physical = physical_root / logical.relative_to(root)
            check(physical_root == physical_root.resolve() and physical == physical.resolve(),
                  "redirected policy asset")
            target = temp / "initial-inputs" / logical.relative_to("/")
            if not target.exists():
                copy_verified(physical, target, ref["sha256"], ref["bytes"])
            else:
                check(target.is_file() and not target.is_symlink()
                      and target.stat().st_size == ref["bytes"]
                      and sha(target) == ref["sha256"], "reused policy asset changed")
            return target

        def document(ref):
            return read(project(ref))

        branch = document(initial["branch_ref"])
        document(initial["clock_ref"])
        stream["behavior_policy_ref"] = cfg["behavior_policy_ref"]
        initial_anchor(initial, branch, generation["anchor"], stream["behavior_policy_ref"], document)
        for ref in initial["assets"].values():
            project(ref)
        if 'recovery' in cfg:
            recovery=cfg['recovery']
            check(not historical and set(recovery)=={'restore_checkpoint','restore_command','prior_step'},
                  'invalid recovery bindings')
            spec.pop('initial_actor')
            spec.update(restore_checkpoint=recovery['restore_checkpoint'],restore_command=recovery['restore_command'],
                        continuation=dict(prior_step=recovery['prior_step']))

        # Fail on a historical worker overlay before it can reserve accelerators.
        events_ast = ast.parse((temp/"events.py").read_bytes())
        actor_fn, = [n for n in events_ast.body if isinstance(n, ast.FunctionDef) and n.name=="run_existing_actor"]
        check({"finite", "finite_layout"} <= {a.arg for a in actor_fn.args.kwonlyargs}, "incompatible finite loss interface")
        if historical:
            source_package = kit / "local-package"
            payload_source = source_package / "payload" / manifest["content"]
            payload = temp / "local-package" / "payload" / manifest["content"]
            copy_verified(payload_source, payload, manifest["content"], manifest["bytes"])
            sealed_source = flow.index(source_package, "sealed", 0)
            check(sealed_source == sealed_source.resolve() and read(sealed_source) == manifest, "wrong sealed manifest")
            put(flow.index(temp / "local-package", "sealed", 0), manifest)

        # runc cannot create a child mountpoint after its parent is bound read-only.
        # This directory stays empty; the qualified predecessor provides the contents.
        (temp / "tree").mkdir(mode=0o700)
        put(temp / "TRAIN.local.json", spec)
        # The fixed launcher repeats this preflight under the host guard. This first
        # preflight prevents publishing an incomplete or unconsumable staged bundle.
        sys.path.insert(0, str(temp))
        preflight(spec, temp)
        for directory in sorted((p for p in temp.rglob("*") if p.is_dir()),
                                 key=lambda path: len(path.parts), reverse=True):
            fsync_dir(directory)
        fsync_dir(temp)
        os.rename(temp, bundle)
        fsync_dir(bundle.parent)
        committed = True
        return bundle / "TRAIN.local.json"
    finally:
        if not committed and temp.exists():
            shutil.rmtree(temp)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("config", type=Path)
    print(stage(parser.parse_args().config))
