"""Assemble a new local-only training bundle from approved arithmetic, inputs and trainer."""
import argparse,hashlib,json,os,subprocess,time
from pathlib import Path


def read(p):return json.loads(p.read_bytes())
def pin(p,visible=None):
    data=p.read_bytes()
    return dict(path=str(visible or p),bytes=len(data),sha256=hashlib.sha256(data).hexdigest())
def clone(src,dst):
    subprocess.run(['cp','-al','--',str(src),str(dst)],check=True)
def emit(p,x):
    with p.open('x') as f:json.dump(x,f,indent=2);f.flush();os.fsync(f.fileno())

def alignment_member(root,name):
    if not isinstance(name,str) or Path(name).name!=name or Path(name).suffix!='.json':
        raise ValueError('alignment_report must name one local JSON member')
    path=root/name
    if path.is_symlink() or not path.is_file():raise ValueError('missing local alignment_report')
    return path

def window_count(cfg,index,report):
    count=index.get('branches',index['recordings']);width=report['recordings']
    if type(count)!=int or type(width)!=int or width<=0 or count<=0 or (count%width and 'branches' not in index):
        raise ValueError('locked dataset does not fit the qualified window')
    n=(count+width-1)//width
    if 'windows' in cfg and (type(cfg['windows'])!=int or cfg['windows']!=n):
        raise ValueError('configured windows do not cover the complete dataset')
    return n


