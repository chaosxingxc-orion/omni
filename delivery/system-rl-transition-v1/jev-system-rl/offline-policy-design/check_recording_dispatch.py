"""CPU regressions for package loans, exact recovery and shared request admission."""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from pg_producer import reserve, UnresolvedTrainRoute
from stream_cursor import StreamCursor
from recording_dispatch import send_feedback


def check_mix():
    docs={}
    def put(x):
        k=len(docs); docs[k]=x
        return {'sha256':k}
    def read(r):return docs[r['sha256']]
    rows=[dict(reference_id=str(i),sample_id=str(i),split='TRAIN') for i in range(45)]
    sh=put(dict(schema='omni-shared-train-shard-v1',split='TRAIN',rows=rows))
    ds=put(dict(schema='omni-shared-official-train-v1',split='TRAIN',shards=[dict(ref=sh,count=len(rows))],
                recordings=len(rows),business_ref={}))
    train=dict(shared_dataset_ref=ds,cursor_scopes=['P','S1','S2','D'],scan_limit_per_scope=len(rows))
    quotas=dict(P=8,S1=8)
    dispatch=dict(lookahead_packages=2,feedback_interval_seconds=.01)
    receipts={}
    def journal(n,x):
        if x is None:return receipts.get(n)
        receipts[n]=x
    calls=[]
    def resolve(n,row,raw):raise AssertionError('ready inventory should cover both packages')
    def cached(n,row,raw):
        i=int(row['recording']); calls.append((n,i))
        if n=='P' and i>=7 and 0 not in receipts:return None
        return put(dict(schema='omni-native-train-candidate-index-v1',scope=n,recording=str(i),
                        environment='env',upstream='up',split='TRAIN',disposition='admitted',source_reference=str(i),
                        states=[dict(condition=str(f),material_ref={'fixture':True},factor_lengths=[4]) for f in range(2)]))
    resolve.cached=cached
    args=dict(anchor='a',environment='env',upstream='up',packages=2,quotas=quotas,
              geometry=dict(world=8,micro=8,accumulation=2),resolve=resolve,dispatch=dispatch,
              distinct_recording_window_packages=2,journal=journal)
    slots, bindings, reservations=reserve(train,read,**args)
    mix=[{n:len(v) for n,v in r['selected'].items()} for r in reservations]
    assert mix==[dict(P=7,S1=9),dict(P=9,S1=7)] and reservations[-1]['debt_after']==dict(P=0,S1=0)
    assert len({v['recording_ref'] for v in bindings.values()})==32
    calls.clear()
    assert reserve(train,read,**args)==(slots,bindings,reservations) and not calls
    try:reserve(train,read,**dict(args,anchor='stale'))
    except ValueError as e:assert 'stale' in str(e)
    else:raise AssertionError('foreign reservation accepted')
    def held(n,row,raw):
        i=row['recording']
        return put(dict(schema='omni-native-train-candidate-index-v1',scope=n,recording=i,
                        environment='env',upstream='up',split='TRAIN',disposition='unresolved',source_reference=i,states=[]))
    try:reserve(train,read,**dict(args,resolve=held,journal=None))
    except UnresolvedTrainRoute:pass
    else:raise AssertionError('empty inventory emitted a package')
    cfg=dict(packaging=dict(recordings_per_node_per_package=quotas,packages_per_policy_release=2,ready_dispatch=dispatch),
             consume=dict(recording_micro_batch_size=2,packages_per_optimizer_step=2,recovery_checkpoint_every_packages=2))
    g=dict(slots=slots,actor_geometry=args['geometry'],supply='teacher_forced',recording_targets=quotas,
           recording_debt_before=dict(P=0,S1=0),recording_debt_after=dict(P=0,S1=0),recording_mix=mix,
           official_recording_refs={m['recording']:bindings[m['group']]['recording_ref'] for slot in slots for m in slot})
    assert StreamCursor(SimpleNamespace(key='g',g=g),cfg,tail=False).recordings_per_step==32
    try:StreamCursor(SimpleNamespace(key='g',g=dict(g,recording_mix=mix[::-1])),cfg,tail=False)
    except ValueError:pass
    else:raise AssertionError('wrong composition accepted')
    return mix


async def check_gate(directory):
    from cohort_capture import DemandGate
    p=directory/'demand.json'
    cfg=dict(path=str(p),anchor='a',targets=dict(P=1,S1=1,D=1),lookahead_packages=1,feedback_interval_seconds=.01)
    async def grant(demand,rates,first,pending):
        send_feedback(p,dict(anchor='a',demand=demand,yield_rate=rates))
        gate=DemandGate(len(first),cfg)
        keys=[await gate.acquire(node,str(i)) for i,node in enumerate(first)]
        jobs=[asyncio.create_task(gate.acquire(n,'next')) for n in pending]
        await asyncio.sleep(0)
        assert not any(j.done() for j in jobs)
        gate.release(keys.pop())
        await asyncio.sleep(0)
        winner=next(n for n,j in zip(pending,jobs) if j.done())
        for key in keys:gate.release(key)
        for j in asyncio.as_completed(jobs):gate.release(await j)
        return winner
    full=dict.fromkeys(cfg['targets'],1.)
    assert await grant(dict(P=0,S1=0,D=8),full,['P'],['S1','D'])=='D'
    assert await grant(dict(P=4,S1=4,D=0),dict(full,S1=.25),['D'],['P','S1'])=='S1'
    assert await grant(dict(P=4,S1=4,D=0),full,['P','D'],['P','S1'])=='S1'
    # S2 is not a training target, but can unlock D.
    assert await grant(dict(P=0,S1=0,D=8),full,['D'],['S2','P'])=='S2'


if __name__=='__main__':
    with TemporaryDirectory() as tmp:
        mix=check_mix()
        asyncio.run(check_gate(Path(tmp)))
        print(json.dumps(dict(mix=mix,unique_recordings=32,replay_materializer_calls=0,request_priority='passed')))
