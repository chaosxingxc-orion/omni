"""Transfer registered direct-PG material, score slots and closed evaluation evidence."""
import argparse
import hashlib
import re
import sys
from pathlib import Path

from finite_groups import identity
from package_flow import Flow, encode, install, put, read, temporary
from reward_kernel import check

REGISTRATION = ('SOURCE-BINDINGS.json', 'GENERATION.json', 'REGISTERED.json')
LAYOUT = {'registration_mirror', 'material_source_root', 'max_transfer_bytes'}


def boot():
    return Path('/proc/sys/kernel/random/boot_id').read_text().strip()


def path(value):
    p = Path(value)
    check(p.is_absolute() and p != Path('/') and '..' not in p.parts, 'invalid handoff path')
    return p


def validate_layout(cfg, handoff):
    scorer = cfg['anchor_scorer']
    producer = cfg['roles']['producer']
    training = cfg['consumer']['deployment']
    score = scorer['deployment']
    check(set(handoff) in (LAYOUT, LAYOUT | {'relay'})
          and type(handoff['max_transfer_bytes']) is int and handoff['max_transfer_bytes'] > 0
          and scorer['source'] == handoff['registration_mirror']
          and score['boot_id'] == training['boot_id'] != producer['boot_id']
          and score['guard'] == training['guard']
          and score.get('reader_uid') == training.get('reader_uid')
          and path(scorer['anchor_score_only']['material_root']) != path(handoff['material_source_root'])
          and path(producer['teacher_forced_score_root']) != path(score['bundle']) / 'hot/anchor-scores',
          'split anchor scoring requires a local replica and the original training guard')
    for location in ('material_source_root', 'registration_mirror'):
        path(handoff[location])


def material_leaf(ref, source, kind):
    p = path(ref['path'])
    check(p.parent == source / kind and re.fullmatch(r'[a-f0-9]{64}\.json', p.name)
          and re.fullmatch(r'[a-f0-9]{64}', ref['sha256'])
          and type(ref['bytes']) is int and ref['bytes'] > 0, 'foreign material member')
    return p.relative_to(source)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def published(p, limit=None):
    check(p == p.resolve() and p.is_file(), 'missing or redirected handoff member')
    if limit is None:
        return p.read_bytes()
    check(p.stat().st_size <= limit, 'handoff member exceeds its budget')
    with p.open('rb') as f:
        data = f.read(limit + 1)
    check(len(data) <= limit, 'handoff member exceeds its budget')
    return data


def registration(load, experiment, provenance):
    from json import loads
    files = {name: load(name) for name in REGISTRATION}
    reg, g, bindings = (loads(files[name]) for name in reversed(REGISTRATION))
    plan = experiment['producer_plan']
    check(reg == dict(plan=identity(plan), generation=identity(g), provenance=provenance,
                      capture_admissions={})
          and g['source_digest'] == identity(bindings) and g['supply'] == 'teacher_forced'
          and g['producer_boot'] == experiment['capture_placement']['producer_boot'],
          'handoff registration changed')
    flow = Flow(g)
    check(bindings.keys() == {m['group'] for slot in g['slots'] for m in slot},
          'handoff registration has foreign members')
    return files, flow, bindings


def visit_material(source, bindings, load):
    from json import loads
    seen = set()
    for item in bindings.values():
        ref = item['material_ref']
        rel = material_leaf(ref, source, 'material')
        data = load(rel, ref)
        proof = loads(data)['native_verification_ref']
        rel = material_leaf(proof, source, 'proof')
        if rel not in seen:
            load(rel, proof)
            seen.add(rel)


def atomic_bytes(p, data, *, authorize=None):
    check(p == p.resolve(), 'redirected handoff destination')
    if not p.exists():
        import os
        with temporary(p.parent) as (tmp, out):
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
            install(tmp, p, authorize=authorize)
    check(published(p) == data, 'immutable handoff conflict')


class Wire:
    def __init__(self, stream, limit):
        self.stream, self.remaining = stream, limit

    def send(self, data):
        check(0 < len(data) <= self.remaining, 'handoff transfer exceeds its budget')
        self.remaining -= len(data)
        self.stream.write(str(len(data)).encode('ascii') + b'\n')
        self.stream.write(data)

    def receive(self, expected=None):
        prefix = self.stream.readline(24)
        check(re.fullmatch(rb'[1-9][0-9]{0,20}\n', prefix), 'missing handoff member size')
        size = int(prefix)
        check(size <= self.remaining and (expected is None or size == expected),
              'handoff transfer exceeds its budget or member length changed')
        self.remaining -= size
        data = self.stream.read(size)
        check(len(data) == size, 'incomplete handoff member')
        return data


