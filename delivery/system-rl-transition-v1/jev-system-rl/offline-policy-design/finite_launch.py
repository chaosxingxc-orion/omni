"""Shared host-side admission for the native FSDP launcher. No device access."""
import hashlib
import json
import time
from pathlib import Path
from finite_groups import identity
from finite_initial import initial_anchor
from finite_resident import configuration
from reward_kernel import check
from stream_cursor import StreamCursor


def digest(p):
    with Path(p).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def member(root,name):
    p=root/name
    check(Path(name).name==name and p==p.resolve() and p.is_file(),'invalid staged member')
    return p


def validate_restore(spec,bundle,flow,contract,settings):
    cmd=spec['restore_command'];n=cmd['sequence'];step=spec['continuation']['prior_step']
    owner=Path(cmd['owner']);area=owner/'hot/resident/results'/f'{n:06d}'
    cp=area/f'step-{step}';commit=cp/'COMMITTED.json';closed=area/'CLOSED.json'
    check(owner==owner.resolve() and owner.parent==bundle.parent and owner!=bundle and cp==cp.resolve() and
          str(cp)==spec['restore_checkpoint']['directory'] and digest(closed)==cmd['closure_sha256']
          and digest(commit)==spec['restore_checkpoint']['sha256'],'wrong recovery source')
    rec=json.loads(commit.read_bytes());end=json.loads(closed.read_bytes())
    from finite_transition import checkpoint_context
    archive=Path(spec['finite_stream']['archive_root'])
    flow,contract,cursor=checkpoint_context(flow,contract,settings,archive,
                                              rec,verify_prefix=True)
    ordinal=cursor.state['through']
    if ordinal+1<cursor.size and flow.g.get('queue_retention'):
        pending=flow.index(archive,'ready',ordinal+1)
        if pending.is_file():
            manifest=json.loads(pending.read_bytes())
            flow._check_manifest(manifest,ordinal+1)
            check(not flow.retired(archive,ordinal+1,manifest),'restore checkpoint predates retired trajectory packages')
    check(rec['kind']=='lora_training_state' and rec['recoverable'] is True and rec['contract']==contract
          and rec['world_size']==len(spec['devices']) and step>0 and rec['step']==step
          and end['checkpoint']==dict(path=str(commit),sha256=digest(commit),bytes=commit.stat().st_size)
          and end['contract']==identity(contract) and end['generation']==flow.key and end['step']==step
          and rec['clock']==end['clock'] and end['through']==ordinal and n==cursor.first+ordinal
          and rec['clock']['successful_optimizer_steps']==step,'wrong recovery boundary or lineage')
    check((ordinal+1<cursor.size and (ordinal+1)%cursor.every==0) or
          (ordinal+1==cursor.size and flow.g['generation']+1<contract['generations_in_run']
           and (area/'CANDIDATE.json').is_file()),'terminal or non-recoverable package boundary')
    return cp


