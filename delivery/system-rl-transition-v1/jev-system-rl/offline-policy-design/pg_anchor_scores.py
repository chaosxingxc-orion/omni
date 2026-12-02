"""Registered, per-package teacher forcing for the current finite PG anchor."""
import base64
import hashlib
import re
from contextlib import nullcontext
from pathlib import Path

from finite_groups import identity
from package_flow import put, read
from pg_producer import checked_scores, rows_for, score_header, verified_material
from reward_kernel import check


def score_slot(flow, bindings, ordinal, root, read_ref, score, *, anchor, source, publish=put,
               coordinate=lambda fn: fn(), consensus=lambda value:None, schedule_empty=False):
    """Call a bound scorer once for all missing unique rows; publish only complete tables."""
    plans,lengths,inputs,audios,cached=coordinate(lambda: score_plan(flow,bindings,ordinal,root,read_ref,
                                                                   anchor=anchor,source=source))
    consensus([ordinal,cached,[(str(path),header) for path,header,_ in plans],sorted(lengths.items())])
    features = {}
    def make_input(key):
        import torch
        from safetensors.torch import load
        audio,prompt,positions,tokens=inputs[key]
        if audio not in features:
            blob=base64.b64decode(audios[audio],validate=True)
            check(hashlib.sha256(blob).hexdigest()==audio,'anchor input audio differs from recorded features')
            features[audio]=load(blob)
        p,a=lengths[key]
        pos=torch.tensor(positions,dtype=torch.long).unsqueeze(0)
        check(pos.shape==(1,3,p+a), 'anchor input RoPE shape differs from recorded geometry')
        ids=torch.tensor([prompt+tokens],dtype=torch.long)
        return dict(input_ids=ids,responses=ids[:,p:],attention_mask=torch.ones_like(ids),
                    response_mask=torch.ones_like(ids[:,p:]),position_ids=pos,
                    multi_modal_inputs=[features[audio]])

    scores, stats=score(lengths,make_input) if lengths or schedule_empty else ({},{})
    def tables():
        check(set(scores)==set(lengths),'scorer returned an incomplete or foreign batch')
        pending=[]
        for path,header,action_lengths in plans:
            table=dict(header,logprob=[scores[key] for key in header['inputs']])
            checked_scores(table,header,action_lengths)
            pending.append((path,table))
        return pending

    for path,table in coordinate(tables):
        publish(path,table)
    return dict(states_scored=len(plans),states_reused=cached,unique_rows=len(lengths),batch=stats)


def score_plan(flow, bindings, ordinal, root, read_ref, *, anchor, source):
    root = Path(root)
    g = flow.g
    check(g.get('supply')=='teacher_forced' and anchor==g['anchor'] and source==g['anchor_scorer']
          and identity(bindings)==g['source_digest'], 'wrong registered scorer, anchor or bindings')
    destination = root/flow.key
    check(root.is_absolute() and root.is_dir() and destination==destination.resolve(), 'invalid anchor score root')
    plans, lengths, inputs, audios = [], {}, {}, {}
    cached=0
    for member in flow.slot(ordinal):
        group=member['group']
        check(re.fullmatch('[a-f0-9]{64}',group) is not None, 'invalid score table address')
        path=destination/(group+'.json')
        check(path==path.resolve(), 'redirected anchor score table')
        binding=bindings[group]
        raw=verified_material(read_ref, member, binding, g)
        state=dict(raw,node=member['node'])
        model=state['model_input']
        check('observations' not in model, 'behavior scores do not belong to the anchor scorer')
        header=score_header(state,binding,g)
        rows=[(x['prompt_ids'], x['positions'], a['tokens']) for x,a in rows_for(state)]
        measure=[(len(prompt),len(tokens)) for prompt,_,tokens in rows]
        check(rows and [p+a for p,a in measure]==binding['factor_lengths'], 'score rows differ from registered geometry')
        action_lengths=[a for _,a in measure]
        if path.is_file():
            checked_scores(read(path),header,action_lengths)
            cached+=1
            continue
        audio=model['audio']
        blob=model['audio_blob']
        # Independent folds of one recording carry the same sealed features.
        check(audios.setdefault(audio,blob)==blob, 'conflicting audio for registered score input')
        for key, row, length in zip(header['inputs'],rows,measure,strict=True):
            check(inputs.setdefault(key,(audio,*row))==(audio,*row), 'score input identity conflict')
            lengths[key]=length
        plans.append((path,header,action_lengths))

    return plans,lengths,inputs,audios,cached


