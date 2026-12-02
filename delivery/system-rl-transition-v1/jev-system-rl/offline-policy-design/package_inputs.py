"""Native TRAIN output -> one self-contained model input per state; no actor/reference forward."""
import base64
import hashlib
from types import SimpleNamespace

from finite_groups import compile_state,identity
from reward_kernel import check


def configured_processor(path):
    """Only the tokenizer/feature extractor and installed Thinker position operator; no model weights."""
    from unittest.mock import patch
    # This role never uses a device. The fixed image ships torch_npu, which
    # Transformers otherwise imports at module load even without mounted drivers.
    # Restore the probes after importing; the separate training process is unaffected.
    with patch('transformers.utils.is_torch_npu_available',return_value=False), \
         patch('transformers.utils.import_utils.is_torch_npu_available',return_value=False):
        from transformers import Qwen3OmniMoeProcessor,AutoConfig
        from transformers.models.qwen3_omni_moe.modeling_qwen3_omni_moe import Qwen3OmniMoeThinkerForConditionalGeneration as Thinker
    from cohort_capture import prepare_packet
    from capture_protocol import render_prompt
    from validate_npu import inputs_for
    proc=Qwen3OmniMoeProcessor.from_pretrained(path,local_files_only=True)
    cfg=AutoConfig.from_pretrained(path,local_files_only=True).thinker_config
    body=SimpleNamespace(config=cfg,spatial_merge_size=cfg.vision_config.spatial_merge_size)
    body.get_rope_index=lambda **kw:Thinker.get_rope_index(body,**kw)
    adapter=SimpleNamespace(get_base_model=lambda:body)
    return (lambda p:prepare_packet(proc,p,renderer=render_prompt),
            lambda prep,ids:inputs_for(prep,ids,adapter,'cpu')['position_ids'][0],
            proc.tokenizer)


def training_state(g,node,profile,objective,anchor,prepare,positions,tokenizer,labels,assets,*,expected_replicates):
    """Input is the original physical capture closed by the fenced producer, never actor-generated labels."""
    import torch
    from safetensors.torch import save
    from cohort_capture import PreparedPacketCache
    from capture_protocol import SAMPLING,REMOVE
    check(type(expected_replicates) is int and expected_replicates>0 and
          sorted(e['replicate'] for e in g['episodes'])==list(range(expected_replicates)),'partial draw')
    state=compile_state(g,labels,node,profile,objective,anchor)
    prepared=None;common=None;seen_positions={};observations=[]
    for ep,row in zip(g['episodes'],state['rows'],strict=True):
        call,=ep['calls'];pkt=call['packet'];reply=call['reply'];meta=pkt['fresh_capture_identity']
        wire=pkt['wire'];req=pkt['request_id'];resp=reply['native_response_sha256']
        check(g['policy']['formal_sampled'] is True and
              reply['receipt']==dict(request_sha256=pkt['wire_sha256'],response_sha256=resp)
              and meta['replicate']==ep['replicate'] and meta['boot_id'] and meta['run_id'] and meta['attempt_id']
              and identity(wire)==pkt['wire_sha256']==reply['native_envelope']['wire_ref']['sha256']
              and reply['native_envelope']['stage']==node and reply['request_id']==req==reply['native_envelope']['request_id']
              and reply['wire_sha256']==pkt['wire_sha256'] and reply['response_sha256']==resp,
              'unbound native response')
        check(all(wire[k]==v for k,v in SAMPLING.items()) and not set(REMOVE).intersection(wire)
              and not wire.get('tools') and wire.get('tool_choice','none')=='none'
              and wire['model']==profile['model_inputs']['serving_model']
              and wire['chat_template_kwargs'].get('enable_thinking') is False,'non-anchor sampling law')
        key=PreparedPacketCache.conditioning_key(pkt)
        if prepared is None:
            audio,=(item['input_audio']['data'] for msg in wire['messages'] if isinstance(msg['content'],list)
                    for item in msg['content'] if item['type']=='input_audio')
            blob=base64.b64decode(audio,validate=True);asset,=call['online']['audio_assets']
            check(len(blob)==asset['bytes'] and hashlib.sha256(blob).hexdigest()==asset['sha256'],'recording differs from wire')
            common=key;prepared=prepare(pkt);enc=prepared['encoded']
            ids=enc['input_ids'][0].tolist()
            check(identity(ids)==state['prompt'],'processor and HTTP prompt differ')
            mm={k:enc[k].cpu().contiguous() for k in ('input_features','feature_attention_mask')}
            feature=mm['input_features'];mask=mm['feature_attention_mask']
            check(feature.ndim==3 and feature.shape[:2]==(1,profile['model_inputs']['feature_bins'])
                  and tuple(mask.shape)==(1,feature.shape[-1]) and mask.sum()>0 and
                  bool(torch.isfinite(feature).all()) and bool(((mask==0)|(mask==1)).all()),'audio dimensions or values')
            # Scope this map to one package. Persist audio only on its first occurrence.
            fp=tuple((k,str(v.dtype),tuple(v.shape),hashlib.sha256(v.view(torch.uint8).numpy()).digest()) for k,v in sorted(mm.items()))
            recordings=assets.setdefault('recordings',{})
            features=assets.setdefault('features',{})
            rid=state['recording']
            check(recordings.setdefault(rid,fp)==fp,'one recording has different processor features')
            model=dict(prompt_ids=ids,positions={},observations=observations)
            if fp not in features:
                raw=save(dict(sorted(mm.items())))
                features[fp]=hashlib.sha256(raw).hexdigest()
                model['audio_blob']=base64.b64encode(raw).decode('ascii')
            model['audio']=features[fp]
            state['model_input']=model
        check(common==key and call['prompt_token_ids']==ids and tokenizer.decode(call['token_ids'],
              skip_special_tokens=True,clean_up_tokenization_spaces=False)==call['raw_output'],'native conditioning/action changed')
        j=row['event'];tokens=call['token_ids']
        if j not in seen_positions:
            pos=positions(prepared,tokens)
            check(tuple(pos.shape)==(3,len(ids)+len(tokens)) and pos.dtype==torch.long,'invalid native RoPE')
            seen_positions[j]=True;model['positions'][str(j)]=pos.tolist()
        observations.append(dict(episode=row['episode'],request=req,event=j,logp=call['behavior_logprobs'],
            boot=meta['boot_id'],run=meta['run_id'],attempt=meta['attempt_id'],response=resp))
        if 'sampling_activation' in call:
            observations[-1]['sampling_activation'] = call['sampling_activation']
    return state


