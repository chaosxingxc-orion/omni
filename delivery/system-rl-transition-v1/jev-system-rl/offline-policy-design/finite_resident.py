"""Consume ready packages on one already constructed native worker. No rollout service or re-launch."""
import json
import time
from pathlib import Path

from finite_actor import ActorEvents,objective_mode,update_package
from finite_groups import identity
from package_flow import Flow
from package_inputs import pack_states
from reward_kernel import check
from stream_cursor import StreamCursor

MEMBERS=('local_diagnostic.py','finite_initial.py','finite_transition.py','finite_resident.py','finite_actor.py','finite_groups.py','package_flow.py','package_inputs.py','pg_paths.py',
         'reward_kernel.py','recording_dispatch.py','stream_cursor.py','events.py')
NATIVE_MEMBERS=('actor_arithmetic.py','bounded_actor_step.py','policy_identity.py','lora_row_precision.py',
                'retained_attention_candidate.py','retained_expert_candidate.py','retained_router_candidate.py',
                'retained_kv_candidate.py','BASE-ASSETS.json')


def registered_row_geometry(flow, spec, settings):
    geometry = flow.g['actor_geometry']
    keys = {'world', 'micro', 'accumulation'}
    check(set(geometry) in (keys, keys | {'padded_tokens_per_rank'})
          and all(type(value) is int and value > 0 for value in geometry.values()),
          'invalid registered actor geometry')
    registered = {key: geometry[key] for key in ('world', 'micro', 'accumulation')}
    retained = dict(world=len(spec['devices']), micro=spec['actor_batch']['microbatch_per_card'],
                    accumulation=spec['actor_batch'].get('gradient_accumulation_steps', 1))
    if 'recording_micro_batch_size' in settings['consume']:
        check(flow.g.get('supply') == 'teacher_forced' and registered['world'] == retained['world']
              and registered['micro'] <= retained['micro']
              and 'padded_tokens_per_rank' in geometry,
              'fixed recording batches require registered token and device budgets within the retained microbatch limit')
    else:
        check(registered == retained, 'producer and trainer geometry differ')
    return registered


