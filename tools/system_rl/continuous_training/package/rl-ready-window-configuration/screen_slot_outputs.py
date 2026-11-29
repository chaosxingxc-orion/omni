"""Measure frozen S2 on its S1-conditioned TRAIN branches; sample only observed outcomes."""
import argparse, asyncio, hashlib, json, math, os, random, urllib.request
from collections import Counter
from pathlib import Path
from s2_block_eval import canonical, sha, seal, require
from s1_reply_parser import make_parser

def read(p): return json.loads(Path(p).read_bytes())
def loadref(r, logical, actual):
    rel=Path(r['path']).relative_to(logical)
    require('..' not in rel.parts,'input outside frozen dataset')
    raw=(actual/rel).read_bytes()
    require(len(raw)==r['bytes'] and sha(raw)==r['sha256'],'changed screening input')
    return json.loads(raw)

def classify(parsed, labels, typ):
    ts,es=labels.get('tokens'),labels.get('entities')
    if not isinstance(ts,list) or not isinstance(es,list): return 'masked'
    tokens={t['id']:t.get('surface') for t in ts}
    require(len(tokens)==len(ts),'duplicate annotation token identity')
    gold=[]
    for ent in es:
        if ent['type']!=typ: continue
        span=ent.get('span')
        if not span or any(not isinstance(tokens.get(i),str) for i in span):return 'masked'
        v=' '.join(tokens[i] for i in span)
        if not v.strip():return 'masked'
        gold.append(v)
    if parsed['status'] not in ('valid_empty','valid_nonempty'):return 'hard'
    pred=[v['filler'] for v in parsed['entities'] if v['filler'] is not None]
    return 'easy' if Counter(pred)==Counter(gold) else 'hard'

