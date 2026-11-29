"""Read selected sealed TRAIN cohorts on their owner CPU. Emit aggregate results only."""
import argparse
import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean

from reward_kernel import check, components, score, target


def read(path):
    return json.loads(path.read_bytes())


def example(g, spec, node, profile):
    panel=profile['panel']; events={}; state=None; rid=None
    for e in g['episodes']:
        check(len(e['calls'])==1,'multi-call')
        c=e['calls'][0]; w=c['packet']['wire']
        check(c['packet']['stage']==node,'stage')
        check(Path(c['annotation_ref']['path']).name in panel['train_sources'],'non-TRAIN source')
        check(w['temperature']==w['top_p']==w['repetition_penalty']==1 and
              w['top_k']==w['min_p']==w['presence_penalty']==w['frequency_penalty']==0 and
              not w['ignore_eos'],'unsupported sampler')
        audio=tuple(a['sha256'] for a in c['online']['audio_assets'])
        check(len(audio)==1,'audio identity')
        ids=tuple(c['token_ids']); lp=c['behavior_logprobs']
        check(len(ids)==len(lp)>0 and c['reply']['finish_reason']=='stop' and
              ids[-1] in panel['accepted_stop_ids'],'incomplete event')
        check(all(math.isfinite(x) and x<=0 for x in lp),'invalid logp')
        ctx=(audio,tuple(c['prompt_token_ids']),g['policy']['current_ref']['sha256'])
        check(state in (None,ctx),'group state mismatch'); state=ctx; rid=audio[0]
        if node=='P':
            s=c['annotation']
        else:
            part,=spec['offline']['group_supervision'][e['episode_id']][node]['calls']
            check(part['output']==c['output'],'supervision/returned action mismatch')
            s=part['labels']
        v=components(node,profile['tasks'][node],c['online'],s,c['output'])
        p=math.exp(math.fsum(lp))
        if ids in events:
            mass,rewards=events[ids]
            check(abs(mass-p)<=panel['duplicate_mass_atol'] and rewards==v,'duplicate event mismatch')
        else:events[ids]=(p,v)
    ps=[v[0] for v in events.values()]
    check(0<math.fsum(ps)<=1,'mass outside range')
    return rid, ps,[v[1] for v in events.values()]


def evaluate(groups, weights, proposal, node):
    rec=defaultdict(list); metrics=defaultdict(lambda:defaultdict(list)); mixed=0; backwards=0
    for rid,ps,parts in groups:
        raw=[score(v,weights) for v in parts]
        q=target(ps,raw,proposal['temperature'],proposal['max_kl_per_input_coarse_events'])
        d=[a-b for a,b in zip(q,ps)] # minus coarse categorical logit gradient at anchor
        mixed+=max(raw)>min(raw)
        for k in parts[0]:
            vals=[v[k] for v in parts]
            if all(v is None for v in vals):continue
            check(None not in vals,'changing guard denominator')
            metrics[k][rid].append(math.fsum(x*y for x,y in zip(d,vals)))
        rec[rid].append(math.fsum(abs(x) for x in d))
        objective='rank' if node=='P' else 'primary'
        backwards+=sum((raw[i]-raw[j])*(parts[i][objective]-parts[j][objective])<0
                       for i in range(len(raw)) for j in range(i))
    return dict(groups=len(groups),recordings=len(rec),mixed=mixed,
                old_to_target_gradient_l1=mean(mean(v) for v in rec.values()),
                objective_pair_reversals=backwards,
                delta={k:mean(mean(a) for a in x.values()) for k,x in metrics.items()},
                guard_recordings={k:len(v) for k,v in metrics.items()})


def run(root,node,windows,profile,objective):
    panel=profile['panel'];groups=[]; skips=Counter(); attempted=episodes=0; digest=hashlib.sha256()
    for name in windows:
        w=root/name
        if node=='P':
            base=w/'cohort'; close=base/'GENERATION-CLOSED.json'; closure=read(close); ids=closure['groups']
        else:
            close=w/'CLOSED.json'; closure=read(close); base=w/'finalized-cohort'
            check(closure['immutable'] and closure['sequence']==int(name),'unclosed window')
            ids=[x['group_id'] for x in read(w/'RESULT.json')['result']['objective_observation']['sampling_reward_diagnostics']['groups']]
        digest.update(hashlib.sha256(close.read_bytes()).digest()); seen=set()
        for f in sorted(base.glob('groups/*/GENERATED.json')):
            g=read(f); check(g['group_id'] not in seen,'duplicate group'); seen.add(g['group_id'])
            attempted+=1; episodes+=len(g['episodes'])
            try:
                groups.append(example(g,None if node=='P' else read(f.parent/'GROUP.json'),node,profile))
            except ValueError as err:
                if str(err) not in ('incomplete event','multi-call','partial S1 supervision','partial S2 supervision','mass outside range','duplicate event mismatch'):raise
                skips[str(err)]+=1
        check(seen==set(ids),'sealed roster does not match events')
    def is_check(item):
        return int(hashlib.sha256((panel['seed']+item[0]).encode()).hexdigest(),16)%panel['buckets']==panel['check_bucket']
    fit=[g for g in groups if not is_check(g)]; audit=[g for g in groups if is_check(g)]
    grid=[{'rank':1.}] if node=='P' else [{'primary':a,'exact':1-a} for a in panel['primary_fraction_grid']]
    rows=[evaluate(fit,m,objective['proposal'],node) for m in grid]
    key='rank' if node=='P' else 'primary'
    # Retain the primary metric and avoid reversing its pair order. Prefer exact gain within near-ties.
    feasible=[i for i,r in enumerate(rows) if not r['objective_pair_reversals'] and
              all(v>=-1e-12 for v in r['delta'].values())]
    check(feasible,'no feasible TRAIN proposal')
    best=max(rows[i]['delta'][key] for i in feasible)
    tied=[i for i in feasible if rows[i]['delta'][key]>=best*(1-panel['near_tie_relative'])]
    pick=max(tied,key=lambda i:(rows[i]['delta'].get('exact',0.),grid[i].get('primary',1.)))
    return dict(node=node,windows=windows,source_closure_chain=digest.hexdigest(),attempted=attempted,episodes=episodes,
                exclusions=dict(skips),fit_grid=[dict(weights=m,**row) for m,row in zip(grid,rows)],
                selected=grid[pick],held_train=evaluate(audit,grid[pick],objective['proposal'],node),
                held_primary_only=evaluate(audit,grid[0],objective['proposal'],node))


if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('node',choices=('P','S1','S2'));ap.add_argument('root',type=Path)
    ap.add_argument('windows',nargs='+');ap.add_argument('--profile',type=Path,required=True);ap.add_argument('--objective',type=Path,required=True)
    a=ap.parse_args();print(json.dumps(run(a.root,a.node,a.windows,read(a.profile),read(a.objective)),indent=2,allow_nan=False))
