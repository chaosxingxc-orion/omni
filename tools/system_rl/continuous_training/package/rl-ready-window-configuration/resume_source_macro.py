"""Apply a qualified producer layout to the unspent suffix of one closed resident dataset."""
import argparse,os,sys,time,subprocess
from pathlib import Path
from stage_macro_continuation import read,sha,stage,pinned,save
from handoff_resident_after_close import wait
from resident_input_admission import source_draws,macro_order

def ref(p,at):return dict(path=str(at),sha256=sha(p),bytes=p.stat().st_size)
def replace_file(p,data):
    # Staged bundles share immutable file inodes. Never write through those links.
    new=p.with_name('.new-'+p.name);save(new,data);os.replace(new,p)

def plan(owner,qualified,seq):
    cfg=read(owner/'TRAIN.local.json');g=cfg['generation'];m=cfg['capture_mounts']
    role='node_material';material=Path(m['resident_input_root'])/role;logical=Path(m['logical_roots'][role])
    def load(r):return pinned(dict(r,path=str(material/Path(r['path']).relative_to(logical))))
    ds=load(g['dataset_ref']);old=load(ds['selected_ref']);proof=load(ds['measured_sample_ref'])
    q=qualified/'published';candidate=read(q/'DATASET.json')
    sel=pinned(dict(candidate['selected_ref'],path=str(q/'SELECTED.json')))
    checked=read(qualified/'CPU-CHECK.json');width=ds['specification']['queries_per_cohort'];world=len(cfg['devices'])
    if (checked['count']!=ds['count'] or checked['ranks']!=world or checked['width']!=width
        or ds['candidate_dataset_ref']!=candidate['candidate_dataset_ref'] or proof!=read(q/'SCREEN-SAMPLE.json')
        or 'source_macro_batches' in old or old['draws']!=source_draws(sel,proof,width,world)):
        raise ValueError('qualification or predecessor population differs')
    offset=g['start_recording']+(seq+1)*width
    layout=dict(sel['source_macro_batches']);policy=dict(layout['policy'],keep_prefix=offset)
    order=macro_order(layout['screen_prompt_tokens'],width,policy)
    sel=dict(old,source_macro_batches=dict(layout,policy=policy),draws=[old['draws'][j] for j in order])
    if source_draws(sel,proof,width,world)!=old['draws'] or sel['draws'][:offset]!=old['draws'][:offset]:
        raise ValueError('consumed prefix or sampling probabilities changed')
    return cfg,ds,sel,offset

def run(site,seq,dispatch):
    c=read(site);base=site.parent.parent
    owner,qual,dest=[base/c[k] for k in ('owner','qualified','destination')]
    if any(p.parent!=base for p in (owner,qual,dest)) or dest.exists():raise ValueError('target must be a fresh sibling')
    cfg,ds,sel,offset=plan(owner,qual,seq);h=owner/'hot';cid=read(h/'CONTAINER.json')['container_id']
    if cfg['boot_id']!=Path('/proc/sys/kernel/random/boot_id').read_text().strip():raise ValueError('boot changed')
    root=h/'resident/results'/f'{seq:06d}';pending=h/'windows'/f'{seq+1:06d}'/'cohort/RESIDENT-GENERATION-INTENT.json'
    wait(root/'CLOSED.json',cfg['continuous_actor']['deadline_epoch'])
    close=read(root/'CLOSED.json');r=pinned(close['result_ref']);cp=pinned(r['checkpoint_ref']);w=pinned(r['sampled_window_ref'])
    if (close['run_id']!=owner.name or close['sequence']!=seq or w['dataset_ref']!=cfg['generation']['dataset_ref']
        or w['end']!=offset or cp['recoverable'] is not True or cp['step']!=cp['clock']['successful_optimizer_steps']
        or cp['world_size']!=len(cfg['devices']) or r['optimizer_steps']!=1):raise ValueError('wrong committed window')
    if dispatch:
        if pending.exists() or subprocess.check_output(['docker','inspect','-f','{{.Name}} {{.State.Running}}',cid],text=True).strip()!='/'+owner.name+' true':
            raise ValueError('owner no longer at drained boundary')
        subprocess.run(['docker','stop','-t','2',cid],check=True);wait(h/'EXIT.json',time.time()+180)
        if pending.exists() or read(h/'EXIT.json')['container_id']!=cid:raise ValueError('unreconciled successor generation')
    stage(owner,seq,dest,owner,None)
    c=read(dest/'TRAIN.local.json');g=c['generation'];m=c['capture_mounts'];role='node_material'
    logical=Path(m['logical_roots'][role]);before=Path(g['dataset_ref']['path']).parent
    at=before.with_name(dest.name);folder=Path(m['resident_input_root'])/role/at.relative_to(logical)
    folder.mkdir();save(folder/'SELECTED.json',sel);ds=dict(ds,selected_ref=ref(folder/'SELECTED.json',at/'SELECTED.json'))
    save(folder/'DATASET.json',ds);g['dataset_ref']=ref(folder/'DATASET.json',at/'DATASET.json')
    invname=Path(g['input_inventory_ref']['path']).name;inv=read(dest/invname)
    for f in ('SELECTED.json','DATASET.json'):
        inv['files'][str(Path(role)/(at/f).relative_to(logical))]=sha(folder/f)
        inv['bytes']+=(folder/f).stat().st_size
    inv.update(dataset_ref=g['dataset_ref'],selected_ref=ds['selected_ref'])
    replace_file(dest/invname,inv);g['input_inventory_ref']=ref(dest/invname,'/sealed/'+invname)
    c['configuration_sha256'][invname]=sha(dest/invname)
    n='resident_input_admission.py';os.unlink(dest/n);os.link(site.parent/n,dest/n);c['files'][n]=sha(dest/n)
    if any(cp['contract']['sources'][k]!=c['files'][k] for k in ('bounded_actor_step.py','events.py','retained_attention_candidate.py','retained_hf_fsdp_control.py')):
        raise ValueError('source layout cannot change actor arithmetic')
    c.pop('batch_migration',None);c.pop('qualified_b_transition',None)
    replace_file(dest/'TRAIN.local.json',c)
    cmd=[sys.executable,'-B',str(dest/'launch_retained_hf_fsdp.py'),'--config',str(dest/'TRAIN.local.json')]
    subprocess.run(cmd+['--check-capture'],check=True)
    print('admitted',dest.name,'step',cp['step'],'offset',offset,'dataset',g['dataset_ref']['sha256'],flush=True)
    if dispatch:os.execv(sys.executable,cmd)
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('site',type=Path);p.add_argument('sequence',type=int);p.add_argument('--dispatch',action='store_true')
    a=p.parse_args();run(a.site.resolve(),a.sequence,a.dispatch)