def material_receipt(flow, material_source_root):
    return dict(schema='omni-anchor-material-handoff-v1', generation=flow.key,
                producer_boot=flow.g['producer_boot'], source=material_source_root,
                bindings=flow.g['source_digest'])


def verify_local_material(handoff, flow, bindings):
    mirror = path(handoff['registration_mirror'])
    check(identity(bindings) == flow.g['source_digest']
          and read(mirror / 'ANCHOR-MATERIAL-READY.json') ==
          material_receipt(flow, handoff['material_source_root']),
          'missing or mismatched completed anchor material handoff')


def score_receipt(flow, ordinal, scoring_boot):
    return dict(schema='omni-anchor-scores-handoff-v1', generation=flow.key, anchor=flow.g['anchor'],
                scorer=flow.g['anchor_scorer'], scoring_boot=scoring_boot, ordinal=ordinal)


def transfer_material(cfg, provenance, wire, exporting):
    from stage_finite_actor import check_capacity
    h = cfg['anchor_handoff']
    source = path(h['material_source_root'])
    mirror = path(h['registration_mirror'])
    destination = path(cfg['anchor_scorer']['anchor_score_only']['material_root'])
    check(boot() == (cfg['capture_placement']['producer_boot'] if exporting else
                     cfg['anchor_scorer']['deployment']['boot_id']), 'wrong material host boot')
    if exporting:
        root = path(cfg['producer_plan']['output_root'])
        files, flow, bindings = registration(lambda n: published(root/n, min(32 << 20, wire.remaining)),
                                             cfg, provenance)
        for n in REGISTRATION:
            wire.send(files[n])
    else:
        # All runtime output stays on an already provisioned local filesystem.
        from package_read_access import reader_access

        authorize = reader_access(cfg['anchor_scorer']['deployment'].get('reader_uid'))
        check_capacity(mirror if mirror.is_dir() else mirror.parent, h['max_transfer_bytes'])
        check_capacity(destination if destination.is_dir() else destination.parent, h['max_transfer_bytes'])
        files, flow, bindings = registration(lambda n: wire.receive(), cfg, provenance)

    def member(rel, ref):
        check(ref['bytes'] <= wire.remaining, 'anchor material exceeds transfer budget')
        data = published(source/rel, ref['bytes']) if exporting else wire.receive(ref['bytes'])
        check(len(data) == ref['bytes'] and digest(data) == ref['sha256'], 'anchor material digest changed')
        if exporting:
            wire.send(data)
        else:
            atomic_bytes(destination/rel, data, authorize=authorize)
        return data

    visit_material(source, bindings, member)
    if not exporting:
        check(wire.stream.read(1) == b'', 'extra material handoff bytes')
        for n in REGISTRATION:
            atomic_bytes(mirror/n, files[n], authorize=authorize)
        put(mirror/'ANCHOR-MATERIAL-READY.json', material_receipt(flow, str(source)), authorize=authorize)


def transfer_scores(cfg, provenance, wire, ordinal, exporting):
    from json import loads
    from stage_finite_actor import check_capacity
    from pg_producer import checked_scores, rows_for, score_header, verified_material
    from package_roles import pinned
    h = cfg['anchor_handoff']
    scorer = cfg['anchor_scorer']['deployment']
    producer = cfg['roles']['producer']
    expected_boot = scorer['boot_id'] if exporting else producer['boot_id']
    check(boot() == expected_boot, 'wrong score handoff host boot')
    registration_root = path(h['registration_mirror'] if exporting else cfg['producer_plan']['output_root'])
    _, flow, bindings = registration(lambda n: published(registration_root/n), cfg, provenance)
    members = flow.slot(ordinal)
    expected = score_receipt(flow, ordinal, scorer['boot_id'])
    if exporting:
        initial = path(scorer['bundle'])
        slot = Path('anchor-receipts')/('%06d.json' % ordinal)
        hot = initial/'hot'
        # Already published scores remain authoritative. Resolve an admissible
        # successor only when the original attempt never published this slot.
        if not (hot/slot).is_file():
            from finite_owner import anchor_score_owner
            hot = anchor_score_owner(initial, flow)/'hot'
        root = hot/'anchor-scores'
        receipt = read(hot/slot)
        check(all(receipt[k] == v for k,v in dict(generation=flow.key, anchor=flow.g['anchor'],
                  source=flow.g['anchor_scorer'], ordinal=ordinal, optimizer_updates=0,
                  generated_tokens=0).items()), 'uncompleted anchor score slot')
        wire.send(encode(expected))
    else:
        from package_read_access import reader_access

        authorize = reader_access(producer.get('reader_uid'))
        root = path(producer['teacher_forced_score_root'])
        check_capacity(root.parent, h['max_transfer_bytes'])
        check(loads(wire.receive()) == expected, 'wrong scorer boot, anchor or ordinal')
    for m in members:
        key = m['group']
        check(re.fullmatch(r'[a-f0-9]{64}', key), 'invalid handoff group')
        p = root/flow.key/(key+'.json')
        if exporting:
            wire.send(published(p, wire.remaining))
        else:
            binding = bindings[key]
            row = verified_material(pinned, m, binding, flow.g)
            state = dict(row, node=m['node'])
            table = loads(wire.receive())
            checked_scores(table, score_header(state, binding, flow.g),
                           [len(action['tokens']) for _, action in rows_for(state)])
            put(p, table, authorize=authorize)
    if not exporting:
        check(wire.stream.read(1) == b'', 'extra score handoff bytes')
        put(root/flow.key/('SLOT-%06d.json' % ordinal), expected, authorize=authorize)


