"""Register the original controller's reserved TRAIN draws, before any generated output exists."""
import argparse
import math
from pathlib import Path
import time
from curriculum import generation_slots, sampling_phase
from finite_groups import identity, pack_groups
from native_package_stream import bind_capture_generation, NativeProducer
from package_flow import Flow, put, read as read_file, syncdir
from package_roles import pinned, require_local
from reward_kernel import check
from stream_cursor import StreamCursor, package_schedule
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
        check(not cfg['capture'].get('native_boundary_scope'),'adoption panel cannot provide training packages')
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
            if 'completion_tokens_by_node' in cfg['capture']:
                extra['completion_tokens']=cfg['capture']['completion_tokens_by_node'][node]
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


def capture_admissions(c, prepared, *, read=pinned, pin=None, boot=None, output=None):
    """Bind the original prepared inputs to this generation and physical producer."""
    pin=pin or release_ref
    boot=boot or Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    out={}
    for name,session in c['capture_sessions'].items():
        root=Path(session['capture_root'])
        refs={key:pin(root/key) for key in ('INPUT.json','SELECTED.json','RESERVED-CLOCK.json','RUN-BOOT.json')}
        source=read(refs['INPUT.json'])
        spec=source.get('finite_capture')
        check(spec is not None and (spec['source'],spec['run'],spec['stream'],spec['registration_root'])==
              (name,c['run'],c['stream'],str(prepared)) and
              spec['producer_boot']==session['boot_id']==read(refs['RUN-BOOT.json'])['boot_id']==boot,
              'register finite capture on the configured producer boot, run and stream')
        if output is not None:
            node=source['sampling']['node']
            expected={node:output['completion_tokens_by_node'][node]}
            check(source['capture'].get('completion_tokens_by_node')==expected and
                  source.get('prompt_context_limit')==output['context_limit'] and
                  source['budget'].get('sampled_request_limit')==
                  dict(node=node,max_tokens=expected[node]),
                  'prepared request does not match the experiment output limits')
        out[name]=refs
    return out


