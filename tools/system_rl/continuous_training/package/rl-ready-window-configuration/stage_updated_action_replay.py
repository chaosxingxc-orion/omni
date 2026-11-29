"""Bind saved behavior and the published adapter of its exact update to the existing replay diagnostic."""
import argparse,json,os,shutil,subprocess
from pathlib import Path
from stage_macro_continuation import read,pinned,sha,save
from stage_resident_action_replay import digest

def stage(owner,parent,target,release,plan):
    root=owner/'hot';cfg=read(owner/'TRAIN.local.json');g=cfg['generation'];cp=Path(cfg['restore_checkpoint']['directory'])
    ck=read(cp/'COMMITTED.json');policy=pinned(g['initial_policy_ref'])
    if (target.exists() or owner.parent!=target.parent or parent.parent!=owner.parent or
            not read(root/'EXIT.json')['exit_code'] or sha(cp/'COMMITTED.json')!=cfg['restore_checkpoint']['sha256'] or
            not ck['recoverable'] or ck['step']!=policy['step'] or not policy['version'].startswith('checkpoint-sha256:') or
            any((root/'resident/results').glob('*/CLOSED.json'))):raise ValueError('wrong failed restore')
    data=root/'windows/000000/cohort';order=read(data/'SELECTED.json')['draws'];seen=set();rows=[];wires=[]
    world=len(cfg['devices']);G=g['episodes_per_recording'];batch=cfg['actor_batch']
    if len(order)*G!=world*batch['microbatch_per_card']:raise ValueError('expected a full failed window')
    for rank in range(world):
        for d in order[rank::world]:
            group=read(data/'groups'/str(d['draw_index'])/'GENERATED.json')
            if group['group_id']!=d['group_id'] or len(group['episodes'])!=G:raise ValueError('group mismatch')
            for e in group['episodes']:
                item,=e['calls'];pk=item['packet'];rid=pk['request_id'];env=item['envelope'];act=env['actor']
                if (rid in seen or env['request_id']!=rid or act['checkpoint_sha256']!=cfg['restore_checkpoint']['sha256']
                        or act['step']!=ck['step'] or act['policy_version']!=policy['version'] or
                        any(digest(v)!=env[k] for v,k in ((pk['wire'],'wire_sha256'),(item['token_ids'],'token_sha256'),
                            (item['behavior_logprobs'],'behavior_logprobs_sha256'),(item['prompt_token_ids'],'prompt_sha256')))):
                    raise ValueError('changed actual action')
                seen.add(rid);i=len(rows);wires.append(dict(row=i,request_id=rid,wire_sha256=env['wire_sha256'],wire=pk['wire']))
                rows.append(dict(row=i,request_id=rid,replicate=e['replicate'],recording_id=d['group_id'],prompt=item['prompt_token_ids'],
                                 tokens=item['token_ids'],log_probs=item['behavior_logprobs']))
    target.mkdir(mode=0o700);old=read(parent/'TRAIN.local.json')
    exp=dict(read(parent/'EXPERIMENT.json'),actor_batch=batch)
    hashes=ck['ranks'][0]['files'];dst=target/'initial-adapter';dst.mkdir()
    assets={}
    for r in policy['assets']:
        f=Path(r['path']);n=f.name
        if f!=cp/'lora_adapter'/n or sha(f)!=r['sha256'] or hashes['lora_adapter/'+n]!=r['sha256']:raise ValueError('adapter does not belong to checkpoint')
        os.link(f,dst/n);assets[n]=r['sha256']
    for n,value in [('WIRES.json',dict(rows=wires,policy_version=policy['version'])),('EXPERIMENT.json',exp),
                    ('REPLAY-WIDTHS.json',dict(widths=plan['widths'])),('TRACE-CONFIG.json',plan['trace'])]:
        save(target/n,value)
    save(target/'ACTIONS.json',dict(rows=rows,dataset=g['dataset_ref']['sha256'],policy_version=policy['version'],wire_sha256=sha(target/'WIRES.json')))
    for n in old['files']:
        if not (target/n).exists():
            if n in ('observed_action_eval.py','resident_predictor_compare.py'):shutil.copyfile(release/n,target/n)
            elif n in cfg['files']:os.link(owner/n,target/n)
            else:os.link(parent/n,target/n)
        old['files'][n]=sha(target/n)
    subprocess.run(['cp','-al',str(parent/'tree'),str(target/'tree')],check=True)
    q=old['observed_action_eval'];q.update(weights_sha256=assets['adapter_model.safetensors'],adapter_files=assets,actor_batch=batch,
                  policy_kind='checkpoint',checkpoint_sha256=cfg['restore_checkpoint']['sha256'])
    old.update(hot=str(target/'hot'),name=target.name,timeout_seconds=plan['timeout_seconds'])
    save(target/'TRAIN.local.json',old)
if __name__=='__main__':
    p=argparse.ArgumentParser()
    for n in ('owner','parent','target','release','plan'):p.add_argument(n,type=Path)
    a=p.parse_args();stage(*(p.resolve() for p in (a.owner,a.parent,a.target,a.release)),read(a.plan))
