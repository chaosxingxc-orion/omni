"""Read-only replay of initial and updated policy identities using the original saved S1 runs."""
import argparse,hashlib,json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent/'source'))
from resident_policy_binding import validate,live_policy


def read(ref):
    b=Path(ref['path']).read_bytes()
    if hashlib.sha256(b).hexdigest()!=ref['sha256']:raise ValueError('policy input changed')
    return json.loads(b)


def digest(x):
    return hashlib.sha256(json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def run(inputs):
    cases=[];rejections=0
    for path in inputs:
        c=json.loads(path.read_bytes());spec=dict(c['policy'],rollout_backend='resident_hf')
        current=read(spec['current_ref']);publication=read(current['publication_ref'])
        learning=read(c['learning_config_ref']);state=read(c['clock_state_ref'])
        ref=c['branch_initial_ref'] if current['step']==0 else publication['checkpoint_ref']
        live=dict(version=current['version'],step=current['step'],model=current['model'],checkpoint_ref=ref)
        with live_policy(live):validate(spec,learning,state,read,digest)
        for ctx in ({},dict(version='stale'),dict(step=current['step']+1)):
            try:
                if not ctx:validate(spec,learning,state,read,digest)
                else:
                    with live_policy(dict(live,**ctx)):validate(spec,learning,state,read,digest)
            except ValueError:rejections+=1
            else:raise AssertionError('accepted missing or different live policy')
        cases.append(current['step'])
    return dict(checked_steps=cases,rejected_stale_or_absent=rejections,new_rollouts=0,optimizer_steps=0)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('inputs',type=Path,nargs='+');print(json.dumps(run(p.parse_args().inputs)))
