"""Wire contract for an inference-only LoRA update."""
import re
from pathlib import Path

SYNC_SCHEMA = 'finite-inference-adapter-sync-v1'
SYNC_ASSETS = ('adapter_model.safetensors', 'adapter_config.json')


def check_sync(policy, path, *, model, pin=None):
    path = Path(path)
    root = path.parent
    fields = {'schema', 'kind', 'model', 'thinking', 'step', 'version', 'artifact_version',
              'assets', 'predecessor_sha256', 'predecessor_version', 'checkpoint_sha256'}
    valid = (set(policy) == fields and path.name == 'ADAPTER-SYNC.json' and path.is_absolute()
             and path == path.resolve() and policy['schema'] == SYNC_SCHEMA and policy['kind'] == 'checkpoint'
             and policy['model'] == model and policy['thinking'] is False
             and type(policy['step']) is int and policy['step'] > 0
             and all(re.fullmatch(r'[0-9a-f]{64}', policy[k]) for k in ('checkpoint_sha256','predecessor_sha256'))
             and [r['path'] for r in policy['assets']] == [str(root/name) for name in SYNC_ASSETS]
             and policy['version'] == policy['artifact_version'] == 'checkpoint-sha256:'+policy['assets'][0]['sha256']
             and {p.name for p in root.iterdir()} == {'ADAPTER-SYNC.json', *SYNC_ASSETS})
    if not valid:
        raise ValueError('invalid inference adapter sync manifest or member roster')
    for ref in policy['assets']:
        asset = Path(ref['path'])
        if (set(ref) != {'path', 'sha256', 'bytes'} or not asset.is_file() or asset != asset.resolve()
                or not re.fullmatch(r'[0-9a-f]{64}', ref['sha256']) or ref['bytes'] != asset.stat().st_size
                or ref['bytes'] <= 0):
            raise ValueError('invalid inference adapter asset')
        if pin is not None and pin(asset) != ref:
            raise ValueError('inference adapter asset changed')
    return policy