def anchor_admission(spec, bundle, flow, read, trainer):
    """Authorize only a registered, immutable producer-local scoring input."""
    mode=spec['finite_stream']['anchor_score_only'];root=Path(mode['material_root']);docs=mode['documents']
    logical_root=Path(mode.get('material_source_root',root))
    scorer_boot=mode.get('scoring_boot',flow.g['producer_boot'])
    check(flow.g.get('supply')=='teacher_forced' and spec['boot_id']==scorer_boot
          and 'initial_actor' in spec and 'restore_checkpoint' not in spec
          and root.is_absolute() and root==root.resolve() and root.is_dir()
          and root.parent==bundle.parent and root not in (bundle,trainer)
          and logical_root.is_absolute() and '..' not in logical_root.parts
          and ('material_source_root' not in mode or scorer_boot!=flow.g['producer_boot'])
          and set(docs)=={'bindings','scorer'}, 'unqualified anchor score input root')
    bindings=read(docs['bindings']);law=read(docs['scorer'])
    files=('pg_anchor_scores.py','reference_batch.py','bounded_actor_step.py')
    check(docs['scorer']['sha256']==flow.g['anchor_scorer'] and identity(bindings)==flow.g['source_digest']
          and law['schema']=='omni-hf-anchor-scorer-v1'
          and law['arithmetic']==spec['actor_batch']['arithmetic']
          and law['rank']==spec['training']['lora_rank'] and law['alpha']==spec['training']['lora_alpha']
          and law['base']==spec['initial_actor']['base']
          and law['members']=={name:spec['files'][name] for name in files}
          and set(law['limits'])=={'rows_per_rank','padded_tokens_per_rank'}
          and all(type(x) is int and x>0 for x in law['limits'].values()), 'unregistered anchor scoring law')
    if 'fitted_policy' in mode:
        from pg_scoring_policy import verify_scoring_policy
        profile=read(spec['finite_stream']['profile_ref'])
        verify_scoring_policy(mode,spec['finite_stream']['behavior_policy_ref'],flow,read,
                              model=profile['model_inputs']['serving_model'])
        for name, ref in mode['fitted_policy']['weights'].items():
            path=bundle/'scoring-adapter'/name
            check(path==path.resolve() and path.is_file() and path.stat().st_size==ref['bytes'],
                  'missing or redirected checkpoint scoring file')
    else:
        check(flow.g['generation']==0,'next generation requires a checkpoint scoring policy')
    for record in bindings.values():
        raw=Path(record['material_ref']['path'])
        check(raw.parent.name=='material' and raw.is_relative_to(logical_root)
              and '..' not in raw.parts, 'foreign native candidate path')
        physical=root/raw.relative_to(logical_root)
        check(physical==physical.resolve() and physical.is_file(),
              'foreign or missing native candidate path')
    return root


