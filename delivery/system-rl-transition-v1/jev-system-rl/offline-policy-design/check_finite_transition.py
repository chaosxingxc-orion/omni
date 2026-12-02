"""Two real protocol generations on local test storage; no endpoint or accelerator calls."""
import tempfile
from pathlib import Path
from copy import deepcopy
from finite_groups import identity
from package_flow import Flow,put
from finite_transition import advance,checkpoint_context
from stream_cursor import StreamCursor


def verify_yield(root, flow, cur, contract, settings, msg, consume):
    """A clean owner may be replaced only at its committed, applied boundary."""
    from hashlib import sha256
    from finite_owner import yielded_recovery, verify_owner, verify_failed_owner
    from package_flow import read

    boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    parent=root/'parent'; child=root/'child'; hot=parent/'hot'; resident=hot/'resident'
    lease=root/'guard'
    root.mkdir()
    lease.touch()
    cid='a'*64
    devices=list(range(8))
    cfg=dict(boot_id=boot,existing_guard=str(lease),hot=str(hot),image='image',
             devices=devices,lineage='lineage',continuous_actor=dict(run_id=flow.g['run']),
             finite_stream=dict(generation_ref={'sha256':flow.key},archive_root=str(root/'archive')))
    put(parent/'TRAIN.local.json',cfg)
    put(hot/'INTENT.json',dict(boot_id=boot,image=cfg['image'],devices=devices,
        config_sha256=sha256((parent/'TRAIN.local.json').read_bytes()).hexdigest(),
        guard_inode=lease.stat().st_ino))
    put(hot/'CONTAINER.json',dict(container_id=cid))
    put(hot/'EXIT.json',dict(container_id=cid,exit_code=0,failure=None,complete_ranks=8))
    contract=dict(contract,boundary_worker='yield_for_scoring')
    put(resident/'OWNER.json',dict(boot=boot,run_id=flow.g['run'],generation=flow.key,contract=identity(contract)))
    n=cur.first+cur.size-1
    area=resident/'results'/f'{n:06d}'
    cp=area/f"step-{cur.state['successful_optimizer_steps']}"
    commit=cp/'COMMITTED.json'
    put(commit,dict(clock=cur.state,contract=contract))
    pin=lambda p: dict(path=str(p),sha256=sha256(p.read_bytes()).hexdigest(),bytes=p.stat().st_size)
    ck=pin(commit)
    put(area/'CLOSED.json',dict(clock=cur.state,checkpoint=ck,generation=flow.key,contract=identity(contract)))
    put(area/'CANDIDATE.json',dict(clock=cur.state,checkpoint_ref=ck,generation=flow.key))
    put(resident/'END.json',dict(schema='finite-boundary-yield-v1',status='waiting_for_policy_boundary',
        clock=cur.state,recovery=ck,sequence=n,candidate_ref=pin(area/'CANDIDATE.json'),active_policy_unchanged=True))
    recovery=yielded_recovery(parent,child)
    spec=dict(cfg,restore_command=recovery['restore_command'])
    verified=(flow,contract,settings,cp)
    exited=dict(Id=cid,State=dict(Status='exited',Running=False,ExitCode=0))
    with lease.open() as guard:
        try: verify_failed_owner(spec,child,guard,parent,inspect=lambda _:exited)
        except ValueError: pass
        else: raise AssertionError('clean yield was accepted as a crash retry')
        try: verify_owner(spec,child,guard,inspect=lambda _:exited,validated=verified)
        except ValueError: pass
        else: raise AssertionError('resumed before the independent transition')
        next_path=root/'archive'/flow.key/'NEXT.json'
        next_doc=dict(msg,checkpoint=ck['sha256'],generation=dict(msg['generation'],
                       predecessor=dict(msg['generation']['predecessor'],checkpoint=ck['sha256'])))
        put(next_path,dict(next_doc,lanes=['a']))
        try: verify_owner(spec,child,guard,inspect=lambda _:exited,validated=verified)
        except ValueError: pass
        else: raise AssertionError('partial activation resumed')
        next_path.unlink()
        put(next_path,next_doc)
        assert verify_owner(spec,child,guard,inspect=lambda _:exited,validated=verified)==parent
        assert read(resident/'END.json')['clock']==cur.state
        new,successor,_=advance(flow,cur.state,contract,ck,next_doc,settings)
        consume(root/'archive',new,successor)
        assert successor.state['successful_optimizer_steps']==cur.state['successful_optimizer_steps']+1


