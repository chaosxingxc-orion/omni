"""Register the original controller's reserved TRAIN draws, before any generated output exists."""
import argparse
from pathlib import Path
import time
from curriculum import generation_slots
from finite_groups import identity, pack_groups
from native_package_stream import bind_capture_generation, NativeProducer
from package_flow import Flow, put, read as read_file
from package_roles import pinned, require_local
from reward_kernel import check
from stream_cursor import StreamCursor
from stage_finite_actor import sha


def release_ref(path):
    check(path.is_absolute() and path==path.resolve() and path.is_file(),'missing or redirected original reservation member')
    return dict(path=str(path),sha256=sha(path),bytes=path.stat().st_size)


def resolved_sessions(sessions, *, read=pinned, pin=release_ref):
    """Resolve run IDs and endpoint pins at prepare time, with no restaging of configs."""
    out={}
    for name,session in sessions.items():
        if 'prepared_ref' in session:
            out[name]=session
            continue
        check(set(session).issubset({'capture_root','boot_id','lanes','parent_folds_ref'}),
              'unexpected finite capture source fields')
        root=Path(session['capture_root'])
        prepared=pin(root.parent/'PREPARED.json')
        receipt=read(prepared)
        check(receipt['input']==pin(root/'INPUT.json') and receipt['selected']==pin(root/'SELECTED.json'),
              'prepare receipt does not address the configured root')
        config=read(receipt['input'])
        out[name]=dict(session,prepared_ref=prepared,run_id=read(receipt['selected'])['version'],
                      endpoint_ref=config['capture']['endpoint_policy_ref'])
    return out


def reserved_inputs(sessions, policy_ref, *, read=pinned, pin=None, preview=False):
    """Derive native addresses from original prepare receipts, before any requests."""
    pin=pin or release_ref
    bindings={};roster={};states=set()
    for name,session in sessions.items():
        pre=read(session['prepared_ref']);selected=read(pre['selected']);cfg=read(pre['input'])
        root=Path(session['capture_root'])
        check(root.is_absolute() and root==root.resolve() and
              pre['selected']==pin(root/'SELECTED.json') and pre['input']==pin(root/'INPUT.json') and
              cfg['output_root']==str(root) and cfg['policy']==selected['policy'] and
              cfg['policy']['current_ref']==policy_ref and cfg['policy']['runtime_evidence_ref']==session['endpoint_ref'] and
              selected['schema']=='selected-fresh-cohort-v1' and selected['synthetic_fixture'] is False and
              selected['training_ready'] is False and selected['version']==session['run_id'] and
              read(pin(root/'RUN-BOOT.json'))['boot_id']==session['boot_id'],'original capture reservation identity differs')
        node=selected['sampling']['node']
        check(node in ('P','S1','S2') and selected['sampling']['scope']=='node' and
              cfg['capture']['endpoint_policy_ref']==session['endpoint_ref'] and
              set(cfg['capture']['lanes'])==set(session['lanes']),'unsupported or changed reserved node/lane')
        clock_ref=pin(root/'RESERVED-CLOCK.json');clock=read(clock_ref);consumer=read(pin(root/'CONSUMER.json'))
        check(consumer['clock_state_ref']==clock_ref and consumer['selected_cohort_ref']==pre['selected'],
              'original consumer is not bound to the reserved clock')
        learning=read(cfg['learning_config_ref']);g=learning['kernel']['G']
        check(type(g) is int and g>0,'original capture cardinality missing')
        mapping=read(consumer['recording_map_ref'])['records'];origin={x['recording_ref_id']:x for x in mapping}
        check(len(origin)==len(mapping),'ambiguous original recording map')
        check(selected['group_ids']==[d['group_id'] for d in selected['draws']],'selected group order differs')
        parent_folds=read(session['parent_folds_ref']) if node=='S2' else {}
        for idx,d in enumerate(selected['draws']):
            record=d['record'];gid=d['group_id'];rid=record['recording_ref_id'];src=origin[rid]
            res=clock['groups'][gid];snapshot=res['snapshot']
            check(d['draw_index']==idx and gid not in bindings and (preview or res['consumed'] is False) and
                  snapshot['rollout_scope']=='node' and snapshot['target_nodes']==[node] and
                  record['split']==src['split']=='TRAIN' and record['synthetic_fixture'] is False and
                  record['source_id']==src['source_id'],'wrong original TRAIN draw or snapshot')
            check(preview or not (root/'groups'/str(idx)).exists(),'draw already started; use original registration')
            obs_ref=record['screen_observation_ref'];obs=read(obs_ref);packet_ref=record['online']['node_input_ref']
            packet=read(packet_ref);audio=src['audio_ref']['sha256'];branch=packet['branch']
            check(obs['schema']=='node-screen-observation-v1' and obs['split']=='TRAIN' and
                  obs['node']==packet['stage']==node and obs['reference_id']==rid and
                  obs['sample_id']==packet['sample_id']==record['sample_id'] and
                  obs['packet_ref']==packet_ref and identity(packet['wire'])==packet['wire_sha256'],
                  'reserved harness packet differs from the screened input')
            parents=[];extra={}
            if node=='S2':
                from curriculum import fold_gate
                parent=parent_folds[obs['s1_request_id']]
                check(parent['request_id']==read(obs['s1_response_ref'])['request_id']==obs['s1_request_id'] and
                      fold_gate(parent['gold'],parent['selected'],parent['allowed']) and branch in parent['selected'],
                      'ineligible S2 parent at reservation')
                parents=[parent['request_id']];extra['parent_fold']=parent
            key=identity([rid,node,branch,obs_ref['sha256']]);state=(rid,node,branch)
            check(state not in states,'duplicate conditioning state in original reservations')
            states.add(state)
            roster.setdefault(rid,[]).append([node,branch,obs_ref['sha256']])
            bindings[gid]=dict(mining_state=key,binding=dict(split='TRAIN',recording_ref=rid,
                annotation=obs['source_record_sha256'],node=node,branch=branch,
                original_wire=packet['wire_sha256'],parents=parents),audio_sha256=audio,
                source=name,draw_index=idx,query_draw_id=d['query_draw_id'],
                endpoint_witness=session['endpoint_ref']['sha256'],replicates=g,**extra)
    return [[rid,rows] for rid,rows in roster.items()],bindings


