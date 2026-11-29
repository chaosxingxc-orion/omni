"""CPU semantic example: joint-leaf target, absolute probability, residual, gradient and parent checks."""
import json
import math
from pathlib import Path
import torch
from reward_kernel import check, target, batched_event_kl

ROOT=Path(__file__).resolve().parent


def compile_example(d):
    check(d['usage']=='synthetic_contract_example_only','this example checker is not producer admission')
    states,actions=d['states'],d['actions']; legal=set(d['context']['stop_ids'])
    action_ids=list(actions);events={}; old=[]; bystate={}
    for a,row in actions.items():
        tokens=row['tokens'];lp=row['anchor_token_logp'];s=row['state']
        check(s in states and len(tokens)==len(lp)>0 and tokens[-1] in legal and not legal.intersection(tokens[:-1])
              and all(math.isfinite(v) and v<=0 for v in lp),'invalid complete reply')
        check((s,tuple(tokens)) not in events,'duplicate state+reply')
        events[s,tuple(tokens)]=a;bystate.setdefault(s,[]).append(len(old));old.append(math.exp(math.fsum(lp)))
    check(all(sum(old[j] for j in js)<=1 for js in bystate.values()),'overlapping events')
    paths=[];seen=set();returns=[]
    for leaf in d['offline']['leaves']:
        names=leaf['actions'];reached={};prior=[]
        for a in names:
            act=actions[a];s=act['state'];node=states[s]['node'];parents=states[s]['parents']
            check(s not in reached and set(parents)<=set(prior),'mismatched parents')
            if node=='D':check(set(prior)==set(parents),'D did not receive this path')
            reached[s]=a;prior.append(a)
        # The demonstrator has one P, one S1 fold, zero/one S2 and exactly one D.
        # Real multiplicities and early stops must come from the native terminal contract.
        nodes=[states[s]['node'] for s in reached];with_slot='has' in names
        check(nodes==['P','S1']+(['S2'] if with_slot else [])+['D'] and
              leaf['route']==('s2_called' if with_slot else 's2_not_scheduled'),'wrong route')
        k=frozenset(reached.items());check(k not in seen,'duplicate complete path');seen.add(k)
        paths.append([action_ids.index(a) for a in names]);returns.append(leaf['joint_exact'])
    return old,bystate,paths,returns


def run(d,objective,mix_grid):
    old,by,paths,r=compile_example(d)
    masses=[math.prod(old[j] for j in path) for path in paths]
    prop=objective['proposal']
    q=target(masses,r,prop['temperature'],prop['max_kl_per_input_coarse_events'])
    t=lambda v:torch.tensor(v,dtype=torch.float64)
    rest=1-math.fsum(masses); rem=t([rest]);mask=torch.ones(1,len(r),dtype=torch.bool)
    # Full disjoint categorical choices in each call, including its other-actions category.
    logits=[t([math.log(old[j]) for j in js]+[math.log1p(-sum(old[j] for j in js))]).requires_grad_()
            for js in by.values()]
    def logpaths(xs):
        pieces={}
        for js,x in zip(by.values(),xs,strict=True):
            pieces.update(zip(js,x.log_softmax(0),strict=False))
        return torch.stack([sum(pieces[j] for j in path) for path in paths]).unsqueeze(0)
    def loss(xs,alpha):
        lp=logpaths(xs)
        return ((1-alpha)*batched_event_kl(lp,t([q]),mask,rem)
                +alpha*batched_event_kl(lp,t([masses]),mask,rem)).sum()
    base=float(loss(logits,0).detach()); grads=torch.autograd.grad(loss(logits,0),logits)
    ablations={}
    for a in mix_grid:
        gs=torch.autograd.grad(loss(logits,a),logits)
        ablations[str(a)]=max(float((g-(1-a)*ref).abs().max()) for g,ref in zip(gs,grads))
    eps=1e-5
    def changed(i,j,sign):
        xs=[x.detach().clone() for x in logits];xs[i][j]+=sign*eps
        return float(loss(xs,0))
    fd=max(abs((changed(i,j,1)-changed(i,j,-1))/(2*eps)-float(g[j]))
           for i,g in enumerate(grads) for j in range(len(g)))
    xs=[x.detach()-0.1*g for x,g in zip(logits,grads)]
    after=float(loss(xs,0));check(fd<1e-8 and after<base and max(ablations.values())<1e-8,'incorrect joint VJP')
    # D-only mode: topological factors for each fixed D input are NOT summed
    # into its conditional softmax; masking shared weights needs detach on frozen calls.
    corrupt=json.loads(json.dumps(d));corrupt['offline']['leaves'][-1]['actions'][-1]='yes'
    try:compile_example(corrupt)
    except ValueError:pass
    else:raise ValueError('cross-route D accepted')
    return dict(example_only=True,anchor=masses,q=q,residual=rest,kl_at_anchor=base,
                kl_after_one_logit_step=after,gradient_max_abs_error=fd,
                max_anchor_mix_scaling_error=ablations,unrouted_s2_calls=0)
if __name__=='__main__':
    rd=lambda n:json.loads((ROOT/n).read_bytes())
    o=rd('objective.example.json');print(json.dumps(run(rd('trajectory.example.json'),o,
         rd(o['reward_profile'])['panel']['anchor_mix_ablation']),indent=2,allow_nan=False))
