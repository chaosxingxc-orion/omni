"""Summarize a closed local diagnostic. Compare tensor bytes, not safetensors metadata order."""
import argparse
import hashlib
import json
import math
import mmap
import struct
from pathlib import Path


def check(ok, message):
    if not ok:
        raise ValueError(message)


def tensor_ranges(buf):
    size, = struct.unpack_from('<Q',buf)
    meta=json.loads(buf[8:8+size]); base=8+size
    result={}
    for name,s in meta.items():
        if name=='__metadata__': continue
        a,b=s['data_offsets']
        check(0<=a<=b<=len(buf)-base,'bad tensor extent')
        result[name]=(s['dtype'],s['shape'],base+a,base+b)
    return result


def verify(config):
    read=lambda p:json.loads(p.read_bytes())
    config=Path(config).resolve()
    cfg=read(config); b=config.parent; h=b/'hot'; run=h/'resident'; area=run/'results/000000'
    check(cfg['finite_stream']['transport']=='local_diagnostic' and Path(cfg['hot'])==h,'not a local diagnostic')
    obs=read(area/'OBSERVATION.json'); end=read(run/'END.json'); ex=read(h/'EXIT.json')
    closed=read(area/'CLOSED.json'); step=area/'step-1'; cp=step/'COMMITTED.json'; ck=read(cp)
    ref=dict(path=str(cp),bytes=cp.stat().st_size,sha256=hashlib.sha256(cp.read_bytes()).hexdigest())
    ranks=cfg['devices']; clock=obs['clock']; objective=obs['objective']
    check(ex['exit_code']==0 and not ex['failure'] and ex['complete_ranks']==len(ranks)==ck['world_size']
          and ex['container_id']==read(h/'CONTAINER.json')['container_id'] and
          read(h/'INTENT.json')['config_sha256']==hashlib.sha256(config.read_bytes()).hexdigest(),'incomplete owner')
    check(obs['optimizer_updated'] is True and objective['optimizer_step'] is True and
          clock==end['clock']==closed['clock']==ck['clock'] and clock['successful_optimizer_steps']==ck['step']==1
          and clock['through']==0 and ck['kind']=='lora_training_state' and ck['recoverable'] is True and
          end['status']=='historical_diagnostic_only' and end['active_policy_unchanged'] is True and
          end['recovery']==closed['checkpoint']==ref and sorted(p['rank'] for p in ck['ranks'])==ranks,
          'inconsistent package closure')
    for row in ck['ranks']:
        i=row['rank']
        check(all(name in row['files'] and (step/name).is_file() for name in
                  (f'jev-master-rank-{i}.pt',f'replay-rng-rank-{i}.pt')),'missing rank state')
    asset='adapter_model.safetensors'
    original=cfg['initial_actor']['assets'][asset]
    before=b/'initial-inputs'/Path(original['path']).relative_to('/')
    after=step/'lora_adapter'/asset
    changed=0
    with before.open('rb') as a,after.open('rb') as c, mmap.mmap(a.fileno(),0,access=mmap.ACCESS_READ) as old, mmap.mmap(c.fileno(),0,access=mmap.ACCESS_READ) as new:
        check(hashlib.sha256(old).hexdigest()==original['sha256'] and
              hashlib.sha256(new).hexdigest()==ck['ranks'][0]['files']['lora_adapter/'+asset],'foreign adapter')
        left,right=tensor_ranges(old),tensor_ranges(new)
        check(left.keys()==right.keys() and left,'LoRA parameter names differ')
        for k,(dtype,shape,start,stop) in left.items():
            t,s,begin,finish=right[k]
            check(dtype==t and shape==s and stop-start==finish-begin,'LoRA schema changed')
            changed+=int(old[start:stop]!=new[begin:finish])
    total=objective['components']['total']
    check(changed>0 and math.isfinite(total),'missing weight change or finite loss')
    files=[h/'CONTAINER.json',run/'READY.json',area/'OBSERVATION.json',cp,h/'EXIT.json']
    times=[p.stat().st_mtime for p in files]
    check(times==sorted(times),'unordered receipt timestamps')
    return dict(scope='historical_offline_diagnostic',complete_ranks=len(ranks),
                recordings=objective['recording_denominator'],responses=objective['owned_rows'],
                loss=total,updates=1,fresh_updates=0,checkpoint_sha256=ref['sha256'],
                lora_tensors=len(left),changed_lora_tensors=changed,
                seconds=dict(zip(('load_to_ready','ready_to_observation','observation_to_commit','commit_to_exit'),
                                 [round(b-a,3) for a,b in zip(times,times[1:])])))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config',type=Path,required=True)
    print(json.dumps(verify(p.parse_args().config),sort_keys=True))