def sample(draws,strata,policy):
    require(policy['unit']=='recording_and_supplied_slot_type' and policy['replacement'] is False
            and policy['criterion']=='observed_valid_exact_value_multiset','unsupported sample unit or rule')
    weights=policy['weights'];require(set(weights)=={'hard','easy'} and all(type(x)==int and x>0 for x in weights.values()),'invalid weights')
    g=math.gcd(*weights.values());weights={k:v//g for k,v in weights.items()}
    pool={k:[i for i in range(len(draws)) if strata[i]==k] for k in weights}
    rounds=min(len(pool[k])//v for k,v in weights.items());require(rounds>0,'insufficient measured strata')
    rng=random.Random(policy['seed']);selected=[]
    for k,v in weights.items():selected.extend(rng.sample(pool[k],rounds*v))
    rng.shuffle(selected);return selected

async def run(cfg, out):
    import aiohttp
    from recording_workflow import invoke_recording
    from importlib.metadata import version
    c=read(cfg);logical=Path(c['logical']);actual=Path(c['actual'])
    require(version('openjiuwen')==c['sdk_version'] and sha(Path(invoke_recording.__code__.co_filename).read_bytes())==c['sdk_sha256'],'workflow differs')
    get=lambda r:loadref(r,logical,actual)
    ds=get(c['dataset']);sel=get(ds['selected_ref']);supply=get(ds['phase_frozen_upstream_ref'])
    require(ds['sampling']['split']=='TRAIN' and ds['sampling']['node']=='S2' and not ds['fresh_actions'],'not frozen candidate roster')
    parents={r['reference_id']:r for r in supply['rows']};draws=sel['draws']
    require(len(draws)==ds['count']==supply['counts']['slot_branches'],'coverage differs')
    parser=make_parser(c['parser'],node='S2'); model=c['model'];lanes=c['lanes']; policy=read(c['sampling'])
    endpoints=[l['endpoint'] for l in lanes]
    require(len(set(endpoints))==len(lanes) and all(u.startswith('http://127.0.0.1:') for u in endpoints),'expected distinct local services')
    for u in endpoints:
        with urllib.request.urlopen(u+'/v1/models',timeout=10) as res:
            data=json.load(res)['data'];require([m['id'] for m in data]==[model],'unexpected model or adapter')
    root=out/'blocks';root.mkdir(exist_ok=True);width=c['block_size'];status={};keys=set()
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=c['request_timeout']),trust_env=False,
              connector=aiohttp.TCPConnector(limit=sum(l['inflight'] for l in lanes))) as http:
        gates=[asyncio.Semaphore(l['inflight']) for l in lanes]
        for start in range(0,len(draws),width):
            end=min(start+width,len(draws));dst=root/f'{start:06}';dst.mkdir(exist_ok=True)
            binding=dict(dataset=c['dataset']['sha256'],start=start,end=end,config_sha256=sha(Path(cfg).read_bytes()))
            if not (dst/'RESULT.json').is_file():
                require(not (dst/'INTENT.json').exists(),'unresolved block; reconcile captured responses before redispatch')
                specs=[]
                for i in range(start,end):
                    d=draws[i];r=get(d['record_ref']);p=get(r['online']['node_input_ref']);obs=get(r['screen_observation_ref'])
                    parent=parents[r['recording_ref_id']];typ=p['branch'];wire=p['wire']
                    require(r['split']==p['source_binding']['split']==obs['split']=='TRAIN' and p['stage']=='S2' and p['allowed_types']==[typ]
                        and typ==obs['slot_type'] and typ in parent['slot_types'] and r['sample_id']==p['sample_id']
                        and r['recording_ref_id']==p['source_binding']['reference_id']==obs['reference_id']
                        and obs['s1_response_ref']==parent['s1_response_ref'] and obs['supply_ref']==ds['phase_frozen_upstream_ref']
                        and obs['packet_ref']==r['online']['node_input_ref'] and wire['model']==model and sha(canonical(wire))==p['wire_sha256'],'foreign branch')
                    specs.append((i,r,p,obs))
                async def node(sid,stage,upstream):
                    require(sid==str(start) and stage['id']=='S2' and not upstream,'foreign workflow block')
                    seal(dst/'INTENT.json',dict(binding,requests=[p['request_id'] for _,_,p,_ in specs]))
                    async def one(i,r,p,o):
                        lane=i%len(lanes);rid=p['request_id'];typ=p['branch']
                        async with gates[lane]:
                            async with http.post(endpoints[lane]+'/v1/chat/completions',data=canonical(p['wire']),
                                headers={'Content-Type':'application/json','X-Request-Id':rid},allow_redirects=False) as resp:
                                raw=await resp.read(); http_status=resp.status
                        # Persist the original result before offline parsing, even on service error.
                        evidence=dict(row=i,request_id=rid,wire_sha256=p['wire_sha256'],response_sha256=sha(raw),
                            response=raw.decode(),http_status=http_status)
                        await asyncio.to_thread(seal,dst/f'{i}.reply.json',evidence)
                        require(http_status==200,'non-success service reply: '+str(http_status))
                        body=json.loads(raw);require(body['model']==model,'foreign reply');choice,=body['choices']
                        parsed=parser(p,dict(request_id=rid,wire_sha256=p['wire_sha256'],receipt={'request_sha256':p['wire_sha256']},
                             text=choice['message']['content'],finish_reason=choice['finish_reason'],usage=body.get('usage')))
                        return dict(row=i,recording=r['recording_ref_id'],slot_type=typ,request_id=rid,response_sha256=sha(raw),
                            s1_response_sha256=o['s1_response_ref']['sha256'],stratum=classify(parsed,r['offline_supervision']['labels'],typ))
                    rows=await asyncio.gather(*(one(*item) for item in specs))
                    seal(dst/'RESULT.json',dict(binding,rows=rows));return dict(completed=len(rows))
                await invoke_recording({'dag':[dict(id='S2',needs=[])]},str(start),node,c['workflow_timeout'])
            result=read(dst/'RESULT.json');require(all(result[k]==v for k,v in binding.items()),'wrong block result')
            require([r['row'] for r in result['rows']]==list(range(start,end)),'incomplete block')
            for r in result['rows']:
                key=(r['recording'],r['slot_type']);require(key not in keys and r['row'] not in status,'duplicate branch')
                keys.add(key);status[r['row']]=r['stratum']
    selected=sample(draws,status,policy);pop=Counter(status.values());kept=Counter(status[i] for i in selected)
    seal(out/'SAMPLED.json',dict(schema='measured-s2-train-sample-v1',candidate=c['dataset'],source=ds['phase_frozen_upstream_ref'],
        policy=policy,measured=len(status),population=pop,counts=kept,indices=selected,
        sample_refs=[draws[i]['record_ref'] for i in selected],optimizer_steps=0))
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('config',type=Path);p.add_argument('output',type=Path);a=p.parse_args()
    asyncio.run(run(a.config,a.output))
