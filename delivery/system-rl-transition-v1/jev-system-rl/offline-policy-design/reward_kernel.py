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
    check(len(old) == len(rewards) > 0 and 0 <= mass <= 1 and all(math.isfinite(x) and x >= 0 for x in old)
          and all(math.isfinite(x) and 0<=x<=1 for x in rewards), 'invalid known mass/utility')
    check(math.isfinite(temperature) and temperature>0 and math.isfinite(cap) and cap>=0,'invalid KL config')
    if not mass or max(rewards)==min(rewards) or not cap:
        return list(old)
    hi=1/temperature; lo=0.; best=list(old); peak=max(r for p,r in zip(old,rewards) if p)
    for n in range(52):
        scale=hi if n==0 else (lo+hi)/2
        a=[x*math.exp((r-peak)*scale) if x else 0. for x,r in zip(old,rewards)]
        z=math.fsum(a)
        q=[((mass*v)/z if mass*v else mass*(v/z)) for v in a]
        kl=math.fsum(y*(math.log(y/x) if math.isfinite(y/x)
                         else math.log(y)-math.log(x)) for x,y in zip(old,q) if y)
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
    Preserve an explicitly requested float64 accumulator; ordinary actor log-probability
    tensors remain float32. Never exponentiate and renormalise a shortlist. Impossible
    support propagates nonfinite for the step guard.
    """
    import torch
    if (logp.ndim != 2 or target_known.shape != logp.shape or present.shape != logp.shape
            or residual.shape != logp.shape[:1] or present.dtype != torch.bool):
        raise ValueError('invalid padded state/event geometry')
    class _StableFiniteKL(torch.autograd.Function):
        @staticmethod
        def forward(ctx,x,q,present,rem):
            m=x.masked_fill(~present,-torch.inf).logsumexp(-1)
            p_rest=(-torch.expm1(m)).clamp_min(0.)
            log_rest=p_rest.log()
            def generalized(log_p,q_mass,p_mass=None):
                positive=q_mass>0
                safe_q=torch.where(positive,q_mass,torch.ones_like(q_mass))
                v=torch.where(positive,log_p-safe_q.log(),torch.zeros_like(log_p))
                small=v.abs()<0.01
                # exp(v)-1-v, evaluated through degree six near zero.
                series=v.square()*(0.5+v*(1/6+v*(1/24+v*(1/120+v/720))))
                other=log_p.exp() if p_mass is None else p_mass
                value=torch.where(small,safe_q*series,other-safe_q-safe_q*v)
                return torch.where(positive,value,other)
            known=generalized(x.masked_fill(~present,-torch.inf),q.masked_fill(~present,0.)).sum(-1)
            total=known+generalized(log_rest,rem,p_rest)
            good=(m<=0)&((rem==0)|(m<0))&((~present)|((x<=0)&~x.isnan())).all(-1)
            ctx.save_for_backward(x,q,present,rem,log_rest)
            return torch.where(good,total,torch.full_like(total,float('nan')))

        @staticmethod
        def backward(ctx,upstream):
            x,q,present,rem,log_rest=ctx.saved_tensors
            # Exact derivative through the residual category. Writing this
            # explicitly avoids subtracting two rounded expm1 derivatives on
            # Ascend when the target and current policy nearly coincide.
            live=rem>0
            safe_log_rest=torch.where(live,log_rest,torch.zeros_like(log_rest))
            safe_log_rem=torch.where(live,rem,torch.ones_like(rem)).log()
            positive=q>0
            safe_q=torch.where(positive,q,torch.ones_like(q))
            # q*(exp(z)-1) is algebraically rem*exp(x-log(p_rest))-q,
            # but avoids subtracting two rounded O(q) values at the anchor.
            z=(x-safe_q.log())+safe_log_rem[:,None]-safe_log_rest[:,None]
            z=torch.where(positive & live[:,None],z,torch.zeros_like(z))
            close=torch.where(z.abs()<0.5,q*torch.expm1(z),rem[:,None]*torch.exp(x-safe_log_rest[:,None])-q)
            other=rem[:,None]*torch.exp(x-safe_log_rest[:,None])
            grad=torch.where(positive,torch.where(live[:,None],close,-q),other)
            grad=torch.where(live[:,None]|positive,grad,torch.zeros_like(grad))
            grad=grad.masked_fill(~present,0.)
            return upstream[:,None]*grad,None,None,None
    x=logp if logp.dtype==torch.float64 else logp.float()
    q=target_known.detach().to(x);rem=residual.detach().to(x)
    return _StableFiniteKL.apply(x,q,present,rem)


def finite_policy_gradient(logp, anchor_logp, reward, present, anchor_kl):
    """Optimize centered utility on disjoint known events; constrain their residual bucket too.

    Anchor log probabilities must be scored on the same events as the actor. They
    are inputs, not observations of a behavior policy. Unknown reward is modeled
    as the frozen baseline for this surrogate, not asserted to be that value.
    """
    import torch
    if (logp.ndim != 2 or anchor_logp.shape != logp.shape or reward.shape != logp.shape
            or present.shape != logp.shape or present.dtype != torch.bool
            or not math.isfinite(anchor_kl) or anchor_kl < 0):
        raise ValueError('invalid direct PG geometry or anchor coefficient')
    a = anchor_logp.detach().to(logp).masked_fill(~present, -torch.inf)
    r = reward.detach().to(logp).masked_fill(~present, 0.)
    x = logp.masked_fill(~present, -torch.inf)
    am = a.logsumexp(-1)
    m = x.logsumexp(-1)
    valid = (torch.isfinite(am) & torch.isfinite(m) & (am <= 0) & (m <= 0)
             & ((~present) | (torch.isfinite(a) & (a <= 0) & (x <= 0) & (r >= 0) & (r <= 1))).all(-1))
    safe_am = torch.where(torch.isfinite(am), am, torch.zeros_like(am))
    b = ((a - safe_am[:, None]).exp() * r).sum(-1)
    advantage = (r - b[:, None]).masked_fill(~present, 0.)
    # A constant reward should yield exactly zero signal, including with near
    # zero anchor mass where rounding the conditional baseline can be noticeable.
    variable = r.masked_fill(~present, -torch.inf).amax(-1) > r.masked_fill(~present, torch.inf).amin(-1)
    utility = -(x.exp() * advantage.masked_fill(~variable[:, None], 0.)).sum(-1)
    if anchor_kl:
        # KL([current, rest] || [anchor, rest]), in generalized form to avoid
        # cancellation at equality. d/d(log p) = p * (log(p/q)) for each mass;
        # the residual derivative is carried by expm1, including near mass one.
        p = x.exp()
        q = a.exp()
        supported = present & torch.isfinite(x)
        d = torch.where(supported, x, 0.) - torch.where(supported, a, 0.)
        near = d.abs() < 0.01
        series = d.square() * (.5 + d * (1/3 + d * (1/8 + d * (1/30 + d / 144))))
        k = torch.where(supported & near, q * series, p * (d - 1) + q).sum(-1)
        safe_m = torch.where(m <= 0, m, torch.zeros_like(m))
        safe_am = torch.where(am <= 0, am, torch.zeros_like(am))
        rest = -torch.expm1(safe_m)
        old_rest = -torch.expm1(safe_am)
        live = (rest > 0) & (old_rest > 0)
        rest_log = torch.where(live, rest, 1.).log()
        old_rest_log = torch.where(live, old_rest, 1.).log()
        delta = rest_log - old_rest_log
        series = delta.square() * (.5 + delta * (1/3 + delta * (1/8 + delta * (1/30 + delta / 144))))
        rest_kl = torch.where(live & (delta.abs() < .01), old_rest * series,
                              rest * (delta - 1) + old_rest)
        valid &= (old_rest > 0) == (rest > 0)
        utility = utility + anchor_kl * (k + rest_kl)
    return torch.where(valid, utility, torch.full_like(utility, float('nan')))
