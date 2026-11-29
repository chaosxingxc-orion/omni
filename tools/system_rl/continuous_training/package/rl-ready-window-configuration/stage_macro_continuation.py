"""Resume a closed dataset cursor; promote only a bound, repeated real-window A/B."""
import argparse,hashlib,json,os,shutil,subprocess
from pathlib import Path

def read(p):return json.loads(p.read_bytes())
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def pinned(ref):
    p=Path(ref['path'])
    if sha(p)!=ref['sha256'] or p.stat().st_size!=ref['bytes']:raise ValueError('changed '+p.name)
    return read(p)
def save(p,value):p.write_text(json.dumps(value,indent=2))

def stage(owner,seq,dest,release,bench):
    owner=owner.resolve(strict=True);dest=dest.resolve();release=release.resolve(strict=True)
    if dest.parent!=owner.parent or dest.exists():raise ValueError('fresh sibling target required')
    cfg=read(owner/'TRAIN.local.json');root=owner/'hot/resident/results'/f'{seq:06d}'
    cl=read(root/'CLOSED.json');res=pinned(cl['result_ref']);checkpoint=pinned(res['checkpoint_ref'])
    w=pinned(res['sampled_window_ref']);g=cfg['generation'];m=cfg['capture_mounts']
    policy=pinned(res['policy_ref']);ds=g['dataset_ref']
    if (cl['run_id']!=owner.name or cl['sequence']!=seq or res['status']!='updated' or
        not checkpoint['recoverable'] or checkpoint['step']!=policy['step'] or w['dataset_ref']!=ds or
        not w['start']<w['end'] or res['checkpoint_ref']['path']!=str(root/f"step-{checkpoint['step']}"/'COMMITTED.json')):
        raise ValueError('unbound predecessor')
    replacements={'resident.py','resident_dataset_commands.py','launch_retained_hf_fsdp.py'}
    previous=pinned(dict(g['alignment_ref'],path=str(owner/Path(g['alignment_ref']['path']).name)))
    if bench:
        b=read(bench/'TRAIN.local.json');hot=bench/'hot';done=read(hot/'EXIT.json')
        if any(sha(bench/n)!=b['files'][n] for n in ('EXPERIMENT.json','WIRES.json','ACTIONS.json','actor_local_alignment.py')):
            raise ValueError('benchmark inputs changed after execution')
        if (done['failure'] or done['exit_code'] or done['complete_ranks']!=len(cfg['devices']) or
            done['container_id']!=read(hot/'CONTAINER.json')['container_id'] or
            read(hot/'INTENT.json')['config_sha256']!=sha(bench/'TRAIN.local.json') or
            b['source_pins']!=previous['source_pins'] or b['actor_local_alignment']['weights_sha256']!=previous['weights_sha256'] or
            b['files']['WIRES.json']!=previous['files']['WIRES.json'] or b['devices']!=cfg['devices']):
            raise ValueError('no matched, successful A/B run')
        rows=[read(hot/f'rank-{k}/RESULT.json') for k in b['devices']]
        plan=read(bench/'EXPERIMENT.json')['rollout_ab'];r=rows[0];trials=r['trials'];order=plan['order']
        if (not all(x==r for x in rows) or not r['passed'] or r['optimizer_steps']!=0 or
            [t['prompts_per_rank'] for t in trials]!=order or min(order.count(n) for n in set(order))<2 or
            any(not t['identical'] or not 0<=max(t['scorer_error'],t['behavior_error'])<=g['same_action_max_abs']
                or t['seconds']<=0 for t in trials) or
            max(t['seconds'] for t in trials if t['prompts_per_rank']!=1)>
            (1-plan['min_wall_reduction'])*min(t['seconds'] for t in trials if t['prompts_per_rank']==1)):
            raise ValueError('no repeatable rollout benefit')
        changed={'bounded_actor_step.py','retained_attention_candidate.py','actor_local_rollout.py'}
        for n in changed:
            if b['files'][n]!=sha(release/n) or sha(bench/n)!=b['files'][n]:raise ValueError('changed candidate '+n)
        replacements|=changed|{'resident.py','resident_dataset_commands.py','resident_s1_window.py','resident_s1_result.py'}
        previous=dict(previous,predecessor_alignment_sha256=g['alignment_ref']['sha256'],rank_evidence={str(k):sha(hot/f'rank-{k}/RESULT.json') for k in b['devices']},actions=r['trials'][-1]['tokens'],files=dict(previous['files'],**{n:b['files'][n] for n in changed}),
            max_abs=max(t['scorer_error'] for t in trials),config_sha256=sha(bench/'TRAIN.local.json'),
            exit_sha256=sha(hot/'EXIT.json'),macro_rollout_result_sha256=sha(hot/'rank-0/RESULT.json'))
        g['rollout_prompts_per_rank']='macro'
    dest.mkdir(mode=0o700)
    alg=Path(g['alignment_ref']['path']).name
    for n in set(cfg['files'])|set(cfg['configuration_sha256']):
        if Path(n).name!=n or sha(owner/n)!=(cfg['files']|cfg['configuration_sha256'])[n]:raise ValueError('changed '+n)
        if n in replacements:shutil.copyfile(release/n,dest/n)
        elif n==alg and bench:save(dest/n,previous)
        else:os.link(owner/n,dest/n)
        if n in cfg['files']:cfg['files'][n]=sha(dest/n)
        if n in cfg['source_pins']:cfg['source_pins'][n]=sha(dest/n)
        if n in cfg['configuration_sha256']:cfg['configuration_sha256'][n]=sha(dest/n)
    g['alignment_ref']=dict(g['alignment_ref'],sha256=sha(dest/alg),bytes=(dest/alg).stat().st_size)
    for n in ('tree',):subprocess.run(['cp','-al','--',str(owner/n),str(dest/n)],check=True)
    projected=dest.parent/(dest.name+'-inputs')
    subprocess.run(['cp','-al','--',m['resident_input_root'],str(projected)],check=True)
    role='resume_policy_'+str(checkpoint['step']);m['resident_input_root']=str(projected);m['logical_roots'][role]=str(root);m['formal_input_roles'].append(role)
    src=projected/role;src.mkdir();subprocess.run(['cp','-al',str(root/'publication'),str(src/'publication')],check=True)
    cp=Path(res['checkpoint_ref']['path']).parent;cp_dest=src/cp.name;cp_dest.mkdir()
    os.link(cp/'COMMITTED.json',cp_dest/'COMMITTED.json')
    subprocess.run(['cp','-al',str(cp/'lora_adapter'),str(cp_dest/'lora_adapter')],check=True)
    roles=m['logical_roots'];key='node_material'
    dataset=read(projected/key/Path(ds['path']).relative_to(roles[key]));width=dataset['specification']['queries_per_cohort']
    if not w['end']<dataset['count']:raise ValueError('dataset has no remaining window')
    g.update(initial_policy_ref=res['policy_ref'],start_recording=w['end'],seed_sequence_offset=seq+1+g.get('seed_sequence_offset',0))
    cfg.pop('initial_actor',None);cfg.update(name=dest.name,hot=str(dest/'hot'),
        restore_checkpoint=dict(directory=str(cp),sha256=res['checkpoint_ref']['sha256']),
        restore_command=dict(owner=str(owner),sequence=seq,closure_sha256=sha(root/'CLOSED.json')))
    sources=checkpoint['contract']['sources'];cfg['continuation'].update(prior_step=checkpoint['step'],zero_result_refs=[],
        predecessor_driver_sha256=sources['bounded_actor_step.py'],predecessor_control_sha256=sources['retained_hf_fsdp_control.py'])
    if bench:
        names=('events.py','bounded_actor_step.py','retained_attention_candidate.py','retained_hf_fsdp_control.py')
        cfg['batch_migration']=dict(prior_sha256=res['checkpoint_ref']['sha256'],predecessor_sources={n:sources[n] for n in names},
                                   candidate_sources={n:cfg['files'][n] for n in names})
    cfg['continuous_actor'].update(run_id=dest.name,max_commands=1+(dataset['count']-w['end']+width-1)//width)
    save(dest/'TRAIN.local.json',cfg)
    print(json.dumps(dict(next_record=w['end'],checkpoint_step=checkpoint['step'],macro=bool(bench))))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('owner',type=Path);p.add_argument('sequence',type=int)
    p.add_argument('dest',type=Path);p.add_argument('--release',type=Path,required=True);p.add_argument('--bench',type=Path)
    a=p.parse_args();stage(a.owner,a.sequence,a.dest,a.release,a.bench)
