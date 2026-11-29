"""Exercise dataset admission in the locked training image, without devices or historical generation."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess


def check(template,aligned,dataset,source,output,deployment):
    old=json.loads((template/'TRAIN.local.json').read_bytes())
    exp=json.loads((aligned/'EXPERIMENT.json').read_bytes())
    index=json.loads((dataset/'INPUTS.json').read_bytes())
    def pin(path,visible):
        raw=path.read_bytes()
        return dict(path=visible,bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest())
    cfg=dict(old)
    # Resolve staged arithmetic from the already accepted run. An old training
    # bundle contains a different cached-attention implementation.
    from stage_resident_dataset_training import alignment_member,window_count
    deploy=json.loads(deployment.read_bytes())
    report=alignment_member(source,deploy['alignment_report'])
    ack=json.loads(report.read_bytes())
    window_count(deploy,index,ack)
    if pin(aligned/'TRAIN.local.json','unused')['sha256']!=ack['config_sha256']:
        raise ValueError('different qualified bundle')
    for k in ('retained_attention_candidate.py','actor_arithmetic.py','lora_row_precision.py',
              'retained_kv_candidate.py','retained_expert_candidate.py','retained_router_candidate.py'):
        cfg['files'][k]=pin(aligned/k,k)['sha256']
    cfg['generation']=dict(rollout_backend='resident_hf',dataset_ref=index['dataset_ref'],
            model=dict(name=exp['model'],path=exp['model_path']),initial_adapter_sha256=ack['weights_sha256'],
            episodes_per_recording=exp['episodes_per_recording'],same_action_max_abs=exp['same_action_max_abs'],
            input_inventory_ref=pin(dataset/'INPUTS.json','/dataset-index.json'),alignment_ref=pin(report,'/code/'+report.name))
    if output.exists():raise ValueError('use a new readback output')
    output.mkdir(mode=0o700)
    (output/'INPUT.json').write_text(json.dumps(cfg))
    cmd=['docker','run','--rm','--read-only','--network','none','--user',f'{os.getuid()}:{os.getgid()}',
         '-e','PYTHONDONTWRITEBYTECODE=1','-v',f'{source}:/code:ro','-v',f'{output}:/check:ro',
         '-v',f'{dataset}/INPUTS.json:/dataset-index.json:ro']
    for role,path in index['logical_roots'].items():
        cmd+=['-v',f'{dataset/role}:{path}:ro']
    cmd+=['--entrypoint','python3',cfg['image'],'/code/check_resident_input_container.py','--inside']
    readback=json.loads(subprocess.check_output(cmd,text=True))
    dest=output/'RESULT.json'
    with dest.open('x') as f:
        json.dump(readback,f,sort_keys=True);f.flush();os.fsync(f.fileno())
    return readback


def inside():
    from resident_input_admission import validate
    def pin(r):
        p=Path(r['path']);data=p.read_bytes();h=hashlib.sha256(data).hexdigest()
        if h!=r['sha256'] or len(data)!=r['bytes']:raise ValueError('changed input')
        return r
    def read(r):return json.loads(Path(pin(r)['path']).read_bytes())
    cfg=json.loads(Path('/check/INPUT.json').read_bytes())
    result=validate(cfg,read,pin)
    bad=dict(cfg,generation=dict(cfg['generation'],generation_inventory_ref={'unused':True}))
    try:validate(bad,read,pin)
    except ValueError:pass
    else:raise AssertionError('admitted a historical generation')
    return dict(result,rejected_historical_generation=True,optimizer_steps=0)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--inside',action='store_true')
    for k in ('template','aligned','dataset','source','output','deployment'):p.add_argument('--'+k,type=Path)
    a=p.parse_args()
    if not a.inside and not all((a.template,a.aligned,a.dataset,a.source,a.output,a.deployment)):
        p.error('host check requires template, aligned, dataset, source, output and deployment')
    print(json.dumps(inside() if a.inside else check(a.template,a.aligned,a.dataset,a.source,a.output,a.deployment),sort_keys=True))
