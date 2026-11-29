"""Derive each formal resident command from the locked population and previous live close."""
from pathlib import Path


def recovered_command(spec,seq,last_closed,last_ref,prior):
    """Consume a sealed unspent first window; never issue a generation request."""
    from run_package import read,pin
    from dependencies import require
    from policy_identity import digest
    g=spec['generation'];rec=g['closed_first_window'];w=Path(rec['window']);inv=read(rec['inventory'])
    require(seq==0 and prior.get('kind')=='branch_initial' and prior['step']==0 and inv['closed'] is True
            and Path(inv['cohort_root'])==w/'cohort','wrong recovery boundary')
    files=inv['files']
    selected=read(files['SELECTED.json']); owner=read(files['RESIDENT-GENERATION-INTENT.json'])
    cfg=read(files['INPUT.json']);clock=read(files['RESERVED-CLOCK.json'])
    ds=read(g['dataset_ref']);width=ds['specification']['queries_per_cohort']
    view=read(selected['sampled_window_ref']); rows=read(ds['selected_ref'])['draws'][:width]
    template=read(g['input_template_ref']); learning=read(template['learning_config_ref'])
    require(read(cfg['learning_config_ref'])==learning,'recovered first window changed its learning configuration')
    expected_clock=dict(prior['clock'],config_version=learning['version'],config_sha256=digest(learning))
    require(view['dataset_ref']==g['dataset_ref'] and view['screen_ref']==ds['screen_ref']
            and (view['start'],view['end'])==(0,width) and selected['sampled_window_ref']==cfg['sampled_window_ref']
            and read(cfg['clock_state_ref'])==expected_clock and cfg['policy']==selected['policy']
            and cfg['policy']['current_ref']==g['initial_policy_ref']
            and cfg['policy']['reference_ref']==template['policy']['reference_ref']
            and owner['window']==files['SELECTED.json'] and owner['owner']==dict(backend='resident_hf',
            policy_version=prior['version'],step=0,checkpoint_sha256=last_ref['sha256'],clock_sha256=digest(clock),
            run_id=w.parents[2].name,sequence=0,boot_id=spec['boot_id']),'recovery dataset, Clock or policy changed')
    require(read(inv['generation_closed_ref'])['groups']==selected['group_ids'] and len(rows)==width
            and len(selected['draws'])==width,'incomplete recovery window')
    for d,r in zip(selected['draws'],rows,strict=True):
        group=read(files['groups/'+str(d['draw_index'])+'/GENERATED.json'])
        require(d['recording_origin_ref']==r['recording_origin_ref'] and d['record']==read(r['record_ref'])
                and group['group_id']==d['group_id'] and group['policy']==cfg['policy']
                and len(group['episodes'])==g['episodes_per_recording'],'recovered recording or action roster changed')
        for episode in group['episodes']:
            call,=episode['calls']
            require(call['envelope']['actor']==dict(owner['owner'],query_draw_id=d['query_draw_id'])
                    and call['envelope']['token_sha256']==digest(call['token_ids'])
                    and call['envelope']['behavior_logprobs_sha256']==digest(call['behavior_logprobs']),
                    'changed recovered actions or behavior policy')
    return dict(action='update',run_id=spec['continuous_actor']['run_id'],sequence=seq,
                previous_close_sha256=last_closed['sha256'],checkpoint_sha256=last_ref['sha256'],
                pending_capture_ref=files['NATIVE.pending.disabled.json'],generation_inventory_ref=rec['inventory'])


