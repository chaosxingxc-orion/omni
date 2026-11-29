"""Join an immutable measured S2 screen with the actual S1 fold, at dataset granularity."""
import argparse,hashlib,json
from collections import Counter
from pathlib import Path
from curriculum import disposition,fold_gate
from package_flow import put,temporary,install
from reward_kernel import check

def doc(p):return json.loads(Path(p).read_bytes())
def pinned(r):
    b=Path(r['path']).read_bytes()
    check(len(b)==r['bytes'] and hashlib.sha256(b).hexdigest()==r['sha256'],'source drift')
    return json.loads(b)

def audit(site,policy):
    cfg=doc(site);ds=doc(cfg['dataset']);proof=pinned(ds['measured_sample_ref']);sup=pinned(proof['source'])
    check(proof['source']==ds['phase_frozen_upstream_ref'] and proof['candidate']==ds['candidate_dataset_ref']
          and ds['sampling']['split']=='TRAIN' and ds['sampling']['node']=='S2','wrong measured corpus')
    part=pinned(sup['source']['partition']);sel=set(proof['indices']);by={};parents={};freq=Counter()
    for row in part['rows']:
        if row['split']!='selection':continue
        key=row['packet']['sha256'];check(key not in by,'duplicate partition state');by[key]=row
    for p in sup['rows']:
        k=p['s1_response_ref']['sha256'];row=by[p['s1_packet_ref']['sha256']]
        check(row['packet']==p['s1_packet_ref'] and row['reference_id']==p['reference_id'] and k not in parents,
              'parent response or recording drift')
        ann=row['supervision']; exact=fold_gate(ann['present_types'],p['slot_types'],ann['annotated_types'])
        parents[k]=(row['reference_id'],frozenset(p['slot_types']),exact);freq[exact]+=1
    path=Path(cfg['roster']);counts=Counter();selected_counts=Counter();seen=set();recordings=set();bh=hashlib.sha256();out_n=0
    with temporary(path.parent) as (tmp,f):
        for pin in proof['blocks']:
            raw=(Path(cfg['blocks'])/('%06d'%pin['start'])/'RESULT.json').read_bytes()
            check(hashlib.sha256(raw).hexdigest()==pin['sha256'],'wrong score block')
            b=json.loads(raw);check(b['start']==pin['start']==len(seen) and b['config_sha256']==proof['config_sha256']
                and b['dataset']==proof['candidate']['sha256'] and b['end']-b['start']==len(b['rows']),'block lineage')
            for i,r in enumerate(b['rows'],b['start']):
                parent=r['s1_response_sha256'];rid,types,exact=parents[parent];typ=r['slot_type'];key=(rid,typ)
                check(r['row']==i and r['recording']==rid and typ in types and key not in seen and r['stratum'] in ('easy','hard'),'wrong parent/branch')
                seen.add(key);cell=('S1_exact' if exact else 'S1_not_exact')+'/'+r['stratum'];counts[cell]+=1
                if i in sel:selected_counts[cell]+=1
                kind=disposition('values',policy,'S2',observed=True,label_known=True,reachable=True,outcome=r['stratum'],parent_exact=exact)
                if kind=='node_error':
                    rec=dict(recording=rid,node='S2',slot=typ,s1_response=parent,s2_request=r['request_id'],
                             s2_response=r['response_sha256'],block=pin['sha256'],row=i,
                             source='historical_train_mining_only')
                    line=(json.dumps(rec,sort_keys=True,separators=(',',':'))+'\n').encode();f.write(line);bh.update(line);recordings.add(rid);out_n+=1
        check(len(seen)==proof['measured']==sup['counts']['slot_branches'] and sum(selected_counts.values())==len(sel)==ds['count']
              and all(sum(cnt for key,cnt in counts.items() if key.endswith('/'+s))==n for s,n in proof['population'].items()),'incomplete screen')
        import os
        f.flush();os.fsync(f.fileno())
        if not install(tmp,path):
            with path.open('rb') as existing:
                check(hashlib.file_digest(existing,'sha256').digest()==bh.digest(),'immutable output conflict')
    return put(Path(cfg['report']),dict(schema='historical-frozen-s1-conditioned-s2-audit-v1',
        scope='one supplied fold per audited parent, not all folds or a current policy',observed_branches=len(seen),
        parents_correct=freq[True],parents_not_exact=freq[False],branches=dict(counts),previously_selected=dict(selected_counts),
        eligible_hard_branches=out_n,eligible_hard_recordings=len(recordings),roster_digest=bh.hexdigest(),
        policy_digest=hashlib.sha256(Path(__file__).with_name('curriculum.json').read_bytes()).hexdigest() if policy==doc(Path(__file__).with_name('curriculum.json')) else None,
        source_digest=proof['source']['sha256'],measured_digest=ds['measured_sample_ref']['sha256'],model_calls=0))
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('site');p.add_argument('--policy',type=Path,default=Path(__file__).with_name('curriculum.json'))
    a=p.parse_args();print(json.dumps(audit(a.site,doc(a.policy)),indent=2))
