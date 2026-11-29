"""CPU reference for a finite, disjoint event set. Entries are absolute mass, not list softmax."""
import itertools
import json
import math


def bounds(old, new, low, high, floor=0., ceiling=1.):
    if not (len(old) == len(new) == len(low) == len(high)):
        raise ValueError('inconsistent event set')
    for mass in (old, new):
        if any(not math.isfinite(v) or v < 0 for v in mass) or math.fsum(mass) > 1:
            raise ValueError('invalid probability mass')
    if not all(math.isfinite(z) for z in [floor, ceiling, *low, *high]) or not floor <= ceiling or any(
            not floor <= l <= h <= ceiling for l, h in zip(low, high)):
        raise ValueError('invalid utility interval')
    d = [b-a for a, b in zip(old, new)]
    u0, u1 = 1-math.fsum(old), 1-math.fsum(new)
    return (math.fsum(min(z*l, z*h) for z,l,h in zip(d,low,high)) + u1*floor-u0*ceiling,
            math.fsum(max(z*l, z*h) for z,l,h in zip(d,low,high)) + u1*ceiling-u0*floor)


def target(old, verified_return, tau):
    """KL-proximal proposal on known leaves. Keep the old total known mass exactly."""
    if len(old)!=len(verified_return) or not math.isfinite(tau) or tau<=0:
        raise ValueError('invalid target geometry/temperature')
    mass=math.fsum(old)
    if not 0<mass<=1 or any(not math.isfinite(x) or x<0 for x in old):
        raise ValueError('empty or invalid known mass')
    if not all(math.isfinite(r) for r in verified_return):
        raise ValueError('unknown return must not be used as an exact return')
    shift=max(r for p,r in zip(old,verified_return) if p>0)
    u=[p*math.exp((r-shift)/tau) if p else 0. for p,r in zip(old,verified_return)]
    return [mass*x/math.fsum(u) for x in u]


def selfcheck():
    # Observed A/B, two hidden leaves. Average on shortlist improves; true utility falls.
    old=[.4,.4,.19,.01]; new=[.3,.1,.01,.59]; r=[1,0,1,0]
    dot=lambda p,r: math.fsum(x*y for x,y in zip(p,r))
    actual=dot(new,r)-dot(old,r)
    assert new[0]/sum(new[:2]) > old[0]/sum(old[:2]) and actual<0
    lo,hi=bounds(old[:2],new[:2],r[:2],r[:2])
    assert lo<=actual<=hi
    # Check every corner, including values of two not-exactly-known observed returns.
    for a,b,c,d in itertools.product(*[(.2,.8),(.1,.7),(0.,1.),(0.,1.)]):
        l,h=bounds(old[:2],new[:2],[.2,.1],[.8,.7])
        delta=dot(new,[a,b,c,d])-dot(old,[a,b,c,d])
        assert l-1e-12<=delta<=h+1e-12
    # A decision that can be certified without learning the missing leaf's utility.
    l2,h2=bounds([.3,.68],[.5,.48],[1.,0.],[1.,0.])
    assert math.isclose(l2,.18) and math.isclose(h2,.22)
    # Complete system paths: choosing a locally correct route can reduce terminal success.
    route_p=(.2,.8); continuation=(.9,.1)
    j=lambda p:(1-p)*continuation[0]+p*continuation[1]
    assert j(route_p[1]) < j(route_p[0])
    # Numerical KL identity for the unconstrained proposal on a partially covered input.
    reward=[0., .75, 1.]
    before=[.45,.2,.2]
    q=target(before,reward,.5)
    assert math.isclose(sum(q),sum(before)) and q[2]>before[2]
    expected=.5*sum((x-y)*math.log(x/y) for x,y in zip(q,before))
    assert math.isclose(dot(q,reward)-dot(before,reward),expected)
    assert all(math.isclose(x,y) for x,y in zip(target(before,[0.,0.,0.],.5),before))
    return {'tilt_known_mass_gain':round(expected,4),'shortlist_counterexample':{'actual':round(actual,4),'bounds':[round(x,4) for x in (lo,hi)]},
            'certified_improvement_lower':round(l2,4),
            'two_route_system':{'old':round(j(route_p[0]),4),'new':round(j(route_p[1]),4)},
            'interval_corners_checked':16}


if __name__ == '__main__':
    print(json.dumps(selfcheck(),indent=2))
