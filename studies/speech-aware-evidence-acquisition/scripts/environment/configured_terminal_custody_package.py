#!/usr/bin/env python3
"""Produce a validated terminal custody package from explicitly pinned evidence.

All paths are absolute paths as visible inside the fixed source image. Inputs are
read-only; output is a new directory on the same filesystem as its parent.
"""
import argparse
import copy
import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

# This script may be mounted alone outside the release tree.  Its sibling
# helper and the package implementation belong to the immutable image.
_release_study = Path('/opt/saea-release/studies/speech-aware-evidence-acquisition')
for _path in (_release_study / 'src', _release_study / 'scripts' / 'environment'):
    if _path.is_dir() and str(_path) not in sys.path:
        sys.path.append(str(_path))

from checkpoint_terminal_custody import _pinned, inventory_snapshot, validate_terminal_custody
from speech_aware_evidence_acquisition.contracts import ExecutionPlan
from speech_aware_evidence_acquisition.core.contact_journal import ContactJournal
from speech_aware_evidence_acquisition.core.attempts import AttemptStore


def encode(value):
    return (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + '\n').encode()


def strict(blob):
    def pairs(items):
        result = {}
        for k, v in items:
            if k in result:
                raise ValueError('duplicate JSON key: ' + k)
            result[k] = v
        return result
    def constant(v):
        raise ValueError('invalid JSON constant: ' + v)
    return json.loads(blob, object_pairs_hook=pairs, parse_constant=constant)


def pin(path):
    return {'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


def scan(roots):
    inventory = []
    for root in sorted(roots):
        p = Path(root)
        if not p.is_absolute() or str(p) != str(p.resolve()) or not p.is_dir():
            raise ValueError('invalid or redirected inventory root: ' + root)
        files = {}
        def onerror(e):
            raise e
        for parent, dirs, names in os.walk(p, followlinks=False, onerror=onerror):
            for name in dirs:
                d = Path(parent) / name
                if d.is_symlink() or not d.is_dir():
                    raise ValueError('inventory directory symlink or non-directory')
            for name in names:
                f = Path(parent) / name
                if f.is_symlink() or not f.is_file():
                    raise ValueError('inventory non-regular file')
                files[f.relative_to(p).as_posix()] = hashlib.sha256(f.read_bytes()).hexdigest()
        inventory.append({'root': root, 'files': files})
    inventory_snapshot(inventory)
    return inventory


def write(path, blob):
    with path.open('xb') as f:
        f.write(blob)
        f.flush()
        os.fsync(f.fileno())


def fsync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish(src, dst):
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renameat2(-100, os.fsencode(src), -100, os.fsencode(dst), 1):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(dst))
    fsync_dir(dst.parent)


