"""Derive a new actor qualification from a sealed S1 window, retaining its source and weights."""
import argparse, hashlib, json, os, subprocess
from pathlib import Path


def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(1<<20),b''):h.update(chunk)
    return h.hexdigest()


def stage(parent,dst,boot):
    parent=parent.resolve(strict=True);dst=dst.resolve(strict=True)
    if parent.parent!=dst.parent or parent==dst or boot!=Path('/proc/sys/kernel/random/boot_id').read_text().strip():
        raise ValueError('invalid bundle location or deployment boot')
    old=json.loads((parent/'TRAIN.local.json').read_bytes())
    new=('actor_local_alignment.py','actor_local_rollout.py','retained_hf_fsdp_control.py',
         'bounded_actor_step.py','retained_attention_candidate.py')
    if not all((dst/n).is_file() for n in new) or (dst/'TRAIN.local.json').exists():
        raise ValueError('missing implementation or existing run')
    for name,sha in old['files'].items():
        if Path(name).name!=name or digest(parent/name)!=sha:raise ValueError('parent input changed: '+name)
        if name not in new:os.link(parent/name,dst/name)
    for name in ('tree','initial-adapter'):
        subprocess.run(['cp','-al',str(parent/name),str(dst/name)],check=True)
    cfg=dict(old)
    if 'actor_local_alignment' not in cfg:
        cfg['actor_local_alignment']=cfg.pop('observed_action_eval')
    elif json.loads((parent/'hot/EXIT.json').read_bytes())['exit_code']==0:
        raise ValueError('alignment retry requires a failed, terminal predecessor')
    cfg.update(boot_id=boot,hot=str(dst/'hot'),name=dst.name)
    cfg['files'].update({name:digest(dst/name) for name in new})
    cfg['source_pins']['retained_hf_fsdp_control.py']=cfg['files']['retained_hf_fsdp_control.py']
    with (dst/'TRAIN.local.json').open('x') as f:json.dump(cfg,f,indent=2)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('parent',type=Path);p.add_argument('destination',type=Path)
    p.add_argument('--deployment-boot',required=True);a=p.parse_args();stage(a.parent,a.destination,a.deployment_boot)
