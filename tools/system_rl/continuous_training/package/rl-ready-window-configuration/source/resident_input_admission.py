"""Admission for an actor-local rollout: verify the input roster, not future actions."""
import json
from pathlib import Path


def admission_input(cfg):
    g=cfg['generation']
    name=g.get('rollout_backend')
    if name not in (None,'resident_hf'):
        raise ValueError('unknown rollout backend')
    if name=='resident_hf':
        if 'generation_inventory_ref' in g or not cfg.get('continuous_actor'):
            raise ValueError('resident sampling requires original resident owner and ungenerated inputs')
        return 'dataset_ref',g['dataset_ref']
    return 'generation_inventory_ref',g['generation_inventory_ref']


def validate(spec, read, pin):
    _,ref=admission_input(spec)
    g=spec['generation'];ds=read(ref);selection=read(ds['selected_ref']);report=read(g['alignment_ref'])
    groups=ds['specification']['queries_per_cohort'];G=g['episodes_per_recording'];b=spec['actor_batch']
    node=g.get('target_node','S1'); first=g.get('first_window_same_action') is True
    measured_node=report['schema']=='resident-hf-node-alignment-v1'
    if measured_node and (report.get('node')!=node or report.get('dataset_sha256')!=ds.get('candidate_dataset_ref',ref)['sha256']
                          or report['actor_batch']!=b or any(report['files'][k]!=spec['files'][k]
                          for k in ('bounded_actor_step.py','actor_local_rollout.py','reference_batch.py'))):
        raise ValueError('node qualification differs from actual dataset, batch or arithmetic')
    if node=='S2':
        proof=read(ds['measured_sample_ref']) if ds.get('measured_sample_ref') else {}
        counts=proof.get('counts',{}); weights=proof.get('policy',{}).get('weights',{})
        if (not proof or proof['candidate']!=ds['candidate_dataset_ref'] or proof['source']!=ds['phase_frozen_upstream_ref']
                or set(counts)!=set(weights) or set(counts)!={'hard','easy'} or sum(counts.values())!=ds['count']
                or any(counts[k]*sum(weights.values())!=ds['count']*weights[k] for k in weights)
                or proof['sample_refs']!=[r['record_ref'] for r in selection['draws']]):
            raise ValueError('formal S2 training requires measured hard/easy selection')
        # Check the publisher/loader contract once, before allocating the actor.
        from collections import Counter
        used=Counter(); population=proof['population']; size=ds['count']
        for j,row in enumerate(selection['draws']):
            k=row['cell']['outcome']
            if k not in counts or used[k]>=counts[k] or counts[k]>population[k]:
                raise ValueError('invalid measured slot stratum')
            q=((counts[k]-used[k])/(size-j))/(population[k]-used[k])
            inclusion=counts[k]/population[k]
            if (row['cell']['source']!='SLURP' or row.get('cell_draw_index')!=used[k]
                    or row.get('conditional_source_probability')!=1.
                    or row.get('conditional_within_cell_probability')!=q or row.get('conditional_record_probability')!=q
                    or row.get('inclusion_probability')!=inclusion or row.get('random_output_position_probability')!=inclusion/size):
                raise ValueError('invalid measured slot sampling probabilities at draw '+str(j))
            used[k]+=1
    if (not spec['formal_sampled'] or ds['schema']!='frozen-sampled-query-dataset-v1' or ds['fresh_actions'] is not False
            or selection['historical_actions_are_behavior'] is not False or ds['sampling']['node']!=node or node not in ('S1','S2') or (node=='S2' and not first)
            or ds['sampling']['split']!='TRAIN' or ds['sampling']['replacement']!='forbid'
            or ds['count']!=len(selection['draws']) or ds['count']!=selection['unique_records'] or (node=='S1' and ds['count']%groups)
            or groups*G!=len(spec['devices'])*b['microbatch_per_card']*b['gradient_accumulation_steps']
            or (not measured_node and report['schema']!='resident-hf-s1-alignment-v1') or report['passed'] is not True
            or not 0<=report['max_abs']<=report['threshold']<=g['same_action_max_abs']
            or report['actor_batch']['arithmetic']!=b['arithmetic'] or (not first and report['actor_batch']!=b) or report['devices']!=spec['devices'] or report['recordings']!=groups
            or report['trajectories']!=groups*G or report['actions']<groups*G
            or report['model']!=g['model']['name'] or report['weights_sha256']!=g['initial_adapter_sha256']):
        raise ValueError('dataset geometry, initial policy or alignment evidence differs')
    if 'initial_actor' in spec and spec['initial_actor']['assets']['adapter_model.safetensors']['sha256']!=report['weights_sha256']:
        raise ValueError('initial actor differs from qualified adapter')
    for n in ('worker_dp8.py','validate_npu.py','forward.py'):
        if report['source_pins'][n]!=spec['source_pins'][n]:
            raise ValueError('changed trained arithmetic: '+n)
    for n in ('lora_row_precision.py','retained_attention_candidate.py','retained_expert_candidate.py',
              'retained_kv_candidate.py','retained_router_candidate.py','actor_arithmetic.py'):
        if report['files'][n]!=spec['files'][n]:
            raise ValueError('changed qualified operator: '+n)
    # Every record and source waveform has been checked by the one-time input
    # publisher. Bind its immutable receipt and read a real first and last fold
    # from the final container namespace to detect a wrong or shadowed mount.
    inventory=read(g['input_inventory_ref'])
    if inventory['dataset_ref']!=ref or inventory.get('branches',inventory['recordings'])!=ds['count']:
        raise ValueError('staged dataset differs from the selected training population')
    for item in (selection['draws'][0],selection['draws'][-1]):
        rec=read(item['record_ref']);packet=read(rec['online']['node_input_ref'])
        origin=read(item['recording_origin_ref']);obs=read(rec['screen_observation_ref'])
        if (pin(origin['audio_ref'])['sha256']!=origin['audio_ref']['sha256'] or
                packet['stage']!=node or obs['fold' if node=='S1' else 'slot_type']!=packet['branch'] or obs['reference_id']!=rec['recording_ref_id']
                or packet['source_binding']['reference_id']!=origin['recording_ref_id']):
            raise ValueError('training container cannot resolve selected recording and fold')
    return dict(groups=groups,recordings=inventory['recordings'],selected_units=ds['count'],windows=(ds['count']+groups-1)//groups,
                input_files=len(inventory['files']),operator_baseline_max_abs=report['max_abs'],first_window_alignment_pending=first,backend='resident_hf')