def plan(c,read=pinned,*,reserved=None,lora_arithmetic=None, persist_mix=False, demand_reader=None):
    check(c['schema']=='finite-capture-plan-v1','unknown producer plan')
    pg=c.get('supply')=='teacher_forced'
    if not pg and reserved is None:
        bindings=read(c['bindings_ref']);roster=read(c['roster_ref'])
    elif not pg:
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
              and witness['thinking'] is False and set(session['lanes'])<=set(witness['lanes']) and
              len(set(session['lanes']))==len(session['lanes'])>0,'unverified serving roster')
        sessions[name]=dict(run_id=session['run_id'],boot_id=session['boot_id'],endpoint_witness=session['endpoint_ref']['sha256'])
    if lora_arithmetic is not None:
        from prepare_finite_kit import check_rollout_lora_arithmetic
        check(pg, 'shared LoRA arithmetic requires direct PG')
        check_rollout_lora_arithmetic(c, lora_arithmetic, read)
    packaging=settings['packaging']
    from recording_dispatch import dispatch_settings, feedback_path, send_feedback
    dispatch=dispatch_settings(packaging)
    check(dispatch is None or pg and 'recording_micro_batch_size' in settings['consume'],
          'ready dispatch requires fixed recording direct PG')
    upstream_mode=packaging.get('upstream_policy','frozen_within_phase')
    check(upstream_mode in ('frozen_within_phase','follow_applied_policy')
          and (upstream_mode!='follow_applied_policy' or pg), 'invalid upstream policy mode')
    follow=upstream_mode=='follow_applied_policy'
    if follow:
        parents=read(c['upstream_ref'])
        check(parents.get('schema')=='omni-native-pg-upstream-v1'
              and set(parents['nodes'])=={'P','S1','S2'}
              and all(parent['policy_ref']==c['policy_ref']
                      and any(parent['endpoint_ref']==session['endpoint_ref']
                              and set(parent['lanes'])<=set(session['lanes'])
                              for session in c['capture_sessions'].values())
                      for parent in parents['nodes'].values()),
              'generation upstream must use the applied policy and registered serving lanes')
    geom=c['actor_geometry']
    geometry_keys = {'world','micro','accumulation'}
    check((set(geom)==geometry_keys or pg and set(geom)==geometry_keys|{'padded_tokens_per_rank'})
          and all(type(i) is int and i>0 for i in geom.values()),
          'unregistered trainer capacity')
    packages, _, packages_per_step, width = package_schedule(settings, geom['world'], direct_pg=pg)
    check(type(width) is int and width > 0, 'missing positive package recording count')
    by_node=packaging.get('recordings_per_node_per_package')
    early=packaging.get('first_error')
    if early is not None:
        from train_first_error import validate
        validate(early)
        check(pg and dispatch and c['task_train'].get('native_materializer_ref') and by_node is None
              and 'sampling_curriculum' not in packaging and set(c['nodes'])=={'P','S1','S2','D'},
              'first-error packages require the four decision scopes and no per-node quota')
        by_node=dict.fromkeys(c['nodes'],0)
    phase_id=None
    if 'sampling_curriculum' in packaging:
        check(by_node is None, 'configure fixed node quotas or a sampling curriculum')
        start_step=0 if 'previous_generation_ref' not in c else read(c['boundary_checkpoint_ref'])['clock']['successful_optimizer_steps']
        phase_id,by_node=sampling_phase(packaging['sampling_curriculum'],start_step,width)
    if by_node is not None:
        check(isinstance(by_node,dict) and set(by_node)==set(c['nodes']),
              'package quotas differ from the configured training nodes')
    before=None
    if pg:
        from pg_producer import reserve
        train=c['task_train']
        fixed_recordings = 'recording_micro_batch_size' in settings['consume']
        required_scopes = set(c['nodes'])
        for phase in packaging.get('sampling_curriculum', {}).get('phases', []):
            required_scopes.update(n for n, weight in phase['sampling_weights'].items() if weight > 0)
        source_nodes = set(train['cursor_scopes'] if 'shared_dataset_ref' in train else train['sources'])
        check(required_scopes <= source_nodes,
              'configure an independent TRAIN source for every scheduled task')
        check(by_node and (early or sum(by_node.values())==width)
              and set(by_node)<=source_nodes and len({s['boot_id'] for s in sessions.values()})==1,
              'direct PG requires task TRAIN sources and explicitly configured quotas')
        if 'previous_generation_ref' in c:
            prev=Flow(read(c['previous_generation_ref']))
            check(prev.g.get('supply')=='teacher_forced','direct PG cannot resume a sampled generation')
            before=prev.g['train_cursors_after']
        from contextlib import nullcontext
        materializers = nullcontext(None)
        if train.get('native_materializer_ref') is not None:
            from pg_materialize_shard import generation_materializers
            materializers = generation_materializers(c,read=read)
        debt=None
        if dispatch and not early and before is not None and prev.g.get('recording_targets')==by_node and prev.g.get('sampling_phase')==phase_id:
            debt=prev.g.get('recording_debt_after')
        feedback=journal=None
        if persist_mix and dispatch:
            path=feedback_path(c)
            directory=path.parent/'mixed-reservations'/identity(c)
            def journal(ordinal, value):
                p=directory/('%08d.json'%ordinal)
                check(p==p.resolve(), 'redirected mixed reservation')
                return (read_file(p) if p.is_file() else None) if value is None else put(p,value)
            previous_feedback=None
            next_refresh=0
            def feedback(value):
                nonlocal previous_feedback,next_refresh
                if time.monotonic()<next_refresh and any(value['demand'].values()):
                    return
                if value!=previous_feedback:
                    send_feedback(path,value,authorize=demand_reader)
                    previous_feedback=value
                    next_refresh=time.monotonic()+dispatch['feedback_interval_seconds']
        with materializers as resolve:
            slots,bindings,reservations=reserve(train,read,anchor=c['policy_ref']['sha256'],
                environment=c['environment_ref']['sha256'],upstream=c['upstream_ref']['sha256'],
                packages=packages,quotas=by_node,geometry=geom,before=before,
                resolve=resolve,distinct_recording_window_packages=packages_per_step if fixed_recordings else None,
                dispatch=dispatch,debt=debt,feedback=None if early else feedback,journal=journal,first_error_width=width if early else None)
    else:
        slots=generation_slots(roster,width,bindings,recordings_by_node=by_node)
    g=dict(schema='finite-package-generation-v1',purpose='fresh_generation',generation=0,scope='mixed_node',
           slots=slots,roster_digest=identity(slots),source_digest=identity(bindings),nodes=c['nodes'],
           run=c['run'],stream=c['stream'],anchor=c['policy_ref']['sha256'],actor_geometry=geom,
           validator=c['validator'],publisher=c['publisher'],fence=c['fence'],
           environment_digest=c['environment_ref']['sha256'],upstream_vector_digest=c['upstream_ref']['sha256'],
           contract=identity([objective,profile]),settings_digest=identity(settings),capture_sources=sessions,
           registered_lanes=sorted({lane for session in c['capture_sessions'].values() for lane in session['lanes']}))
    if pg:
        from recording_identity import add_recording_ref

        if lora_arithmetic is not None:
            g['lora_arithmetic'] = lora_arithmetic
        recording_refs = {}
        for slot in slots:
            for member in slot:
                add_recording_ref(recording_refs, member['recording'],
                                  bindings[member['group']]['recording_ref'])
        read(c['anchor_scorer_ref'])
        verifier=read(c['native_verifier_ref'])
        check(verifier.get('schema')=='omni-native-verifier-release-v1' and verifier.get('code')
              and verifier.get('environment')==c['environment_ref']['sha256'],
              'unregistered native candidate verifier')
        limits=c['completion_tokens_by_node']
        check(set(limits)=={'P','S1','S2','D'} and all(type(v) is int and v>0 for v in limits.values()),
              'direct PG requires per-call completion horizons')
        g.update(supply='teacher_forced',producer_boot=next(iter(sessions.values()))['boot_id'],
            official_recording_refs=recording_refs,
            anchor_scorer=c['anchor_scorer_ref']['sha256'],completion_tokens_by_node=limits,
            native_verifier=c['native_verifier_ref']['sha256'],
            train_cursors_before=reservations[0]['before'],train_cursors_after=reservations[-1]['after'],
            train_reservations=identity(reservations))
    if early:
        g.update(first_error=early,recording_mix=[{n:len(rows) for n,rows in r['selected'].items()}
                                                 for r in reservations])
    elif dispatch:
        g.update(recording_targets=by_node,recording_debt_before=reservations[0]['debt_before'],
                 recording_debt_after=reservations[-1]['debt_after'],
                 recording_mix=[{n:len(rows) for n,rows in r['selected'].items()} for r in reservations])
    if phase_id is not None:
        g.update(sampling_phase=phase_id,recordings_per_node_per_package=by_node)
    if follow:
        g['upstream_policy']=c['policy_ref']['sha256']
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
        expected = {}
        for name, session in c['capture_sessions'].items():
            witness = read(session['endpoint_ref'])
            expected[name] = []
            for lane in session['lanes']:
                receipts = read(witness['lanes'][lane])
                ref = receipts['activation_ref']
                active = read(ref)
                check(receipts['activation_depth'] > 0 and active['policy_version'] == policy['version']
                      and active['weights_ref']['sha256'] == policy['assets'][0]['sha256'],
                      'successor rollout lane does not bind the applied adapter')
                expected[name].append(dict(activation_sha256=ref['sha256'], adapter_id=active['adapter_id'],
                    policy_version=active['policy_version'], adapter_sha256=active['weights_ref']['sha256']))
        g['sampling_activations'] = expected
    # Authenticate the immutable input environment, not just the notification digest.
    read(c['environment_ref']); read(c['upstream_ref'])
    flow=Flow(g)
    StreamCursor(flow,settings,tail=c['tail'])
    if pg:
        from finite_actor import objective_mode
        check(objective_mode(profile['loss_mix'])=='finite_policy_gradient','wrong direct PG loss profile')
        return g, bindings, reservations
    bind_capture_generation(g,bindings)
    # Check *reserved* source addresses and geometry; no responses, tokenizer, or model access.
    NativeProducer(flow,bindings,{name:Path('.') for name in sessions},profile,objective,None)
    # Admission cannot assume that independently sampled complete actions will
    # coincide. A state must stay within one microbatch even if all G differ.
    check_capacity_slots(slots,bindings,geom)
    return g