def configuration(spec,read,*,host_bundle=None):
    f=spec['finite_stream'];owner=spec['continuous_actor']
    from actor_arithmetic import PROFILES
    qualified_image = read(f['runtime_ref'])['training']['image_id']
    runtime_parent = f.get('training_image_parent')
    flow = Flow(read(f['generation_ref']))
    image_matches = (qualified_image == spec['image'] if runtime_parent is None else
                     flow.g.get('supply') == 'teacher_forced' and
                     qualified_image == runtime_parent and runtime_parent != spec['image'])
    check(spec['training']['actor_arithmetic_profile']==PROFILES.get(len(spec['devices']))
          and spec['training'].get('checkpoint_storage_mode')=='lora_training_state'
          and image_matches,'unqualified arithmetic, image or recovery')
    check(owner['protocol']=='finite-package-resident-v1' and spec['formal_sampled'] is True and
          spec['deterministic_backward'] is True and spec['training_memory_gib']>1024 and
          not {'generation','accepted_fields'}&spec.keys() and owner['max_idle_seconds']>=owner['poll_seconds']>0
          and spec['training']['world_size']==len(spec['devices'])==8,'incompatible resident owner')
    settings=read(f['settings_ref']);phase,=[p for p in read(f['curriculum_ref'])['phases'] if p['id']==f['phase']]
    profile=read(f['profile_ref']);objective=read(f['objective_ref'])
    check(profile.get('loss_compute_backend') in ('device_fp32','cpu_fp64'),
          'finite-loss arithmetic backend must be explicitly configured')
    check(flow.g['contract']==identity([objective,profile]) and flow.g['scope']=='mixed_node'
          and set(flow.g['nodes'])==set(phase['nodes'])<=set(('P','S1','S2','D','system'))
          and flow.g['run']==owner['run_id'] and (flow.g['generation']==0 or 'anchor_score_only' in f)
          and set(phase['node_loss_weights'])==set(phase['nodes']),'unqualified phase, policy lineage or generation')
    check((objective_mode(profile['loss_mix'])=='finite_policy_gradient')==(flow.g.get('supply')=='teacher_forced'),
          'configured objective and registered source mode disagree')
    registered_row_geometry(flow, spec, settings)
    registered_limit = flow.g['actor_geometry'].get('padded_tokens_per_rank')
    token_limit = f.get('padded_tokens_per_rank')
    check((registered_limit is None or token_limit == registered_limit) and
          (token_limit is None or flow.g.get('supply') == 'teacher_forced' and
           type(token_limit) is int and token_limit > 0), 'training token budget differs from registration')
    StreamCursor(flow,settings,tail=f['tail'])
    from finite_transition import curriculum_phase
    scheduled = curriculum_phase(flow, settings, step=flow.g.get('predecessor',{}).get('successful_optimizer_steps',0))
    check(scheduled is None or scheduled == phase, 'staged training phase differs from the sampling schedule')
    archive=Path(f['archive_root']);shared=Path(spec['shared_root'])
    diagnostic=flow.g.get('purpose')=='historical_offline_diagnostic'
    if diagnostic:
        from local_diagnostic import validate
        check('restore_checkpoint' not in spec and f.get('transport')=='local_diagnostic' and
              str(archive)=='/sealed/local-package','local replay cannot resume or use a shared source')
        archive=(host_bundle or Path('/sealed'))/'local-package'
        validate(flow,archive,archive.parent,host=host_bundle is not None)
    else:
        check(flow.g.get('purpose')=='fresh_generation' and flow.g.get('capture_sources') and
              'source_inventory_sha256' not in flow.g and f.get('transport')=='shared_archive' and archive.is_absolute() and
              archive==archive.resolve() and archive.is_relative_to(shared.resolve()) and archive!=shared and
              archive.is_dir(),'consumer archive outside read-only shared mount')
    limit=settings['packaging'].get('generations_in_run',1)
    check(type(limit) is int and limit>=1 and (not diagnostic or limit==1),'invalid number of generations')
    boundary_worker = settings['consume'].get('boundary_worker')
    if boundary_worker is not None:
        check(boundary_worker in ('resident', 'yield_for_scoring')
              and (boundary_worker != 'yield_for_scoring' or
                   (not diagnostic and flow.g.get('supply')=='teacher_forced' and limit > 1)),
              'invalid worker placement at the policy boundary')
    contract=dict(schema='finite-package-optimizer-v1',lineage=spec['lineage'],generation=flow.key,generations_in_run=limit,
        purpose=flow.g['purpose'],anchor=flow.g['anchor'],environment=flow.g['environment_digest'],
        publication_norm_atol=spec['publication_norm_atol'],
        lora_arithmetic=dict(geometry=spec['lora_row_geometry'],source_sha256=spec['files']['lora_row_precision.py']),
        objective=flow.g['contract'],phase=phase,training=spec['training'],image=spec['image'],
        base=spec['files']['BASE-ASSETS.json'],devices=spec['devices'],actor_batch=spec['actor_batch'],
        geometry=spec['lora_row_geometry'],source_pins=spec['source_pins'],runtime=f['runtime_ref']['sha256'],
        exact_sources={k:spec['files'][k] for k in MEMBERS+NATIVE_MEMBERS},
        pacing=[settings['packaging']['packages_per_policy_release'],settings['consume']['recovery_checkpoint_every_packages'],f['tail']])
    if token_limit is not None:
        contract['padded_tokens_per_rank'] = token_limit
    if 'packages_per_optimizer_step' in settings['consume']:
        contract['packages_per_optimizer_step'] = settings['consume']['packages_per_optimizer_step']
    if 'recording_micro_batch_size' in settings['consume']:
        contract['recording_micro_batch_size'] = settings['consume']['recording_micro_batch_size']
    if boundary_worker is not None:
        contract['boundary_worker'] = boundary_worker
    return flow,archive,settings,phase,profile,contract


def close_shared_boundary(area, folder, ref, peers, closure, *, terminal, anchor, boot, run_id, read, pin, write, seal):
    """All ranks have committed. Publish immutable metadata and the existing archive-reader projection."""
    ck=read(ref)
    members=[ref,pin(area/'OBSERVATION.json'),*peers]
    shards={}
    for row in ck['ranks']:
        for name,digest in row['files'].items():
            path=folder/name
            check(path==path.resolve() and path.is_relative_to(folder) and path.is_file(),'unsafe shard path')
            item=dict(path=str(path),bytes=path.stat().st_size,sha256=digest)
            check(shards.setdefault(name,item)==item,'conflicting shard claims')
    members.extend(shards.values())
    proposal=None
    if terminal:
        policy=seal(ref,area/'candidate',fresh_commit=True)
        doc=read(policy)
        proposal=write(area/'CANDIDATE.json',dict(generation=closure["generation"],expected_parent=anchor,
            clock=closure["clock"],checkpoint_ref=ref,policy_ref=policy,active_policy_unchanged=True))
        members.extend((policy,doc['publication_ref'],doc['asset_manifest_ref'],proposal))
    returned=write(area/'RETURN.json',dict(schema='finite-package-return-v1',clock=closure["clock"],
        generation=closure["generation"],full_checkpoint=True,checkpoint_ref=ref,candidate_ref=proposal))
    write(area/'CLOSED.json',dict(closure,schema='formal-resident-command-v1',immutable=True,
        sequence=closure.get('sequence',closure['through']),run_id=run_id,source_boot=boot,rank_live_refs=peers,
        result_ref=pin(area/'OBSERVATION.json'),projected_members=members,return_ref=returned))
    return proposal


