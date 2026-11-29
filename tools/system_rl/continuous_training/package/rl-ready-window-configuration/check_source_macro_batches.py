"""Fixed-image CPU readback of sealed source macro pages, without model or policy updates."""
import argparse
import json
from pathlib import Path
from statistics import pstdev
from resident_input_admission import source_draws, macro_order
from run_package import read, pin
from training_references import window_draws


def check(original, candidate, ranks):
    ds=read(candidate); old=read(original)
    s=read(ds['selected_ref']); prev=read(old['selected_ref']); proof=read(ds['measured_sample_ref'])
    plan=s['source_macro_batches']; cfg=plan['policy']; width=ds['specification']['queries_per_cohort']
    if (ds['candidate_dataset_ref']!=old['candidate_dataset_ref'] or
            ds['phase_frozen_upstream_ref']!=old['phase_frozen_upstream_ref'] or
            proof!=read(old['measured_sample_ref']) or source_draws(s,proof,width,ranks)!=prev['draws']):
        raise ValueError('population, sampling metadata or source identity changed')
    lengths=plan['screen_prompt_tokens']
    def volume(index):
        a=[lengths[i] for i in index]
        return sum(len(lane)*max(lane) for r in range(ranks) if (lane:=a[r::ranks]))
    schedules=[[],[]];offsets=[];seen=set()
    for lo in range(0,len(lengths),width):
        end=min(lo+width,len(lengths))
        window=dict(schema='reference-query-window-v1',dataset_ref=pin(candidate),screen_ref=ds['screen_ref'],start=lo,end=end)
        rows=window_draws(window,ds,s)
        idx=[r['draw_index'] for r in rows]
        if len(idx)!=end-lo or seen.intersection(idx) or len(set(idx))!=len(idx):
            raise ValueError('duplicate or missing packed record')
        seen.update(idx)
        for j,row in zip(idx,rows):
            if row['record']!=read(prev['draws'][j]['record_ref']):raise ValueError('consumer resolved wrong record')
        schedules[0].append(volume(range(lo,end)));schedules[1].append(volume(idx));offsets.append(end-lo)
    if seen!=set(range(ds['count'])):raise ValueError('coverage mismatch')
    def stats(vols):
        full=[v for v,n in zip(vols,offsets) if n==width]
        return dict(full_min=min(full),full_max=max(full),full_stddev=round(pstdev(full),2),
                    padding_fraction=1-sum(lengths)/sum(vols))
    # A new consumption order may only retain completed original pages as a prefix.
    if len(lengths)>width:
        follow=macro_order(lengths,width,dict(cfg,keep_prefix=width))
        if follow[:width]!=list(range(width)) or sorted(follow)!=list(range(len(lengths))):
            raise ValueError('prefix or remaining membership changed on resume')
    def rejected(fn):
        try:fn()
        except ValueError:return
        raise AssertionError('unsafe candidate was admitted')
    swapped=list(s['draws']);swapped[0],swapped[-1]=swapped[-1],swapped[0]
    rejected(lambda:source_draws(dict(s,draws=swapped),proof,width,ranks))
    rejected(lambda:macro_order(lengths,width,dict(cfg,full_macro_padded_tokens=[1,1])))
    return dict(count=len(seen),pages=len(offsets),full_pages=offsets.count(width),tail=offsets[-1],ranks=ranks,
                width=width,counts=proof['counts'],source_length='frozen_screen_usage_prompt_tokens',
                before=stats(schedules[0]),after=stats(schedules[1]),optimizer_steps=0)
if __name__=='__main__':
    p=argparse.ArgumentParser()
    for k in ('original','candidate'):p.add_argument(k,type=Path)
    p.add_argument('--ranks',type=int,required=True)
    a=p.parse_args();print(json.dumps(check(a.original,a.candidate,a.ranks),indent=2))
