"""Stage a read-only paired rollout benchmark from a previously qualified real window."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess


def sha(p):
    with p.open('rb') as f:
        h=hashlib.sha256()
        for part in iter(lambda:f.read(1048576),b''):h.update(part)
        return h.hexdigest()


def stage(parent, dest, release, plan):
    parent=parent.resolve(strict=True);dest=dest.resolve();release=release.resolve(strict=True)
    if parent.parent!=dest.parent or dest.exists():
        raise ValueError('expected a fresh sibling bundle')
    cfg=json.loads((parent/'TRAIN.local.json').read_bytes())
    if ('actor_local_alignment' not in cfg or 'generation' in cfg or
            not all(json.loads((parent/'hot'/f'rank-{i}'/'RESULT.json').read_bytes())['passed']
                    for i in cfg['devices'])):raise ValueError('qualified read-only window required')
    changes={'actor_local_alignment.py':'macro_rollout_ab.py','actor_local_rollout.py':'actor_local_rollout.py',
             'retained_attention_candidate.py':'retained_attention_candidate.py','bounded_actor_step.py':'bounded_actor_step.py'}
    dest.mkdir(mode=0o700)
    for name,expected in cfg['files'].items():
        if Path(name).name!=name or sha(parent/name)!=expected:raise ValueError('changed input '+name)
        if name in changes:
            shutil.copyfile(release/changes[name],dest/name)
        elif name=='EXPERIMENT.json':
            exp=json.loads((parent/name).read_bytes());exp['rollout_ab']=plan
            (dest/name).write_text(json.dumps(exp,indent=2))
        else:os.link(parent/name,dest/name)
        cfg['files'][name]=sha(dest/name)
    for d in ('tree','initial-adapter'):subprocess.run(['cp','-al','--',str(parent/d),str(dest/d)],check=True)
    cfg.update(name=dest.name,hot=str(dest/'hot'),timeout_seconds=plan['timeout_seconds'])
    (dest/'TRAIN.local.json').write_text(json.dumps(cfg,indent=2))
    return dest/'TRAIN.local.json'


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('source',type=Path);p.add_argument('destination',type=Path)
    p.add_argument('--release',type=Path,required=True);p.add_argument('--plan',type=Path,required=True)
    a=p.parse_args();print(stage(a.source,a.destination,a.release,json.loads(a.plan.read_bytes())))
