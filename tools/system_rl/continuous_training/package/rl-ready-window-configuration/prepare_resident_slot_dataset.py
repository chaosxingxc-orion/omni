"""Compile frozen S1-conditioned TRAIN branches for the existing resident consumer."""
import argparse, fcntl, random
from pathlib import Path
from build import pin, save
from prepare_s1_recordings import checked, needed, read

def compile_dataset(cfg,out):
    wires=read(checked(cfg['wires']));supply=read(checked(wires['supply_ref']))
    branch=read(checked(cfg['branch']));static=read(checked(cfg['static']))
    needed(wires['schema']=='frozen-s2-train-wires-v1' and wires['model_calls']==0 and
           branch['node']=='S2' and branch['frozen_upstream_ref']==wires['supply_ref']
           and supply['source']['partition']==static['partition'] and
           supply['source']['system_version']==branch['system_ref']['sha256'], 'upstream/branch identity differs')
    lookup={x['reference_id']:x for x in static['rows'] if x['split']=='selection'}
    parents={x['reference_id']:x for x in supply['rows']}
    needed(len(parents)==wires['recordings']==len(wires['rows']), 'incomplete S1 supply')
    seen=set(); draws=[]
    for row in wires['rows']:
        rid=row['reference_id']; src=lookup[rid]; parent=parents.pop(rid)
        needed(all(row[k]==v for k,v in parent.items()) and
               all(row[k]==src[k] for k in ('record_ref','recording_origin_ref')), 'changed frozen row')
        s1=read(checked(row['s1_packet_ref']));rsp=read(checked(row['s1_response_ref']))
        record=read(checked(row['record_ref']));bind=s1['source_binding']
        needed(s1['stage']=='S1' and rsp['request_id']==s1['request_id'] and
               rid==bind['reference_id']==record['recording_ref_id'] and bind['split']==record['split']=='TRAIN'
               and record['online']['node_input_ref']==row['s1_packet_ref'],'foreign S1 answer')
        for typ,packet_ref in zip(row['slot_types'],row['packets'],strict=True):
            p=read(checked(packet_ref))
            needed(p['stage']=='S2' and p['branch']==typ and p['allowed_types']==[typ] and
                   p['sample_id']==s1['sample_id'] and p['source_binding']==bind and
                   (rid,typ) not in seen,'duplicate or foreign S2 branch')
            seen.add((rid,typ));key=packet_ref['sha256']
            obs=save(out/'observations'/(key+'.json'),dict(schema='node-screen-observation-v1',
                node='S2',split='TRAIN',domain=bind['domain'],source_id=bind['source_id'],
                reference_id=rid,sample_id=p['sample_id'],source_component=bind['source_component'],
                source_record_sha256=src['source_record_sha256'],packet_ref=packet_ref,source_wire=p['wire_sha256'],
                packet_version=p['version'],slot_type=typ,s1_request_id=s1['request_id'],s1_response_ref=row['s1_response_ref'],
                supply_ref=wires['supply_ref']))
            r=save(out/'records'/(key+'.json'),dict(record,online=dict(node_input_ref=packet_ref),
                        screen_observation_ref=obs,outcome='unscored'))
            draws.append(dict(record_ref=r,recording_origin_ref=row['recording_origin_ref'],duplicate_occurrence=1,
                cell=dict(domain=bind['domain'],source=record['source'],slot_type=typ,outcome='unscored')))
    needed(not parents and len(draws)==wires['branches']==supply['counts']['slot_branches'],'partial branch selection')
    seed=cfg['seed'];width=cfg['queries_per_cohort']
    needed(type(seed) is int and type(width) is int and width>0,'bad sampling geometry')
    random.Random(seed).shuffle(draws)
    for i,d in enumerate(draws):
        d.update(draw_index=i,conditional_record_probability=1/(len(draws)-i),inclusion_probability=1.,
            random_output_position_probability=1/len(draws),probability_scope='all frozen nonempty S1 TRAIN branches')
    sampling=dict(schema='frozen-slot-branch-sampling-v1',purpose='screen',node='S2',split='TRAIN',scope='node',
            replacement='forbid',sample_count=len(draws),seed=seed,format='separated-json-v1',
            system_version=branch['system_ref']['sha256'],pool_version=cfg['wires']['sha256'])
    scope='frozen_S1_TRAIN_type_branches'
    pool=save(out/'NODE-POOL.json',dict(schema='node-panel-selection-v1',node='S2',split='TRAIN',
        version=cfg['wires']['sha256'],population=len(draws),population_scope=scope,inputs_ref=cfg['wires'],
        sealed=True,synthetic_fixture=False,sampling=sampling,system_version=sampling['system_version'],
        frozen_upstream_ref=branch['frozen_upstream_ref']))
    stats=dict(samples=len(draws),recordings=wires['recordings'],inputs_ref=cfg['wires'],population_scope=scope,fresh_actions=False)
    sel=save(out/'SELECTED.json',dict(schema='reference-query-selection-v1',draws=draws,unique_records=len(draws),
              historical_actions_are_behavior=False,statistics=stats))
    return save(out/'DATASET.json',dict(schema='frozen-sampled-query-dataset-v1',specification=dict(
        sample_count=len(draws),queries_per_cohort=width),screen_ref=pool,selected_ref=sel,
        count=len(draws),sampling=sampling,statistics=stats,fresh_actions=False,training_ready=False,
        phase_frozen_upstream_ref=branch['frozen_upstream_ref'],selected_recording_origins=True))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('config',type=Path);p.add_argument('output',type=Path)
    a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    with (a.output/'compile.guard').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);print(compile_dataset(read(a.config),a.output))
