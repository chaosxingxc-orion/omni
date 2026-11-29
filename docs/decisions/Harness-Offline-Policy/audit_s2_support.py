"""Aggregate only. Finite S2 completed raw token strings, including EOS. No model calls."""
import argparse
import json
import math
from collections import Counter
from pathlib import Path
from statistics import mean


def read(p):
    return json.loads(p.read_bytes())


def measure(root, start, end, tau):
    from policy_bounds import target
    report=[]
    for seq in range(start,end+1):
        r=root/f'{seq:06d}'
        closed=read(r/'CLOSED.json')
        step=read(r/'RESULT.json')['result']['objective_observation']['successful_step_after']
        if closed['sequence']!=seq:raise ValueError('wrong window')
        groups=sorted((r/'finalized-cohort/groups').glob('*/GENERATED.json'))
        masses=[]; gains=[]; total=unique=fail=0
        roster={v['group_id']:v for v in read(r/'RESULT.json')['result']['objective_observation']['sampling_reward_diagnostics']['groups']}

        for f in groups:
            payload=read(f); assert len({tuple(e['calls'][0]['prompt_token_ids']) for e in payload['episodes']})==1
            entries={}; rewards={}; raw_rewards=[]
            labels=read(f.parent/'GROUP.json')['offline']['group_supervision']
            for e in payload['episodes']:
                c,=e['calls']; w=c['packet']['wire']; reply=c['reply']
                if not (w['temperature']==w['top_p']==1 and w['top_k']==w['min_p']==0 and
                        not w['ignore_eos'] and w['repetition_penalty']==1 and w['frequency_penalty']==w['presence_penalty']==0):
                    raise ValueError('unsupported sampler')
                if reply['finish_reason']!='stop':raise ValueError('expected completed EOS action')
                ids=tuple(c['token_ids']); lp=c['behavior_logprobs']
                assert ids and len(ids)==len(lp) and all(math.isfinite(x) and x<=0 for x in lp)
                assert w['max_tokens']>=len(ids)
                mass=math.exp(math.fsum(lp))
                if ids in entries and abs(entries[ids]-mass)>1e-7:raise ValueError('inconsistent duplicate')
                part,=labels[e['episode_id']]['S2']['calls']
                value_mask=part['labels']['value_annotation_mask']
                if not value_mask or not all(value_mask.values()): raise ValueError('masked label: not in this audit')
                mult=lambda d: Counter((t,v) for t,vs in d.items() for v in vs if v is not None)
                gold=mult(part['labels']['slots']); pred=mult(part['output']['slots'])
                size=sum(gold.values())+sum(pred.values())
                score=(2*sum((pred & gold).values())/size if size else 1.) if part['output']['terminal']=='valid_final' else 0.
                assert ids not in rewards or rewards[ids]==score
                rewards[ids]=score;raw_rewards.append(score)
                entries[ids]=mass;total+=1;fail+=c['parse_diagnostic']['status']=='protocol_error'
            s=math.fsum(entries.values());assert 0<s<=1+1e-6
            row=roster[payload['group_id']]
            assert abs(mean(raw_rewards)-row['mean_reward'])<1e-8
            assert abs(mean([(v-mean(raw_rewards))**2 for v in raw_rewards])-row['population_variance'])<1e-8
            old=list(entries.values()); reward=[rewards[k] for k in entries]
            q=target(old,reward,tau)
            gains.append(sum((a-b)*v for a,b,v in zip(q,old,reward)))
            masses.append(s);unique+=len(entries)
        diag=read(r/'RESULT.json')['result']['objective_observation']['sampling_reward_diagnostics']['groups']
        counts=Counter('mixed' if row['population_variance']>0 else str(row['mean_reward']) for row in diag)
        assert len(groups)==len(diag)
        report.append(dict(step=step,inputs=len(masses),receipts=total,distinct_within_inputs=unique,
                           ideal_known_gain_mean=mean(gains),tilt_temperature=tau,mass_mean=mean(masses),mass_min=min(masses),protocol_errors=fail,reward_groups=dict(counts)))
    return report


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('results',type=Path);p.add_argument('start',type=int);p.add_argument('end',type=int)
    p.add_argument('--temperature',type=float,required=True)
    a=p.parse_args();print(json.dumps(measure(a.results,a.start,a.end,a.temperature),indent=2))
