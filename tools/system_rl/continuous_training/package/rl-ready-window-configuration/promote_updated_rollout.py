"""Release a measured updated-policy rollout only after a matching closed, successful ABBA."""
import argparse,os,sys,subprocess,time,shutil
from pathlib import Path
from handoff_resident_after_close import wait
from stage_macro_continuation import read,sha,save,pinned

def run(template,ab,dest,release,failed):
    cfg=read(template/'TRAIN.local.json');test=read(ab/'TRAIN.local.json');q=test['actor_local_alignment'];cp=cfg['restore_checkpoint']
    if (not all(p.parent==template.parent for p in (ab,dest,failed)) or dest.exists()
            or cfg['devices']!=test['devices'] or cfg['existing_guard']!=test['existing_guard']
            or q.get('policy_kind')!='checkpoint' or cp['sha256']!=q['checkpoint_sha256'] or
            test['lora_row_geometry']!=dict(cfg['lora_row_geometry'],paired_b=True)):
        raise ValueError('different actor, checkpoint, topology or rollout geometry')
    src=read(failed/'TRAIN.local.json');h=failed/'hot'
    if (src['restore_checkpoint']!=cp or read(h/'EXIT.json')['exit_code']==0 or any((h/'resident/results').glob('*/CLOSED.json'))
            or any((h/'resident/results').glob('*/rank-*/LOSS.json')) or
            src['generation']['start_recording']!=cfg['generation']['start_recording'] or (template/'hot').exists()):
        raise ValueError('cannot reissue consumed or unknown optimizer work')
    wait(ab/'hot/EXIT.json',time.time()+test['timeout_seconds']+300)
    end=read(ab/'hot/EXIT.json')
    if (end['exit_code'] or end['failure'] or end['complete_ranks']!=len(cfg['devices'])
            or end['container_id']!=read(ab/'hot/CONTAINER.json')['container_id']
            or read(ab/'hot/INTENT.json')['config_sha256']!=sha(ab/'TRAIN.local.json')):
        raise ValueError('updated-window ABBA did not pass')
    recs=[read(ab/f'hot/rank-{i}/RESULT.json') for i in cfg['devices']];r=recs[0]
    trials=r['trials'];exp=read(ab/'EXPERIMENT.json');order=exp['rollout_ab']['order']
    if (not all(x==r for x in recs) or r['optimizer_steps']!=0 or not r['passed'] or
        [x['prompts_per_rank'] for x in trials]!=order or min(order.count(i) for i in set(order))<2
        or min(t['seconds'] for t in trials)<=0 or not all(t['identical'] for t in trials)
        or max(max(t['behavior_error'],t['scorer_error']) for t in trials)>cfg['generation']['same_action_max_abs']
        or 1-max(t['seconds'] for t in trials if t['prompts_per_rank']!=1)/min(t['seconds'] for t in trials if t['prompts_per_rank']==1)<exp['rollout_ab']['min_wall_reduction']):
        raise ValueError('insufficient updated precision/performance evidence')
    if cfg['files']['actor_local_rollout.py']!=test['files']['actor_local_rollout.py'] or cfg['files']['retained_attention_candidate.py']!=test['files']['retained_attention_candidate.py']:
        raise ValueError('different macro sampler')
    dest.mkdir(mode=0o700)
    report=Path(cfg['generation']['alignment_ref']['path']).name
    for n in set(cfg['files'])|set(cfg['configuration_sha256']):
        if sha(template/n)!=(cfg['files']|cfg['configuration_sha256'])[n]:raise ValueError('template drift')
        if n=='lora_row_precision.py':
            if sha(ab/n)!=test['files'][n]:raise ValueError('unqualified B kernel')
            os.link(ab/n,dest/n)
        elif n in ('bounded_actor_step.py','resident_s1_window.py'):shutil.copyfile(release/n,dest/n)
        elif n==report:continue
        else:os.link(template/n,dest/n)
        if n in cfg['files']:cfg['files'][n]=sha(dest/n)
    op='lora_row_precision.py'
    summary=dict(passed=True,checkpoint=cp['sha256'],kernel=cfg['files'][op],ab_config=sha(ab/'TRAIN.local.json'),
                 max_abs=max(max(t['behavior_error'],t['scorer_error']) for t in trials),trials=trials)
    proof=dest/'UPDATED-AB.json';save(proof,summary)
    def sealed(p):return dict(path='/sealed/'+p.name,bytes=p.stat().st_size,sha256=sha(p))
    old=pinned(dict(cfg['generation']['alignment_ref'],path=str(template/report)))
    save(dest/report,dict(old,updated_qualification=sealed(proof),files=dict(old['files'],**{n:cfg['files'][n] for n in (op,'bounded_actor_step.py')})))
    cfg['configuration_sha256'].update({proof.name:sha(proof),report:sha(dest/report)})
    cfg['generation']['alignment_ref']=sealed(dest/report)
    prior=read(Path(cp['directory'])/'COMMITTED.json')['contract']['lora_arithmetic']
    cfg['lora_row_geometry']=test['lora_row_geometry']
    cfg['qualified_b_transition']=dict(checkpoint=cp['sha256'],result_ref=sealed(proof),
        **{'from':prior,'to':dict(geometry=test['lora_row_geometry'],source_sha256=cfg['files'][op])})
    cfg['batch_migration']['candidate_sources']['bounded_actor_step.py']=cfg['files']['bounded_actor_step.py']
    cfg.update(name=dest.name,hot=str(dest/'hot'));cfg['continuous_actor']['run_id']=dest.name
    subprocess.run(['cp','-al',str(template/'tree'),str(dest/'tree')],check=True)
    save(dest/'TRAIN.local.json',cfg);command=[sys.executable,'-B',str(dest/'launch_retained_hf_fsdp.py'),'--config',str(dest/'TRAIN.local.json')]
    subprocess.run(command+['--check-capture'],check=True)
    os.execv(sys.executable,command)
if __name__=='__main__':
    p=argparse.ArgumentParser()
    for n in ('template','ab','dest','release','failed'):p.add_argument(n,type=Path)
    a=p.parse_args();run(*(v.resolve() for v in (a.template,a.ab,a.dest,a.release,a.failed)))
