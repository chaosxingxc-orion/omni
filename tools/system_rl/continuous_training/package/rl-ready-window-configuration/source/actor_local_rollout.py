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
    seeds = [w['seed'] for w in wires]
    draws = sample_group(worker,adapted,prepared,seeds=seeds,max_tokens=agree_limits(first['max_tokens']),
                         eos_ids=eos_ids,temperature=first['temperature'],synchronize=synchronize)
    return [dict(draw,request_id=p['request_id'],wire_sha256=p['wire_sha256'])
            for draw,p in zip(draws,packets,strict=True)]
