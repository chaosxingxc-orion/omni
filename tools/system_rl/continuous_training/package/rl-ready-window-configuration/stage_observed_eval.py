"""Create a separate, local diagnostic under the existing actor guard, using a registered actor tree."""
import argparse, hashlib,json,os,shutil,subprocess
from pathlib import Path


def sha(p):
    h=hashlib.sha256()
    with p.open('rb') as f:
        for chunk in iter(lambda:f.read(1<<20),b''):h.update(chunk)
    return h.hexdigest()


def stage(config):
    root=config.resolve().parent
    c=json.loads(config.read_bytes());parent=Path(c['actor_source'])
    if parent.resolve()!=parent or parent.parent!=root.parent or root==parent:raise ValueError('not a separate local actor bundle')
    old=json.loads((parent/'TRAIN.local.json').read_bytes())
    init=json.loads((root/'ACTOR-START.json').read_bytes())
    exp=json.loads((root/'EXPERIMENT.json').read_bytes())
    for k in ('training','devices','image'):
        if old[k]!=init[k]:raise ValueError('different actor topology: '+k)
    if init['actor_batch']!=exp['actor_batch'] or old['training_memory_gib']!=exp['training_memory_gib']:
        raise ValueError('actor profile mismatch')
    for name,digest in c['transfer'].items():
        if sha(root/name)!=digest:raise ValueError('transferred asset differs: '+name)
    folder=root/'initial-adapter'
    assets={n:v['sha256'] for n,v in init['assets'].items()}
    if set(assets)!={'adapter_config.json','adapter_model.safetensors'} or any(sha(folder/n)!=v for n,v in assets.items()):
        raise ValueError('adapter differs')
    for name in ('dispatch_retained_hf_boundary.py','retained_attention_candidate.py','retained_router_candidate.py',
                 'retained_expert_candidate.py','retained_kv_candidate.py','actor_arithmetic.py','lora_row_precision.py',
                 'BASE-ASSETS.json','rank_profile.py','bounded_actor_step.py','launch_retained_hf_fsdp.py'):
        if sha(parent/name)!=old['files'][name]:raise ValueError('registered actor source drift: '+name)
        os.link(parent/name,root/name)
    subprocess.run(['cp','-al',str(parent/'tree'),str(root/'tree')],check=True)
    cfg={k:old[k] for k in ('devices','image','training','training_memory_gib','existing_guard','boot_id','source_pins',
         'shared_root','communication','storage_budget_bytes','lora_row_geometry','timeout_seconds')}
    cfg['source_pins']['retained_hf_fsdp_control.py']=sha(root/'retained_hf_fsdp_control.py')
    cfg.update(name=root.name,hot=str(root/'hot'),files={p.name:sha(p) for p in root.iterdir() if p.is_file()},
        observed_action_eval=dict(actions='ACTIONS.json',wires='WIRES.json',weights_sha256=assets['adapter_model.safetensors'],
            adapter_files=assets,actor_batch=init['actor_batch'],prepared_cache_bytes=exp['prepared_cache_bytes']))
    with (root/'TRAIN.local.json').open('x') as f:json.dump(cfg,f,indent=2)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('config',type=Path);stage(parser.parse_args().config)