def fixed_recording_macro():
    """Verify the recording denominator and checkpoint clock across a two-package update."""
    from finite_groups import pack_pg_groups
    from finite_resident import registered_row_geometry

    slots=[[dict(recording=f'recording-{p}-{j}',group=f'group-{p}-{j}',node='P' if j < 8 else 'S1')
            for j in range(16)] for p in range(4)]
    refs={s['recording']:s['recording'] for slot in slots for s in slot}
    digest=identity('fixture')
    generation=dict(run='macro',stream='train',generation=0,purpose='fresh_generation',scope='mixed_node',
                    supply='teacher_forced',nodes=['P','S1'],slots=slots,roster_digest=identity(slots),
                    official_recording_refs=refs,anchor=digest,contract=digest,validator='validator',
                    publisher='producer',fence='lease',environment_digest=digest,upstream_vector_digest=digest,
                    actor_geometry=dict(world=8,micro=8,accumulation=8,padded_tokens_per_rank=32768))
    flow=Flow(generation)
    settings=dict(packaging=dict(packages_per_policy_release=4,recordings_per_node_per_package={'P':8,'S1':8}),
                  consume=dict(recovery_checkpoint_every_packages=2,packages_per_optimizer_step=2,
                               recording_micro_batch_size=2))
    cursor=StreamCursor(flow,settings,tail=False)
    assert cursor.recordings_per_package==16 and cursor.recordings_per_step==32
    spec=dict(devices=list(range(8)),actor_batch=dict(microbatch_per_card=8,gradient_accumulation_steps=2))
    row_geometry=registered_row_geometry(flow,spec,settings)
    assert row_geometry==dict(world=8,micro=8,accumulation=8)
    lengths=[[6000]*4]*8+[[6000]*40]*8
    positions,_,_=pack_pg_groups(lengths,generation['actor_geometry'])
    assert sum(map(len,positions))==352
    try:
        pack_pg_groups(lengths,dict(generation['actor_geometry'],accumulation=2))
    except ValueError:
        pass
    else:
        raise AssertionError('oversized package fitted the retained row budget')
    for bad_geometry in (dict(generation['actor_geometry'],world=4),dict(generation['actor_geometry'],micro=9),row_geometry):
        try:
            registered_row_geometry(Flow(dict(generation,actor_geometry=bad_geometry)),spec,settings)
        except ValueError:
            pass
        else:
            raise AssertionError('unqualified actor row geometry admitted')
    initial=cursor.state
    manifests=[dict(flow.binding(i),bytes=10,states=16,content=identity(i)) for i in range(4)]
    with tempfile.TemporaryDirectory() as tmp:
        archive=Path(tmp)
        for i,manifest in enumerate(manifests):
            put(flow.index(archive,'ready',i),manifest)
        for invalid in (manifests[:1], manifests[:2][::-1]):
            try:
                cursor.advance_batch(invalid,True)
            except ValueError:
                assert cursor.state==initial
            else:
                raise AssertionError('partial or reordered macro batch advanced the optimizer clock')
        assert cursor.advance_batch(manifests[:2],True)
        assert cursor.state['through']==1 and cursor.state['successful_optimizer_steps']==1
        restored=StreamCursor(flow,settings,tail=False,clock=cursor.state)
        restored.verify_prefix(archive)
        assert tuple(restored.next_ordinals())==(2,3)
        assert restored.advance_batch(manifests[2:],True)
        assert restored.state['through']==3 and restored.state['successful_optimizer_steps']==2
    duplicate_refs=dict(refs)
    duplicate_refs[slots[1][0]['recording']]=refs[slots[0][0]['recording']]
    for bad_flow,bad_settings in (
        (Flow(dict(generation,official_recording_refs=duplicate_refs)),settings),
        (flow,dict(settings,consume=dict(settings['consume'],recovery_checkpoint_every_packages=3))),
        (flow,dict(settings,packaging=dict(settings['packaging'],distinct_recordings_per_full_package=15))),
        (flow,dict(settings,packaging=dict(settings['packaging'],recordings_per_node_per_package={'P':9,'S1':7}))),
    ):
        try:
            StreamCursor(bad_flow,bad_settings,tail=False)
        except ValueError:
            pass
        else:
            raise AssertionError('duplicate recording or unaligned checkpoint admitted')
    return dict(recordings_per_package=16,packages_per_update=2,successful_steps=2)


