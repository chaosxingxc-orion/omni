"""Sample siblings from a single Omni prefill on the resident, sharded HF actor."""
from contextlib import contextmanager

import torch


def text_eos_ids(model, tokenizer):
    """Resolve the text stop policy from the loaded model and its paired tokenizer."""
    configured = getattr(getattr(model, 'generation_config', None), 'eos_token_id', None)
    if configured is None:
        value = tokenizer.eos_token_id
        if not tokenizer.eos_token or tokenizer.convert_tokens_to_ids(tokenizer.eos_token) != value:
            raise ValueError('tokenizer has no consistent text EOS')
        configured = value
    ids = configured if isinstance(configured, (list, tuple)) else [configured]
    if not ids or any(type(i) is not int or not 0 <= i < len(tokenizer) for i in ids):
        raise ValueError('invalid text EOS for actor vocabulary')
    return list(dict.fromkeys(ids))


@contextmanager
def sampling_mode(module):
    modes = [(child, child.training) for child in module.modules()]
    try:
        module.eval()
        with torch.no_grad():
            yield
    finally:
        for child, training in modes:
            child.training = training


def any_rank_live(local_live, device):
    import torch.distributed as dist
    live = torch.tensor(int(local_live), device=device, dtype=torch.int32)
    if dist.is_initialized():
        dist.all_reduce(live, op=dist.ReduceOp.MAX)
    return bool(live.item())


def sample_group(worker, adapted, prepared, *, seeds, max_tokens, eos_ids, temperature,
                 synchronize=any_rank_live):
    """Each FSDP rank owns one unpadded recording and G independent request seeds.

    Ranks enter the same number of sharded forwards. Locally completed branches
    participate with padding input only and never contribute a padded action.
    The cache is scoped to this group and cannot survive a weight update.
    """
    if (not seeds or any(type(s) is not int for s in seeds) or len(set(seeds)) != len(seeds)
            or type(max_tokens) is not int or max_tokens < 1 or not eos_ids
            or any(type(i) is not int or i < 0 for i in eos_ids)
            or temperature != 1.0):
        raise ValueError('expected independent seeds and the configured raw-policy sampler')
    actor = worker.actor
    module = actor.actor_module
    device = next(module.parameters()).device
    enc = prepared['encoded']
    ids = enc['input_ids'].long()
    mask = enc['attention_mask']
    if ids.ndim != 2 or ids.shape[0] != 1 or mask.shape != ids.shape or not bool((mask == 1).all()):
        raise ValueError('one complete unpadded model prompt required')
    mm = enc['feature_attention_mask']
    lengths = mm.sum(-1)
    pos, delta = adapted.get_base_model().get_rope_index(
        input_ids=ids, attention_mask=mask, audio_seqlens=lengths, use_audio_in_video=False)
    if not torch.equal(pos, pos.long()) or not torch.equal(delta, delta.long()) or delta.numel() != 1:
        raise ValueError('nonintegral multimodal position')
    group, width = len(seeds), ids.shape[-1]
    kwargs = dict(input_ids=ids.to(device), attention_mask=mask.to(device),
                  position_ids=pos.to(device=device, dtype=torch.long),
                  input_features=enc['input_features'].to(device, torch.bfloat16),
                  feature_attention_mask=mm.to(device), audio_feature_lengths=lengths.to(device))
    generators = [torch.Generator(device=device).manual_seed(s) for s in seeds]
    actions = [[] for _ in seeds]
    scores = [[] for _ in seeds]
    stopped = [False] * group
    pad = eos_ids[0]
    with sampling_mode(module):
        step = 0
        while True:
            with torch.autocast(device_type=actor.device_name, dtype=actor.param_dtype):
                out = module(**kwargs, use_cache=True, output_router_logits=False)
            lp = out.logits[:, -1].float().log_softmax(-1)
            cache = out.past_key_values
            del out
            if cache is None or cache.get_seq_length() != width + step:
                raise ValueError('actor did not advance the prompt KV cache')
            if step == 0:
                lp = lp.expand(group, -1)
            picked = [pad] * group
            for i, rng in enumerate(generators):
                if not stopped[i]:
                    token = int(torch.multinomial(lp[i].exp(), 1, generator=rng).item())
                    picked[i] = token
                    actions[i].append(token)
                    scores[i].append(float(lp[i, token].item()))
                    stopped[i] = token in eos_ids
            step += 1
            if step >= max_tokens or not synchronize(not all(stopped), device):
                break
            if step == 1:
                cache.batch_repeat_interleave(group)
            kwargs = dict(input_ids=torch.tensor(picked, device=device).reshape(group, 1),
                          past_key_values=cache,
                          attention_mask=torch.ones(group, width+step, dtype=mask.dtype, device=device),
                          cache_position=torch.tensor([width+step-1], device=device),
                          position_ids=torch.full((3, group, 1), width+step-1+int(delta.item()),
                                                  dtype=torch.long, device=device))
    return [dict(seed=seed, token_ids=t, behavior_logprobs=p, finish_reason='stop' if done else 'length')
            for seed,t,p,done in zip(seeds,actions,scores,stopped,strict=True)]


