"""Bind the measured subset to a new resident bundle, reusing staged candidate assets."""
import argparse,hashlib,json,os,subprocess
from pathlib import Path
from stage_resident_dataset_training import stage,emit,pin,read,clone

def prepare(c):
    dest=Path(c['target']);old=Path(c['candidate_run']);source=Path(c['candidate_inputs']);closed=Path(c['published'])
    require=lambda ok,msg: None if ok else (_ for _ in ()).throw(ValueError(msg))
    require(not (dest/'DEPLOY.local.json').exists() and all(x.parent==dest.parent for x in (source,old)), 'foreign or previously staged run')
    t=read(old/'TRAIN.local.json');term=read(old/'hot/EXIT.json')
    require(term['container_id']==read(old/'hot/CONTAINER.json')['container_id'] and not any((old/'hot/resident/results').glob('*/CLOSED.json'))
            and not any((old/'hot/resident/results').glob('*/rank-*/LOSS.json')),'attempt already consumed')
    config=read(old/'DEPLOY.local.json');index=read(source/'INPUTS.json');ds=read(closed/'DATASET.json');sel=read(closed/'SELECTED.json')
    require(ds['candidate_dataset_ref']==index['dataset_ref'] and ds['phase_frozen_upstream_ref']==read(old/'INPUT-TEMPLATE.json')['phase_frozen_upstream_ref']
            and ds['statistics']['counts']==read(closed/'SCREEN-SAMPLE.json')['counts'],'wrong measured dataset')
    role='node_material';logical=Path(index['logical_roots'][role]);local=Path(ds['selected_ref']['path']).parent
    for n in ['SELECTED.json','NODE-POOL.json','SCREEN-SAMPLE.json']:
        ref={'SELECTED.json':ds['selected_ref'],'NODE-POOL.json':ds['screen_ref'],'SCREEN-SAMPLE.json':ds['measured_sample_ref']}[n]
        require(pin(closed/n,local/n)==ref,'changed '+n)
    data=Path(c['dataset']);data.mkdir()
    refs={};total=0
    def linkref(ref,*,parse=True,new=False):
        nonlocal total
        rel=Path(ref['path']).relative_to(logical);key=str(Path(role)/rel)
        require('..' not in rel.parts,'invalid member')
        src=closed/rel.name if new else source/key
        if key not in refs:
            if new:require(pin(src,ref['path'])==ref,'changed measured member')
            else:require(index['files'].get(key)==ref['sha256'] and src.stat().st_size==ref['bytes'],'unregistered candidate member')
            to=data/key;to.parent.mkdir(parents=True,exist_ok=True);os.link(src,to);refs[key]=ref['sha256'];total+=ref['bytes']
        else:require(refs[key]==ref['sha256'],'duplicate reference differs')
        return read(src) if parse else None
    dsref=pin(closed/'DATASET.json',local/'DATASET.json')
    for ref in [dsref,ds['selected_ref'],ds['screen_ref'],ds['measured_sample_ref']]:linkref(ref,new=True,parse=False)
    for ref in [ds['statistics']['inputs_ref'],ds['phase_frozen_upstream_ref'],ds['candidate_dataset_ref']]:linkref(ref,parse=False)
    recordings=set();branches=set()
    for d in sel['draws']:
        r=linkref(d['record_ref']);o=linkref(d['recording_origin_ref']);obs=linkref(r['screen_observation_ref'])
        linkref(obs['s1_response_ref'],parse=False);linkref(o['audio_ref'],parse=False);linkref(r['online']['node_input_ref'],parse=False)
        key=(r['recording_ref_id'],obs['slot_type']);require(key not in branches and key[0]==o['recording_ref_id'],'repeated branch')
        branches.add(key);recordings.add(key[0])
    require(len(recordings)==ds['statistics']['recordings'] and len(branches)==ds['count'],'bad population')
    emit(data/'INPUTS.json',dict(index,dataset_ref=dsref,selected_ref=ds['selected_ref'],recordings=len(recordings),branches=len(branches),bytes=total,files=refs))
    newset=set(c['overrides'])
    for n in [*config['release_files'],config['actor_start'],config['alignment_report'],'OFFICIAL-SOURCE.json','slot_stage_knowledge.py','slot_stages.py','stage_resident_dataset_training.py','CONSUMER-TEMPLATE.json']:
        if n not in newset:os.link(old/n,dest/n)
    clone(old/'start-assets',dest/'start-assets');template=read(old/'INPUT-TEMPLATE.json')
    logical_sampling=local/'SAMPLING.json';sam=dest/'start-assets'/role/logical_sampling.relative_to(logical);sam.parent.mkdir(parents=True,exist_ok=True)
    emit(sam,ds['sampling']);sr=pin(sam,logical_sampling)
    template.update(sampling=ds['sampling'],screen_ref=ds['screen_ref'],sampling_config_ref=sr)
    template['sampling_lineage']['sampling']=ds['sampling']['seed']
    emit(dest/'INPUT-TEMPLATE.json',template);config['start_assets'][role].append(sr)
    config['dataset']=str(data);config.pop('windows',None)
    emit(dest/'DEPLOY.local.json',config);stage(dest/'DEPLOY.local.json')
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('site',type=Path);prepare(read(p.parse_args().site))
