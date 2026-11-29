"""Compile one immutable, same-policy historical P window into a local-only package."""
import argparse
import hashlib
import json
from pathlib import Path

from curriculum import generation_slots
from finite_groups import identity
from package_flow import Flow
from native_package_stream import NativeProducer, source_binding
from package_flow import put
from reward_kernel import check


def pinned(path, expected=None):
    path=Path(path)
    check(path==path.resolve() and path.is_file(),'missing/redirected diagnostic source')
    with path.open('rb') as f:
        sha=hashlib.file_digest(f,'sha256').hexdigest()
    check(expected is None or sha==expected,'diagnostic source digest differs')
    return json.loads(path.read_bytes()),sha


def build(config_path):
    cfg,_=pinned(config_path)
    source=Path(cfg['source_root']);out=Path(cfg['output_root'])
    check(source==source.resolve() and out==out.resolve() and source.is_dir()
          and out.is_dir() and source!=out and not source.is_relative_to(out)
          and not out.is_relative_to(source),'invalid local diagnostic roots')
    inventory,inv_sha=pinned(cfg['inventory_path'],cfg['inventory_sha256'])
    selected,sel_sha=pinned(cfg['selected_path'],cfg['selected_sha256'])
    closed,closed_sha=pinned(cfg['closed_path'],cfg['closed_sha256'])
    check(inventory.get('closed') is True and Path(inventory['cohort_root'])==source
          and closed.get('training_ready') is False
          and len(selected.get('draws',[]))==cfg['population_size']
          and selected.get('training_ready') is False
          and selected.get('synthetic_fixture') is False,
          'only a physically closed non-fixture historical cohort is eligible')
    objective,_=pinned(cfg['objective_path'],cfg['objective_sha256'])
    profile,_=pinned(cfg['profile_path'],cfg['profile_sha256'])
    actor,_=pinned(cfg['actor_config'],cfg['actor_config_sha256'])
    check(cfg['node']=='P' and cfg['historical_offline_diagnostic'] is True
          and cfg['geometry']==dict(world=actor['training']['world_size'],micro=actor['actor_batch']['microbatch_per_card'],
              accumulation=actor['actor_batch']['gradient_accumulation_steps']),
          'diagnostic scope/geometry differs from the admitted experiment')

    draws=selected['draws'];bindings={};roster=[];seen_groups=set();seen_recordings=set();anchor=None
    for index in range(cfg['population_size']):
        draw=draws[index]
        check(draw['draw_index']==index and draw['record']['split']=='TRAIN',
              'diagnostic roster is not the closed TRAIN prefix')
        rel=f"groups/{index}/GENERATED.json";ref=inventory['files'].get(rel)
        check(ref is not None and Path(ref['path'])==source/rel,'generated packet absent from closure inventory')
        group_path=source/rel
        generated,_=pinned(group_path,ref['sha256'])
        check(group_path.stat().st_size==ref['bytes'] and generated['group_id']==draw['group_id']
              and generated['query_draw_id']==draw['query_draw_id'],'roster/group identity differs')
        packet=generated['episodes'][0]['calls'][0]['packet'];call=generated['episodes'][0]['calls'][0]
        ann=call['annotation'];binding=source_binding(packet,ann)
        audio=call['online']['audio_assets'][0]['sha256'];group=generated['group_id']
        policy=generated['policy']['current_ref']['sha256']
        check(packet['stage']=='P' and binding['split']=='TRAIN' and
              len(generated['episodes'])==cfg['replicates'] and
              group not in seen_groups and audio not in seen_recordings and
              (anchor is None or anchor==policy),'duplicate/foreign sample or mixed policy')
        seen_groups.add(group);seen_recordings.add(audio);anchor=policy
        mining=identity([binding['recording_ref'],'P',binding['branch'],binding['annotation']])
        bindings[group]=dict(mining_state=mining,binding=binding,audio_sha256=audio,source='historical',
            draw_index=index,query_draw_id=generated['query_draw_id'],
            endpoint_witness=generated['policy']['runtime_evidence_ref']['sha256'],
            replicates=len(generated['episodes']))
        roster.append((binding['recording_ref'],[('P',binding['branch'],binding['annotation'])]))

    slots=generation_slots(roster,cfg['recordings_per_package'],bindings)
    check(len(slots)==1 and len(slots[0])==cfg['population_size'],'diagnostic must be one complete optimizer package')
    flow=Flow(dict(schema='finite-package-generation-v1',run=cfg['run_id'],generation=0,stream='P',
        scope='mixed_node',nodes=['P'],slots=slots,anchor=anchor,roster_digest=identity(slots),
        source_digest=identity(bindings),contract=identity([objective,profile]),
        validator='native-p-consumer-v1',publisher='historical-read-only-owner',fence=cfg['fence'],
        environment_digest=identity(dict(processor=cfg['processor_identity'],objective=cfg['objective_sha256'])),
        upstream_vector_digest=identity(dict(P=anchor)),actor_geometry=cfg['geometry'],
        purpose='historical_offline_diagnostic',source_inventory_sha256=inv_sha,
        source_selected_sha256=sel_sha,source_closed_sha256=closed_sha))
    processor=actor['training']['model_path']
    from package_inputs import configured_processor
    ops=configured_processor(processor)
    producer=NativeProducer(flow,bindings,{'historical':source},profile,objective,ops)
    manifest=producer.seal_if_ready(out/'local-package',0)
    check(manifest is not None and manifest['states']==cfg['population_size'],
          'producer did not close the full diagnostic package')
    return dict(schema='historical-offline-diagnostic-v1',generation=flow.key,
        generation_document=flow.g,manifest=manifest,inventory_sha256=inv_sha,
        selected_sha256=sel_sha,closed_sha256=closed_sha,recordings=len(seen_recordings),
        physical_responses=cfg['population_size']*cfg['replicates'],node=cfg['node'],
        policy_anchor=anchor,optimizer_packages=1,shared_archive=False,training_ready=True)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True)
    a=p.parse_args()
    import transformers.utils as u, transformers.utils.import_utils as iu
    iu.is_torch_npu_available=u.is_torch_npu_available=lambda *args,**kw:False
    result=build(a.config)
    put(Path(json.loads(a.config.read_bytes())['output_root'])/'DIAGNOSTIC.json',result)
    print(json.dumps({k:result[k] for k in ('recordings','physical_responses','optimizer_packages','generation')}))
