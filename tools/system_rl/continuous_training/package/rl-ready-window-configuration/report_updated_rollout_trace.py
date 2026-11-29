"""Summarize actual paired predictor traces; distinguish a leaf's first error from propagation."""
import argparse,json
from pathlib import Path
def summarize(hot):
    cards=[]
    for rank in range(8):
        root=hot/f'rank-{rank}';trace=root/'PREDICTOR.json'
        if not trace.exists():
            fail=root/'REPLAY-DIFFERENCE.json'
            cards.append(dict(rank=rank,status='draw_replay_differs' if fail.exists() else 'pending',
                              **(json.loads(fail.read_bytes()) if fail.exists() else {})));continue
        doc=json.loads(trace.read_bytes());by={d['site']:d for d in doc['observations']}
        keys=['input_ids','position_ids']+[f'layer.{j:02d}.{k}' for j in range(48) for k in
                ('input_norm','q_proj','k_proj','v_proj','attention','o_proj','post_norm','mlp','output')]+['final_norm','lm_head']
        dif=[d for d in keys if d in by and by[d]['different']]
        leaves=[dict(site=n[:-7],max_abs=d['max_abs']) for n,d in by.items() if n.endswith('.output') and
                d['different'] and (other:=by.get(n[:-7]+'.input')) is not None and not other['different']]
        cards.append(dict(rank=rank,status='paired',first_observed=dif[0] if dif else None,
              predictor_logprob_abs=abs(doc['logp_decode']-doc['logp_full']),equal_input_changed_output=leaves))
    return cards
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('hot',type=Path);print(json.dumps(summarize(p.parse_args().hot),indent=2))