def transfer_boundary(binding, wire, exporting):
    """Move exactly the pinned, closed scoring view using the existing transport."""
    from stage_finite_actor import check_capacity

    which = 'source_boot' if exporting else 'destination_boot'
    check(boot()==binding[which], 'wrong boundary handoff boot')
    ref = binding['manifest_ref']
    location = path(ref['path'])
    staging = path(binding['staging_root'])
    allowed = tuple(path(p) for p in binding['logical_roots'])
    authorize = None
    check(allowed and type(ref['bytes']) is int and 0<ref['bytes']<=min(wire.remaining,32<<20),
          'invalid boundary manifest size or roots')
    if not exporting:
        from package_read_access import reader_access

        authorize = reader_access(binding.get('reader_uid'))
        check_capacity(staging, wire.remaining)
    raw = published(location,ref['bytes']) if exporting else wire.receive(ref['bytes'])
    check(len(raw)==ref['bytes'] and digest(raw)==ref['sha256'],'boundary manifest digest changed')
    import json
    manifest = json.loads(raw)
    refs = manifest['members']
    check(manifest['schema']=='omni-native-boundary-projection-v1'
          and manifest['outcome_ref'] in refs,'invalid boundary projection manifest')
    members = []
    seen = set()
    for pin in refs:
        p = path(pin['path'])
        check(p not in seen and str(p)==pin['path'] and any(p.is_relative_to(root) for root in allowed)
              and re.fullmatch(r'[a-f0-9]{64}',pin['sha256'])
              and type(pin['bytes']) is int and pin['bytes']>0,
              'invalid or foreign boundary projection member')
        seen.add(p)
        members.append((p,pin))
    check(location not in seen, 'boundary projection manifest cannot include itself')
    check(sum(pin['bytes'] for _,pin in members)+ref['bytes']*int(exporting)<=wire.remaining,
          'boundary evidence exceeds transfer budget')
    if exporting:
        wire.send(raw)
    for p, pin in members:
        data = published(p,pin['bytes']) if exporting else wire.receive(pin['bytes'])
        check(len(data)==pin['bytes'] and digest(data)==pin['sha256'],'boundary evidence digest changed')
        if exporting:
            wire.send(data)
        else:
            atomic_bytes(staging/p.relative_to('/'),data,authorize=authorize)
    if not exporting:
        check(wire.stream.read(1)==b'', 'extra boundary handoff bytes')
        atomic_bytes(staging/location.relative_to('/'),raw,authorize=authorize)


def relay_command(peer, image, direction, kind, ordinal, *, arm=None):
    import shlex

    host = peer['host']
    check(re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_@.\-]*', host), 'invalid handoff SSH host')
    args = ['-B', str(path(peer['entrypoint'])),
            '--experiment', str(path(peer['experiment'])), '--site', str(path(peer['site'])),
            direction, kind]
    if ordinal is not None:
        args += ['--ordinal', str(ordinal)]
    if arm is not None:
        args += ['--arm', arm]
    python = str(path(peer['python']))
    argv = [python]
    container = peer.get('container')
    if container is not None:
        check(re.fullmatch(r'sha256:[0-9a-f]{64}', image) and
              set(container) <= {'mounts', 'python_path'}, 'invalid handoff container')
        argv = ['docker', 'run', '--rm', '-i', '--pull=never', '--network=none', '--read-only',
                '--env', 'TORCH_DEVICE_BACKEND_AUTOLOAD=0']
        if 'python_path' in container:
            python_path = container['python_path']
            check(isinstance(python_path, list) and python_path, 'invalid handoff module path')
            argv += ['--env', 'PYTHONPATH=' + ':'.join(str(path(item)) for item in python_path)]
        targets = set()
        for mount in container['mounts']:
            required = {'source', 'target', 'writable'}
            check(set(mount) in (required, required | {'direction'}) and type(mount['writable']) is bool
                  and mount.get('direction', direction) in ('export', 'import'),
                  'invalid handoff mount')
            if mount.get('direction', direction) != direction:
                continue
            source, target = map(path, (mount['source'], mount['target']))
            check(target not in targets and not any(c in str(p) for p in (source, target) for c in ',\r\n'),
                  'duplicate or malformed handoff mount')
            targets.add(target)
            # An export only reads sealed inputs. Each import still validates
            # the configured output filesystem and boot before writing.
            readonly = direction == 'export' or not mount['writable']
            argv += ['--mount', f'type=bind,src={source},dst={target}' + (',readonly' if readonly else '')]
        argv += ['--entrypoint', python, image]
    return ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8', host,
            shlex.join(argv + args)]