def preflight(spec,bundle,*,now=None):
    f=spec['finite_stream'];owner=spec['continuous_actor']
    check(not set(spec)&{'capture_mounts','closed_score_replay','batch_probe','operator_vjp','profile_batch_check',
        'updated_http_parity','actor_local_alignment','observed_action_eval','efficiency','trace_update'}
        and owner['deadline_epoch']>(time.time() if now is None else now)
        and 0<owner['poll_seconds']<=owner['max_idle_seconds'] and ('restore_checkpoint' in spec)!=('initial_actor' in spec)
        and ('restore_checkpoint' in spec)==('restore_command' in spec),'mixed or expired finite worker')
    def read(ref):
        p=Path(ref['path'])
        check(p.parent==Path('/sealed') and spec['files'][p.name]==ref['sha256'],'unregistered stream input')
        data=member(bundle,p.name).read_bytes()
        check(hashlib.sha256(data).hexdigest()==ref['sha256'] and len(data)==ref['bytes'],'stale stream input')
        return json.loads(data)
    flow,archive,settings,phase,profile,contract=configuration(spec,read,host_bundle=bundle)
    arithmetic = flow.g.get('lora_arithmetic')
    if arithmetic is not None:
        check(spec.get('lora_row_geometry') == arithmetic['geometry']
              and spec['files'].get('lora_row_precision.py') == arithmetic['source_sha256'],
              'worker LoRA arithmetic differs from the registered generation')
    tree=Path(f['trainer_tree'])
    check(tree==tree.resolve() and tree.name=='tree' and tree.parent.parent==bundle.parent and tree.parent!=bundle
          and tree.is_dir(),'foreign trainer tree')
    runtime=tree/'parents/jev-system-rl/implementation/runtime.json'
    check(digest(runtime)==f['runtime_ref']['sha256'],'runtime differs from qualified worker tree')
    # Never mount an arbitrary directory from configuration. Mount *only* the exact
    # files used by open_start, in the qualified predecessor's logical namespace.
    binds=[(tree,'/sealed/tree')]
    if 'anchor_score_only' in f:
        root=anchor_admission(spec,bundle,flow,read,tree.parent)
        from stage_finite_actor import check_capacity
        check_capacity(root,0)
        # Preserve the producer's logical pins; no rewritten bindings or digests.
        logical=f['anchor_score_only'].get('material_source_root',str(root))
        binds.append((root,logical))
    if 'initial_actor' in spec:
        initial=spec['initial_actor']
        check(initial['schema']=='resident-actor-initialization-v1' and spec['continuation']['prior_step']==0
              and all(initial[k]==spec[k] for k in ('training','actor_batch','devices','lineage','image'))
              and set(initial['assets'])=={'adapter_config.json','adapter_model.safetensors'},'wrong initial actor')
        known={};stage=bundle
        source_ref=f['initial_source_ref']
        source_doc=read(source_ref)
        original=source_doc['initial_actor']
        training_parent = f.get('training_image_parent')
        if training_parent is not None:
            check(flow.g.get('supply') == 'teacher_forced'
                  and training_parent == source_doc['image'] == original['image']
                  and training_parent != spec['image'], 'wrong initial actor image parent')
            original = dict(original, image=spec['image'])
        check(initial==original and digest(tree.parent/'TRAIN.local.json')==source_ref['sha256'],
              'initial inputs differ from pinned training predecessor')
        roots=f.get('logical_source_roots',[])
        check(roots and len(set(roots))==len(roots),'missing/duplicate logical source roots')
        staged_roots={}
        for name in roots:
            logical=Path(name)
            check(logical.is_absolute() and len(logical.parts)>=4 and logical.parts[1:3]==('var','tmp')
                  and logical.parts[3].startswith('omni-') and '..' not in logical.parts,'unsafe logical source root')
            host=bundle/'initial-inputs'/logical.relative_to('/')
            check(host==host.resolve() and host.is_dir(),'missing staged initial source root')
            staged_roots[logical]=host
        check(not any(a!=b and (a.is_relative_to(b) or b.is_relative_to(a))
                      for a in staged_roots for b in staged_roots),'overlapping logical source roots')
        def mounted(ref):
            dst=Path(ref['path'])
            if dst in known:
                check(known[dst][0]==ref,'conflicting input reference')
                return known[dst][1]
            return register(ref)
        def register(ref):
            dst=Path(ref['path'])
            check(dst.is_absolute() and len(dst.parts)>=3 and any(dst!=root and dst.is_relative_to(root) for root in staged_roots)
                  and '..' not in dst.parts and ',' not in str(dst),'foreign initial mount')
            logical=next(root for root in staged_roots if dst.is_relative_to(root))
            src=staged_roots[logical]/dst.relative_to(logical)
            check(src==src.resolve() and src.is_file() and src.stat().st_size==ref['bytes']
                  and dst not in known,'missing/duplicate initial input')
            known[dst]=(ref,src)
            return src
        def doc(ref):
            if Path(ref['path']).parent==Path('/sealed'):
                return read(ref)
            src=mounted(ref);check(digest(src)==ref['sha256'],'initial metadata changed')
            return json.loads(src.read_bytes())
        branch=doc(initial['branch_ref'])
        check(branch['clock_ref']==initial['clock_ref']
              and branch['step']==0 and not branch['optimizer_inherited'],'initial branch/anchor differ')
        if flow.g['generation']==0:
            initial_anchor(initial,branch,flow.g['anchor'],f.get('behavior_policy_ref'),doc)
        else:
            initial_anchor(initial,branch,branch['policy_ref']['sha256'],None,doc)
        clock=doc(initial['clock_ref'])
        check(clock['successful_optimizer_steps']==0,'wrong initial policy')
        for name,ref in initial['assets'].items():
            check(Path(ref['path']).name==name,'wrong adapter member')
            mounted(ref) # adapter_directory authenticates bytes before construction.
        for logical,host in staged_roots.items():
            expected={src for dst,(_,src) in known.items() if dst.is_relative_to(logical)}
            actual=set()
            for path in host.rglob('*'):
                check(not path.is_symlink(),'symlink in staged initial source root')
                if path.is_file():actual.add(path)
                elif not path.is_dir():check(False,'non-file staged initial source member')
            check(actual==expected,'unregistered file in staged initial source root')
            binds.append((host,str(logical)))
    # Mutable recovery state is checked exactly once, under the launcher guard.
    return tree,binds
