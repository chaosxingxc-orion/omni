"""Exercise independent TRAIN intake and the real actor's factored PG loss."""
import base64
import hashlib
import json

import torch
from safetensors.torch import save

from finite_actor import ActorEvents
from finite_groups import identity
from package_inputs import pack_states
from train_sources import TaskTrainSources, source_document


def source_check():
    docs = {}
    def seal(value):
        key = identity(value)
        docs[key] = value
        return dict(sha256=key)
    read = lambda ref: docs[ref['sha256']]
    refs = {}
    for scope in ('P', 'S1', 'S2', 'D', 'system'):
        rows = [dict(split='TRAIN',scope=scope,recording=f'rec-{i}',input_ref={'x':i}) for i in range(2)]
        sh = seal(dict(schema='omni-task-train-shard-v1',scope=scope,version='one',split='TRAIN',rows=rows))
        refs[scope] = seal(source_document(scope,'one',[sh],read))
    p_shard=read(refs['P'])['shards'][0]['ref']
    for scope,shards in [('S1',[p_shard]),('P',[p_shard,p_shard])]:
        try: source_document(scope,'one',shards,read)
        except ValueError: pass
        else: raise AssertionError('foreign or repeated shard entered the TRAIN index')
    sources = TaskTrainSources(refs, read)
    c = sources.initial()
    def judge(node, row):
        disp = 'unresolved' if node == 'S2' else 'admitted'
        return dict(scope=node,recording=row['recording'],anchor='anchor',disposition=disp,evidence_ref={'id':node})
    r = sources.reserve(c, dict(P=1,S2=1,D=1,system=1), judge, anchor='anchor', scan_limit=2)
    assert r == sources.reserve(c, r['quotas'], judge, anchor='anchor', scan_limit=2)
    assert r['after']['S2']==c['S2']
    assert r['after']['S1']==c['S1'] and r['held']=={'S2':{'id':'S2'}}
    assert [r['selected'][n][0]['recording'] for n in ('P','D','system')]==['rec-0']*3
    n = sources.reserve(r['after'], dict(P=1), judge, anchor='anchor', scan_limit=2)
    assert n['selected']['P'][0]['recording'] == 'rec-1' and n['exhausted']['P']
    for bad in ({'P':refs['S1']},{'P':refs['P'],'S1':refs['P']}):
        try: TaskTrainSources(bad,read)
        except ValueError: pass
        else: raise AssertionError('foreign or shared task dataset accepted')
    return r['counts']


def path_check():
    import math
    dtype=torch.float64
    raw=save(dict(input_features=torch.zeros((1,128,1)),feature_attention_mask=torch.ones((1,1),dtype=torch.long)))
    # One shared P, S1 and S2, then two alternative decisions in the same D call.
    factors=[]; rows=[]; inputs=[]
    old = (.71, .45, .6, .31, .25)
    for i,(node,p) in enumerate(zip(('P','S1','S2','D','D'),old,strict=True)):
        tokens=[9+i,2]; prompt=[4,14+min(i,3)]
        parents={'P':[],'S1':[],'S2':[1],'D':[0,1,2]}[node]
        factors.append(dict(node=node,site=node,prompt=identity(prompt),tokens=tokens,parents=parents,anchor_logp=math.log(p)))
        rows.append(dict(factor=i,episode=f'ep-{i}',request=f'req-{i}'))
        inputs.append(dict(prompt_ids=prompt,positions=[list(range(4))]*3))
    paths=((0,1,2,3),(0,1,2,4))
    events=[dict(factors=list(fs),reward=float(i),anchor_logp=math.fsum(factors[j]['anchor_logp'] for j in fs),
                 terminal='native_d',terminal_identity=identity(['terminal',i]))
            for i,fs in enumerate(paths)]
    state=dict(group='sys',node='system',recording='rec',factors=factors,events=events,rows=rows,
        probability_source='teacher_forced',model_input=dict(audio=hashlib.sha256(raw).hexdigest(),
        audio_blob=base64.b64encode(raw).decode('ascii'),factors=inputs,owner=dict(boot='test',run='test',attempt='test')))
    fields=pack_states([state],pad=0,context_limit=32)
    assert torch.count_nonzero(fields['tensors']['old_log_probs']).item()==0
    mix=dict(policy_gradient=1.,anchor_reverse_kl=.3)
    actor=ActorEvents([state],fields,mix,loss_compute_backend='cpu_fp64')
    wave=actor.layout(fields,world=1,micro=5,accumulation=1)['schedules'][0]
    v=torch.tensor([[-.12,-.31],[-.26,-.7],[-.21,-.27],[-1.3,-.04],[-.9,-.05]],dtype=dtype,requires_grad=True)
    terms=actor.wave_loss(v[[x['row'] for x in wave]],fields['tensors']['response_mask'],wave)
    p=torch.stack([v[list(fs)].sum().exp() for fs in paths]);a=torch.tensor([math.prod(old[j] for j in fs) for fs in paths],dtype=dtype)
    base=a[1]/a.sum()
    reference=p[0]*base-p[1]*(1-base)+.3*((p*(p.log()-a.log())).sum()+(1-p.sum())*(torch.log1p(-p.sum())-torch.log1p(-a.sum())))
    g1,=torch.autograd.grad(terms,v,retain_graph=True);g2,=torch.autograd.grad(reference,v)
    torch.testing.assert_close(terms,reference,atol=1e-13,rtol=0)
    torch.testing.assert_close(g1,g2,atol=1e-13,rtol=0)
    # This overlapping prefix keeps total mass below one; a sum check misses it.
    truncated=dict(factors=[0,1,2],reward=0.,terminal='proved_unreachable',
        terminal_identity=identity(['prefix']),anchor_logp=math.fsum(factors[j]['anchor_logp'] for j in (0,1,2)))
    from pg_paths import disjoint_paths
    try:
        disjoint_paths([*events,truncated],factors)
    except ValueError as exc:
        assert 'ancestor' in str(exc)
    else:
        raise AssertionError('non-disjoint system paths admitted')
    # Producer runs before actor packing: reject negative indices (Python would
    # alias the last factor), booleans, omitted factors, and repeated leaves.
    for malformed in ([*events,dict(events[1],factors=[0,1,2,-1])],
                      [events[0],dict(events[1],factors=[0,True,2,4])],
                      events[:1], [*events,events[1]]):
        try:
            disjoint_paths(malformed,factors)
        except ValueError as exc:
            assert 'action factor' in str(exc)
        else:
            raise AssertionError('invalid factor geometry admitted')
    return dict(physical_action_rows=len(actor.groups[0]),paths=len(events),gradient_error=(g1-g2).abs().max().item())


if __name__=='__main__':
    print(json.dumps(dict(datasets=source_check(),joint_loss=path_check()),allow_nan=False))
