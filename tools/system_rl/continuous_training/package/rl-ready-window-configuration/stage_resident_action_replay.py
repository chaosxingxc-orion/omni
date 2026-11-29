"""Project an unsuccessful, unspent resident window into the existing observed-action scorer."""
import argparse,hashlib,json,os
from pathlib import Path
from stage_observed_eval import stage,sha

def write(p,data):
    with p.open('x') as f:json.dump(data,f,ensure_ascii=False,allow_nan=False)
def read(p):return json.loads(p.read_bytes())
def digest(x):return hashlib.sha256(json.dumps(x,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()).hexdigest()
def prepare(site):
    c=read(site);out=site.parent;old=Path(c['actor_source']);h=old/'hot';cfg=read(old/'TRAIN.local.json');init=cfg['initial_actor']
    assert old.parent==out.parent and read(h/'EXIT.json')['exit_code']!=0 and not any((h/'resident/results').glob('*/CLOSED.json'))
    data=h/'windows/000000/cohort';plan=read(data/'SELECTED.json');order=plan['draws'];world=len(cfg['devices']);G=cfg['generation']['episodes_per_recording']
    assert len(order)*G==world*cfg['actor_batch']['microbatch_per_card'] and cfg['actor_batch']['gradient_accumulation_steps']==1
    wires=[];rows=[];ids=set()
    for rank in range(world):
        for draw in order[rank::world]:
            g=read(data/'groups'/str(draw['draw_index'])/'GENERATED.json')
            assert g['group_id']==draw['group_id'] and len(g['episodes'])==G
            for ep in g['episodes']:
                item,=ep['calls'];pk=item['packet'];rid=pk['request_id'];env=item['envelope']
                assert rid not in ids and env['request_id']==rid and env['actor']['checkpoint_sha256']==init['branch_ref']['sha256'] and env['actor']['step']==0
                assert env['actor']['policy_version']==init['version'] and digest(pk['wire'])==env['wire_sha256'] and digest(item['token_ids'])==env['token_sha256'] and digest(item['behavior_logprobs'])==env['behavior_logprobs_sha256'] and digest(item['prompt_token_ids'])==env['prompt_sha256']
                ids.add(rid);i=len(rows);wires.append(dict(row=i,request_id=rid,wire_sha256=env['wire_sha256'],wire=pk['wire']));rows.append(dict(row=i,request_id=rid,replicate=ep['replicate'],recording_id=draw['group_id'],prompt=item['prompt_token_ids'],tokens=item['token_ids'],log_probs=item['behavior_logprobs']))
    if c.get('diagnostic_widths'):
        write(out/'REPLAY-WIDTHS.json',dict(widths=c['diagnostic_widths'],same_action_max_abs=cfg['generation']['same_action_max_abs']))
    write(out/'WIRES.json',dict(policy_version=init['version'],rows=wires))
    write(out/'ACTIONS.json',dict(dataset=cfg['generation']['dataset_ref']['sha256'],policy_version=init['version'],wire_sha256=sha(out/'WIRES.json'),rows=rows))
    write(out/'ACTOR-START.json',init)
    write(out/'EXPERIMENT.json',dict(training_memory_gib=cfg['training_memory_gib'],actor_batch=cfg['actor_batch'],prepared_cache_bytes=cfg['generation']['runtime']['prepared_cache_bytes']))
    folder=out/'initial-adapter';folder.mkdir()
    for name,ref in init['assets'].items():
        logical=Path(cfg['capture_mounts']['logical_roots']['node_material'])
        src=Path(cfg['capture_mounts']['resident_input_root'])/'node_material'/Path(ref['path']).relative_to(logical)
        assert sha(src)==ref['sha256'];os.link(src,folder/name)
    extra=[]
    if 'predictor_trace' in c:
        write(out/'TRACE-CONFIG.json',c['predictor_trace']);extra=['actor_local_rollout.py']
    for n in ('retained_hf_fsdp_control.py','reference_batch.py',*extra):
        assert sha(old/n)==cfg['files'][n];os.link(old/n,out/n)
    stage(site)
    if 'paired_geometry_candidate' in c:
        # A changed actor path must supply its own fresh siblings; historical logp
        # is only retained for the prior failure. This run never updates weights.
        import time
        trial=c['paired_geometry_candidate']
        tested=read(out/'TRAIN.local.json')
        assert tested['observed_action_eval']['actor_batch']==cfg['actor_batch']
        geom=dict(cfg['actor_batch'],arithmetic=trial['arithmetic'])
        exp=dict(read(out/'EXPERIMENT.json'),node=cfg['generation']['target_node'],model=cfg['generation']['model']['name'],actor_batch=geom,episodes_per_recording=G,same_action_max_abs=cfg['generation']['same_action_max_abs'])
        # These are private, newly emitted files, not hardlinks to a closed source.
        (out/'EXPERIMENT.json').write_text(json.dumps(exp,indent=2))
        for name in ('bounded_actor_step.py','actor_local_alignment.py','actor_local_rollout.py'):
            candidate=(out/('candidate-'+name)) if (out/('candidate-'+name)).exists() else old/name
            if (out/name).exists():(out/name).unlink()
            os.link(candidate,out/name);tested['files'][name]=sha(out/name)
        tested['files']['EXPERIMENT.json']=sha(out/'EXPERIMENT.json')
        tested['actor_local_alignment']=tested.pop('observed_action_eval')
        tested['actor_local_alignment']['actor_batch']=geom
        (out/'TRAIN.local.json').write_text(json.dumps(tested,indent=2))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('site',type=Path);prepare(p.parse_args().site.resolve())
