"""Compile native closed node calls into finite targets, without a second model call."""
import hashlib
import json
import math
import sys
from reward_kernel import check,components,score,target
from pathlib import Path


def identity(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,
                                     allow_nan=False).encode()).hexdigest()


def _packing_inputs(lengths, geometry):
    check(set(geometry)=={'world','micro','accumulation'} and
          all(type(v) is int and v>0 for v in geometry.values()),'invalid package actor geometry')
    world,micro,acc=(geometry[k] for k in ('world','micro','accumulation'))
    check(lengths and all(group and all(type(v) is int and v>0 for v in group) for group in lengths),
          'empty support or invalid sequence length')
    return world,micro,acc


def execution_geometry(geometry, padded_width):
    """Keep the registered package capacity while bounding each actual forward."""
    geometry = dict(geometry)
    limit = geometry.pop('padded_tokens_per_rank', None)
    if limit is None:
        return geometry
    check(type(limit) is int and type(padded_width) is int and 0 < padded_width <= limit,
          'one action row exceeds the configured training token budget')
    rows = geometry['micro']
    width = min(rows, limit // padded_width)
    geometry['micro'] = width
    capacity = rows * geometry['accumulation']
    geometry['accumulation'] = (capacity + width - 1) // width
    return geometry


def pack_groups(lengths, geometry):
    """Assign complete action sets. Legacy sampled KL keeps whole-state geometry."""
    world,micro,acc=_packing_inputs(lengths,geometry)
    bins=[[0]*acc for _ in range(world)];load=[0]*world;placement=[None]*len(lengths)
    for i,group in sorted(enumerate(lengths),key=lambda pair:(-len(pair[1]),-max(pair[1]),pair[0])):
        options=((load[r],b,r) for r in range(world) for b in range(acc) if bins[r][b]+len(group)<=micro)
        pick=min(options,default=None)
        check(pick is not None,'whole state does not fit configured microbatch/accumulation; resize before dispatch')
        _,b,r=pick;placement[i]=(r,b);bins[r][b]+=len(group);load[r]+=sum(group)
    return placement,load


def pack_pg_groups(lengths, geometry):
    """Keep a PG state in one wave when possible; split only when necessary.

    Returns per-factor ownership in state order and the set of states needing
    a joint probability reduction before the single optimizer update.
    """
    world,micro,acc=_packing_inputs(lengths,{k:v for k,v in geometry.items() if k!='padded_tokens_per_rank'})
    check(sum(map(len,lengths))<=world*micro*acc,
          'finite PG factors exceed configured optimizer package capacity')
    world,micro,acc=_packing_inputs(lengths,execution_geometry(geometry,max(max(group) for group in lengths)))
    room=[[micro]*acc for _ in range(world)];load=[0]*world
    placement=[None]*len(lengths);split=[]
    for g,group in sorted(enumerate(lengths),key=lambda pair:(-len(pair[1]),-max(pair[1]),pair[0])):
        locations=[]
        while len(locations)<len(group):
            left=len(group)-len(locations)
            # Prefer a full fit. Otherwise fill larger holes first; prefer
            # existing waves and balance actual token load across ranks.
            _,_,_,b,r=min((room[r][b]<left,-min(room[r][b],left),load[r],b,r)
                          for r in range(world) for b in range(acc) if room[r][b])
            count=min(left,room[r][b]);start=len(locations)
            locations.extend([(r,b)]*count)
            room[r][b]-=count;load[r]+=sum(group[start:start+count])
        placement[g]=locations
        if len(set(locations))>1:split.append(g)
    return placement,load,sorted(split)


def compile_state(g, labels_for_call, node, profile, objective, anchor):
    """The native recording/slot roster and policy digest must also match the delivery."""
    check(node in ('P','S1','S2','D') and g['policy']['current_ref']['sha256']==anchor,
          'wrong scope or producer policy')
    cfg=profile['tasks'][node]; panel=profile['panel']; events={}; rows=[]; state=None; horizon=None
    check(g['episodes'] and len({e['episode_id'] for e in g['episodes']})==len(g['episodes']),'duplicate/absent episode')
    for ep in g['episodes']:
        c,=ep['calls']; p=c['packet']; w=p['wire']; meta=p['fresh_capture_identity']
        check(p['stage']==meta['node']==node and meta['split']=='TRAIN' and meta['group_id']==g['group_id']
              and meta['episode_id']==ep['episode_id'],'foreign capture')
        check(not ep['synthetic'] and not c['reply']['synthetic'],'fixture is not observed policy evidence')
        check(w['temperature']==w['top_p']==w['repetition_penalty']==1 and
              w['top_k']==w['min_p']==w['presence_penalty']==w['frequency_penalty']==0 and
              w['ignore_eos'] is False,'unqualified sampling distribution')
        ids=c['token_ids']; lp=c['behavior_logprobs']; eos=panel['accepted_stop_ids']
        limit=w['max_tokens']
        check(type(limit) is int and limit>0 and (horizon is None or horizon==limit),
              'inconsistent action horizon')
        horizon=limit
        # The deployed action space terminates at EOS or the request horizon.
        # At that horizon a length failure is a disjoint, observed leaf, with
        # actual log probabilities and the harness reward for the failed action.
        stopped=(c['reply']['finish_reason']=='stop' and ids and ids[-1] in eos
                 and not set(eos).intersection(ids[:-1]))
        length=(c['reply']['finish_reason']=='length' and len(ids)==limit
                and c['output']['terminal']=='model_length' and not set(eos).intersection(ids))
        check(len(ids)==len(lp)>0 and all(type(i) is int and i>=0 for i in ids)
              and len(ids)<=limit and (stopped or length),'incomplete/non-disjoint terminal action')
        check(all(math.isfinite(v) and -9999<v<=0 for v in lp),'invalid observed probability')
        audio,=c['online']['audio_assets']; prompt=c['prompt_token_ids']
        check(prompt and all(type(i) is int and i>=0 for i in prompt),'missing prompt identity')
        parents=meta['parents']
        if node=='S2':
            check(len(parents)==1 and parents[0]==p['frozen_s1_request_id'],'missing frozen S1 parent')
        labels=labels_for_call(ep,c)
        check(labels is not None,'missing supervision')
        if node=='S1':
            from harness_objective import s1_training_state
            r=s1_training_state(c['online'],labels,c['output'],cfg)['reward']
        elif node=='D':
            from harness_objective import d_action_reachable
            check(parents and len(set(parents))==len(parents) and all(isinstance(x,str) and x for x in parents)
                  and d_action_reachable(c['online'],labels),'D-only training lacks parents or reachable gold')
            import importlib.util
            scorer=Path(__file__).resolve().parents[2]/'unified-learning/scoring.py'
            if str(scorer.parent) not in sys.path:sys.path.insert(0,str(scorer.parent))
            spec=importlib.util.spec_from_file_location('harness_terminal_scorer',scorer)
            module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
            scored=module.score_component('D',c['online'],c['output'],labels)
            check(scored['mask']==1 and cfg['reward']=={'system_terminal':1.0}
                  and cfg['gradient_nodes']==['D'] and cfg['local_auxiliary']==0,
                  'D requires the native terminal joint scorer and D-only gradient')
            r=float(scored['metrics']['joint_exact'])
        else:r=score(components(node,cfg,c['online'],labels,c['output']),cfg['reward'])
        info=dict(recording=audio['sha256'],prompt=identity(prompt),branch=p['branch'],parents=parents,
                  annotation=c['annotation']['source_record_sha256'])
        check(state is None or state==info,'mixture of different conditioning states')
        state=info; key=tuple(ids); log_mass=math.fsum(lp); mass=math.exp(log_mass)
        if key in events:
            h=events[key];check(abs(h['p']-mass)<=panel['duplicate_mass_atol'] and h['reward']==r,'conflicting duplicate')
        else:
            events[key]=dict(index=len(events),p=mass,reward=r,tokens=ids)
            # Extremely long actions can round to zero in float64. Keep
            # their observed log likelihood and do not invent mass.
            if not mass:
                events[key]['log_p']=log_mass
        rows.append(dict(episode=ep['episode_id'],request=p['request_id'],event=events[key]['index']))
    ev=list(events.values()); ps=[h['p'] for h in ev]; total=math.fsum(ps)
    check(0<=total<=1,'invalid known probability mass')
    prop=objective['proposal']
    qs=target(ps,[h['reward'] for h in ev],prop['temperature'],prop['max_kl_per_input_coarse_events'])
    for h,q in zip(ev,qs,strict=True):h['q']=q
    return dict(**state,group=g['group_id'],node=node,anchor=anchor,rows=rows,events=ev,residual=1-total)