def resolve_pg_plan(config, placement, role, wait, *, lora_arithmetic=None):
    from pg_producer import UnresolvedTrainRoute

    deadline = None
    while True:
        try:
            from package_read_access import reader_access
            return plan(config, lora_arithmetic=lora_arithmetic, persist_mix=True,
                        demand_reader=reader_access(role.get('reader_uid')))
        except UnresolvedTrainRoute as pending:
            if not wait:
                raise
            if deadline is None:
                idle = placement.get('wait_seconds', role.get('idle_seconds'))
                poll = placement.get('poll_seconds', role.get('poll_seconds'))
                check(all(type(n) in (int, float) and math.isfinite(n) for n in (poll, idle))
                      and 0 < poll <= idle, 'invalid TRAIN evidence wait lifetime')
                deadline = time.monotonic() + idle
            remaining = min(deadline - time.monotonic(), role['deadline_epoch'] - time.time())
            if remaining <= 0:
                raise TimeoutError(str(pending)) from pending
            time.sleep(min(remaining, poll))


def register(experiment,provenance,*,wait_for_prepare=False):
    placement=experiment.get('capture_placement')
    output=experiment.get('rollout_output')
    c=experiment['producer_plan'] if experiment['schema']=='finite-experiment-v1' else experiment
    if c.get('supply')=='teacher_forced':
        from prepare_finite_kit import experiment_training_image
        check(experiment_training_image(experiment) is not None,
              'direct PG registration requires the unified experiment configuration')
        if experiment.get('anchor_handoff'):
            from prepare_finite_kit import check_pg_experiment_bindings
            check_pg_experiment_bindings(experiment, check_lifetimes=not
                                         (Path(c['output_root'])/'REGISTERED.json').is_file())
    out=Path(c['output_root'])
    require_local(out,c['budget_bytes'])
    generation=out/'GENERATION.json'
    registered=out/'REGISTERED.json'
    if experiment['schema'] == 'finite-experiment-v1' and not registered.is_file():
        from package_read_access import configured_archive_reader
        configured_archive_reader(experiment)
    original_plan=identity(c)
    if c.get('supply')=='teacher_forced':
        from package_read_access import reader_access
        boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        check(placement is not None and placement['producer_boot']==boot
              and (placement['registration_root'],placement['run'],placement['stream'])==(str(out),c['run'],c['stream'])
              and all(s['boot_id']==boot for s in c['capture_sessions'].values()),
              'direct PG registration must originate on its configured producer')
        authorize=reader_access(experiment['roles']['producer'].get('reader_uid'))
        pending_path = out / 'TRAIN-REGISTRATION-PENDING.json'
        check(all(p==p.resolve() for p in (registered,generation,out/'SOURCE-BINDINGS.json',
                  out/'TRAIN-RESERVATIONS.json',out/'PLAN-PROVENANCE.json',pending_path)),
              'redirected teacher-forced registration')
        if registered.is_file():
            g=read_file(generation)
            check(read_file(registered)==dict(plan=original_plan,generation=identity(g),provenance=provenance,
                                             capture_admissions={})
                  and g['source_digest']==identity(read_file(out/'SOURCE-BINDINGS.json'))
                  and g['train_reservations']==identity(read_file(out/'TRAIN-RESERVATIONS.json')),
                  'cannot replace original TRAIN reservations')
            return identity(g)
        if pending_path.is_file():
            pending = read_file(pending_path)
            check(pending['plan'] == original_plan and pending['provenance'] == provenance,
                  'interrupted TRAIN registration belongs to another plan')
            g, bindings, reservations = (pending[key] for key in ('generation', 'bindings', 'reservations'))
            check(g['source_digest'] == identity(bindings) and g['train_reservations'] == identity(reservations),
                  'interrupted TRAIN registration content changed')
        else:
            token_limit=c['actor_geometry'].get('padded_tokens_per_rank')
            check(type(token_limit) is int and token_limit>0,
                  'new direct PG registration requires actor_geometry.padded_tokens_per_rank')
            g, bindings, reservations = resolve_pg_plan(
                c, placement, experiment['roles']['producer'], wait_for_prepare,
                lora_arithmetic=experiment.get('lora_arithmetic'))
            # Seal the chosen witnesses before publishing multiple files. A later
            # arrival must not select a different route during partial recovery.
            put(pending_path, dict(plan=original_plan, provenance=provenance,
                                   generation=g, bindings=bindings, reservations=reservations))
        put(out/'SOURCE-BINDINGS.json',bindings,authorize=authorize)
        put(out/'TRAIN-RESERVATIONS.json',reservations,authorize=authorize)
        put(out/'PLAN-PROVENANCE.json',provenance)
        put(generation,g,authorize=authorize)
        put(registered,dict(plan=original_plan,generation=identity(g),provenance=provenance,
                            capture_admissions={}),authorize=authorize)
        pending_path.unlink(missing_ok=True)
        syncdir(out)
        return identity(g)
    derived='bindings_ref' not in c and 'roster_ref' not in c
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
        if derived:receipt['capture_admissions']=capture_admissions(c,out,output=output)
        check(read_file(registered)==receipt and
              (not derived or identity(read_file(out/'SOURCE-BINDINGS.json'))==g['source_digest']),
              'cannot replace original registered generation')
        return identity(g)
    reserved=reserved_inputs(c['capture_sessions'],c['policy_ref']) if derived else None
    admissions=capture_admissions(c,out,output=output) if derived else None
    g=plan(c,reserved=reserved)
    from package_read_access import reader_access
    role=experiment.get('roles',{}).get('producer',{})
    authorize=reader_access(role.get('reader_uid'))
    if derived:
        put(out/'SOURCE-ROSTER.json',reserved[0])
        put(out/'SOURCE-BINDINGS.json',reserved[1],authorize=authorize)
    put(out/'PLAN-PROVENANCE.json',provenance)
    put(out/'GENERATION.json',g,authorize=authorize)
    receipt=dict(plan=original_plan,generation=identity(g),provenance=provenance)
    if derived:receipt['capture_admissions']=admissions
    put(out/'REGISTERED.json',receipt,authorize=authorize)
    return identity(g)


if __name__=='__main__':
    from multimodal_jev.local_config import load_config
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--experiment',type=Path,required=True)
    p.add_argument('--site',type=Path,required=True)
    a=p.parse_args(); c,provenance=load_config(a.experiment,a.site)
    print(register(c,provenance))