def run():
    settings={'consume':{'recovery_checkpoint_every_packages':2},'packaging':{'packages_per_policy_release':2}}
    slots=lambda n:[ [dict(recording=f'{n}:{i}',group=f'{n}:{i}',node='P')] for i in range(2)]
    g=dict(run='r',stream='p',generation=0,purpose='fresh_generation',scope='mixed_node',nodes=['P'],
           slots=slots(0),roster_digest=identity(slots(0)),anchor=identity('old'),contract=identity('loss'),
           validator='v',publisher='p',fence='f0',environment_digest=identity('e'),upstream_vector_digest=identity('u'),
           actor_geometry={'world':8,'micro':8,'accumulation':2},registered_lanes=['a','b'],
           capture_sources={'capture':{'run_id':'r0'}})
    flow=Flow(g); cur=StreamCursor(flow,settings,tail=False)
    c=dict(generation=flow.key,anchor=g['anchor'],pacing=[2,2,False],generations_in_run=2)
    def consume(root,f,cursor):
        n=cursor.state['through']+1
        m=dict(f.binding(n),bytes=10,states=len(f.slot(n)),content=identity([f.key,n]))
        put(f.index(root,'ready',n),m);cursor.advance(m,True)
    with tempfile.TemporaryDirectory() as scratch:
        root=Path(scratch)
        consume(root,flow,cur);consume(root,flow,cur)
        ck=dict(sha256=identity('boundary'))
        nxt=dict(g,generation=1,anchor=identity('applied'),slots=slots(1),fence='f1',roster_digest=identity(slots(1)),
                 capture_sources={'capture':{'run_id':'r1'}},predecessor=dict(generation=flow.key,checkpoint=ck['sha256'],
                    next_sequence=2,successful_optimizer_steps=2,package_chain=cur.state['package_chain']))
        msg=dict(schema='archived-applied-generation-v1',parent=flow.key,active=nxt['anchor'],lanes=['a','b'],
                 checkpoint=ck['sha256'],generation=nxt,tail=False)
        for edit in ('lanes','clock','stale_source','foreign_parent'):
            bad=deepcopy(msg)
            if edit=='lanes':bad['lanes'].pop()
            elif edit=='clock':bad['generation']['predecessor']['successful_optimizer_steps']=0
            elif edit=='stale_source':bad['generation']['capture_sources']=g['capture_sources']
            else:bad['parent']='wrong'
            try:advance(flow,cur.state,c,ck,bad,settings)
            except ValueError:pass
            else:raise AssertionError(edit)
        put(root/flow.key/'NEXT.json',msg)
        verify_yield(root/'yield',flow,cur,c,settings,msg,consume)
        new,cursor,contract=advance(flow,cur.state,c,ck,msg,settings)
        consume(root,new,cursor)
        assert cursor.state['successful_optimizer_steps']==3 and cursor.first==2
        _,_,restored=checkpoint_context(flow,c,settings,root,dict(contract=contract,clock=cursor.state),verify_prefix=True)
        consume(root,new,cursor);consume(root,new,restored)
        assert restored.state==cursor.state and cursor.state['successful_optimizer_steps']==4
    # A stage change may expand the producer roster while the consumer keeps
    # its run, optimizer clock and completed package chain.
    from finite_transition import curriculum_phase
    from curriculum import NODES, sampling_phase
    schedule = dict(schema='producer-sampling-curriculum-v1', phases=[
        dict(id=name, from_optimizer_step=step, sampling_weights=dict(zip(NODES, weights)),
             node_loss_weights={node: 1. for node, weight in zip(NODES, weights) if weight})
        for name, step, weights in [('roots',0,(5,5,0,0)), ('values',2,(3,4,3,0)), ('decision',4,(1,1,4,4))]
    ])
    settings['packaging'].update(sampling_curriculum=schedule, distinct_recordings_per_full_package=32)
    assert sampling_phase(schedule,0,32)==('roots',{'P':16,'S1':16})
    assert sampling_phase(schedule,2,32)==('values',{'P':10,'S1':13,'S2':9})
    assert sampling_phase(schedule,4,32)==('decision',{'P':3,'S1':3,'S2':13,'D':13})
    def phase_plan(original, step):
        name, quotas = sampling_phase(schedule, step, 32)
        packages = [[dict(node=node, recording=f'{step}:{slot}:{node}:{i}', group=f'{step}:{slot}:{node}:{i}')
                     for node,count in quotas.items() for i in range(count)] for slot in range(2)]
        return dict(original, nodes=list(quotas), slots=packages, roster_digest=identity(packages),
                    sampling_phase=name, recordings_per_node_per_package=quotas)
    staged = Flow(phase_plan(g,0))
    cursor = StreamCursor(staged,settings,tail=False)
    phase = curriculum_phase(staged,settings,step=0)
    contract = dict(c, generation=staged.key, phase=phase)
    with tempfile.TemporaryDirectory() as scratch:
        root=Path(scratch)
        consume(root,staged,cursor);consume(root,staged,cursor)
        future = phase_plan(dict(nxt,predecessor=dict(nxt['predecessor'],
            generation=staged.key,package_chain=cursor.state['package_chain'])),2)
        msg = dict(msg, parent=staged.key, generation=future)
        next_flow,next_cursor,new_contract = advance(staged,cursor.state,contract,ck,msg,settings)
        assert next_cursor.state['successful_optimizer_steps']==2 and next_cursor.first==2
        assert new_contract['phase']['nodes']==['P','S1','S2']
        assert next_flow.g['recordings_per_node_per_package']=={'P':10,'S1':13,'S2':9}
        try:
            advance(staged,cursor.state,contract,ck,dict(msg,generation=dict(future,sampling_phase='decision')),settings)
        except ValueError:
            pass
        else:
            raise AssertionError('early curriculum switch accepted')
    return {'generation_steps':[2,4],'cross_generation_restore':True,'clean_boundary_yield':True,
            'rejected_transitions':5,'curriculum':True}


if __name__=='__main__':
    import json
    print(json.dumps(dict(run(),fixed_recording_macro=fixed_recording_macro())))
