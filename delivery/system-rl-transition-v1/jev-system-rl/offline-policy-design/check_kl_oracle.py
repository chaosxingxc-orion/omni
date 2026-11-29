"""Compare the configured differentiable batched KL to an independent scalar oracle."""
import torch
from reward_kernel import batched_event_kl,event_kl,target,check


def run():
    cases=[
        ([[-0.7,-1.2,-2.4,0.]],[[.42,.18,.1,0.]],[[1,1,1,0]],.30),
        ([[-.4,-1.8,-float('inf'),-.3]],[ [.8,0.,0.,0.] ],[[1,1,0,0]],.2),
        ([[-.916290731874155,-.510825623765991,0.]],[ [.4,.6,0.] ],[[1,1,0]],0.),
        ([[-21.,-1.000000001,-3.,0.]],[ [1e-12,.74,.08,0.] ],[[1,1,1,0]],.179999999999),
    ]
    result=[]
    for x0,q0,m0,r0 in cases:
        x=torch.tensor(x0,dtype=torch.float64,requires_grad=True)
        q=torch.tensor(q0,dtype=torch.float64);mask=torch.tensor(m0,dtype=torch.bool)
        loss=batched_event_kl(x,q,mask,torch.tensor([r0],dtype=torch.float64)).sum()
        oracle=event_kl(x[0][mask[0]],q[0][mask[0]])
        # For the single zero-q residual case, scalar oracle conditions on retained support.
        actual,=torch.autograd.grad(loss,x);expected,=torch.autograd.grad(oracle,x)
        err=float((actual-expected).abs().max())
        check(torch.isfinite(loss) and loss.item()>=-1e-14 and abs(loss.item()-oracle.item())<2e-10 and err<2e-10,
              'batched finite KL differs from independent scalar oracle')
        result.append(dict(width=len(x0[0]),loss=float(loss.detach()),max_gradient_error=err))
    # Jointly differentiate two unequal padded states in one tensor; gradients
    # must remain state-local and match the independent scalar construction.
    joint=torch.tensor([[-.9,-1.7,-float('inf'),0.],[-1.0,-1.2,-2.1,0.]],
                       dtype=torch.float64,requires_grad=True)
    q=torch.tensor([[.55,.15,0.,0.],[.32,.24,.11,0.]],dtype=torch.float64)
    mask=torch.tensor([[1,1,0,0],[1,1,1,0]],dtype=torch.bool)
    residual=torch.tensor([.30,.33],dtype=torch.float64)
    actual_loss=batched_event_kl(joint,q,mask,residual).sum()
    expected_loss=event_kl(joint[0][mask[0]],q[0][mask[0]])+event_kl(joint[1][mask[1]],q[1][mask[1]])
    actual_grad,=torch.autograd.grad(actual_loss,joint)
    expected_grad,=torch.autograd.grad(expected_loss,joint)
    joint_error=float((actual_grad-expected_grad).abs().max())
    check(abs(actual_loss.item()-expected_loss.item())<2e-10 and joint_error<2e-10,
          'joint unequal-width batch differs from independent states')
    for old,rewards,temperature,cap in [
        ([.2,.1],[.4,.4],.5,.05),([.2,.1],[0.,1.],.5,0.),
        ([1e-300,.2],[0.,1.],.5,.04)
    ]:
        q=target(old,rewards,temperature,cap)
        check(len(q)==len(old) and all(torch.isfinite(torch.tensor(v)) and v>=0 for v in q)
              and abs(sum(q)-sum(old))<1e-12,'finite target lost known event mass')
    return dict(cases=len(result),rows=result,joint_unequal_width_error=joint_error,finite_target_edges=3)

if __name__=='__main__':
    import json
    print(json.dumps(run(),allow_nan=False))
