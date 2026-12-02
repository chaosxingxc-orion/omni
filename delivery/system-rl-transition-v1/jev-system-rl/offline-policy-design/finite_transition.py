"""Small immutable generation links; the original resident keeps its optimizer and model."""
from finite_groups import identity
from package_flow import Flow
from reward_kernel import check
from stream_cursor import StreamCursor, package_schedule


def curriculum_phase(flow, settings, *, step):
    schedule = settings['packaging'].get('sampling_curriculum')
    if schedule is None:
        check('sampling_phase' not in flow.g, 'sampling phase has no configured curriculum')
        return None
    from curriculum import sampling_phase
    _, _, _, width = package_schedule(settings, flow.g['actor_geometry']['world'],
                                     direct_pg=flow.g.get('supply')=='teacher_forced')
    phase_id, quotas = sampling_phase(schedule, step, width)
    check(flow.g['sampling_phase'] == phase_id and set(flow.g['nodes']) == set(quotas)
          and flow.g['recordings_per_node_per_package'] == quotas,
          'generation roster differs from the configured successful-step curriculum')
    from collections import Counter
    for i,slot in enumerate(flow.g['slots']):
        if 'ready_dispatch' in settings['packaging']:
            from recording_dispatch import validate_mix
            validate_mix(slot,quotas,flow.g['recording_mix'][i])
            continue
        actual = Counter(node for node, _ in {(state['node'], state['recording']) for state in slot})
        check(dict(actual) == quotas, 'generation package differs from the configured recording quotas')
    phase = next(row for row in schedule['phases'] if row['id'] == phase_id)
    return dict(id=phase_id, nodes=list(quotas), node_loss_weights=phase['node_loss_weights'])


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
    for k in ('run','stream','scope','actor_geometry','environment_digest','contract','validator','publisher'):
        check(old.g[k]==new.g[k],'unregistered lineage change: '+k)
    check(old.g.get('supply')==new.g.get('supply'),'producer objective changed within lineage')
    if old.g.get('supply')=='teacher_forced':
        check(new.g['train_cursors_before']==old.g['train_cursors_after']
              and new.g['anchor_scorer']==old.g['anchor_scorer']
              and new.g['completion_tokens_by_node']==old.g['completion_tokens_by_node']
              and new.g.get('lora_arithmetic')==old.g.get('lora_arithmetic'),
              'direct PG successor changed TRAIN cursors or scoring law')
    if 'recording_targets' in new.g:
        same = (old.g.get('recording_targets')==new.g['recording_targets']
                and old.g.get('sampling_phase')==new.g.get('sampling_phase'))
        expected=old.g['recording_debt_after'] if same else dict.fromkeys(new.g['recording_targets'],0)
        check(new.g['recording_debt_before']==expected,'mixed generation lost or invented sampling debt')
    phase = curriculum_phase(new, settings, step=clock['successful_optimizer_steps'])
    upstream_mode=settings['packaging'].get('upstream_policy','frozen_within_phase')
    check(upstream_mode in ('frozen_within_phase','follow_applied_policy')
          and (upstream_mode!='follow_applied_policy' or new.g.get('supply')=='teacher_forced'),
          'invalid upstream policy mode')
    follow=upstream_mode=='follow_applied_policy'
    if follow:
        check(new.g.get('upstream_policy')==new.g['anchor']
              and old.g.get('upstream_policy')==old.g['anchor'],
              'successor upstream is not the applied policy')
    if phase is None:
        check(old.g['nodes'] == new.g['nodes'] and (follow or
              old.g['upstream_vector_digest'] == new.g['upstream_vector_digest']),
              'unconfigured node or upstream change')
    else:
        check(old.g['sampling_phase'] == old_contract['phase']['id'] and
              (follow or phase['id'] != old.g['sampling_phase'] or old.g['upstream_vector_digest'] == new.g['upstream_vector_digest']),
              'upstream changed within the same workflow phase')
    check(old.g.get('queue_retention')==new.g.get('queue_retention'),'unregistered queue retention change')
    check(msg['schema']=='archived-applied-generation-v1' and msg['parent']==old.key and
          msg['checkpoint']==prev['checkpoint'] and msg['active']==new.g['anchor']!=old.g['anchor'] and
          set(msg['lanes'])==set(old.g['registered_lanes'])==set(new.g['registered_lanes']) and
          len(set(msg['lanes']))==len(msg['lanes'])>0 and type(msg['tail']) is bool
          and new.g['capture_sources'] and not ({s['run_id'] for s in old.g['capture_sources'].values()} &
                           {s['run_id'] for s in new.g['capture_sources'].values()}),'stale activation/session or incomplete replica set')
    contract=dict(old_contract,generation=new.key,anchor=new.g['anchor'],
                  pacing=[*old_contract['pacing'][:2],msg['tail']])
    if phase is not None:
        contract['phase'] = phase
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
