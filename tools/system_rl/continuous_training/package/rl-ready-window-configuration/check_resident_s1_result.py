"""Replay sealed TRAIN actions through the resident-result adapter and original S1 parser.

This checks transport independence only; replay output never goes to the training ledger.
"""
import argparse
import json
from pathlib import Path
import sys
from collections import Counter

HERE=Path(__file__).resolve().parent
sys.path[:0]=[str(HERE/'source'),str(HERE.parents[1]/'fresh-cohort-successor')]
from cohort_io import read,pin
from cohort_capture import normalized
from resident_s1_result import generated_call
from s1_reply_parser import make_parser


def run(actions_path,wires_path,parser_dir):
    actions=read(pin(actions_path));wires=read(pin(wires_path))
    if actions['wire_sha256']!=pin(wires_path)['sha256'] or actions['policy_version']!=wires['policy_version']:
        raise ValueError('changed sealed action window')
    refs=json.loads((HERE/'S1-SCREEN-PARSERS.json').read_bytes())
    parse=make_parser({k:dict(v,path=str(parser_dir/k)) for k,v in refs.items()})
    policy=actions['policy_version']
    replay=dict(backend='resident_hf',policy_version=policy,scope='cpu_replay_only')
    counts=Counter(); tokens=0
    for a,w in zip(actions['rows'],wires['rows'],strict=True):
        original=read(a['packet_ref']);response=read(a['response_ref']);choice=response['choices'][0]
        if (a['row']!=w['row'] or a['request_id']!=w['request_id'] or
                a['tokens']!=choice['token_ids'] or a['prompt']!=response['prompt_token_ids'] or
                a['log_probs']!=[r['logprob'] for r in choice['logprobs']['content']]):
            raise ValueError('unexpected native replay binding')
        packet=dict(original,wire=w['wire'],wire_sha256=w['wire_sha256'],request_id=w['request_id'])
        draw=dict(seed=w['wire']['seed'],request_id=w['request_id'],wire_sha256=w['wire_sha256'],
                  token_ids=a['tokens'],behavior_logprobs=a['log_probs'],finish_reason=choice['finish_reason'])
        text=choice['message']['content']
        native=dict(request_id=a['request_id'],wire_sha256=w['wire_sha256'],text=text,finish_reason=choice['finish_reason'],
                    usage=response['usage'],receipt=dict(request_sha256=w['wire_sha256'],response_sha256=a['response_ref']['sha256']))
        # Do not infer missing ground truth or produce any supervision in this transport test.
        item=generated_call(packet,a['prompt'],draw,text,policy,replay,parse,{},[],normalized)
        expected=parse(packet,native)
        if (item['output']!=normalized(packet,expected,native,[])[1] or item['parse_diagnostic']['status']!=expected['status']
                or item['token_ids']!=choice['token_ids'] or item['raw_output']!=text or
                any(response['usage'][k]!=v for k,v in item['usage'].items())):
            raise ValueError('changed S1 parsed output, actions or usage')
        counts[expected['status']]+=1;tokens+=len(a['tokens'])
    for change in [dict(policy_version='different'),dict(backend='remote')]:
        try:generated_call(packet,a['prompt'],draw,text,policy,dict(replay,**change),parse,{},[],normalized)
        except ValueError:pass
        else:raise AssertionError('accepted different actor')
    print(json.dumps(dict(rows=sum(counts.values()),recordings=len({a['recording_id'] for a in actions['rows']}),
                          tokens=tokens,status=counts,negative_controls=2,new_rollouts=0),sort_keys=True))


if __name__=='__main__':
    p=argparse.ArgumentParser()
    for k in ['actions','wires','parser_dir']:p.add_argument(k,type=Path)
    a=p.parse_args();run(a.actions,a.wires,a.parser_dir)
