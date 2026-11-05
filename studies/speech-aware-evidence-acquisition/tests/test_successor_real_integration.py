"""Opt-in CPU integration with externally mounted, pinned real arm inputs.

SAEA_SUCCESSOR_REAL_CONFIGS names a JSON array of finalize config paths.
Only the unfinished terminal custody gate is replaced; no execution is admitted.
"""
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/environment/configured_checkpoint_successor.py'
spec = importlib.util.spec_from_file_location('real_successor_compiler', SCRIPT)
compiler = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compiler)
sys.path.insert(0, str(ROOT / 'scripts/analysis'))


@pytest.mark.skipif(not os.environ.get('SAEA_SUCCESSOR_REAL_CONFIGS'), reason='real pinned inputs not mounted')
def test_real_successor_compiler(tmp_path, monkeypatch):
    from registered_workload import validate_workload

    paths = json.loads(os.environ['SAEA_SUCCESSOR_REAL_CONFIGS'])
    assert len(paths) == 2
    monkeypatch.setattr(compiler, 'validate_terminal_custody', lambda **kwargs: None)
    for index, config_path in enumerate(paths):
        config = json.loads(Path(config_path).read_bytes())
        config['output'] = str(tmp_path / str(index))
        config_path = tmp_path / (str(index) + '.json')
        config_path.write_text(json.dumps(config))
        result = compiler.execute(config_path)
        assert result['rows'] == 1080 and result['status'] == 'HELD'
        output = Path(config['output'])
        manifest_path = output / 'assets.json'
        manifest = json.loads(manifest_path.read_bytes())
        assert hashlib.sha256((output / config['plan']['relpath']).read_bytes()).hexdigest() == config['plan']['sha256']
        candidate = json.loads((output / config['candidate']['relpath']).read_bytes())
        repo, data = Path(config['repo']), Path(config['data'])
        with compiler.asset_environment(manifest_path):
            altered = copy.deepcopy(candidate)
            altered['job_config']['sample_ids'][0] += '-changed'
            with pytest.raises(ValueError):
                validate_workload(repo, data, config['fragments']['experiment'], altered)
            altered = copy.deepcopy(candidate)
            altered['fit_attempt_id'] = 'fit-v1'
            with pytest.raises(ValueError):
                validate_workload(repo, data, config['fragments']['experiment'], altered)
        assert all(Path(pin['path']).is_file() for pin in manifest['files'].values())