def prepare(config):
    """Resolve a pinned source manifest and native bridge into held templates."""
    keys = {'schema', 'source_manifest', 'source_paths', 'bridge', 'bridge_paths',
            'compiler', 'admission', 'predecessor_decision_file', 'lock', 'output', 'package_output'}
    if set(config) != keys or config['schema'] != 'saea-terminal-package-prepare-v1':
        raise ValueError('invalid prepare configuration')
    manifest = strict(_pinned(config['source_manifest']))
    bridge = strict(_pinned(config['bridge']))
    compiler = strict(_pinned(config['compiler']))
    if manifest.get('schema') != 'saea-experiment-assets-v1' or set(manifest) != {'schema', 'files'}:
        raise ValueError('invalid source manifest')
    if set(config['source_paths']) != set(manifest['files']):
        raise ValueError('source mapping must cover exactly every asset')
    for name, old in manifest['files'].items():
        new = config['source_paths'][name]
        _pinned(new)
        if old['sha256'] != new['sha256']:
            raise ValueError('source asset pin differs: ' + name)
        manifest['files'][name] = copy.deepcopy(new)
    evidence = bridge['evidence']
    names = set(evidence) - {'startup_data_root'}
    if set(config['bridge_paths']) != names:
        raise ValueError('bridge mapping must cover exactly every evidence pin')
    for name in names:
        new = config['bridge_paths'][name]
        _pinned(new)
        if new['sha256'] != evidence[name]['sha256']:
            raise ValueError('bridge evidence pin differs: ' + name)
        evidence[name] = copy.deepcopy(new)
    _pinned(config['lock'])
    _pinned(config['predecessor_decision_file'])
    if config['admission']['predecessor_decision']['sha256'] != config['predecessor_decision_file']['sha256']:
        raise ValueError('predecessor decision pin differs')
    if bridge['predecessor_fragments'] != compiler['fragments']:
        raise ValueError('bridge and compiler fragments differ')
    bridge['successor_attempt_id'] = compiler['target']['attempt_id']
    out = Path(config['output'])
    if not out.is_absolute() or not out.parent.is_dir() or out.parent.resolve() != out.parent or os.path.lexists(out):
        raise ValueError('fresh absolute output with existing real parent required')
    stage = Path(tempfile.mkdtemp(prefix='.' + out.name + '.', dir=out.parent))
    try:
        assets_bytes, bridge_bytes = encode(manifest), encode(bridge)
        write(stage / 'source-manifest.json', assets_bytes)
        write(stage / 'bridge.json', bridge_bytes)
        compiler['assets_manifest'] = {'path': str(out / 'source-manifest.json'), 'sha256': hashlib.sha256(assets_bytes).hexdigest()}
        compiler['admission'] = copy.deepcopy(config['admission'])
        compiler['terminal'] = None
        for name in ('candidate', 'plan'):
            item = compiler[name]
            if manifest['files'][item['relpath']]['sha256'] != item['sha256']:
                raise ValueError(name + ' mismatch')
        compiler_bytes = encode(compiler)
        write(stage / 'compiler-template.json', compiler_bytes)
        candidate = manifest['files'][compiler['candidate']['relpath']]
        plan = manifest['files'][compiler['plan']['relpath']]
        package = {'schema': 'saea-terminal-custody-package-config-v1', 'repo': compiler['repo'],
                   'data': compiler['data'], 'candidate': candidate, 'plan': plan, 'target': compiler['target'],
                   'resume_from': None, 'bridge': {'path': str(out / 'bridge.json'), 'sha256': hashlib.sha256(bridge_bytes).hexdigest()},
                   'ancestors': None, 'evidence': None, 'output': config['package_output'],
                   'compiler': {'template': {'path': str(out / 'compiler-template.json'), 'sha256': hashlib.sha256(compiler_bytes).hexdigest()},
                                'registration_relpath': config['admission']['registration_relpath'], 'lock': config['lock']}}
        # registration_relpath belongs to the package, not native admission.
        del compiler['admission']['registration_relpath']
        compiler_bytes = encode(compiler)
        (stage / 'compiler-template.json').unlink()
        write(stage / 'compiler-template.json', compiler_bytes)
        package['compiler']['template']['sha256'] = hashlib.sha256(compiler_bytes).hexdigest()
        write(stage / 'package-held.json', encode({'status': 'HELD_TERMINAL', 'config': package,
              'required_terminal_fields': ['resume_from', 'ancestors', 'evidence'], 'activation_authorized': False}))
        fsync_dir(stage)
        publish(stage, out)
        return {'output': str(out), 'held': pin(out / 'package-held.json')}
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def complete(config):
    if set(config) != {'schema', 'held', 'resume_from', 'ancestors', 'evidence'} or config['schema'] != 'saea-terminal-package-complete-v1':
        raise ValueError('invalid terminal completion configuration')
    held = strict(_pinned(config['held']))
    if held.get('status') != 'HELD_TERMINAL' or held.get('activation_authorized') is not False:
        raise ValueError('invalid held template')
    package = held['config']
    for name in ('resume_from', 'ancestors', 'evidence'):
        package[name] = config[name]
    return build(package)


