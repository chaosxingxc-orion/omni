"""CPU checks on the real SDK dispatcher, physical request ledger and intake."""
from pathlib import Path
from types import SimpleNamespace

from train_first_error import judge,outcome,select,marker
from package_flow import put,read
from pg_producer import reserve
from finite_groups import identity
from stream_cursor import StreamCursor


def run(root, invoke):
    from cohort_capture import SYSTEM_DAG,dispatch_native_workflows
    from compile_fresh_generation import release_ref
    from package_roles import pinned
    rule={'p_max_rank':1}; passed=dict(terminal='valid_final')
    slots={'city':['北京','北京']};wrong={'city':['北京']}
    assert judge('S2',{},dict(passed,slots=wrong),dict(slots=slots,value_annotation_mask={'city':True}),rule)=='mismatch'
    assert judge('S2',{},dict(passed,slots={}),dict(slots={},value_annotation_mask={'city':False}),rule)=='missing_label'
    assert judge('S1',{},dict(passed,present_types=['city']),dict(present_types=['city','city']),rule)=='pass'
    assert judge('P',dict(retrieved_candidates=['a','b']),dict(passed,selected=['b','a']),{'intent':'a'},{'p_max_rank':3})=='pass'
    class Transport:
        def __init__(self):self.sent={}
        def inspect(self,p):return {'state':'known' if p['request_id'] in self.sent else 'absent'}
        def reconcile(self,k,p):return dict(status='known',result=self.sent[k])
        def submit(self,k,p):
            assert k not in self.sent
            self.sent[k]=p['stage'];return p['stage']
    t=Transport()
    recordings=['P','S1','both','S2','D','clean','unreachable','missing']
    def work(record):
        trace=[]
        class Pipe:
            def __init__(self):self.stages={}
            def first_error(self,final=False):
                return outcome(trace,lambda item:item['status'],reached_d=not final or 'D' in self.stages)
            def calls(self,n):
                return [(dict(stage=n,branch=n+str(i),request_id=record+n+str(i),sample_id=record,
                              fresh_capture_identity=dict(run_id='run'),wire_sha256=identity([n,i])),None)
                        for i in range(2 if n=='S1' else 1)]
            def accept(self,n,ps,rs):self.stages[n]=True
        pipe=Pipe()
        def consume(p,_parser,reply):
            n=p['stage']
            fail=record==n or record=='both' and n in ('S1','P')
            if n=='P':
                targets={'retrieved_candidates':[] if record=='unreachable' else ['gold','wrong']}
                status=judge(n,targets,dict(passed,selected=['wrong' if fail else 'gold']),{'intent':'gold'},rule)
            elif n=='S1':
                labels=None if record=='missing' else {'present_types':['city']}
                status=judge(n,{},dict(passed,present_types=[] if fail and p['branch']=='S10' else ['city']),labels,rule)
            elif n=='S2':
                status=judge(n,{},dict(passed,slots=wrong if fail else slots),dict(slots=slots,value_annotation_mask={'city':True}),rule)
            else:
                status=judge(n,dict(actual_candidates=['gold'],actual_slot_values=slots),dict(passed,intent='gold',slots=wrong if fail else slots),dict(intent='gold',slots=slots),rule)
            trace.append(dict(packet=p,status=status,raw_output='sampled',sampling_activation=dict(policy_version='v'),reply=dict(response_sha256=identity(reply),finish_reason='stop')))
        def close():
            result=pipe.first_error(True)
            ep=root/'groups'/str(recordings.index(record))/'episode-0/GENERATED.json'
            put(ep,dict(synthetic=False,first_error=result,annotation_sha256='gold',calls=sorted(trace,key=lambda c:c['packet']['request_id'])))
            put(marker(root,record,record),dict(schema='omni-first-error-v1',rule=rule,run='run',policy=policy,
                endpoint='ep',split='TRAIN',sample_id=record,recording=record,annotation='gold',episode=release_ref(ep),result=result))
        return record,pipe,lambda _:None,consume,t,close,lambda _:None
    put(root/'policy.json',dict(version='v'))
    policy=release_ref(root/'policy.json'); session=dict(run_id='run',endpoint_ref='ep',capture_root=str(root))
    rt=dict(timeout_seconds=30,episodes_in_flight=4),invoke,dict(dag=[dict(id=n,needs=list(ps)) for n,ps in SYSTEM_DAG])
    for _ in range(2):
        out=dispatch_native_workflows(map(work,recordings),4,rt)
        assert out['workflow_episodes']==8 and len(t.sent)==out['workflow_requests']==29
    sample=lambda r:dict(split='TRAIN',sample_id=r,reference_id=r,source_record_sha256='gold')
    for record in recordings:
        hits=[s for n,_ in SYSTEM_DAG for s in select([session],sample(record),policy,rule,n,pinned,release_ref)['sites']]
        expect=({'P','S1'} if record=='both' else {record} if record in dict(SYSTEM_DAG) else set())
        assert {s['node'] for s in hits}==expect
        if record in ('both','S1','P','missing','unreachable'):
            assert record+'S20' not in t.sent and record+'D0' not in t.sent
        if record=='S2':assert record+'D0' not in t.sent
    try:select([session],sample('P'),{'sha256':'other'},rule,'P',pinned,release_ref)
    except ValueError:pass
    else:raise AssertionError('old policy error selected')
    def seal(p,obj):
        put(p,obj)
        return release_ref(p)
    sh=seal(root/'rows.json',dict(schema='omni-shared-train-shard-v1',split='TRAIN',rows=list(map(sample,recordings))))
    ds=seal(root/'dataset.json',dict(schema='omni-shared-official-train-v1',split='TRAIN',shards=[dict(ref=sh,count=8)],recordings=8,business_ref={}))
    def material(n,row,doc):
        r=row['recording']
        s=select([session],sample(r),policy,rule,n,pinned,release_ref)
        states=[dict(condition=x['branch'],factor_lengths=[2],material_ref={'fixture':True}) for x in s['sites']]
        return seal(root/'indices'/(n+r+'.json'),dict(schema='omni-native-train-candidate-index-v1',scope=n,recording=r,
            environment='env',upstream='up',split='TRAIN',disposition='admitted' if states else 'no_signal',source_reference=r,states=states))
    material.cached=material
    quotas=dict.fromkeys(dict(SYSTEM_DAG),0)
    dispatch=dict(lookahead_packages=1,feedback_interval_seconds=1)
    geometry=dict(world=1,micro=8,accumulation=1)
    slots,bind,rs=reserve(dict(shared_dataset_ref=ds,cursor_scopes=list(quotas),scan_limit_per_scope=8),pinned,
        anchor='policy',environment='env',upstream='up',packages=1,quotas=quotas,geometry=geometry,
        resolve=material,first_error_width=5,dispatch=dispatch,distinct_recording_window_packages=1)
    refs={m['recording']:bind[m['group']]['recording_ref'] for m in slots[0]}
    assert set(refs)=={'P','S1','both','S2','D'} and len(slots[0])==5
    mix=[{n:len(v) for n,v in rs[0]['selected'].items()}]
    g=dict(slots=slots,actor_geometry=geometry,supply='teacher_forced',first_error=rule,nodes=list(quotas),recording_mix=mix,official_recording_refs=refs)
    settings=dict(packaging=dict(ready_dispatch=dispatch,first_error=rule,packages_per_policy_release=1),
                  consume=dict(recording_micro_batch_size=5,packages_per_optimizer_step=1,recovery_checkpoint_every_packages=1))
    assert StreamCursor(SimpleNamespace(key='g',g=g),settings,tail=False).recordings_per_step==5
    return dict(recordings=8,physical_calls=len(t.sent),full_dag_calls=40,new_calls_on_replay=0,
                error_recordings=len(refs),mix=mix)
