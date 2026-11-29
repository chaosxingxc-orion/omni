"""Seal a consumer-readable S2 dataset from the measured, stratified TRAIN sample."""
import argparse,hashlib,json,math,random
from collections import Counter
from pathlib import Path
from s2_block_eval import seal,require,sha

def materialize(cfg,screen,dest,visible,macro_policy=None):
    c=json.loads(cfg.read_bytes()); base=Path(c['logical']);root=Path(c['actual'])
    def get(ref):
        rel=Path(ref['path']).relative_to(base);require('..' not in rel.parts,'unsafe input')
        raw=(root/rel).read_bytes();require(len(raw)==ref['bytes'] and sha(raw)==ref['sha256'],'input changed')
        return json.loads(raw)
    def publish(name,row):
        p=dest/name;seal(p,row);v=p.read_bytes();return dict(path=str(visible/name),sha256=sha(v),bytes=len(v))
    a=json.loads((screen/'SAMPLED.json').read_bytes());ds=get(c['dataset']);src=get(ds['selected_ref']);parent=get(ds['screen_ref'])
    pol=json.loads(Path(c['sampling']).read_bytes())
    require(a['policy']==pol and a['candidate']==c['dataset'] and a['source']==ds['phase_frozen_upstream_ref'] and a['measured']==ds['count']
            and a['optimizer_steps']==0 and pol['replacement'] is False,'unbound sample')
    status=[];recordings=[];hashes=[];rawcfg=sha(cfg.read_bytes())
    for lo in range(0,ds['count'],c['block_size']):
        p=screen/'blocks'/f'{lo:06}'/'RESULT.json';raw=p.read_bytes();r=json.loads(raw);hi=min(lo+c['block_size'],ds['count'])
        require((r['config_sha256'],r['dataset'],r['start'],r['end'])==(rawcfg,c['dataset']['sha256'],lo,hi)
                and [x['row'] for x in r['rows']]==list(range(lo,hi)),'changed screening block')
        hashes.append(dict(start=lo,sha256=sha(raw)))
        status.extend(x['stratum'] for x in r['rows']);recordings.extend(x['recording'] for x in r['rows'])
    pop=Counter(status);w=pol['weights'];ix=a['indices'];cnt=Counter(status[i] for i in ix);n=len(ix)
    require(pop==a['population'] and cnt==a['counts'] and set(cnt)==set(w)=={'hard','easy'} and
            all(cnt[k]*sum(w.values())==n*w[k] for k in w) and n==len(set(ix)) and
            a['sample_refs']==[src['draws'][i]['record_ref'] for i in ix],'invalid quota or membership')
    rem=cnt.copy();used=Counter();draws=[]
    for j,i in enumerate(ix):
        k=status[i];row=src['draws'][i];inclusion=cnt[k]/pop[k]
        # One source (SLURP); the shuffled stratum allocation and the remaining
        # candidates in that stratum determine the conditional record probability.
        require(row['cell']['source']=='SLURP','unexpected source for single-source sampling')
        q=(rem[k]/(n-j))/(pop[k]-used[k])
        draws.append(dict(row,draw_index=j,cell=dict(row['cell'],outcome=k),cell_draw_index=used[k],
            conditional_source_probability=1.,conditional_within_cell_probability=q,
            inclusion_probability=inclusion,conditional_record_probability=q,random_output_position_probability=inclusion/n,
            probability_scope='frozen S2 measured stratum; random draw without replacement'))
        used[k]+=1;rem[k]-=1
    layout={}
    if macro_policy is not None:
        from resident_input_admission import macro_order, source_draws
        policy=json.loads(macro_policy.read_bytes())
        width=ds['specification']['queries_per_cohort']
        by_block={}
        for j,i in enumerate(ix):
            by_block.setdefault(i//c['block_size']*c['block_size'],[]).append((j,i))
        lengths=[None]*n
        expected_blocks={b['start']:b['sha256'] for b in hashes}
        for lo,positions in by_block.items():
            folder=screen/'blocks'/f'{lo:06}'
            raw=(folder/'RESULT.json').read_bytes()
            require(sha(raw)==expected_blocks[lo],'length block changed')
            rows=json.loads(raw)['rows']
            for j,i in positions:
                row=rows[i-lo];reply=json.loads((folder/f'{i}.reply.json').read_bytes())
                require(reply['row']==i==row['row'] and reply['http_status']==200 and
                        reply['request_id']==row['request_id'] and
                        sha(reply['response'].encode())==reply['response_sha256']==row['response_sha256'],
                        'length evidence differs from measured record')
                body=json.loads(reply['response'])
                require(body['model']==c['model'],'length measured on different model')
                lengths[j]=body['usage']['prompt_tokens']
        order=macro_order(lengths,width,policy)
        layout['source_macro_batches']=dict(schema='sealed-source-macro-batches-v1',width=width,
                policy=policy,source_indices=ix,screen_prompt_tokens=lengths)
        draws=[draws[j] for j in order]
        source_draws(dict(draws=draws,**layout),a,width,policy['ranks'])
    dest.mkdir(parents=True,exist_ok=True);receipt=publish('SCREEN-SAMPLE.json',dict(a,blocks=hashes,config_sha256=rawcfg))
    sampling=dict(ds['sampling'],sample_count=n,seed=pol['seed'],purpose='train',measured_sample_ref=receipt)
    scope='measured_S2_TRAIN_stratified'
    pool=publish('NODE-POOL.json',dict(parent,population_scope=scope,sampling=sampling,candidate_count=ds['count'],population=n,
                                       candidate_dataset_ref=c['dataset'],measured_sample_ref=receipt))
    stats=dict(ds['statistics'],samples=n,recordings=len({recordings[i] for i in ix}),population_scope=scope,measured_sample_ref=receipt,counts=cnt)
    selected=publish('SELECTED.json',dict(src,draws=draws,unique_records=n,statistics=stats,**layout))
    dataset=publish('DATASET.json',dict(ds,selected_ref=selected,screen_ref=pool,sampling=sampling,count=n,
               specification=dict(ds['specification'],sample_count=n),statistics=stats,measured_sample_ref=receipt,candidate_dataset_ref=c['dataset']))
    print(json.dumps(dict(dataset=dataset,counts=cnt,recordings=stats['recordings'])),flush=True)
if __name__=='__main__':
    p=argparse.ArgumentParser()
    for k in ('config','screen','output','visible'):p.add_argument(k,type=Path)
    p.add_argument('--macro-policy',type=Path,help='seal source macro batches before rollout')
    a=p.parse_args();materialize(a.config,a.screen,a.output,a.visible,a.macro_policy)