def next_window(spec,hot,seq,last_closed,last_ref,prior,policy_ref,zero_refs):
    from run_package import write,read,pin
    from dependencies import require
    from policy_identity import digest
    from bounded_actor_step import verified_zero_clock,generation_sources
    from resident_policy_binding import live_policy
    from recording_inputs import window_mapping
    g=spec['generation'];dataset=read(g['dataset_ref']);width=dataset['specification']['queries_per_cohort']
    start=g.get('start_recording',0)+seq*width
    command=dict(run_id=spec['continuous_actor']['run_id'],sequence=seq,previous_close_sha256=last_closed['sha256'])
    if seq==(dataset['count']-g.get('start_recording',0)+width-1)//width:
        return dict(command,action='end')
    width=min(width,dataset['count']-start)
    require(0<=start and width>0,'sampled population or cursor changed')
    root=hot/'windows'/f'{seq:06d}';cohort=root/'cohort'
    config=read(g['input_template_ref'])
    require(config['sampling']==dataset['sampling'] and config['screen_ref']==dataset['screen_ref'],'different preparation template')
    policy=read(policy_ref);version=policy['version'];step=prior['step']
    actual=(prior['version'] if prior.get('kind')=='branch_initial' else
            'checkpoint-sha256:'+prior['ranks'][0]['files']['lora_adapter/adapter_model.safetensors'])
    require(actual==version and policy['step']==step,'window uses a stale policy')
    config['policy']=dict(current_ref=policy_ref,reference_ref=config['policy']['reference_ref'],
                          formal_sampled=True,rollout_backend='resident_hf')
    learning=read(config['learning_config_ref']);kernel=learning['kernel']
    if set(kernel['current_policy_vector'].values())!={version}:
        learning['version']=g['learning_version_prefix']+'@'+version
        kernel['behavior_policy_vector']=kernel['current_policy_vector']=dict.fromkeys(kernel['current_policy_vector'],version)
    clock=prior['clock']
    for ref in zero_refs:clock=verified_zero_clock(clock,read(ref),last_ref['sha256'])
    clock=dict(clock,config_version=learning['version'],config_sha256=digest(learning))
    win=dict(schema='reference-query-window-v1',dataset_ref=g['dataset_ref'],screen_ref=dataset['screen_ref'],
             start=start,end=start+width)
    config['sampled_window_ref']=write(root/'WINDOW.json',win)
    selection=read(dataset['selected_ref'])
    config['clock_state_ref']=write(root/'CLOCK.json',clock)
    config['learning_config_ref']=write(root/'LEARNING.json',learning)
    consumer=read(config['consumer_config_ref'])
    consumer.update(recording_map_ref=window_mapping(selection['draws'][start:start+width],root/'recordings',dataset_ref=g['dataset_ref']),
                    learning_config_ref=config['learning_config_ref'],clock_state_ref=config['clock_state_ref'])
    config['consumer_config_ref']=write(root/'CONSUMER-INPUT.json',consumer)
    config.update(output_root=str(cohort),cohort_id=command['run_id']+':'+str(seq))
    config['native']=dict(config['native'],attempt_id=config['cohort_id'])
    config['native'].pop('policy_config_migration_ref',None)
    config['capture']['seed']=int(digest(dict(seed=g['root_seed'],sequence=seq+g.get('seed_sequence_offset',0)))[:15],16)
    config['capture']['screened_s1_parser_refs']=g['screened_s1_parser_refs']
    official=read(g['official_source_config_ref'])
    official['index_cache_root']=spec['capture_mounts']['logical_roots']['index']
    config['capture']['official_source_config_ref']=write(root/'LOCAL-OFFICIAL.json',official)
    with generation_sources(spec) as runtime:
        from fresh_adapter import scope
        with scope(cohort_source=runtime['cohort_source']) as original,live_policy(dict(version=actual,step=step,checkpoint_ref=last_ref,model=g['model']['name'],node=config['sampling']['node'])):
            from cohort_io import HERE
            source_root=Path(spec['capture_mounts']['logical_roots']['cold'])
            # The copied parent pins retain their original logical paths. Verify
            # the actual pinned bytes in the sealed tree, once per actor boot.
            def verify_local_parents():
                for path,ref in read(HERE/'PARENT-PINS.json').items():
                    rel=Path(path).relative_to(source_root)
                    require('..' not in rel.parts,'parent source escapes tree')
                    observed=pin(HERE.parent/rel)
                    require(observed['sha256']==ref['sha256'],'changed parent: '+str(rel))
            original.verify_parents=verify_local_parents
            original.prepare(config,cohort)
    return dict(command,action='update',checkpoint_sha256=last_ref['sha256'],pending_capture_ref=pin(cohort/'NATIVE.pending.disabled.json'))
