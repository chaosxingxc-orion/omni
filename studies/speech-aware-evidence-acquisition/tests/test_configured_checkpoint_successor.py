import importlib.util
import json
import hashlib
from pathlib import Path
import pytest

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