def read_macro_states(flow,archive,ordinals,manifests):
    """Read each admitted payload once, sharing identical audio across packages."""
    states=[];audio={}
    for n,manifest in zip(ordinals,manifests,strict=True):
        with flow.archive_payload(archive,n,manifest).open('rb') as stream:
            rows=[json.loads(line) for line in stream]
        check([(s['group'],s['node'],s['recording']) for s in rows]==
              [(s['group'],s.get('node',flow.g['scope']),s['recording']) for s in flow.slot(n)]
              and len(rows)==manifest['states'],'package states differ from the ordered roster')
        for state in rows:
            model=state['model_input']; key=model['audio']
            if 'audio_blob' in model:
                blob=model['audio_blob']
                if key in audio:
                    check(audio[key]==blob,'conflicting audio feature payload across packages')
                    del model['audio_blob']
                else:
                    audio[key]=blob
        states.extend(rows)
    return states


def serve(worker,adapted,spec,hot,rank,world,sealed):
    import torch.distributed as dist
    from dependencies import upstream,load
    from resident import collectively,agree
    from run_package import read,pin,write
    from storage import storage
    from bounded_actor_step import actor_batch_geometry,compact_scores
    from checkpoint import save,restore
    from types import SimpleNamespace
    hot=Path(hot);ex=hot/'resident'
    def capacity():
        storage.check_paths({'finite_consumer':hot},min_free_bytes=20*1024**3+spec['storage_budget_bytes'],min_free_fraction=.1)
    f=spec['finite_stream'];owner=spec['continuous_actor']
    flow,archive,settings,phase,profile,contract=collectively(lambda:configuration(spec,read))
    agree(contract)
    runtime=read(f['runtime_ref'])['training']
    # configuration() already compares the selected image or its staged,
    # Docker-verified parent to the qualified runtime. The worker uses the
    # immutable spec image; the runtime contributes the actor math identity.
    geometry = registered_row_geometry(flow, spec, settings)
    native=dict(actor_sha256=runtime['actor_sha256'],forward_api=runtime['forward_api'],
        micro=geometry['micro'],accumulation=geometry['accumulation'],
        lora_dropout=spec['training']['lora_dropout'])
    # Load the staged actor seam explicitly, never an older module cached by the worker.
    collectively(lambda:load(sealed('events.py'),'events'))
    if 'anchor_score_only' in f:
        for name in ('pg_anchor_scores.py','pg_producer.py','train_sources.py','reference_batch.py'):
            collectively(lambda:sealed(name))
        if 'fitted_policy' in f['anchor_score_only']:
            collectively(lambda:sealed('pg_scoring_policy.py'))
        from pg_anchor_scores import serve_anchor
        return serve_anchor(worker,adapted,spec,f['anchor_score_only'],flow,hot,rank)
    def make_snapshot(phase):
        return dict(target_nodes=phase['nodes'],
                    trainable_mask={n:n in phase['nodes'] or 'system' in phase['nodes'] for n in ('P','S1','S2','D')},
                    auxiliary_coefficients=dict.fromkeys(upstream().TERMS,0.))
    boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    check(boot==spec['boot_id'] and world==spec['training']['world_size'],'wrong owner boot or topology')
    def own():
        capacity()
        if rank==0:
            ex.mkdir(exist_ok=False)
            write(ex/'OWNER.json',dict(generation=flow.key,run_id=owner['run_id'],boot=boot,contract=identity(contract)))
    last_checkpoint=None
    restored_generation=None
    if 'restore_checkpoint' in spec:
        cp=Path('/prior-checkpoint')
        mounted=pin(cp/'COMMITTED.json')
        check(mounted['sha256']==spec['restore_checkpoint']['sha256'],'wrong mounted checkpoint')
        last_checkpoint=dict(mounted,path=str(Path(spec['restore_checkpoint']['directory'])/'COMMITTED.json'))
        from finite_transition import checkpoint_context
        flow,contract,cursor=collectively(lambda:checkpoint_context(flow,contract,settings,archive,read(cp/'COMMITTED.json')))
        restored_generation=flow.key
        rec,_=restore(worker,cp,contract)
        check(rec['step']==spec['continuation']['prior_step']==rec['clock']['successful_optimizer_steps'],'wrong restored step')
        # finite_launch.validate_restore already authenticated the complete immutable
        # package prefix against this checkpoint before container creation. The shared
        # archive is mounted read-only and every package is still admitted by its pinned
        # manifest/proof as the cursor reaches it; rescanning the same prefix here adds
        # I/O without strengthening the trust boundary.
    else:
        from actor_start import open_start
        ref,_=collectively(lambda:open_start(worker,spec))
        # Host preflight verified the exact branch/serving publication before mounting
        # the individual immutable files. open_start loaded this very branch and adapter.
        check(ref==spec['initial_actor']['branch_ref'],'runtime opened a different initial branch')
        cursor=StreamCursor(flow,settings,tail=f['tail'])
    phase = contract['phase']
    snapshot = make_snapshot(phase)
    collectively(own)
    agree(cursor.state)
    import torch
    torch.use_deterministic_algorithms(True,warn_only=False)
    check(torch.are_deterministic_algorithms_enabled(),'strict deterministic control not applied')
    worker.actor.actor_module.train()
    collectively(lambda:write(ex/'READY.json',dict(clock=cursor.state,generation=flow.key)) if rank==0 else None)
    context_limit=adapted.get_base_model().config.text_config.max_position_embeddings
    candidate=None
    held=None
    while True:
        if cursor.state['through']+1==cursor.size:
            if flow.g['generation']+1>=contract['generations_in_run'] or cursor.state['successful_optimizer_steps']==cursor.offset:
                break
            if contract.get('boundary_worker')=='yield_for_scoring' and restored_generation!=flow.key:
                check(last_checkpoint is not None and candidate is not None,
                      'cannot release training devices without a committed policy boundary')
                collectively(lambda:write(ex/'END.json',dict(
                    schema='finite-boundary-yield-v1',status='waiting_for_policy_boundary',
                    clock=cursor.state,recovery=last_checkpoint,candidate_ref=candidate,
                    sequence=cursor.first+cursor.size-1,
                    active_policy_unchanged=True)) if rank==0 else None)
                return
            from finite_transition import advance
            start=time.monotonic()
            while True:
                def applied():
                    if rank:return
                    path=archive/flow.key/'NEXT.json'
                    check(path==path.resolve(),'redirected generation transition')
                    check(time.monotonic()-start<owner['max_idle_seconds'] and time.time()<owner['deadline_epoch'],
                          'no accepted generation transition; keep terminal checkpoint')
                    return json.loads(path.read_bytes()) if path.is_file() else None
                msg=[collectively(applied)]
                dist.broadcast_object_list(msg,src=0)
                if msg[0] is not None:break
                time.sleep(owner['poll_seconds'])
            if msg[0]['schema']=='archived-held-generation-v1':
                check(msg[0]['parent']==flow.key and msg[0]['checkpoint']==last_checkpoint['sha256'],
                      'hold decision does not refer to the pending boundary')
                held=msg[0]['decision_ref']
                break
            previous=flow.key
            flow,cursor,contract=advance(flow,cursor.state,contract,last_checkpoint,msg[0],settings)
            phase = contract['phase']
            snapshot = make_snapshot(phase)
            agree([flow.key,cursor.state,identity(contract)])
            collectively(lambda:write(ex/'transitions'/(previous+'.json'),dict(next=flow.key,
                checkpoint=last_checkpoint,clock=cursor.state)) if rank==0 else None)
            candidate=None
        ordinals=cursor.next_ordinals()
        n=ordinals[-1]
        # Only rank zero observes queue/idle time. Keep all-rank rendezvous shorter than HCCL timeout.
        manifests=[]
        for ordinal in ordinals:
            start=time.monotonic()
            while True:
                def next_ready():
                    if rank:return
                    check(time.time()<owner['deadline_epoch'] and time.monotonic()-start<owner['max_idle_seconds'],
                          'ready queue idle or owner deadline reached; preserve last recovery')
                    if f.get('transport')=='local_diagnostic':
                        from package_flow import read as read_json
                        path=flow.index(archive,'sealed',ordinal)
                        check(path.is_file(),'local diagnostic package disappeared')
                        return read_json(path)
                    pair=flow.next_package(archive,ex,ordinal)
                    return pair[0] if pair else None
                msg=[collectively(next_ready)]
                dist.broadcast_object_list(msg,src=0)
                if msg[0] is not None:break
                time.sleep(owner['poll_seconds'])
            manifests.append(msg[0])
        def unpack():
            states=read_macro_states(flow,archive,ordinals,manifests)
            inputs=pack_states(states,pad=worker.tokenizer.pad_token_id,context_limit=context_limit)
            return inputs,states
        fields,states=collectively(unpack)
        finite=collectively(lambda:ActorEvents(states,fields,profile['loss_mix'],node_weights=phase['node_loss_weights'],
                                               loss_compute_backend=profile['loss_compute_backend']))
        if cursor.recordings_per_step is not None:
            collectively(lambda:check(finite.denominator == cursor.recordings_per_step,
                                      'decoded macro batch recording count differs from registration'))
        layout=collectively(lambda:finite.layout(fields,world,native['micro'],native['accumulation']*len(manifests),
                                                 padded_tokens_per_rank=f.get('padded_tokens_per_rank')))
        agree([finite.digest,layout['loads']])
        collectively(lambda:capacity() if rank==0 else None)
        with actor_batch_geometry(adapted,spec['actor_batch']['arithmetic']):
            result=update_package(worker.actor,fields,states,profile,phase,lambda x:compact_scores(worker.actor,x),
                snapshot=snapshot,native=native,rank=rank,world=world,prepared=finite,prepared_layout=layout)
        updated=result['native_optimizer_step'];boundary=cursor.advance_batch(manifests,updated)
        step=cursor.state['successful_optimizer_steps']
        if updated:
            collectively(lambda:worker.audit_master_optimizer(step))
            worker.actor_lr_scheduler.step()
        group_ids=[s['group'] for s in states]
        del states,fields,finite,layout
        agree(cursor.state)
        seq=cursor.first+n
        area=ex/'results'/('%06d'%seq)
        execution = result['layout']
        matching = (dict(manifest=identity(manifests[0])) if cursor.packages_per_step==1 else
                    dict(packages=[dict(ordinal=o,manifest=identity(m)) for o,m in zip(ordinals,manifests,strict=True)]))
        collectively(lambda:write(area/'OBSERVATION.json',dict(clock=cursor.state,**matching,
            optimizer_updated=updated,objective=result['objective_observation'],
            execution=dict(microbatch=execution['execution_microbatch'],
                           waves=execution['slots_per_rank']//execution['execution_microbatch'],
                           real_rows=execution['real_rows']))) if rank==0 else None)
        if boundary and step:
            collectively(lambda:capacity() if rank==0 else None)
            worker.checkpoint_lineage=dict(anchor=flow.g['anchor'],generation=flow.key,
                group_ids=group_ids,package_chain=cursor.state['package_chain'],snapshot=snapshot)
            folder=area/f'step-{step}'
            save(worker,folder,SimpleNamespace(state=cursor.state),contract,step)
            ref=pin(folder/'COMMITTED.json');agree(ref)
            last_checkpoint=ref
            closure=dict(generation=flow.key,sequence=seq,through=n,step=step,checkpoint=ref,clock=cursor.state,contract=identity(contract))
            if f['transport']=='shared_archive':
                # The independent client's existing --formal-resident reader expects the
                # exact rank receipts and an explicit, closed list of relative shard files.
                live=collectively(lambda:write(area/f'rank-{rank}'/'LIVE.json',dict(rank=rank,boot=boot,
                    generation=flow.key,clock=cursor.state,checkpoint_ref=ref)))
                peers=[None]*world
                dist.all_gather_object(peers,live)
                def publish_boundary():
                    if rank:return
                    from publication import seal
                    return close_shared_boundary(area,folder,ref,peers,closure,terminal=n+1==cursor.size and step>cursor.offset,
                        anchor=flow.g['anchor'],boot=boot,run_id=owner['run_id'],read=read,pin=pin,write=write,seal=seal)
                candidate=collectively(publish_boundary)
            else:
                collectively(lambda:write(area/'CLOSED.json',closure) if rank==0 else None)
    collectively(lambda:write(ex/'END.json',dict(status=('historical_diagnostic_only' if f.get('transport')=='local_diagnostic' else
            'candidate_held' if held else 'candidate_requires_evaluation' if candidate else 'no_update'),
        clock=cursor.state,recovery=last_checkpoint,candidate_ref=candidate,hold_ref=held,active_policy_unchanged=True)) if rank==0 else None)
