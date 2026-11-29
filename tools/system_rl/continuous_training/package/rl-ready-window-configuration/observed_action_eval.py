"""No-update qualification of observed service actions using the registered actor."""
import argparse
import hashlib
import json
import math
from pathlib import Path


def check(ok, why):
    if not ok:
        raise ValueError(why)


def verified(ref):
    raw = Path(ref['path']).read_bytes()
    check(len(raw) == ref['bytes'] and hashlib.sha256(raw).hexdigest() == ref['sha256'], 'changed observation source')
    return json.loads(raw)


def bind(actions, wires, destination):
    from build import pin, save
    obs = json.loads(actions.read_bytes())
    probes = verified(obs['probes'])
    result = verified(obs['result'])
    wire_doc = json.loads(wires.read_bytes())
    actor = verified(probes['actor_start'])
    check(obs['formal_updates'] == result['formal_updates'] == 0
          and not probes['is_training_trajectory']
          and obs['policy_version'] == result['policy_version'] == wire_doc['policy_version'] == actor['version']
          and wire_doc['probes_ref'] == obs['probes'] and result['input_sha256'] == pin(wires)['sha256'],
          'different request batch or policy')
    rows = []
    for i, (a,p,w,r) in enumerate(zip(obs['rows'], probes['rows'], wire_doc['rows'], result['rows'], strict=True)):
        check(all(x['row']==i and x['request_id']==a['request_id'] for x in (a,p,w,r))
              and a['packet_ref']==p['packet_ref'] and a['recording_id']==p['recording_id']
              and a['replicate']==p['replicate'] and w['wire']==verified(p['wire_ref'])
              and a['response_ref']['sha256']==r['response_sha256'], 'different observed row')
        body=verified(a['response_ref'])
        c,=body['choices']
        check(body['model']==w['wire']['model'] and body['prompt_token_ids']==a['prompt']
              and c['token_ids']==a['tokens'] and a['tokens']
              and len(a['prompt'])==r['prompt_tokens'] and len(a['tokens'])==r['action_tokens']
              and all(t['token']==f'token_id:{v}' and t['logprob']==s and math.isfinite(s)
                      for t,v,s in zip(c['logprobs']['content'],a['tokens'],a['log_probs'],strict=True)),
              'different actual prompt or action')
        rows.append(a)
    check(rows and len({a['request_id'] for a in rows})==len(rows),'duplicate action')
    return save(destination,dict(dataset=probes.get('diagnostic_window',probes['first_window']),
        policy_version=actor['version'],observed_ref=pin(actions),wire_sha256=pin(wires)['sha256'],rows=rows))