def build(config):
    allowed = {'schema', 'repo', 'data', 'candidate', 'plan', 'target', 'resume_from',
               'bridge', 'ancestors', 'evidence', 'output', 'compiler'}
    if set(config) != allowed or config['schema'] != 'saea-terminal-custody-package-config-v1':
        raise ValueError('invalid package config fields or schema')
    output = Path(config['output'])
    if not output.is_absolute() or str(output.parent) != str(output.parent.resolve()) or not output.parent.is_dir():
        raise ValueError('output parent must be an existing absolute non-symlink directory')
    candidate = strict(_pinned(config['candidate']))
    plan = strict(_pinned(config['plan']))
    bridge = strict(_pinned(config['bridge']))
    compiler = strict(_pinned(config['compiler']['template']))
    if set(config['compiler']) != {'template', 'registration_relpath', 'lock'}:
        raise ValueError('invalid compiler binding')
    evidence = config['evidence']
    if not isinstance(evidence, list) or not evidence:
        raise ValueError('evidence pins required')
    seen = set()
    for p in evidence:
        _pinned(p)
        if p['path'] in seen:
            raise ValueError('duplicate evidence path')
        seen.add(p['path'])
    roots = set()
    ancestors = config['ancestors']
    if not isinstance(ancestors, list) or not ancestors:
        raise ValueError('ancestors required')
    ids = set()
    for a in ancestors:
        if a['attempt_id'] in ids:
            raise ValueError('duplicate ancestor')
        ids.add(a['attempt_id'])
        raw = strict(_pinned(a['plan']))
        data = dict(raw['execution_plan'])
        if 'owner_allowance' in raw:
            if 'owner_allowance' in data and data['owner_allowance'] != raw['owner_allowance']:
                raise ValueError('plan allowance differs')
            data['owner_allowance'] = raw['owner_allowance']
        source = ExecutionPlan(**data).validate(source_root=config['repo'])
        journal = ContactJournal(Path(a['generation_root']), source, 'raw-speech-agent-native-tools', source_root=config['repo'])
        attempt = AttemptStore(Path(a['generation_root']) / 'attempts').handle(source.run_id, source.attempt_id).path
        roots.update(map(str, (journal.root, attempt.parent, Path(a['checkpoint']['path']).parent, Path(a['prepared_root']))))
    if any(output == Path(r) or Path(r) in output.parents for r in roots):
        raise ValueError('output must be outside custody roots')
    before = scan(roots)
    index = {'schema': 'saea-checkpoint-terminal-custody-v1', 'ancestors': ancestors, 'inventory': before}
    if compiler.get('mode') != 'finalize' or compiler.get('repo') != config['repo'] or compiler.get('data') != config['data'] or compiler.get('target') != config['target'] or compiler.get('candidate', {}).get('sha256') != config['candidate']['sha256'] or compiler.get('plan', {}).get('sha256') != config['plan']['sha256']:
        raise ValueError('compiler template identity differs')
    stage = Path(tempfile.mkdtemp(prefix='.' + output.name + '.staging-', dir=output.parent))
    try:
        index_bytes = encode(index)
        write(stage / 'index.json', index_bytes)
        final_index = {'path': str(output / 'index.json'), 'sha256': hashlib.sha256(index_bytes).hexdigest()}
        terminal = {'evidence': [final_index] + copy.deepcopy(evidence), 'resume_from': config['resume_from'],
                    'bridge': bridge, 'registration_relpath': config['compiler']['registration_relpath'],
                    'lock': config['compiler']['lock']}
        audit_terminal = copy.deepcopy(terminal)
        audit_terminal['evidence'][0]['path'] = str(stage / 'index.json')
        result = validate_terminal_custody(cfg={'repo': config['repo'], 'target': config['target'], 'terminal': audit_terminal},
                                           candidate=candidate, plan=plan, data=Path(config['data']))
        if scan(roots) != before:
            raise ValueError('inventory changed during package generation')
        for p in evidence + [config['candidate'], config['plan'], config['bridge'], config['compiler']['template']]:
            _pinned(p)
        compiler['terminal'] = terminal
        write(stage / 'evidence-list.json', encode(terminal['evidence']))
        write(stage / 'terminal.json', encode(terminal))
        write(stage / 'validation.json', encode(result))
        write(stage / 'compiler-finalize.json', encode(compiler))
        write(stage / 'config.json', encode(config))
        fsync_dir(stage)
        try:
            publish(stage, output)
        except FileExistsError:
            if output.is_symlink() or not output.is_dir():
                raise ValueError('conflicting output')
            expected = {p.name: p.read_bytes() for p in stage.iterdir()}
            actual = {p.name: p.read_bytes() for p in output.iterdir() if p.is_file() and not p.is_symlink()}
            if len(list(output.iterdir())) != len(actual) or actual != expected:
                raise ValueError('conflicting existing package')
            fsync_dir(output.parent)
        return {'output': str(output), 'terminal': pin(output / 'terminal.json'),
                'compiler': pin(output / 'compiler-finalize.json')}
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True)
    args = parser.parse_args()
    config = strict(Path(args.config).read_bytes())
    action = {'saea-terminal-package-prepare-v1': prepare,
              'saea-terminal-package-complete-v1': complete}.get(config.get('schema'), build)
    print(json.dumps(action(config), sort_keys=True))


if __name__ == '__main__':
    main()
