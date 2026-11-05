import importlib.util
import json
import hashlib
from pathlib import Path
import pytest
import sys
import types

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/environment/configured_checkpoint_successor.py'
spec = importlib.util.spec_from_file_location('checkpoint_successor_compiler', SCRIPT)
compiler = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compiler)


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    blob = json.dumps(value, sort_keys=True).encode()
    path.write_bytes(blob)
    return {'path': str(path), 'sha256': hashlib.sha256(blob).hexdigest()}


@pytest.fixture
def case(tmp_path):
    repo, data = tmp_path/'repo', tmp_path/'data'
    repo.mkdir(); data.mkdir()
    supply = write(data/'supply.json', {'output': {'items': [1, 2]}})
    supply_pin = {'relpath': 'supply.json', 'sha256': supply['sha256']}
    assets = {}
    def asset(name, value):
        assets[name] = write(tmp_path/'assets'/name, value)
        return {'relpath': name, 'sha256': assets[name]['sha256']}
    candidate = {'experiment':'exp', 'baseline':'base', 'model_fragment':'model',
                 'dataset':{'relpath':'configs/dataset/data.json'}, 'run_id':'RUN',
                 'attempt_id':'generation-v1', 'fit_run_id':'FIT', 'fit_attempt_id':'fit-v1',
                 'protocol_hash':'protocol', 'composed_config_hash':'config'}
    cp = asset('docs/readiness/candidate.json', candidate)
    plan = asset('docs/readiness/generation-plan-registered-v1.json', {
        'execution_plan':{'run_id':'RUN', 'attempt_id':'generation-v1', 'protocol_hash':'protocol'},
        'composed_config_hash':'config'})
    for kind, name in [('model','model'),('dataset','data'),('experiment','exp')]:
        asset('configs/'+kind+'/'+name+'.json', {})
    asset('configs/baseline/base.json', {'prepared_phase_supply':supply_pin})
    manifest = write(tmp_path/'manifest.json', {'schema':'saea-experiment-assets-v1','files':assets})
    config = {'schema':'saea-checkpoint-successor-compiler-v1', 'mode':'prepare',
        'repo':str(repo), 'data':str(data), 'output':str(tmp_path/'output'),
        'assets_manifest':manifest, 'candidate':cp, 'plan':plan,
        'fragments':{'model':'model','dataset':'data','baseline':'base','experiment':'exp'},
        'target':{'attempt_id':'generation-v2','fit_run_id':'FIT2','fit_attempt_id':'fit-v2'},
        'width':32, 'dispatch':None, 'supply':{'old':supply_pin,'new':supply_pin}}
    config_path = tmp_path/'config.json'
    def run():
        config_path.write_text(json.dumps(config))
        return compiler.execute(config_path)
    return config, run, tmp_path


def test_prepare_atomic_held_and_preserves_original(case):
    cfg, run, tmp = case
    result = run()
    assert result['status'] == 'HELD_STATIC_ONLY'
    out = tmp/'output'
    assert json.loads((out/'held-template.json').read_bytes())['activation_authorized'] is False
    assert (out/cfg['plan']['relpath']).read_bytes() == (tmp/'assets'/cfg['plan']['relpath']).read_bytes()
    pins = json.loads((out/'pin-index.json').read_bytes())['assets']
    assert set(pins) == set(json.loads((tmp/'manifest.json').read_bytes())['files'])
    for name, pin in pins.items():
        assert Path(pin['path']) == out/name
        assert hashlib.sha256((out/name).read_bytes()).hexdigest() == pin['sha256']
    with pytest.raises(ValueError, match='fresh output'): run()


@pytest.mark.parametrize('mutator', [
    lambda c: c.update(extra=True),
    lambda c: c['target'].update(attempt_id='generation-v1'),
    lambda c: c['candidate'].update(sha256='0'*64),
    lambda c: c.update(output=c['data']+'/unsafe'),
    lambda c: c.update(mode='finalize'),
])
def test_refuses_invalid_or_unsupported_without_output(case, mutator):
    cfg, run, tmp = case
    mutator(cfg)
    with pytest.raises(ValueError): run()
    assert not (tmp/'output').exists()


@pytest.mark.parametrize('blob', [b'{"mode":"prepare","mode":"finalize"}', b'{"x":NaN}'])
def test_strict_json_refuses_ambiguous_input(blob):
    with pytest.raises(ValueError):
        compiler.strict_json(blob)


def finalize_case(case):
    cfg, run, tmp = case
    evidence = write(tmp/'evidence.json', {'test': True})
    cfg['mode'] = 'finalize'
    cfg['terminal'] = {'evidence': [evidence], 'lock': evidence, 'resume_from': {},
                       'bridge': {}, 'registration_relpath': 'docs/readiness/previous.json'}
    return cfg, run, tmp


def test_terminal_rejection_propagates(case):
    cfg, run, tmp = finalize_case(case)
    with pytest.raises(ValueError, match='terminal custody verifier'):
        run()
    assert not (tmp/'output').exists()