def relay(handoff, kind, ordinal, *, image, arm=None):
    """Run on the independent client using its existing SSH access."""
    import subprocess
    from tempfile import TemporaryFile
    from finite_closed_pull import stream
    from stage_finite_actor import check_capacity

    cfg = handoff['relay']
    source, destination = {'material':('producer','scorer'), 'scores':('scorer','producer'),
                           'boundary':('source','destination')}[kind]
    local = path(cfg['local_spool'])
    timeout = cfg['timeout_seconds']
    check(type(timeout) in (int, float) and 0 < timeout <= 86400, 'invalid handoff timeout')
    # An upper bound including the length line for even a one-byte member.
    limit = 3 * handoff['max_transfer_bytes']
    check_capacity(local, limit)

    incoming_cmd = relay_command(cfg[source], image, 'export', kind, ordinal, arm=arm)
    outgoing_cmd = relay_command(cfg[destination], image, 'import', kind, ordinal, arm=arm)

    # Do not let a failed export EOF commit the receiver's readiness marker.
    with TemporaryFile(dir=local) as spool:
        with stream(incoming_cmd, timeout) as incoming:
            while data := incoming.read(min(1 << 20, limit + 1)):
                limit -= len(data)
                check(limit >= 0, 'handoff spool exceeds its budget')
                spool.write(data)
        spool.seek(0)
        subprocess.run(outgoing_cmd, stdin=spool, check=True, timeout=timeout)


def main():
    from multimodal_jev.local_config import load_config
    from prepare_finite_kit import check_pg_experiment_bindings
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--experiment', type=Path, required=True)
    p.add_argument('--site', type=Path, required=True)
    p.add_argument('direction', choices=('export', 'import', 'relay'))
    p.add_argument('kind', choices=('material', 'scores', 'boundary'))
    p.add_argument('--ordinal', type=int)
    p.add_argument('--arm', choices=('anchor','candidate'))
    a = p.parse_args()
    cfg, provenance = load_config(a.experiment, a.site)
    if a.kind=='boundary':
        check(a.arm is not None and a.ordinal is None and cfg['schema']=='finite-experiment-v1',
              'boundary handoff requires an explicit configured arm')
        handoff = cfg['boundary_handoff'][a.arm]
        check(type(handoff['max_transfer_bytes']) is int and handoff['max_transfer_bytes']>0,
              'invalid boundary handoff budget')
        if a.direction=='relay':
            return relay(handoff,'boundary',None,image=cfg['training_image'],arm=a.arm)
        exporting = a.direction=='export'
        wire = Wire(sys.stdout.buffer if exporting else sys.stdin.buffer, handoff['max_transfer_bytes'])
        return transfer_boundary(handoff,wire,exporting)
    check_pg_experiment_bindings(cfg)
    check(a.arm is None and (a.kind == 'material') == (a.ordinal is None),
          'score handoff requires an explicit slot')
    if a.direction == 'relay':
        return relay(cfg['anchor_handoff'], a.kind, a.ordinal, image=cfg['training_image'])
    exporting = a.direction == 'export'
    wire = Wire(sys.stdout.buffer if exporting else sys.stdin.buffer, cfg['anchor_handoff']['max_transfer_bytes'])
    if a.kind == 'material':
        check(a.ordinal is None, 'material uses exact membership in the registered generation')
        transfer_material(cfg, provenance, wire, exporting)
    else:
        check(a.ordinal is not None, 'score handoff requires an explicit slot')
        transfer_scores(cfg, provenance, wire, a.ordinal, exporting)


if __name__ == '__main__':
    main()
