"""Close a finished real-actor acceptance using per-action evidence and the sealed roster."""
import argparse
import hashlib
import json
import math
from pathlib import Path


def read(path):
    return json.loads(path.read_bytes())


def checksum(path):
    with path.open('rb') as f:
        h=hashlib.sha256()
        for chunk in iter(lambda:f.read(1<<20),b''): h.update(chunk)
        return h.hexdigest()


def close(bundle):
    hot=bundle/'hot'
    cfg=read(bundle/'TRAIN.local.json');exp=read(bundle/'EXPERIMENT.json')
    mode=cfg['actor_local_alignment'];ranks=cfg['devices'];threshold=exp['same_action_max_abs']
    if not math.isfinite(threshold) or threshold<0:raise ValueError('invalid tolerance')
    def sealed(name):
        if checksum(bundle/name)!=cfg['files'][name]:raise ValueError('changed acceptance input: '+name)
        return read(bundle/name)
    actions=sealed(mode['actions']); wires=sealed(mode['wires']);sealed('EXPERIMENT.json')
    done=read(hot/'EXIT.json');container=read(hot/'CONTAINER.json');intent=read(hot/'INTENT.json')
    if (done['exit_code']!=0 or done['failure'] or done['complete_ranks']!=len(ranks) or
            done['container_id']!=container['container_id'] or intent['devices']!=ranks or
            intent['config_sha256']!=checksum(bundle/'TRAIN.local.json') or
            intent['boot_id']!=cfg['boot_id'] or intent['memory_limit_bytes']!=cfg['training_memory_gib']*(1<<30)):
        raise ValueError('missing successful bound FSDP exit')
    group=exp['episodes_per_recording']; micro=exp['actor_batch']['microbatch_per_card'];world=len(ranks)
    roster=actions['rows'];wire=wires['rows']
    version=wires['policy_version']
    if (not roster or len(roster)!=len(wire) or len(roster)%(world*micro) or micro%group or
            ranks!=list(range(world)) or world!=cfg['training']['world_size'] or
            actions['wire_sha256']!=cfg['files'][mode['wires']] or
            version!=actions['policy_version'] or version!='initial-sha256:'+mode['weights_sha256'] or
            len({v['request_id'] for v in wire})!=len(wire)):
        raise ValueError('acceptance roster or policy mismatch')
    refs={};all_rows=[];peaks=[];cards=[];token_count=0
    for rank in ranks:
        folder=hot/f'rank-{rank}';result=read(folder/'RESULT.json');rows=[]
        refs[f'rank-{rank}/RESULT.json']=checksum(folder/'RESULT.json')
        for start in range(rank*micro,len(roster),world*micro):
            f=folder/f'DRAWS-{start:06d}.json';batch=read(f);refs[str(f.relative_to(hot))]=checksum(f)
            if batch['policy']!=version or len(batch['rows'])!=micro:raise ValueError('incomplete rank draws')
            for k,r in enumerate(batch['rows'],start=start):
                a,w=roster[k],wire[k];t=r['token_ids'];b=r['behavior_logprobs'];s=r['teacher_logprobs']
                if (r['row']!=w['row'] or r['request_id']!=w['request_id'] or w['request_id']!=a['request_id'] or
                        r['wire_sha256']!=w['wire_sha256'] or r['seed']!=w['wire']['seed'] or
                        a['replicate']!=k%group or not t or len(t)!=len(b) or len(t)!=len(s) or
                        not all(math.isfinite(x) for x in b+s)):
                    raise ValueError('invalid action coverage')
                peak=max(abs(x-y) for x,y in zip(b,s,strict=True))
                if peak!=r['max_abs']:raise ValueError('reported score difference changed')
                rows.append(peak);all_rows.append(a['recording_id']);token_count+=len(t)
        if (not result['passed'] or result['rollout_backend']!='resident_hf' or not result['same_actor']
                or result['optimizer_steps']!=0 or result['threshold']!=threshold or result['max_abs']!=max(rows)
                or result['trajectories']!=len(rows) or result['groups']*group!=len(rows)):
            raise ValueError('rank result differs from raw scores')
        peaks.extend(rows);cards.append(result)
    peak=max(peaks)
    if (peak>threshold or any(c['global_max_abs']!=peak for c in cards) or
            len(set(all_rows))*group!=len(roster) or sum(c['tokens'] for c in cards)!=token_count):
        raise ValueError('global coverage or tolerance failed')
    identity={}
    schema='resident-hf-s1-alignment-v1'
    if 'node' in exp:
        if exp['node'] not in ('S1','S2') or any(w['wire']['model']!=exp['model'] for w in wire):
            raise ValueError('alignment target differs from measured model')
        schema='resident-hf-node-alignment-v1'
        identity=dict(node=exp['node'],dataset_sha256=actions['dataset'])
    return dict(schema=schema,**identity,passed=True,config_sha256=checksum(bundle/'TRAIN.local.json'),
                model=exp['model'],policy_version=version,devices=ranks,actor_batch=exp['actor_batch'],
                weights_sha256=mode['weights_sha256'],files=cfg['files'],source_pins=cfg['source_pins'],
                recordings=len(set(all_rows)),trajectories=len(peaks),actions=token_count,
                max_abs=peak,threshold=threshold,exit_sha256=checksum(hot/'EXIT.json'),rank_evidence=refs)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('bundle',type=Path)
    print(json.dumps(close(p.parse_args().bundle),sort_keys=True,allow_nan=False))