def stage(config):
    c=read(config); d=config.parent.resolve();base=d.parent
    old,align,dataset=[Path(c[k]).resolve(strict=True) for k in ('trainer','qualification','dataset')]
    if any(p.parent!=base for p in (old,align,dataset)) or (d/'TRAIN.local.json').exists():raise ValueError('invalid destination')
    for member in ('slot_stages.py','slot_stage_knowledge.py','INPUT-TEMPLATE.json','CONSUMER-TEMPLATE.json','OFFICIAL-SOURCE.json',*c['release_files']):
        if Path(member).name!=member or not (d/member).is_file():raise ValueError('missing release member: '+member)
    cfg=read(old/'TRAIN.local.json');cal=read(align/'TRAIN.local.json');index=read(dataset/'INPUTS.json')
    report_path=alignment_member(d,c['alignment_report'])
    report=read(report_path);exp=read(align/'EXPERIMENT.json')
    if report['config_sha256']!=pin(align/'TRAIN.local.json')['sha256']:raise ValueError('wrong qualification')
    if 'actor_start' in c:
        start=read(alignment_member(d,c['actor_start']))
        if any(start[k]!=cfg[k] for k in ('training','devices','image')):raise ValueError('source worker differs from requested actor')
        cfg.update(initial_actor=start,lineage=start['lineage'],actor_batch=start['actor_batch'])
    windows=window_count(c,index,report)
    mounts=cfg['capture_mounts'];inputs=base/(d.name+'-inputs');capture=base/(d.name+'-capture')
    clone(Path(mounts['resident_input_root']),inputs);clone(Path(mounts['root']),capture)
    for role,logical in index['logical_roots'].items():
        if logical!=mounts['logical_roots'][role]:raise ValueError('logical data mount changed')
        for x in (dataset/role).rglob('*'):
            rel=x.relative_to(dataset);to=inputs/rel
            if x.is_dir():to.mkdir(exist_ok=True)
            elif not to.exists():os.link(x,to)
            elif pin(to)['sha256']!=index['files'][str(rel)]:raise ValueError('existing data conflicts: '+str(rel))
    if 'start_assets' in c:
        for role,paths in c['start_assets'].items():
            root=Path(mounts['logical_roots'][role])
            for ref in paths:
                rel=Path(ref['path']).relative_to(root)
                if '..' in rel.parts:raise ValueError('invalid start asset')
                source=d/'start-assets'/role/rel
                if pin(source,ref['path'])!=ref:raise ValueError('unbound start asset')
                dest=inputs/role/rel;dest.parent.mkdir(parents=True,exist_ok=True)
                if dest.exists():
                    if pin(dest,ref['path'])!=ref:raise ValueError('conflicting start asset')
                else:os.link(source,dest)
    overlay=capture/'overlays'/cfg['generation']['runtime']['sources']['fresh_adapter']
    # Replace only the new directory entry, without mutating the source hardlink.
    overlay.unlink();os.link(d/'fresh_adapter.py',overlay)
    mounts['overlays'][cfg['generation']['runtime']['sources']['fresh_adapter']]=pin(overlay)['sha256']
    for role,member in c.get('scorer_overlays',{}).items():
        if role!='capture_source' or member not in c['release_files']:raise ValueError('unsupported scorer binding')
        key=cfg['generation']['runtime']['sources'][role];file=capture/'overlays'/key
        if pin(file)['sha256']!=mounts['overlays'][key]:raise ValueError('unbound original scorer')
        file.unlink();os.link(d/member,file);mounts['overlays'][key]=pin(file)['sha256']
    mounts.update(root=str(capture),resident_input_root=str(inputs))
    clone(old/'tree',d/'tree')
    cfg['files'].pop('finalized_generation')
    for n in list(cfg['files']):
        if not (d/n).exists():
            s=(align/n if n in cal['files'] else old/n)
            os.link(s,d/n)
    for n in c['release_files']+list(cfg['files']):cfg['files'][n]=pin(d/n)['sha256']
    cfg['source_pins']['retained_hf_fsdp_control.py']=cfg['files']['retained_hf_fsdp_control.py']
    g=cfg['generation'];g.pop('generation_inventory_ref');g.pop('pending_capture_ref')
    template=read(d/'INPUT-TEMPLATE.json'); template['consumer_config_ref']=pin(d/'CONSUMER-TEMPLATE.json','/sealed/CONSUMER-TEMPLATE.json')
    if 'actor_start' in c:
        g.update(target_node=template['sampling']['node'],first_window_same_action=True)
    emit(d/'RESIDENT-TEMPLATE.json',template)
    def sealed(n):return pin(d/n,'/sealed/'+n)
    os.link(dataset/'INPUTS.json',d/'DATASET-INPUTS.json')
    g.update(rollout_backend='resident_hf',initial_policy_ref=template['policy']['current_ref'],
         input_template_ref=sealed('RESIDENT-TEMPLATE.json'),dataset_ref=index['dataset_ref'],alignment_ref=sealed(report_path.name),
         input_inventory_ref=sealed('DATASET-INPUTS.json'),model=dict(g['model'],name=exp['model']),root_seed=c['root_seed'],
         initial_adapter_sha256=report['weights_sha256'],episodes_per_recording=exp['episodes_per_recording'],
         same_action_max_abs=exp['same_action_max_abs'],learning_version_prefix=c['learning_version_prefix'],
         screened_s1_parser_refs={n:sealed(n) for n in ('slot_stages.py','slot_stage_knowledge.py')},
         official_source_config_ref=sealed('OFFICIAL-SOURCE.json'))
    cfg['configuration_sha256']={n:pin(d/n)['sha256'] for n in ('RESIDENT-TEMPLATE.json','CONSUMER-TEMPLATE.json',report_path.name,'DATASET-INPUTS.json','OFFICIAL-SOURCE.json','slot_stages.py','slot_stage_knowledge.py')}
    cfg.update(name=d.name,hot=str(d/'hot'),boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip())
    if 'rollout_prompts_per_rank' in c:
        value=c['rollout_prompts_per_rank']
        if value!='macro' and (type(value)!=int or value<1):raise ValueError('invalid rollout prompts per rank')
        g['rollout_prompts_per_rank']=value
    if 'recover_first_window_from' in c:
        prior=Path(c['recover_first_window_from'])
        if prior.resolve()!=prior or prior.parent!=base or prior==d:raise ValueError('invalid recovery source')
        oldcfg=read(prior/'TRAIN.local.json');h=prior/'hot';w=h/'windows/000000'
        if (oldcfg['initial_actor']!=cfg['initial_actor'] or oldcfg['generation']['dataset_ref']!=g['dataset_ref']
                or oldcfg['existing_guard']!=cfg['existing_guard'] or oldcfg['boot_id']!=cfg['boot_id']
                or oldcfg['generation']['root_seed']!=g['root_seed']):raise ValueError('changed recovery lineage')
        g['closed_first_window']=dict(window=str(w),inventory=pin(w/'cohort/GENERATION-INVENTORY.json'),
            config=pin(prior/'TRAIN.local.json'),terminal=pin(h/'EXIT.json'))
    cfg['continuous_actor'].update(run_id=d.name,max_commands=windows+1,deadline_epoch=time.time()+c['watchdog_seconds'])
    emit(d/'TRAIN.local.json',cfg)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('config',type=Path);stage(p.parse_args().config.resolve())
