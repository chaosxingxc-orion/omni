"""Same resident weights, input roster, RNGs and scorer; no optimizer and no training handoff."""
import json
import math
import time


def measure(worker,adapted,spec,out,rank,world,sealed):
    import sys
    import torch
    import torch.distributed as dist
    from dependencies import ROOT
    sys.path.append(str(ROOT/'fresh-cohort-successor'))
    from actor_local_rollout import sample_group,sample_prompt_batch,sampling_mode,text_eos_ids,wire_contract
    from bounded_actor_step import actor_batch_geometry,compact_scores
    from cohort_capture import PreparedPacketCache
    from resident import collectively,agree
    from reference_batch import collate
    from storage import commit
    from validate_npu import inputs_for
    read=lambda n:json.loads(sealed(n).read_bytes())
    c=spec['actor_local_alignment'];wire=read(c['wires']);base=read(c['actions']);exp=read('EXPERIMENT.json')
    plan=exp['rollout_ab'];rows=wire['rows'];g=exp['episodes_per_recording'];micro=exp['actor_batch']['microbatch_per_card']
    if (base['wire_sha256']!=spec['files'][c['wires']] or len(rows)!=len(base['rows']) or
            wire['policy_version']!=base['policy_version'] or wire['policy_version']!=('checkpoint-sha256:' if c.get('policy_kind')=='checkpoint' else 'initial-sha256:')+c['weights_sha256']
            or len(rows)!=world*micro or micro%g or len({p['request_id'] for p in rows})!=len(rows)):
        raise ValueError('A/B needs one identical full macro window and a frozen policy')
    order=plan['order'];width=micro//g
    if set(order)!={1,width} or min(order.count(n) for n in set(order))<2:
        raise ValueError('A/B needs repeated paired full windows')
    cache=PreparedPacketCache(worker.processor,exp['prepared_cache_bytes']);groups=[]
    for start in range(rank*g,len(rows),world*g):
        def prepare():
            packets=rows[start:start+g];ids=base['rows'][start:start+g]
            req=wire_contract(packets);p=cache.prepare(packets[0])
            if any(i['replicate']!=j or i['recording_id']!=ids[0]['recording_id'] or i['request_id']!=r['request_id']
                or i['prompt']!=p['encoded']['input_ids'][0].tolist() for j,(i,r) in enumerate(zip(ids,packets,strict=True))):
                raise ValueError('A/B input or group changed')
            return (p,[r['wire']['seed'] for r in packets],req['max_tokens'])
        groups.append(collectively(prepare))
    limits={q[2] for q in groups}
    if len(limits)!=1:raise ValueError('inconsistent decode limit')
    limit=limits.pop();agree(limit)
    mod=worker.actor.actor_module;dev=next(mod.parameters()).device
    tok=worker.tokenizer;eos=text_eos_ids(adapted.get_base_model(),tok)
    threshold=exp['same_action_max_abs'];expected=None;reports=[]
    torch.use_deterministic_algorithms(True)
    for iteration,n in enumerate(order):
        with actor_batch_geometry(adapted,exp['actor_batch']['arithmetic'],rollout_leaves=(n!=1)):
            dist.barrier();torch.npu.synchronize();torch.npu.reset_peak_memory_stats(dev);t=time.monotonic()
            if n==1:
                actual=[sample_group(worker,adapted,p,seeds=seeds,max_tokens=limit,eos_ids=eos,temperature=1.)
                        for p,seeds,_ in groups]
            else:
                actual=sample_prompt_batch(worker,adapted,[p for p,_,_ in groups],seeds=[ss for _,ss,_ in groups],
                             max_tokens=limit,eos_ids=eos,temperature=1.,pad_id=tok.pad_token_id)
            torch.npu.synchronize();elapsed=time.monotonic()-t;peak=torch.npu.max_memory_allocated(dev)
            if expected is None:expected=actual
            identical=True;delta=0.;items=[];values=[]
            for (p,_,_),aa,bb in zip(groups,actual,expected,strict=True):
                for a,b in zip(aa,bb,strict=True):
                    identical &= all(a[k]==b[k] for k in ('seed','token_ids','finish_reason'))
                    if len(a['token_ids'])==len(b['token_ids']):
                        delta=max(delta,max(abs(x-y) for x,y in zip(a['behavior_logprobs'],b['behavior_logprobs'],strict=True)))
                    items.append(inputs_for(p,a['token_ids'],adapted,dev));values.append(a['behavior_logprobs'])
        with actor_batch_geometry(adapted,exp['actor_batch']['arithmetic']),sampling_mode(mod):
            score=compact_scores(worker.actor,collate(items,tok.pad_token_id)).float().cpu()
        diffs=[abs(x-y) for s,v in zip(score,values,strict=True) for x,y in zip(s[:len(v)].tolist(),v,strict=True)]
        if not all(map(math.isfinite,diffs)):raise ValueError('nonfinite scorer')
        peers=[None]*world;dist.all_gather_object(peers,(elapsed,peak,identical,delta,max(diffs),sum(map(len,values))))
        record=dict(prompts_per_rank=n,seconds=max(x[0] for x in peers),peak_bytes=max(x[1] for x in peers),
                    identical=all(x[2] for x in peers),behavior_error=max(x[3] for x in peers),
                    scorer_error=max(x[4] for x in peers),tokens=sum(x[5] for x in peers))
        reports.append(record)
        if rank==0:commit(out/f'TRIAL-{iteration:02d}.json',record)
        if not record['identical'] or max(record['behavior_error'],record['scorer_error'])>threshold:
            raise ValueError('macro rollout changed token, EOS or probability')
    old=[r['seconds'] for r in reports if r['prompts_per_rank']==1]
    new=[r['seconds'] for r in reports if r['prompts_per_rank']==width]
    gain=1-max(new)/min(old)
    result=dict(optimizer_steps=0,world=world,window_groups=len(rows)//g,trajectories=len(rows),
                trials=reports,conservative_reduction=gain,passed=gain>=plan['min_wall_reduction'])
    commit(out/f'rank-{rank}'/'RESULT.json',result)