def bind_loaded_anchor(worker, adapted, flow, bindings, root, read_ref, *, policy_ref, scorer_ref,
                       limits, arithmetic, publish=put, staged_weights=None):
    """Bind once on the existing read-only HF/verl scoring actor; no optimizer may run here."""
    import torch
    import torch.distributed as dist
    from bounded_actor_step import actor_batch_geometry, compact_scores
    from policy_identity import canonical, resident_lora_weights, tensor_hash
    from reference_batch import score_loaded_anchor
    from resident import agree, collectively
    from safetensors.torch import load_file

    g=flow.g
    def registration():
        check(policy_ref['sha256']==g['anchor'] and scorer_ref['sha256']==g['anchor_scorer'],
              'scoring request selected different registered policy or arithmetic')
        policy=read_ref(policy_ref)
        law=read_ref(scorer_ref)
        check(law['schema']=='omni-hf-anchor-scorer-v1' and law['arithmetic']==arithmetic
              and law['base']==worker.base_identity and law['limits']==limits,
              'loaded actor does not match the registered scoring law')
        return policy,law
    policy,law=collectively(registration)
    # Check the actual active master weights against the exact artifact as
    # represented on this forward path; a matching rank or BF16 rounding alone is insufficient.
    weights_ref,=[a for a in policy['assets'] if Path(a['path']).name=='adapter_model.safetensors']
    if staged_weights is not None:
        check(staged_weights==dict(weights_ref,path='/sealed/scoring-adapter/adapter_model.safetensors'),
              'mounted checkpoint weights differ from scoring policy')
        weights_ref=staged_weights
    rank=dist.get_rank()
    actual=resident_lora_weights(worker)
    def expected_weights():
        if rank!=0:
            return None
        path=Path(weights_ref['path'])
        check(path.is_absolute() and path==path.resolve() and path.stat().st_size==weights_ref['bytes'],
              'unbound anchor adapter artifact')
        with path.open('rb') as stream:
            check(hashlib.file_digest(stream,'sha256').hexdigest()==weights_ref['sha256'], 'anchor adapter changed')
        weights=load_file(str(path),device='cpu')
        canonical_weights={canonical(name):value for name,value in weights.items()}
        check(len(canonical_weights)==len(weights) and set(canonical_weights)==set(actual),
              'registered anchor adapter keys differ')
        return {k:tensor_hash(canonical_weights[k].to(dtype=v.dtype)) for k,v in actual.items()}
    peer=[collectively(expected_weights)]
    dist.broadcast_object_list(peer,src=0)
    expected=peer[0]
    def verify_active():
        geom=worker.actor_module.peft_config['default']
        check(geom.r==law['rank'] and geom.lora_alpha==law['alpha'] and set(expected)==set(actual)
              and all(expected[k]==tensor_hash(v) for k,v in actual.items()),
              'actual loaded LoRA does not match the frozen anchor')
    collectively(verify_active)
    del actual, expected

    device=next(worker.actor.actor_module.parameters()).device
    def score(lengths,make_input):
        def send(batch):
            batch={k:(v.to(device) if isinstance(v,torch.Tensor) else v) for k,v in batch.items()}
            return compact_scores(worker.actor,batch)
        # Scoring may assign different numbers of rows across ranks. Keep the
        # number of FSDP calls independent of the real per-rank row count.
        with actor_batch_geometry(adapted,arithmetic):
            return score_loaded_anchor(worker,lengths,make_input,rows=limits['rows_per_rank'],
                tokens=limits['padded_tokens_per_rank'],pad_id=worker.tokenizer.pad_token_id,
                masked_policy=nullcontext(),policy_forward=send)

    def only_owner(path,table):
        agree([str(path),identity(table)])
        collectively(lambda: publish(path,table) if rank==0 else None)

    def run_slot(ordinal):
        return score_slot(flow,bindings,ordinal,root,read_ref,score,anchor=g['anchor'],
            source=g['anchor_scorer'],publish=only_owner,coordinate=collectively,consensus=agree,schedule_empty=True)

    return run_slot