def test_finalize_publication_and_failure_cleanup(case, monkeypatch):
    cfg, run, tmp = finalize_case(case)
    monkeypatch.setattr(compiler, 'validate_terminal_custody', lambda **kw: None)
    def derive(**kwargs):
        return ({'new': 'baseline'}, {'new': 'experiment'},
                {**kwargs['original'], 'attempt_id': 'generation-v2', 'profile': 'profile'})
    monkeypatch.setattr(compiler, 'build_successor_documents', derive)
    calls = []
    module = types.ModuleType('registered_workload')
    def validate(repo, data, name, spec):
        from speech_aware_evidence_acquisition.core.experiment_assets import resolve_asset
        assert json.loads(resolve_asset(repo, cfg['plan']['relpath']).read_bytes())['execution_plan']['attempt_id'] == 'generation-v1'
        assert json.loads(resolve_asset(repo, cfg['candidate']['relpath']).read_bytes())['attempt_id'] == 'generation-v2'
        calls.append('validate')
        return 1
    module.validate_workload = validate
    module.assert_execution_binding = lambda *a, **kw: calls.append('binding')
    monkeypatch.setitem(sys.modules, 'registered_workload', module)
    from speech_aware_evidence_acquisition.core.flight import campaign, factory
    cell = types.SimpleNamespace(run_id='RUN', attempt_id='generation-v2', resume_from={}, checkpoint_compatibility={})
    monkeypatch.setattr(campaign, 'load_campaign_cells', lambda *a: [cell])
    def fail(*a, **kw):
        raise ValueError('runtime refused')
    monkeypatch.setattr(factory, 'build_flight_runtime', fail)
    with pytest.raises(ValueError, match='runtime refused'):
        run()
    assert not (tmp/'output').exists()
    assert not list(tmp.glob('.output.*'))
    monkeypatch.setattr(factory, 'build_flight_runtime', lambda *a, **kw: calls.append('runtime'))
    assert run()['status'] == 'HELD'
    manifest = json.loads((tmp/'output/assets.json').read_bytes())
    assert all(Path(pin['path']).is_file() for pin in manifest['files'].values())
    assert (tmp/'output'/cfg['plan']['relpath']).read_bytes() == (tmp/'assets'/cfg['plan']['relpath']).read_bytes()
    assert calls == ['validate', 'binding', 'validate', 'binding', 'runtime']


def test_derive_real_campaign_and_identity(tmp_path):
    from speech_aware_evidence_acquisition.core.flight.checkpoint_compatibility import SCHEMA
    fragments = {'model': {'model': 'fixed'}, 'dataset': {'dataset': 'fixed'},
        'baseline': {'arm': 'test', 'native_contact_fit': {'run_id': 'fit-old', 'attempt_id': 'fit-v1'},
                     'prepared_phase_supply': {'relpath': 'supply', 'sha256': 'a'*64}},
        'experiment': {'cells': [{'cell_id': 'exp', 'model_fragment': 'model', 'dataset_fragment': 'data',
            'baseline_fragment': 'base', 'run_id': 'run', 'attempt_id': 'old', 'readiness': {'state':'ready'}}]}}
    original = {'run_id':'run', 'attempt_id':'old', 'fit_run_id':'fit-old', 'fit_attempt_id':'fit-v1',
        'protocol_hash':'old-protocol', 'composed_config_hash':'old-config', 'model_fragment':'model',
        'dataset':{'relpath':'configs/dataset/data.json'}, 'baseline':'base', 'experiment':'exp',
        'split_identity_hash':'b'*64, 'execution':{'admitted_level':32},
        'job_config':{'execution':{'admitted_level':32}}}
    plan = {'execution_plan':{'run_id':'run', 'attempt_id':'old', 'protocol_hash':'old-protocol'},
            'composed_config_hash':'old-config'}
    bridge = {'schema': SCHEMA, 'predecessor_commit':'c'*40,
        'predecessor_fragments':{'model':'model','dataset':'data','baseline':'base','experiment':'exp'},
        'successor_attempt_id':'new', 'change':'contact-executor-width-v1', 'reviewed_source_changes':{}}
    args = dict(original=original, plan=plan, fragments=fragments,
        target={'attempt_id':'new','fit_run_id':'fit-new','fit_attempt_id':'fit-v2'}, dispatch=None, width=32,
        supply={'relpath':'new-supply','sha256':'d'*64}, declarations={'attempt_id':'old','checkpoint_sha256':'e'*64},
        bridge=bridge, registration_relpath='docs/readiness/old.json', registration_sha256='f'*64, data=tmp_path)
    base, exp, successor = compiler.build_successor_documents(**args)
    assert exp['cells'][0]['readiness']['state'] == 'held'
    from speech_aware_evidence_acquisition.core.flight.campaign import CampaignCell
    from speech_aware_evidence_acquisition.core.flight.checkpoint_compatibility import CheckpointCompatibility
    CampaignCell.from_document(exp['cells'][0])
    CheckpointCompatibility.from_document(bridge, attempt_id='new')
    assert base['native_contact_fit']['run_id'] == 'fit-new'
    assert successor['composed_config_hash'] != original['composed_config_hash']
    assert fragments['baseline']['native_contact_fit']['run_id'] == 'fit-old'
    args['target']['fit_run_id'] = 'fit-old'
    with pytest.raises(ValueError, match='identity reused'):
        compiler.build_successor_documents(**args)