def measure(spec,out,rank,world,cfg,sealed):
    import sys,time,torch
    from dependencies import ROOT
    from storage import commit
    from bounded_actor_step import compact_scores,actor_batch_geometry
    from worker_dp8 import construct
    from lora_row_precision import attach_hf
    from validate_npu import inputs_for
    from reference_batch import collate
    from resident import collectively
    sys.path.append(str(ROOT/'fresh-cohort-successor'))
    from cohort_capture import PreparedPacketCache
    q=spec['observed_action_eval']
    a=json.loads(sealed(q['actions']).read_bytes()); w=json.loads(sealed(q['wires']).read_bytes())
    batch=q['actor_batch']; micro=batch['microbatch_per_card']
    check(a['wire_sha256']==spec['files'][q['wires']] and
          a['policy_version']==w['policy_version']==('checkpoint-sha256:' if q.get('policy_kind')=='checkpoint' else 'initial-sha256:')+q['weights_sha256']
          and len(w['rows'])==len(a['rows'])==world*micro*batch['gradient_accumulation_steps'],
          'wrong policy or evaluation geometry')
    stage=Path('/sealed/initial-adapter')
    def verify_weights():
        if rank==0:
            for name,sha in q['adapter_files'].items():
                check(hashlib.file_digest((stage/name).open('rb'),'sha256').hexdigest()==sha,
                      'different published adapter')
    collectively(verify_weights)
    t=time.monotonic();worker,adapted,_=construct(dict(cfg,expanded_publication=str(stage)),out)
    built=time.monotonic()-t
    device=next(worker.actor.actor_module.parameters()).device
    cache=PreparedPacketCache(worker.processor,q['prepared_cache_bytes'])
    torch.use_deterministic_algorithms(True)
    close=attach_hf(adapted.get_base_model().model,spec['lora_row_geometry'])
    rows=[];timings=[]
    try:
        worker.actor.actor_module.eval()
        with actor_batch_geometry(adapted,batch['arithmetic']),torch.no_grad():
            for offset in range(rank*micro,len(a['rows']),world*micro):
                def make():
                    items=[]
                    for i in range(offset,offset+micro):
                        obs=a['rows'][i]; wire=w['rows'][i]
                        check(obs['row']==wire['row']==i and obs['request_id']==wire['request_id'],'row identity')
                        prep=cache.prepare(wire)
                        check(prep['encoded']['input_ids'][0].tolist()==obs['prompt'],'expanded prompt differs')
                        items.append(inputs_for(prep,obs['tokens'],adapted,device))
                    return items
                t=time.monotonic();inputs=collectively(make);prepared=time.monotonic()
                if 'TRACE-CONFIG.json' in spec['files']:
                    sealed('resident_predictor_compare.py')
                    from resident_predictor_compare import compare
                    compare(worker,adapted,inputs,cache,a['rows'][offset:offset+micro],w['rows'][offset:offset+micro],
                            json.loads(sealed('TRACE-CONFIG.json').read_bytes()),out/f'rank-{rank}',rank)
                widths=json.loads(sealed('REPLAY-WIDTHS.json').read_bytes())['widths'] if 'REPLAY-WIDTHS.json' in spec['files'] else [micro]
                check(widths and widths[0]==micro and all(type(z)==int and z>0 and micro%z==0 for z in widths),'invalid width schedule')
                for width in widths:
                    scores=[]
                    for lo in range(0,micro,width):
                        block=collate(inputs[lo:lo+width],worker.tokenizer.pad_token_id)
                        scores.extend(list(compact_scores(worker.actor,block).float().cpu()))
                    if 'REPLAY-WIDTHS.json' in spec['files']:
                        rowscores=[dict(row=offset+j,log_probs=v[:len(a['rows'][offset+j]['tokens'])].tolist()) for j,v in enumerate(scores)]
                        errors=[[abs(x-y) for x,y in zip(r['log_probs'],a['rows'][r['row']]['log_probs'],strict=True)] for r in rowscores]
                        commit(out/f'rank-{rank}'/f'WIDTH-{width}-{offset}.json',dict(rows=rowscores,max_abs=max(map(max,errors)),
                              first_action_max_abs=max(z[0] for z in errors),width=width))

                timings.append(dict(input_and_rank_wait=prepared-t,forward_and_return=time.monotonic()-prepared))
                for j,v in enumerate(scores):
                    obs=a['rows'][offset+j]; vals=v[:len(obs['tokens'])].tolist()
                    check(len(vals)==len(obs['tokens']) and all(map(math.isfinite,vals)),'invalid returned scores')
                    rows.append(dict(row=offset+j,log_probs=vals))
    finally:
        close(); worker.close_actor_arithmetic()
    commit(out/f'rank-{rank}/PROFILE-EVAL.json',dict(dataset=a['dataset'],rows=rows,action_review_sha256=spec['files'][q['actions']]))
    commit(out/f'rank-{rank}/RESULT.json',dict(formal_updates=0,owned_rows=[r['row'] for r in rows],
           model_build_seconds=built,microbatches=timings,prepared_hits=cache.hits,prepared_misses=cache.misses))


if __name__=='__main__':
    p=argparse.ArgumentParser()
    for n in ('actions','wires','destination'): p.add_argument(n,type=Path)
    a=p.parse_args();print(bind(a.actions,a.wires,a.destination))