def check_capacity_slots(slots, bindings, geometry):
    # Each complete finite state stays within one microbatch even if all G actions differ.
    for slot in slots:
        pack_groups([[1]*bindings[s['group']]['replicates'] for s in slot],geometry)


def capture_admissions(c, prepared, *, read=pinned, pin=None, boot=None):
    """Bind the original prepared inputs to this generation and physical producer."""
    pin=pin or release_ref
    boot=boot or Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    out={}
    for name,session in c['capture_sessions'].items():
        root=Path(session['capture_root'])
        refs={key:pin(root/key) for key in ('INPUT.json','SELECTED.json','RESERVED-CLOCK.json','RUN-BOOT.json')}
        spec=read(refs['INPUT.json']).get('finite_capture')
        check(spec is not None and (spec['source'],spec['run'],spec['stream'],spec['registration_root'])==
              (name,c['run'],c['stream'],str(prepared)) and
              spec['producer_boot']==session['boot_id']==read(refs['RUN-BOOT.json'])['boot_id']==boot,
              'register finite capture on the configured producer boot, run and stream')
        out[name]=refs
    return out


def plan(c,read=pinned,*,reserved=None):
    check(c['schema']=='finite-capture-plan-v1','unknown producer plan')
    if reserved is None:
        bindings=read(c['bindings_ref']);roster=read(c['roster_ref'])
    else:
        roster,bindings=reserved
    objective,profile,settings=(read(c[k+'_ref']) for k in ('objective','profile','settings'))
    policy=read(c['policy_ref'])
    check(policy['role']=='current' and policy['version']==policy['artifact_version'] and
          policy['model']==profile['model_inputs']['serving_model'] and policy['thinking'] is False,
          'wrong active policy')
    sessions={}
    for name,session in c['capture_sessions'].items():
        witness=read(session['endpoint_ref'])
        check(witness['schema']=='continuous-training-endpoints-v1' and witness['fixture'] is False
              and witness['passed'] is True and witness['policy_version']==policy['version'] and
              witness['asset_manifest_ref']==policy['asset_manifest_ref'] and witness['model']==policy['model']
              and witness['thinking'] is False and set(witness['lanes'])==set(session['lanes']) and
              len(set(session['lanes']))==len(session['lanes'])>0,'unverified serving roster')
        sessions[name]=dict(run_id=session['run_id'],boot_id=session['boot_id'],endpoint_witness=session['endpoint_ref']['sha256'])
    slots=generation_slots(roster,settings['packaging']['distinct_recordings_per_full_package'],bindings)
    geom=c['actor_geometry']
    check(set(geom)=={'world','micro','accumulation'} and all(type(i) is int and i>0 for i in geom.values()),
          'unregistered trainer capacity')
    g=dict(schema='finite-package-generation-v1',purpose='fresh_generation',generation=0,scope='mixed_node',
           slots=slots,roster_digest=identity(slots),source_digest=identity(bindings),nodes=c['nodes'],
           run=c['run'],stream=c['stream'],anchor=c['policy_ref']['sha256'],actor_geometry=geom,
           validator=c['validator'],publisher=c['publisher'],fence=c['fence'],
           environment_digest=c['environment_ref']['sha256'],upstream_vector_digest=c['upstream_ref']['sha256'],
           contract=identity([objective,profile]),settings_digest=identity(settings),capture_sources=sessions,
           registered_lanes=sorted({lane for session in c['capture_sessions'].values() for lane in session['lanes']}))
    if 'queue_retention' in settings['consume']:
        g['queue_retention']=settings['consume']['queue_retention']
    if 'previous_generation_ref' in c:
        previous=Flow(read(c['previous_generation_ref']))
        clock=read(c['boundary_checkpoint_ref'])['clock']
        check(clock['generation']==previous.key and clock['through']==len(previous.g['slots'])-1
              and policy['step']==clock['successful_optimizer_steps'] and policy['kind']=='checkpoint'
              and read(policy['publication_ref'])['checkpoint_ref']==c['boundary_checkpoint_ref'],
              'new source is not the applied boundary policy')
        g.update(generation=previous.g['generation']+1,predecessor=dict(generation=previous.key,
            checkpoint=c['boundary_checkpoint_ref']['sha256'],successful_optimizer_steps=clock['successful_optimizer_steps'],
            package_chain=clock['package_chain'],next_sequence=previous.g.get('predecessor',{}).get('next_sequence',0)+len(previous.g['slots'])))
    # Authenticate the immutable input environment, not just the notification digest.
    read(c['environment_ref']); read(c['upstream_ref'])
    bind_capture_generation(g,bindings)
    flow=Flow(g)
    StreamCursor(flow,settings,tail=c['tail'])
    # Check *reserved* source addresses and geometry; no responses, tokenizer, or model access.
    NativeProducer(flow,bindings,{name:Path('.') for name in sessions},profile,objective,None)
    # Admission cannot assume that independently sampled complete actions will
    # coincide. A state must stay within one microbatch even if all G differ.
    check_capacity_slots(slots,bindings,geom)
    return g


