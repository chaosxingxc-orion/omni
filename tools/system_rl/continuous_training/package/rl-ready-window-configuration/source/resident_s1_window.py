"""Generate a prepared S1 TRAIN window inside the live FSDP worker."""
from pathlib import Path


def produce(worker,adapted,spec,command,hot,rank,world,live,sealed):
    from dependencies import require,load
    from run_package import read,pin,write
    from actor_local_rollout import text_eos_ids
    from resident import agree,collectively
    from bounded_actor_step import actor_batch_geometry,generation_sources
    from resident_s1_result import generate_recording
    sealed('capture_stage.py')
    from capture_stage import generation_result
    from policy_identity import digest as policy_digest
    last_ref,prior=live
    require(command['checkpoint_sha256']==last_ref['sha256'],'stale resident rollout owner')
    sealed('actor_local_rollout.py');sealed('resident_s1_result.py')
    ref=command['pending_capture_ref'];native=read(ref);pending=read(native['pending_capture_ref'])
    config=read(pending['input_ref']);root=Path(pending['cohort_root'])
    # The actor writes only into this run's writable local hot mount.
    require(root.resolve()==root and root.is_relative_to(hot.resolve()) and
            pin(root/'INPUT.json')==pending['input_ref'] and pin(root/'NATIVE.pending.disabled.json')==ref,
            'resident generation outside its owned, prepared hot cohort')
    plan=read(root/'SELECTED.json');clock=read(root/'RESERVED-CLOCK.json')
    policy=config['policy'];current=read(policy['current_ref']);learning=read(config['learning_config_ref'])
    version=(prior['version'] if prior.get('kind')=='branch_initial' else
             'checkpoint-sha256:'+prior['ranks'][0]['files']['lora_adapter/adapter_model.safetensors'])
    require(plan.get('sampled_window_ref')==config['sampled_window_ref'] and policy.get('formal_sampled')
            and policy.get('rollout_backend')=='resident_hf' and plan['draws'] and current['version']==version and
            current['step']==clock['successful_optimizer_steps']==prior['step'] and
            learning['kernel']['current_policy_vector']==learning['kernel']['behavior_policy_vector']==
            dict.fromkeys(('P','S1','S2','D'),version),'stale or unbound S1 policy/window')
    owner=dict(backend='resident_hf',policy_version=version,step=prior['step'],
               checkpoint_sha256=last_ref['sha256'],clock_sha256=policy_digest(clock),
               run_id=command['run_id'],sequence=command['sequence'],boot_id=spec['boot_id'])
    agree(owner)
    groups=plan['draws'];G=learning['kernel']['G']
    require(groups and G>0 and len({d['draw_index'] for d in groups})==len(groups)
            and len({d['group_id'] for d in groups})==len(groups),'invalid FSDP recording roster')
    def reserve():
        if rank==0:
            path=root/'RESIDENT-GENERATION-INTENT.json'
            require(not path.exists() and not (root/'GENERATION-CLOSED.json').exists() and
                    not any((root/'groups').glob('*/GENERATED.json')),
                    'reconcile existing resident generation before issuing new actions')
            write(path,dict(owner=owner,window=pin(root/'SELECTED.json')))
    collectively(reserve)
    with generation_sources(spec) as runtime:
        from fresh_adapter import scope
        with scope(),actor_batch_geometry(adapted,spec['actor_batch']['arithmetic']):
            from fresh_material import node_screen_packet
            from s1_reply_parser import make_parser
            from cohort_io import BASE
            from official import sources,annotation
            cap=load(runtime['capture_source'],'resident_capture')
            proto=load(sealed('capture_protocol.py'),'resident_draw_protocol')
            cfg=config['capture'];profile=read(cfg['profile_ref'])
            node=config['sampling']['node']
            parse=make_parser(cfg['screened_s1_parser_refs'],node=node)
            cache=cap.PreparedPacketCache(worker.processor,runtime['prepared_cache_bytes'])
            eos=collectively(lambda:text_eos_ids(adapted.get_base_model(),worker.tokenizer))
            mapping=read(read(root/'CONSUMER.json')['recording_map_ref'])
            origins={r['recording_ref_id']:r for r in mapping['records']}
            with sources(config) as (official,_):
                verify=command['sequence']==0 and spec['generation'].get('first_window_same_action') is True
                items=[];observed=[]
                for offset in range(0,len(groups),world):
                    owned=offset+rank<len(groups)
                    d=groups[offset+rank if owned else offset]

                    def prepare():
                        rec=d['record'];gold=annotation(d,official);origin=origins[rec['recording_ref_id']]
                        snap=clock['groups'][d['group_id']]['snapshot']
                        packet=node_screen_packet(d,snap,gold,origin)
                        require(packet['stage']==node and snap['target_nodes']==[node],'unexpected resident slot target')
                        packets=[proto.resident_draw_packet(packet,profile,d,i,cfg['seed'],plan['version'],spec['boot_id'])
                                 for i in range(G)]
                        gd=root/'groups'/str(d['draw_index'])
                        assets=cap.wire_assets(packets[0],origin,gd) if owned else None
                        return gd,packets,cache.prepare(packets[0]),gold,assets
                    gd,packets,prepared,gold,assets=collectively(prepare)
                    def bound(value):
                        agree(value);return value
                    if not owned:
                        # Match every FSDP forward with the donor input. Its local generator is
                        # independent and discarded; publish no packets, actions or charge.
                        from actor_local_rollout import sample_wire_group
                        sample_wire_group(worker,adapted,prepared,packets,eos_ids=eos,agree_limits=bound)
                        group=None
                    else:
                        group=generate_recording(worker,adapted,packets,prepared,eos_ids=eos,agree_limits=bound,
                           actor_receipt=dict(owner,query_draw_id=d['query_draw_id']),policy=policy,
                           parse=parse,annotation=gold,assets=assets,normalize=cap.normalized)
                    if verify:
                        from validate_npu import inputs_for
                        dev=next(worker.actor.actor_module.parameters()).device
                        for episode in group['episodes']:
                            call,=episode['calls']
                            items.append(inputs_for(prepared,call['token_ids'],adapted,dev))
                            observed.append(call['behavior_logprobs'])
                    collectively(lambda:write(gd/'GENERATED.json',group) if owned else None)
                if verify:
                    import math,torch
                    import torch.distributed as dist
                    from actor_local_rollout import sampling_mode
                    from reference_batch import collate
                    from bounded_actor_step import compact_scores
                    micro=spec['actor_batch']['microbatch_per_card']
                    require(len(items)==micro and len(items)*world==len(groups)*G,'alignment needs a full configured microbatch per rank')
                    with sampling_mode(worker.actor.actor_module):
                        actual=compact_scores(worker.actor,collate(items,worker.tokenizer.pad_token_id)).float().cpu()
                    diffs=[abs(a-b) for row,old in zip(actual,observed,strict=True)
                           for a,b in zip(row[:len(old)].tolist(),old,strict=True)]
                    local=max(diffs) if diffs and all(map(math.isfinite,diffs)) else float('inf')
                    values=[None]*world;dist.all_gather_object(values,local)
                    require(max(values)<=spec['generation']['same_action_max_abs'],'first-window same-action difference: '+str(values))
                    collectively(lambda:write(root/'SAME-ACTION.json',dict(max_abs=max(values),by_rank=values,
                          actor_batch=spec['actor_batch'],owner=owner,groups=len(groups),node=node)) if rank==0 else None)

            collectively(lambda:cap.close_generation(root,plan) if rank==0 else None)
    result=collectively(lambda:generation_result(root,None) if rank==0 else None)
    import torch.distributed as dist
    refs=[result['generation_inventory_ref'] if rank==0 else None]
    dist.broadcast_object_list(refs,src=0)
    return refs[0]
