"""Small immutable generation links; the original resident keeps its optimizer and model."""
from finite_groups import identity
from package_flow import Flow
from reward_kernel import check
from stream_cursor import StreamCursor


def advance(old, clock, old_contract, last_ref, msg, settings):
    new=Flow(msg['generation'])
    prev=new.g['predecessor']
    check(old.g['purpose']==new.g['purpose']=='fresh_generation' and
          new.g['generation']==old.g['generation']+1 and
          clock['generation']==old.key and clock['through']==len(old.g['slots'])-1 and
          clock['successful_optimizer_steps']>old.g.get('predecessor',{}).get('successful_optimizer_steps',0) and
          prev==dict(generation=old.key,checkpoint=last_ref['sha256'],successful_optimizer_steps=clock['successful_optimizer_steps'],
          package_chain=clock['package_chain'],next_sequence=old.g.get('predecessor',{}).get('next_sequence',0)+len(old.g['slots'])),
          'generation did not continue the actual terminal checkpoint')
    for k in ('run','stream','nodes','scope','actor_geometry','environment_digest','upstream_vector_digest','contract','validator','publisher'):
        check(old.g[k]==new.g[k],'unregistered lineage change: '+k)
    check(old.g.get('queue_retention')==new.g.get('queue_retention'),'unregistered queue retention change')
    check(msg['schema']=='archived-applied-generation-v1' and msg['parent']==old.key and
          msg['checkpoint']==prev['checkpoint'] and msg['active']==new.g['anchor']!=old.g['anchor'] and
          set(msg['lanes'])==set(old.g['registered_lanes'])==set(new.g['registered_lanes']) and
          len(set(msg['lanes']))==len(msg['lanes'])>0 and type(msg['tail']) is bool
          and new.g['capture_sources'] and not ({s['run_id'] for s in old.g['capture_sources'].values()} &
                           {s['run_id'] for s in new.g['capture_sources'].values()}),'stale activation/session or incomplete replica set')
    contract=dict(old_contract,generation=new.key,anchor=new.g['anchor'],
                  pacing=[*old_contract['pacing'][:2],msg['tail']])
    return new,StreamCursor(new,settings,tail=msg['tail']),contract


def checkpoint_context(flow,contract,settings,archive,receipt,*,verify_prefix=False):
    """Rebuild only the archived link/manifest prefix, bounded by the configured generations."""
    from package_flow import read
    for _ in range(contract['generations_in_run']):
        if receipt['clock']['generation']==flow.key:
            check(receipt['contract']==contract,'restore contract differs from applied generation')
            cursor=StreamCursor(flow,settings,tail=contract['pacing'][2],clock=receipt['clock'])
            if verify_prefix:cursor.verify_prefix(archive)
            return flow,contract,cursor
        path=archive/flow.key/'NEXT.json'
        check(path==path.resolve(),'redirected generation link')
        msg=read(path);parent=msg['generation']['predecessor']
        clock=dict(through=len(flow.g['slots'])-1,generation=flow.key,
                   successful_optimizer_steps=parent['successful_optimizer_steps'],package_chain=parent['package_chain'])
        prefix=StreamCursor(flow,settings,tail=contract['pacing'][2],clock=clock)
        if verify_prefix:prefix.verify_prefix(archive)
        flow,_,contract=advance(flow,clock,contract,dict(sha256=msg['checkpoint']),msg,settings)
    raise ValueError('checkpoint is outside the registered generation chain')
