"""Qualify live on-policy sibling draws against the original training scorer."""
import json
import math
from pathlib import Path


def measure(worker,adapted,spec,out,rank,world,sealed):
    import torch
    import torch.distributed as dist
    import sys
    from dependencies import ROOT
    sys.path.append(str(ROOT/'fresh-cohort-successor'))
    from actor_local_rollout import sample_group,text_eos_ids
    from bounded_actor_step import actor_batch_geometry,compact_scores
    from cohort_capture import PreparedPacketCache
    from resident import collectively
    from reference_batch import collate
    from storage import commit
    from validate_npu import inputs_for
    cfg=spec['actor_local_alignment']
    baseline=json.loads(sealed(cfg['actions']).read_bytes())
    wires=json.loads(sealed(cfg['wires']).read_bytes())
    exp=json.loads(sealed('EXPERIMENT.json').read_bytes())
    if (baseline['wire_sha256']!=spec['files'][cfg['wires']] or
            baseline['policy_version']!=wires['policy_version'] or
            wires['policy_version']!='initial-sha256:'+cfg['weights_sha256']):
        raise ValueError('wrong dataset window or initial weights')
    group=exp['episodes_per_recording']
    micro=exp['actor_batch']['microbatch_per_card']
    if group<=0 or micro%group or len(wires['rows'])!=len(baseline['rows']) or len(wires['rows'])%(world*micro):
        raise ValueError('invalid grouped actor geometry')
    cache=PreparedPacketCache(worker.processor,exp['prepared_cache_bytes'])
    tok=worker.tokenizer
    base=adapted.get_base_model()
    eos=collectively(lambda:text_eos_ids(base,tok))
    commit(out/f'rank-{rank}'/'SAMPLER.json',dict(text_eos_ids=eos))
    device=next(worker.actor.actor_module.parameters()).device
    emitted=[]; num_groups=0; counts=[]; threshold=exp['same_action_max_abs']
    torch.use_deterministic_algorithms(True)
    with actor_batch_geometry(adapted,exp['actor_batch']['arithmetic']):
        for offset in range(rank*micro,len(wires['rows']),world*micro):
            items=[];draws=[]
            for j in range(offset,offset+micro,group):
                def make():
                    obs=baseline['rows'][j:j+group]; rows=wires['rows'][j:j+group]
                    req=[r['wire'] for r in rows]
                    if (len({a['recording_id'] for a in obs})!=1 or [a['replicate'] for a in obs]!=list(range(group))
                            or any(r['request_id']!=a['request_id'] for r,a in zip(rows,obs,strict=True))
                            or any({k:v for k,v in w.items() if k!='seed'}!={k:v for k,v in req[0].items() if k!='seed'} for w in req)):
                        raise ValueError('cohort identity mismatch')
                    contract=dict(top_p=1,top_k=0,min_p=0,min_tokens=0,ignore_eos=False,n=1,watermarking=False,
                                  frequency_penalty=0,presence_penalty=0,repetition_penalty=1)
                    if any(req[0].get(k)!=v for k,v in contract.items()) or set(req[0])&{'stop','stop_token_ids','logit_bias','structured_outputs','allowed_token_ids'}:
                        raise ValueError('unsupported sampling transformation')
                    prep=cache.prepare(rows[0])
                    if any(a['prompt']!=prep['encoded']['input_ids'][0].tolist() for a in obs):
                        raise ValueError('expanded prompt differs')
                    return rows,req,prep
                rows,req,prep=collectively(make)
                if len({w['max_tokens'] for w in req})!=1:raise ValueError('inconsistent token budget')
                limits=[None]*world;dist.all_gather_object(limits,req[0]['max_tokens'])
                if len(set(limits))!=1:raise ValueError('FSDP ranks must agree on decode bound')
                result=sample_group(worker,adapted,prep,seeds=[w['seed'] for w in req],max_tokens=limits[0],
                                    eos_ids=eos,temperature=req[0]['temperature'])
                num_groups+=1
                for r,wire in zip(result,rows,strict=True):
                    items.append(inputs_for(prep,r['token_ids'],adapted,device))
                    draws.append(dict(r,row=wire['row'],request_id=wire['request_id'],wire_sha256=wire['wire_sha256']))
            with torch.no_grad():
                worker.actor.actor_module.eval()
                t=collate(items,tok.pad_token_id)
                scores=compact_scores(worker.actor,t).float().cpu()
            for draw,row in zip(draws,scores,strict=True):
                actual=draw['behavior_logprobs'];expected=row[:len(actual)].tolist()
                if not actual or not all(map(math.isfinite,expected+actual)):raise ValueError('invalid scores')
                delta=max(abs(a-b) for a,b in zip(actual,expected,strict=True))
                emitted.append(dict(draw,teacher_logprobs=expected,max_abs=delta))
            counts.append(len(draws))
            commit(out/f'rank-{rank}'/f'DRAWS-{offset:06d}.json',dict(policy=wires['policy_version'],rows=emitted[-len(draws):]))
    local=max(r['max_abs'] for r in emitted)
    values=[None]*world;dist.all_gather_object(values,local)
    commit(out/f'rank-{rank}'/'RESULT.json',dict(rollout_backend='resident_hf',same_actor=True,optimizer_steps=0,
           groups=num_groups,trajectories=sum(counts),tokens=sum(len(r['token_ids']) for r in emitted),
           max_abs=local,global_max_abs=max(values),threshold=threshold,passed=max(values)<=threshold))
    if max(values)>threshold:raise ValueError('same-action logprob gate failed: '+str(values))
