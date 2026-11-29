"""Two real protocol generations on local test storage; no endpoint or accelerator calls."""
import tempfile
from pathlib import Path
from copy import deepcopy
from finite_groups import identity
from package_flow import Flow,put
from finite_transition import advance,checkpoint_context
from stream_cursor import StreamCursor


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
        m=dict(f.binding(n),bytes=10,states=1,content=identity([f.key,n]))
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
        new,cursor,contract=advance(flow,cur.state,c,ck,msg,settings)
        consume(root,new,cursor)
        assert cursor.state['successful_optimizer_steps']==3 and cursor.first==2
        _,_,restored=checkpoint_context(flow,c,settings,root,dict(contract=contract,clock=cursor.state),verify_prefix=True)
        consume(root,new,cursor);consume(root,new,restored)
        assert restored.state==cursor.state and cursor.state['successful_optimizer_steps']==4
    return {'generation_steps':[2,4],'cross_generation_restore':True,'rejected_transitions':4}


if __name__=='__main__':
    import json
    print(json.dumps(run()))
