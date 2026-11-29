"""Bind a resident actor draw to the frozen S1 parser and the original generated-call contract."""
import hashlib
import json
import math


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,allow_nan=False,sort_keys=True,
                                     separators=(',',':')).encode()).hexdigest()


def bind_draw(packet,prompt_ids,draw,text,policy_version,actor_receipt,parse):
    wire=packet['wire']; rid=packet['request_id'];tokens=draw['token_ids'];scores=draw['behavior_logprobs']
    if (packet['stage'] not in ('S1','S2') or packet['source_binding']['split']!='TRAIN'
            or wire['seed']!=draw['seed'] or digest(wire)!=packet['wire_sha256']
            or actor_receipt.get('backend')!='resident_hf' or actor_receipt['policy_version']!=policy_version
            or not isinstance(policy_version,str) or not policy_version or not rid
            or draw['request_id']!=rid or draw['wire_sha256']!=packet['wire_sha256']
            or not tokens or len(tokens)!=len(scores) or len(tokens)>wire['max_tokens']
            or any(type(t) is not int or t<0 for t in tokens)
            or any(type(lp) not in (int,float) or not math.isfinite(lp) or lp>0 for lp in scores)
            or not isinstance(text,str) or not prompt_ids or any(type(t) is not int or t<0 for t in prompt_ids)
            or draw['finish_reason'] not in ('stop','length')
            or (draw['finish_reason']=='length' and len(tokens)!=wire['max_tokens'])):
        raise ValueError('unbound or invalid resident actor draw')
    usage=dict(prompt_tokens=len(prompt_ids),completion_tokens=len(tokens),total_tokens=len(prompt_ids)+len(tokens))
    envelope=dict(schema='resident-hf-draw-v1',actor=actor_receipt,request_id=rid,
                  wire_sha256=packet['wire_sha256'],prompt_sha256=digest(prompt_ids),
                  token_sha256=digest(tokens),behavior_logprobs_sha256=digest(scores),text_sha256=digest(text),
                  usage=usage,finish_reason=draw['finish_reason'],seed=draw['seed'])
    reply=dict(request_id=rid,wire_sha256=packet['wire_sha256'],text=text,usage=usage,
               finish_reason=draw['finish_reason'],receipt=dict(request_sha256=packet['wire_sha256'],
               response_sha256=digest(envelope)),resident_envelope=envelope)
    parsed=parse(packet,reply)
    return reply,parsed


def generated_call(packet,prompt_ids,draw,text,policy_version,actor_receipt,parse,annotation,assets,normalize):
    reply,parsed=bind_draw(packet,prompt_ids,draw,text,policy_version,actor_receipt,parse)
    online,output=normalize(packet,parsed,reply,assets)
    return dict(packet=packet,reply=reply,online=online,output=output,annotation=annotation,
                annotation_ref=annotation.get('source'),token_ids=draw['token_ids'],
                behavior_logprobs=draw['behavior_logprobs'],prompt_token_ids=prompt_ids,
                raw_output=text,usage=reply['usage'],envelope=reply['resident_envelope'],
                parse_diagnostic={k:parsed[k] for k in ('status','reason','error','model_failure',
                                  'provenance_status','provenance_audit_errors') if k in parsed})


def generate_recording(worker, adapted, packets, prepared, *, eos_ids, agree_limits, actor_receipt,
                       policy, parse, annotation, assets, normalize, draws=None):
    """Produce the existing scorer's group directly from the resident actor."""
    from actor_local_rollout import sample_wire_group
    if not packets:
        raise ValueError('empty recording group')
    owner=actor_receipt['policy_version']
    ids=[p['fresh_capture_identity'] for p in packets]
    gid=ids[0]['group_id']
    if (actor_receipt['backend']!='resident_hf' or not owner or not actor_receipt['checkpoint_sha256']
            or type(actor_receipt['step']) is not int or actor_receipt['step']<0
            or [i['replicate'] for i in ids]!=list(range(len(ids)))
            or any(i['node']!=p['stage'] or i['node'] not in ('S1','S2') or i['split']!='TRAIN'
                   or (i['node']=='S1' and (i['parents']!=[] or i['fold']!=p['branch']))
                   or (i['node']=='S2' and (i.get('slot_type')!=p['branch'] or i['fold'] is not None
                       or i['parents']!=[p['frozen_s1_request_id']] or p['allowed_types']!=[p['branch']] ))
                   or i['group_id']!=gid or i['episode_id']!=gid+':e'+str(i['replicate'])
                   or i['query_id']!=p['sample_id']
                   or i['seed']!=p['wire']['seed'] or digest(p['wire'])!=p['wire_sha256']
                   or p['source_binding']['reference_id']!=annotation['recording_ref_id']
                   for i,p in zip(ids,packets,strict=True))
            or len({(i['run_id'],i['boot_id'],i['query_id'],i['fold']) for i in ids})!=1):
        raise ValueError('recording, fold, policy or replicate identity changed')
    if draws is None:
        draws=sample_wire_group(worker,adapted,prepared,packets,eos_ids=eos_ids,agree_limits=agree_limits)
    prompt=prepared['encoded']['input_ids'][0].tolist()
    episodes=[]
    for p,i,draw in zip(packets,ids,draws,strict=True):
        text=worker.tokenizer.decode(draw['token_ids'],skip_special_tokens=True,clean_up_tokenization_spaces=False)
        item=generated_call(p,prompt,draw,text,owner,actor_receipt,parse,annotation,assets,normalize)
        episodes.append(dict(episode_id=i['episode_id'],replicate=i['replicate'],synthetic=False,calls=[item]))
    return dict(group_id=gid,query_draw_id=actor_receipt['query_draw_id'],episodes=episodes,policy=policy)