def serve_anchor(worker, adapted, spec, score_spec, flow, hot, rank):
    """Use the guarded resident launcher as a read-only scoring role, never train."""
    import torch
    from actor_start import open_start
    from package_flow import mkdir
    from resident import collectively
    from run_package import read as read_sealed

    refs=score_spec['documents']
    bindings=collectively(lambda:read_sealed(refs['bindings']))
    law=collectively(lambda:read_sealed(refs['scorer']))
    torch.use_deterministic_algorithms(True,warn_only=False)
    policy=spec['finite_stream']['behavior_policy_ref']
    registered_anchor=flow.g['anchor']
    score_root=hot/'anchor-scores'
    staged_weights=None
    if 'fitted_policy' in score_spec:
        from actor_start import fresh_optimizer
        from pg_scoring_policy import verify_scoring_policy
        from types import SimpleNamespace
        profile=collectively(lambda:read_sealed(spec['finite_stream']['profile_ref']))
        scored=collectively(lambda:verify_scoring_policy(score_spec,policy,flow,read_sealed,
            model=profile['model_inputs']['serving_model']))
        collectively(lambda:fresh_optimizer(worker))
        policy=score_spec['fitted_policy']['policy']
        staged_weights=score_spec['fitted_policy']['weights']['adapter_model.safetensors']
        if scored!=registered_anchor:
            # Keep the panel and geometry. The alternate identity appears in
            # every score table and has a separate output root.
            flow=SimpleNamespace(g=dict(flow.g,anchor=scored),key=flow.key,slot=flow.slot)
            score_root=hot/'fitted-scores'
    else:
        collectively(lambda:open_start(worker,spec))
    receipt_identity=dict(scored_policy=policy['sha256']) if staged_weights else {}
    def load_ref(ref):
        if ref==policy:
            return read_sealed(ref)
        if ref==refs['scorer']:
            return read_sealed(ref)
        path=Path(ref['path'])
        check(path.is_relative_to(score_spec.get('material_source_root',score_spec['material_root']))
              and path==path.resolve(), 'candidate outside registered material source root')
        return read_sealed(ref)

    collectively(lambda:mkdir(score_root) if rank==0 else None)
    run_slot=bind_loaded_anchor(worker,adapted,flow,bindings,score_root,load_ref,policy_ref=policy,
        scorer_ref=refs['scorer'],limits=law['limits'],arithmetic=spec['actor_batch']['arithmetic'],
        staged_weights=staged_weights)
    for ordinal in range(len(flow.g['slots'])):
        def room():
            if rank==0:
                from storage import storage
                storage.check_paths({'finite_anchor':hot},min_free_bytes=20*1024**3+spec['storage_budget_bytes'],min_free_fraction=.1)
        collectively(room)
        receipt=run_slot(ordinal)
        collectively(lambda:put(hot/'anchor-receipts'/('%06d.json'%ordinal),dict(
            generation=flow.key,anchor=registered_anchor,source=flow.g['anchor_scorer'],ordinal=ordinal,
            optimizer_updates=0,generated_tokens=0,**receipt_identity,**receipt)) if rank==0 else None)
    collectively(lambda:put(hot/'anchor-receipts'/'END.json',dict(
        schema='omni-anchor-scoring-end-v1',generation=flow.key,anchor=registered_anchor,
        packages=len(flow.g['slots']),optimizer_updates=0,generated_tokens=0,**receipt_identity)) if rank==0 else None)
