"""Finite complete-event RL. Pure CPU producer functions; Torch only for consumer backward."""
import math
from collections import Counter


def check(ok, why):
    if not ok:
        raise ValueError(why)


def components(node, cfg, online, labels, output):
    valid = output['terminal'] == 'valid_final'
    if node == 'P':
        choices = list(output['selected'])
        check(not valid or (len(set(choices)) == len(choices) and
                            set(choices) <= set(online['retrieved_candidates'])), 'P choices outside harness')
        scores = cfg['rank_by_position']
        rank = choices.index(labels['gold_intent_id']) if valid and labels['gold_intent_id'] in choices else len(scores)
        return dict(rank=scores[rank] if rank < len(scores) else 0., coverage=float(rank < len(scores)),
                    top1=float(rank == 0))
    if node == 'S1':
        annotated = set(labels['annotated_types'])
        check(annotated == set(online['type_universe']), 'partial S1 supervision')
        g, p = set(labels['present_types']), set(output['present_types'])
        check(g <= annotated and (not valid or p <= annotated), 'type outside fold')
    elif node == 'S2':
        supplied = set(online['supplied_types'])
        mask = labels['value_annotation_mask']
        check(supplied and supplied == set(mask) and all(mask.values()), 'partial S2 supervision')
        def multi(slots):
            return Counter((k, v) for k, vs in slots.items() for v in vs if v is not None)
        g, p = multi(labels['slots']), multi(output['slots'])
        check(all(k in supplied for k, _ in g) and (not valid or all(k in supplied for k, _ in p)), 'value outside S1 route')
    else:
        raise ValueError('node must have a native verified scorer')
    count = (lambda v: sum(v.values())) if node == 'S2' else len
    n, m, tp = count(g), count(p), count(g & p)
    b2 = cfg['f_beta'] ** 2
    return dict(primary=float(valid) * ((1+b2)*tp/(b2*n+m) if n+m else 1.),
                exact=float(valid and g == p),
                positive_recall=(float(valid)*tp/n if n else None),
                empty_correct=(float(valid and m == 0) if not n else None))


def score(parts, coefficients):
    check(all(math.isfinite(w) and w >= 0 for w in coefficients.values()) and
          math.isclose(sum(coefficients.values()), 1.), 'invalid reward mixture')
    return math.fsum(w * parts[k] for k,w in coefficients.items() if w)


def target(old, rewards, temperature, cap):
    """Absolute known masses; residual fixed. Return the strongest feasible tilt up to 1/tau."""
    mass = math.fsum(old)
    check(len(old) == len(rewards) > 0 and 0 < mass <= 1 and all(math.isfinite(x) and x >= 0 for x in old)
          and all(math.isfinite(x) and 0<=x<=1 for x in rewards), 'invalid known mass/utility')
    check(math.isfinite(temperature) and temperature>0 and math.isfinite(cap) and cap>=0,'invalid KL config')
    if max(rewards)==min(rewards) or not cap:
        return list(old)
    hi=1/temperature; lo=0.; best=list(old); peak=max(r for p,r in zip(old,rewards) if p)
    for n in range(52):
        scale=hi if n==0 else (lo+hi)/2
        a=[x*math.exp((r-peak)*scale) if x else 0. for x,r in zip(old,rewards)]
        z=math.fsum(a); q=[mass*v/z for v in a]
        kl=math.fsum(y*math.log(y/x) for x,y in zip(old,q) if y)
        if kl<=cap:
            best=q; lo=scale
            if n==0:break
        else:hi=scale
    return best


def event_kl(current_logp, known_target):
    """Unreduced differentiable loss for ONE state's disjoint complete replies or leaves."""
    import torch
    x=current_logp.to(torch.float64)
    q=torch.as_tensor(known_target,dtype=x.dtype,device=x.device).detach()
    check(x.ndim==q.ndim==1 and x.numel()==q.numel()>0,'event shape')
    check(bool(torch.isfinite(q).all() & (q>=0).all() & (q.sum()<=1)),'invalid target')
    check(bool((~torch.isnan(x)).all() & (x<=0).all()),'invalid absolute logp')
    m=torch.logsumexp(x,0)
    check(bool(m<=0),'events overlap or probability mass exceeds one')
    positive=q>0
    check(bool(torch.isfinite(x[positive]).all()),'target outside actual support')
    result=(q[positive]*(q[positive].log()-x[positive])).sum()
    rest=1-q.sum()
    if bool(rest>0):
        check(bool(m<0),'nonzero residual target outside support')
        result=result+rest*(rest.log()-(-m.expm1()).log())
    return result


def batched_event_kl(logp, target_known, present, residual):
    """One row per state, absolute log likelihoods; targets and masks are producer data.
    Float32 on device; float64 available on CPU for audits. Never exponentiate and
    renormalise a shortlist. Impossible support propagates nonfinite for the step guard.
    """
    import torch
    if (logp.ndim != 2 or target_known.shape != logp.shape or present.shape != logp.shape
            or residual.shape != logp.shape[:1] or present.dtype != torch.bool):
        raise ValueError('invalid padded state/event geometry')
    x=logp if logp.dtype==torch.float64 and logp.device.type=='cpu' else logp.float()
    q=target_known.detach().to(x); rem=residual.detach().to(x)
    pos=present & (q>0)
    known=(torch.where(pos,q,0.)*(torch.where(pos,q,1.).log()-torch.where(pos,x,0.))).sum(-1)
    m=x.masked_fill(~present,-torch.inf).logsumexp(-1)
    # Avoid infinite derivative on the unselected branch for exhaustive supports.
    use=rem>0
    u=torch.where(use,m,-torch.ones_like(m))
    r=torch.where(use,rem,1.)
    # Small known mass: subtracting it from 1 in FP32 discards low bits.
    # Large known mass: expm1 retains a small complement. Keep the unused
    # branch in-domain as well, since its derivative participates in autograd.
    low=u < -math.log(2.)
    low_u=torch.where(low,u,-torch.ones_like(u))
    high_u=torch.where(low,-torch.ones_like(u),u)
    log_p_rest=torch.where(low,torch.log1p(-low_u.exp()),(-high_u.expm1()).log())
    known_q=q.masked_fill(~present,0.).sum(-1)
    small_q=use & (known_q<0.5)
    log_q_rest=torch.where(small_q,torch.log1p(-torch.where(small_q,known_q,0.)),r.log())
    rest=rem*(log_q_rest-log_p_rest)
    good=(m<=0) & ((~use)|(m<0)) & ((~present)|((x<=0)&~x.isnan())).all(-1)
    return torch.where(good,known+rest,torch.full_like(rest,float('nan')))