def pack_states(states,*,pad,context_limit):
    """Pack left-padded prompts and right-padded actions for the existing verl ABI."""
    import numpy as np
    import torch
    from safetensors.torch import load
    check(states and type(pad) is int and pad>=0 and type(context_limit) is int and context_limit>0,'invalid batch config')
    audios={}; rows=[]; seen=set()
    def audio_for(m):
        key=m['audio']
        if 'audio_blob' in m:
            check(key not in audios,'duplicate feature payload')
            raw=base64.b64decode(m['audio_blob'],validate=True)
            # Whole-object integrity was checked on archive transfer, not rescanned on every epoch.
            audios[key]=load(raw)
        check(key in audios,'dangling audio input')
        return audios[key]
    def append(state,row,node,prompt,tokens,positions,owner,features,*,legacy_logp=None):
        check(row['request'] not in seen,'inconsistent action ownership')
        seen.add(row['request'])
        ident=dict(group_id=state['group'],episode_id=row['episode'],node=node,call_id=row['episode']+':c0',
                   request_identity=dict(request_id=row['request'],boot_id=owner['boot'],run_id=owner['run'],attempt_id=owner['attempt']))
        rows.append((prompt,tokens,positions,legacy_logp,ident,features))
    for s in states:
        m=s['model_input'];pg=s.get('probability_source')=='teacher_forced'
        if 'factors' in s:
            check(pg and s['node']=='system','factored inputs require the system PG scope')
            features=audio_for(m)
            supplied=m['factors']
            check(len(supplied)==len(s['factors'])==len(s['rows']), 'incomplete system model inputs')
            for j,(row,factor,inp) in enumerate(zip(s['rows'],s['factors'],supplied,strict=True)):
                check(row['factor']==j and 'logp' not in inp, 'foreign system action input or behavior logprob')
                append(s,row,factor['node'],inp['prompt_ids'],factor['tokens'],inp['positions'],m['owner'],features)
        elif pg:
            check('observations' not in m,'direct PG batch cannot contain behavior observations')
            features=audio_for(m)
            for j,(row,action) in enumerate(zip(s['rows'],s['events'],strict=True)):
                check(row['event']==j,'direct PG row order differs from support')
                append(s,row,s['node'],m['prompt_ids'],action['tokens'],m['positions'][str(j)],m['owner'],features)
        else:
            features=audio_for(m)
            for row,obs in zip(s['rows'],m['observations'],strict=True):
                check(all(obs[k]==v for k,v in row.items()),'inconsistent action ownership')
                j=row['event'];tokens=s['events'][j]['tokens']
                append(s,row,s['node'],m['prompt_ids'],tokens,m['positions'][str(j)],obs,features,legacy_logp=obs['logp'])
    p=max(len(x[0]) for x in rows);a=max(len(x[1]) for x in rows);n=len(rows)
    check(p+a<=context_limit,'package padding exceeds configured context')
    ps=torch.full((n,p),pad,dtype=torch.long);rs=torch.full((n,a),pad,dtype=torch.long)
    att=torch.zeros((n,p+a),dtype=torch.long);pos=torch.zeros((n,3,p+a),dtype=torch.long)
    old=torch.zeros((n,a),dtype=torch.float32)
    for i,(prompt,act,rope,lp,_,_) in enumerate(rows):
        start=p-len(prompt);end=p+len(act)
        ps[i,start:]=torch.tensor(prompt);rs[i,:len(act)]=torch.tensor(act);att[i,start:end]=1
        pos[i,:,start:end]=torch.tensor(rope,dtype=torch.long)
        if lp is not None:old[i,:len(act)]=torch.tensor(lp)
    def objects(values):
        v=np.empty(len(values),dtype=object);v[:]=values;return v
    return dict(tensors=dict(prompts=ps,responses=rs,input_ids=torch.cat((ps,rs),1),attention_mask=att,
            position_ids=pos,response_mask=att[:,p:].contiguous(),old_log_probs=old,
            advantages=torch.zeros_like(old)), # unused ABI slots for direct PG; no behavior observations.
        non_tensors=dict(record_identity=objects([x[-2] for x in rows]),adapter_route=objects(['default']*n),
                         multi_modal_inputs=objects([x[-1] for x in rows])),meta_info={})