def register(experiment,provenance,*,wait_for_prepare=False):
    placement=experiment.get('capture_placement')
    c=experiment['producer_plan'] if experiment['schema']=='finite-experiment-v1' else experiment
    out=Path(c['output_root'])
    require_local(out,c['budget_bytes'])
    generation=out/'GENERATION.json'
    registered=out/'REGISTERED.json'
    derived='bindings_ref' not in c and 'roster_ref' not in c
    original_plan=identity(c)
    if derived:
        sessions=c['capture_sessions']
        if placement is not None:
            check(all(s['boot_id']==placement['producer_boot'] for s in sessions.values()) and
                  placement['producer_boot']==Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                  'finite registration started off the configured producer boot')
        if wait_for_prepare and placement is not None:
            deadline=time.monotonic()+placement['wait_seconds']
            while any(not (Path(s['capture_root']).parent/'PREPARED.json').is_file()
                      for s in sessions.values() if 'prepared_ref' not in s):
                remaining=deadline-time.monotonic()
                check(remaining>0,'original reservations did not finish preparing')
                time.sleep(min(remaining,placement['poll_seconds']))
        c=dict(c,capture_sessions=resolved_sessions(sessions))
    if registered.is_file():
        check(registered==registered.resolve() and generation==generation.resolve(),'redirected original registration')
        g=read_file(generation)
        receipt=dict(plan=original_plan,generation=identity(g),provenance=provenance)
        if derived:receipt['capture_admissions']=capture_admissions(c,out)
        check(read_file(registered)==receipt and
              (not derived or identity(read_file(out/'SOURCE-BINDINGS.json'))==g['source_digest']),
              'cannot replace original registered generation')
        return identity(g)
    reserved=reserved_inputs(c['capture_sessions'],c['policy_ref']) if derived else None
    admissions=capture_admissions(c,out) if derived else None
    g=plan(c,reserved=reserved)
    if derived:
        put(out/'SOURCE-ROSTER.json',reserved[0])
        put(out/'SOURCE-BINDINGS.json',reserved[1])
    put(out/'PLAN-PROVENANCE.json',provenance)
    put(out/'GENERATION.json',g)
    receipt=dict(plan=original_plan,generation=identity(g),provenance=provenance)
    if derived:receipt['capture_admissions']=admissions
    put(out/'REGISTERED.json',receipt)
    return identity(g)


if __name__=='__main__':
    from multimodal_jev.local_config import load_config
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--experiment',type=Path,required=True)
    p.add_argument('--site',type=Path,required=True)
    a=p.parse_args(); c,provenance=load_config(a.experiment,a.site)
    print(register(c,provenance))