def sample_wire_group(worker, adapted, prepared, packets, *, eos_ids, agree_limits, synchronize=any_rank_live):
    """A single request path for qualification and resident TRAIN, with no transport."""
    first = wire_contract(packets)
    wires = [packet['wire'] for packet in packets]
    seeds = [w['seed'] for w in wires]
    draws = sample_group(worker,adapted,prepared,seeds=seeds,max_tokens=agree_limits(first['max_tokens']),
                         eos_ids=eos_ids,temperature=first['temperature'],synchronize=synchronize)
    return [dict(draw,request_id=p['request_id'],wire_sha256=p['wire_sha256'])
            for draw,p in zip(draws,packets,strict=True)]


def sample_prompt_batch(worker, adapted, prompts, *, seeds, max_tokens, eos_ids,
                        temperature, pad_id, synchronize=any_rank_live):
    """One prefill per distinct prompt, one cache per active sibling after step zero.

    All ranks still participate until global EOS. An exhausted rank keeps one
    donor row but never draws a token, advances an RNG, or publishes an action.
    """
    import torch.nn.functional as F
    if (not prompts or len(prompts) != len(seeds) or not seeds[0]
            or any(len(s) != len(seeds[0]) or len(set(s)) != len(s)
                   or any(type(v) != int for v in s) for s in seeds)
            or type(max_tokens) != int or max_tokens < 1 or temperature != 1.
            or type(pad_id) != int or not eos_ids):
        raise ValueError('invalid macro rollout geometry or sampler')
    module = worker.actor.actor_module
    device = next(module.parameters()).device
    rows = [p['encoded'] for p in prompts]
    width = max(r['input_ids'].shape[-1] for r in rows)
    frames = max(r['feature_attention_mask'].shape[-1] for r in rows)
    ids, masks, positions, nextpos, features, audio_masks = [], [], [], [], [], []
    for r in rows:
        x, m, f, a = (r[k] for k in ('input_ids','attention_mask','input_features','feature_attention_mask'))
        if (x.ndim != 2 or x.shape[0] != 1 or x.shape != m.shape or not bool((m == 1).all())
                or f.ndim != 3 or f.shape[0] != 1 or a.shape != (1, f.shape[-1])):
            raise ValueError('expected one complete audio prompt')
        pos, delta = adapted.get_base_model().get_rope_index(
            input_ids=x.long(), attention_mask=m, audio_seqlens=a.sum(-1), use_audio_in_video=False)
        if (pos.shape != (3,1,x.shape[-1]) or delta.numel() != 1 or
                not torch.equal(pos,pos.long()) or not torch.equal(delta,delta.long())):
            raise ValueError('invalid per-prompt RoPE')
        left = width-x.shape[-1]
        ids.append(F.pad(x.long(),(left,0),value=pad_id))
        masks.append(F.pad(m,(left,0)))
        positions.append(F.pad(pos.long(),(left,0)))
        nextpos.append(delta.long().reshape(1)+x.shape[-1])
        features.append(F.pad(f,(0,frames-a.shape[-1])))
        audio_masks.append(F.pad(a,(0,frames-a.shape[-1])))
    mask = torch.cat(masks).to(device)
    lengths = torch.cat(audio_masks).to(device)
    kwargs = dict(input_ids=torch.cat(ids).to(device), attention_mask=mask,
                  position_ids=torch.cat(positions,dim=1).to(device),
                  input_features=torch.cat(features).to(device,torch.bfloat16),
                  feature_attention_mask=lengths,audio_feature_lengths=lengths.sum(-1))
    nextpos = torch.cat(nextpos).to(device)
    g = len(seeds[0])
    flat = [s for group in seeds for s in group]
    generators = [torch.Generator(device=device).manual_seed(s) for s in flat]
    actions, scores = ([[] for _ in flat] for _ in range(2))
    stopped = [False]*len(flat)
    active = list(range(len(flat)))
    with sampling_mode(module):
        for step in range(max_tokens):
            with torch.autocast(device_type=worker.actor.device_name,dtype=worker.actor.param_dtype):
                out = module(**kwargs,use_cache=True,output_router_logits=False)
            lp = out.logits[:,-1].float().log_softmax(-1)
            cache = out.past_key_values
            del out
            if cache is None or cache.get_seq_length() != width+step:
                raise ValueError('macro cache length changed')
            keep, owners, chosen = [], [], []
            if active:
                source = [i//g for i in active] if step == 0 else list(range(len(active)))
                # Each draw retains its own original RNG; collect device results in bulk.
                tokens = torch.cat([torch.multinomial(lp[j].exp(),1,generator=generators[i])
                                    for i,j in zip(active,source,strict=True)])
                idx = torch.tensor(source,device=device)
                probs = lp[idx,tokens]
                for j,(i,t,p) in enumerate(zip(active,tokens.tolist(),probs.tolist(),strict=True)):
                    actions[i].append(t); scores[i].append(p)
                    stopped[i] = t in eos_ids
                    if not stopped[i]:
                        keep.append(source[j]); owners.append(i); chosen.append(t)
            if step+1 == max_tokens or not synchronize(bool(owners),device):
                break
            capacity=max(1,len(keep))
            selection=keep or [0]
            if selection != list(range(mask.shape[0])):
                take = torch.tensor(selection,device=device)
                cache.batch_select_indices(take)
                mask = mask.index_select(0,take)
                nextpos = nextpos.index_select(0,take)
            mask = F.pad(mask,(0,1),value=1)
            kwargs = dict(input_ids=torch.tensor(chosen+[pad_id]*(capacity-len(chosen)),device=device)[:,None],
                          past_key_values=cache,attention_mask=mask,
                          cache_position=torch.tensor([width+step],device=device),
                          position_ids=(nextpos+step)[None,:,None].expand(3,-1,-1).contiguous())
            active = owners
    result = [dict(seed=s,token_ids=a,behavior_logprobs=p,finish_reason='stop' if done else 'length')
              for s,a,p,done in zip(flat,actions,scores,stopped,strict=True)]
    return [result[i:i+g] for i in range(0,len(result),g)]


def wire_contract(packets):
    wires = [packet['wire'] for packet in packets]
    if not wires or len({p['request_id'] for p in packets}) != len(packets):
        raise ValueError('empty group or duplicate action request')
    first = {k:v for k,v in wires[0].items() if k != 'seed'}
    if any({k:v for k,v in w.items() if k != 'seed'} != first for w in wires[1:]):
        raise ValueError('sibling requests have different conditioning or decoding')
    distribution = dict(temperature=1.,top_p=1,top_k=0,min_p=0,min_tokens=0,ignore_eos=False,
                        n=1,watermarking=False,frequency_penalty=0,presence_penalty=0,repetition_penalty=1)
    if (any(first.get(k) != v for k,v in distribution.items())
            or set(first) & {'stop','stop_token_ids','logit_bias','structured_outputs','allowed_token_ids'}):
        raise ValueError('wire requires an unsupported sampling transformation')
    return first
