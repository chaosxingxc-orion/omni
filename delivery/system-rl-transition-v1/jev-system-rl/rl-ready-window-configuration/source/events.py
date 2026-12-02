"""DP event transport into the original verl actor; no backward/optimizer loop.

Only real owned rows contribute. Tail slots replay a declared existing input
with zero VJP, never a fabricated action or a denominator member. Every rank
has the same sequence of policy/NLL/pair forward+backward collective slots.
"""
import copy
from dependencies import require


def assign_policy_rows(lengths, world, micro, accumulation):
    """Same deterministic ownership for the CPU producer and the gradient consumer."""
    require(type(world) is int and world>0 and all(type(n) is int and n>0 for n in lengths),
            'invalid row geometry')
    loads = [0]*world; owners = [-1]*len(lengths)
    if micro is not None:
        require(type(micro) is int and micro > 0 and type(accumulation) is int and accumulation > 0
                and len(lengths) <= world*micro*accumulation, 'cohort exceeds configured policy accumulation capacity')
    counts = [0]*world
    for row in sorted(range(len(lengths)), key=lambda i: (-lengths[i], i)):
        rank = min((r for r in range(world) if micro is None or counts[r]<micro*accumulation), key=lambda r: (loads[r], r))
        counts[rank] += 1
        owners[row] = rank; loads[rank] += int(lengths[row])
    return owners,loads


def partition(plan, fields, world, micro=None, accumulation=1):
    require(type(world) is int and world > 0, 'positive configured world size')
    plan.assert_intact()
    require(plan.base.rows > 0, 'all-empty cohort skips optimizer and clock')
    require(set(plan.base.routes) == {'default'}, 'first release supports shared default LoRA only')
    # Greedy deterministic length balancing, with exactly one row owner.
    lengths = fields['tensors']['attention_mask'].sum(-1).tolist()
    require(len(lengths)==plan.base.rows, 'invalid policy row count')
    owners,loads=assign_policy_rows(lengths,world,micro,accumulation)
    lanes = {kind: [[] for _ in range(world)] for kind in ('policy', 'nll', 'pair')}
    for row, owner in enumerate(owners):
        lanes['policy'][owner].append(dict(kind='policy', row=row, owned=True))
        for event in plan.rows[row]:
            coefficient = plan.coefficients[event['term']]
            if coefficient == 0:
                continue
            require(plan.counts[event['term']] > 0, 'positive original observed denominator')
            kind = 'pair' if event['kind'] == 'ranking' else 'nll'
            require(micro is None or (kind=='nll' and event['term'] in ('S1_presence','S2_values') and isinstance(event['text'],str)),
                    'configured batch requires a supported text NLL event')
            lanes[kind][owner].append(dict(kind=kind, row=row, event=copy.deepcopy(event),
                weight=coefficient/plan.counts[event['term']], owned=True))
    schedules = [[] for _ in range(world)]
    for kind, by_rank in lanes.items():
        count = max(map(len, by_rank))
        if not count:
            continue
        if micro is not None:
            count = ((count+micro-1)//micro)*micro  # zero-weight padding only to the last collective
        donor = next(e for items in by_rank for e in items)
        for index in range(count):
            for rank in range(world):
                event = copy.deepcopy(by_rank[rank][index] if index < len(by_rank[rank]) else donor)
                event['owned'] = index < len(by_rank[rank])
                event['slot'] = len(schedules[rank])
                if kind == 'pair':
                    event['pair_id'] = index
                    for side in ('preferred', 'dispreferred'):
                        schedules[rank].append(dict(event, side=side, slot=len(schedules[rank])))
                else:
                    schedules[rank].append(event)
    return dict(owners=owners, loads=loads, schedules=schedules,
                real_rows=plan.base.rows, slots_per_rank=len(schedules[0]),
                global_episode_denominator=plan.base.denominator,
                task_denominators=plan.counts, full_sample_replicated=False)


def slice_fields(fields, row):
    return dict(tensors={k:v[row:row+1] for k,v in fields['tensors'].items()},
                non_tensors={k:v[row:row+1] for k,v in fields['non_tensors'].items()},
                meta_info=copy.deepcopy(fields['meta_info']))


def transport(fields, schedule, micro=1):
    """Variable shape pieces carry source row + event outside online model kwargs."""
    from verl import DataProto
    class Events(DataProto):
        def select(self, batch_keys=None, non_tensor_batch_keys=None, **kwargs):
            keys = list(dict.fromkeys(list(non_tensor_batch_keys or [])+['record_identity','adapter_route']))
            return super().select(batch_keys=batch_keys, non_tensor_batch_keys=keys, **kwargs)
        def split(self, size):
            if not getattr(self, '_inside', False):
                require(size == len(schedule), 'one optimizer minibatch of events')
                mini = self[:]; mini._inside = True
                return [mini]
            require(size == micro and len(schedule)%micro == 0, 'incorrect configured microbatch')
            return [self[i:i+micro] for i in range(0,len(schedule),micro)]
    # Transport rows retain the original sampled IDs, old logprobs and masks.
    # Teacher targets are built offline in the forward attachment, not admitted
    # as sampled trajectories, not used in the global episode denominator.
    import torch
    order = [e['row'] for e in schedule]
    return Events.from_dict(tensors={k:v[torch.tensor(order)] for k,v in fields['tensors'].items()},
        non_tensors={k:v[order] for k,v in fields['non_tensors'].items()},
        meta_info=dict(fields['meta_info'], temperature=1., use_dynamic_bsz=False))


def report_components(owned_scalars, names):
    """Copy detached values once per dtype/device, retaining Python summation order."""
    import torch
    output={name:0. for name in names}
    buckets={}
    for name,values in owned_scalars.items():
        for index,tensor in enumerate(values):
            buckets.setdefault((tensor.device,tensor.dtype),[]).append((name,index,tensor))
    rows={name:[None]*len(values) for name,values in owned_scalars.items()}
    for group in buckets.values():
        host=torch.stack([v.reshape(()) for _,_,v in group]).cpu().tolist()
        for (name,index,_),value in zip(group,host,strict=True):rows[name][index]=value
    for name,values in rows.items():
        for value in values:output[name]+=value
    return output


def run_existing_actor(actor, fields, plan, scorer, policy_forward, *, actor_sha256, world, rank,
                       before_step=None, forward_api="tuple", after_probe=None, micro_batch=None, accumulation=1,
                       lora_dropout=0., batch_nll=None, finite=None, finite_layout=None):
    """Called by both CPU verification and the configured real worker entry."""
    import inspect
    import torch
    import torch.distributed as dist
    from dependencies import sha, upstream
    from multimodal_jev.verl_native_loss import _register
    from verl.trainer.ppo.core_algos import POLICY_LOSS_REGISTRY
    task = upstream()
    require(sha(inspect.getfile(type(actor))) == actor_sha256, 'installed actor pin differs')
    require(dist.get_world_size() == world and dist.get_rank() == rank, 'actual world/rank differs')
    require(actor.scaler is None, 'BF16/FP32 event callback only')
    require(not any(key in fields['tensors'] for key in ('rollout_log_probs','rollout_is_weights')),
            'event scalars cannot feed token logprob diagnostics or importance correction')
    active = [(n,m) for n,m in actor.actor_module.named_modules() if isinstance(m,torch.nn.modules.dropout._DropoutNd) and m.p]
    require(0 <= lora_dropout < 1 and bool(active)==bool(lora_dropout)
            and all('.lora_dropout.' in n and m.p==lora_dropout and m.training for n,m in active)
            and (not active or not plan.coefficients.get('P_ranking')),
            'only configured PEFT dropout without ranking replay is supported')
    if plan.base.rows == 0:
        return dict(status='no_gradient',optimizer_step=False,advance_successful_step=False)
    micro = 1 if micro_batch is None else micro_batch
    if finite is not None:
        require(not any(plan.coefficients.values()) and micro_batch is not None and batch_nll is None,
                'finite actor requires explicit geometry and no legacy auxiliary losses')
    layout = (partition(plan, fields, world, micro_batch, accumulation) if finite is None
              else finite_layout if finite_layout is not None else finite.layout(fields, world, micro, accumulation))
    indices = [i for i, owner in enumerate(layout['owners']) if owner == rank]
    task.distributed_contract(plan, indices, world, rank)
    peers = [None]*world
    dist.all_gather_object(peers, layout)
    require(all(p == layout for p in peers), 'global event schedule mismatch')
    schedule = layout['schedules'][rank]
    data = transport(fields, schedule, micro)
    pairs = {}; live = None; cursor = 0; backward_complete = True
    trace = []; probes = 0; gradient_signal = None
    split_groups=set(layout.get('split_groups',()))
    split_scores={};split_coefficients={};replay_errors=[];split_probe_waves=0
    split_max_replay_error=None
    # Detached true objective values, already normalized by ORIGINAL global
    # denominators. One owner per row; pair softplus once on preferred side.
    loss_names=['policy','kl','policy_total',*sorted(plan.counts)]
    owned_scalars={name:[] for name in loss_names}
    def observe(name,value,event):
        if event['owned']:owned_scalars[name].append(value.detach())
    def on_device(inputs):
        device = next(actor.actor_module.parameters()).device
        converted = {k:(v.to(device) if isinstance(v,torch.Tensor) else v) for k,v in inputs.items()}
        converted['multi_modal_inputs'] = [{k:v.to(device) for k,v in mm.items()} for mm in inputs['multi_modal_inputs']]
        return converted
    def split_probe():
        """Exchange completed factor scalars, never model activations or tensors of logits."""
        nonlocal split_probe_waves,split_scores,split_coefficients
        if not split_groups:
            return
        probes=data.select(batch_keys=['input_ids','attention_mask','position_ids','responses','response_mask'],
                           non_tensor_batch_keys=['multi_modal_inputs'])
        local={};expected=[];score_kind=None
        for other in layout['schedules']:
            expected.append({e['row'] for e in other if e['owned'] and e['group'] in split_groups})
        with torch.no_grad():
            for start in range(0,len(schedule),micro):
                end=start+micro
                if not any(e['owned'] and e['group'] in split_groups
                           for other in layout['schedules'] for e in other[start:end]):
                    continue
                rows=probes[start:end]
                inputs=on_device({**dict(rows.batch),**rows.non_tensor_batch})
                scores=policy_forward(inputs)
                require(scores.shape==inputs['response_mask'].shape,'invalid split probe score geometry')
                values=finite.factor_scores(scores,inputs['response_mask'])
                score_kind=dict(device=values.device,dtype=values.dtype)
                for e,value in zip(schedule[start:end],values.detach().cpu().tolist(),strict=True):
                    if e['owned'] and e['group'] in split_groups:
                        local[e['row']]=value
                # The resident scorer already uses this boundary for no-grad FSDP
                # forwards. Release unsharded parameters before the actor replay.
                handle=getattr(actor.actor_module,'_handle',None)
                if handle is not None:handle.reshard(True)
                split_probe_waves+=1
        supplied=[None]*world
        dist.all_gather_object(supplied,local)
        for wanted,values in zip(expected,supplied,strict=True):
            require(wanted==set(values) and not split_scores.keys()&values.keys(), 'split probe ownership drift')
            split_scores.update(values)
        require(score_kind is not None,'no split probe ran')
        true_loss,split_coefficients=finite.split_vjp(sorted(split_groups),split_scores,**score_kind)
        if rank==0:owned_scalars['policy_total'].append(true_loss)
    # Probe pair scores without retaining any graph. Parameters never change
    # until the original actor has consumed all event backwards.
    for event in schedule:
        if event['kind'] != 'pair' or event['side'] != 'preferred':
            continue
        source = slice_fields(fields, event['row'])
        inputs = on_device({**source['tensors'], **source['non_tensors']})
        with torch.no_grad():
            a = scorer.probe(inputs, 0, event['event']['preferred'])[0]
            if after_probe: after_probe()
            b = scorer.probe(inputs, 0, event['event']['dispreferred'])[0]
            if after_probe: after_probe()
            require(torch.isfinite(a) and torch.isfinite(b), 'nonfinite pair scalar probe')
            c = event['weight']*torch.sigmoid(b-a)
            pairs[event['pair_id']] = dict(c=c.detach(), a=a.detach(), b=b.detach(),
                value=(event['weight']*torch.nn.functional.softplus(b-a)).detach())
            probes += 2
    saved_config = actor.config
    had_forward = '_forward_micro_batch' in vars(actor)
    saved_forward = vars(actor).get('_forward_micro_batch')
    had_step = '_optimizer_step' in vars(actor)
    saved_step = vars(actor).get('_optimizer_step')
    original_step = actor._optimizer_step
    config = copy.deepcopy(saved_config)
    for key, value in dict(ppo_epochs=1, use_dynamic_bsz=False, use_kl_loss=False,
            entropy_coeff=0., calculate_entropy=False, use_rollout_log_probs=True,
            global_batch_info={}, ppo_mini_batch_size=len(schedule), ppo_micro_batch_size_per_gpu=micro,
            loss_agg_mode='unified-token-sum', policy_loss={'loss_mode':'omni_jev_dp8_events_v1'}).items():
        setattr(config, key, value)
    name = 'omni_jev_dp8_events_v1'
    def forward(inputs, temperature, calculate_entropy=False, **kwargs):
        nonlocal live, backward_complete
        require(live is None and backward_complete and not kwargs and temperature == 1. and not calculate_entropy,
                'new graph before prior backward finalized')
        inputs = on_device(inputs)
        event = schedule[cursor]; row = event['row']
        events = schedule[cursor:cursor+micro]
        require(list(inputs['record_identity']) == [plan.base.identities[e['row']] for e in events], 'event source identity changed')
        require(list(inputs['adapter_route']) == ['default']*micro, 'shared route changed')
        if event['kind']=='finite':
            scores=policy_forward(inputs)
            require(scores.shape==inputs['response_mask'].shape,'invalid full event logprob geometry')
            if not split_groups:
                value=finite.wave_loss(scores,inputs['response_mask'],events)
            else:
                x=finite.factor_scores(scores,inputs['response_mask'])
                direct=[dict(e,owned=False) if e['group'] in split_groups else e for e in events]
                value=finite.state_loss(x,direct)
                items=[(j,e['row']) for j,e in enumerate(events) if e['owned'] and e['group'] in split_groups]
                if items:
                    indices,rows=zip(*items)
                    y=x[list(indices)]
                    replay_errors.append((y.detach()-y.new_tensor([split_scores[i] for i in rows])).abs().amax())
                    # Zero forward value; inject only the VJP. The report uses
                    # true_loss once, independent of wave/rank placement.
                    value=value+((y-y.detach())*y.new_tensor([split_coefficients[i] for i in rows])).sum()
            owned_scalars['policy_total'].append(value.detach())
        elif event['kind'] == 'policy':
            require(all(e['kind']=='policy' for e in events), 'mixed policy and auxiliary microbatch')
            logp = policy_forward(inputs)
            require(logp.shape[0]==len(events), 'batched policy returned wrong row count')
            values = []
            for i,e in enumerate(events):
                v, components = plan.base.loss(logp[i:i+1],e['row'],e['row']+1)
                observe('policy', components['rl'], e)
                observe('kl', components['kl'], e)
                observe('policy_total', v, e)
                values.append(v*int(e['owned']))
            value = torch.stack(values).sum()
        elif event['kind']=='nll' and batch_nll is not None:
            require(all(e['kind']=='nll' for e in events), 'mixed auxiliary microbatch')
            means=batch_nll(inputs,[e['event']['text'] for e in events])
            require(means.shape==(len(events),), 'wrong number of auxiliary scores')
            values=[]
            for e,score in zip(events,means,strict=True):
                v=-e['weight']*score
                observe(e['event']['term'],v,e)
                values.append(v*int(e['owned']))
            value=torch.stack(values).sum()
        else:
            require(micro==1, 'auxiliary batch implementation unavailable')
            target = event['event'][event['side']] if event['kind'] == 'pair' else event['event']['text']
            scores = task.score_target(scorer, inputs, 0, target)
            if event['kind'] == 'nll':
                value = -event['weight']*scores[1]
                observe(event['event']['term'],value,event)
            else:
                pair = pairs[event['pair_id']]
                key = 'a' if event['side'] == 'preferred' else 'b'
                if event['side']=='preferred':observe(event['event']['term'],pair['value'],event)
                require(torch.allclose(scores[0].detach(), pair[key], atol=1e-5, rtol=1e-6),
                        'probe/recompute changed: dropout or model state drift')
                value = scores[0]*pair['c']*(-1 if key == 'a' else 1)
        # Return the actual differentiable event scalar as the callback tensor.
        # Sampled fields remain intact for the original actor transport checks.
        live = value.reshape(1, 1)
        require(live.requires_grad and live.grad_fn is not None, 'frozen base lost LoRA graph')
        backward_complete = False
        def started(grad):
            def finished():
                nonlocal backward_complete
                backward_complete = True
            torch.autograd.Variable._execution_engine.queue_callback(finished)
            return grad
        live.register_hook(started)
        trace.extend(dict(slot=cursor+i,kind=e['kind'],row=e['row'],owned=e['owned']) for i,e in enumerate(events))
        require(forward_api in ('tuple','dict'), 'explicit pinned actor forward ABI')
        return {'log_probs':live} if forward_api == 'dict' else (None, live)
    def loss(old_log_prob, log_prob, advantages, response_mask, **kwargs):
        nonlocal cursor, live
        require(log_prob is live and live is not None, 'exact event graph must be consumed')
        events = schedule[cursor:cursor+micro]
        rows = [e['row'] for e in events]
        for key, actual in [('old_log_probs', old_log_prob), ('advantages', advantages), ('response_mask', response_mask)]:
            require(torch.equal(actual.cpu(), fields['tensors'][key][rows].cpu()), 'changed original transport: '+key)
        value = live.sum() * (1 if events[0]['kind'] in ('policy','finite') or
                            (events[0]['kind']=='nll' and batch_nll is not None) else int(events[0]['owned']))
        cursor += micro; live = None
        # Native loop divides by S, FSDP/DDP averages by W. Compensate ONCE.
        return value*(len(schedule)//micro)*world, {'dp8/owned_event':sum(e['owned'] for e in events)}
    def optimizer_step():
        nonlocal gradient_signal,split_max_replay_error
        require(cursor == len(schedule) and live is None and backward_complete, 'incomplete event backwards')
        plan.assert_intact()
        require(all(p.grad is None for p in actor.actor_module.parameters() if not p.requires_grad), 'frozen parameter got gradient')
        if before_step:
            before_step(actor)
        # Inspect the actual reduced objective gradient, including auxiliary
        # and KL terms. Zero advantages alone say nothing about that gradient.
        # FSDP shards can be empty/zero on one rank; all ranks share the decision.
        device = next(actor.actor_module.parameters()).device
        flags = torch.zeros(3, dtype=torch.int32, device=device)
        for parameter in actor.actor_module.parameters():
            if parameter.requires_grad and parameter.grad is not None:
                grad = parameter.grad
                flags[0] = torch.maximum(flags[0], (~torch.isfinite(grad).all()).to(torch.int32))
                flags[1] = torch.maximum(flags[1], (grad != 0).any().to(torch.int32))
        if finite is not None:
            ok=torch.stack(owned_scalars['policy_total']).isfinite().all().to(device=device)
            flags[0]=torch.maximum(flags[0], (~ok).to(torch.int32))
            if replay_errors:
                errs=torch.stack(replay_errors)
                split_max_replay_error=errs.amax().detach()
                flags[2]=(~(errs.isfinite() & (errs<=1e-8)).all()).to(device=device,dtype=torch.int32)
        dist.all_reduce(flags, op=dist.ReduceOp.MAX)
        require(flags[2].item()==0,'split PG replay score drift exceeds 1e-8; no optimizer step')
        require(flags[0].item() == 0, 'nonfinite objective gradient; no optimizer step')
        gradient_signal = bool(flags[1].item())
        if not gradient_signal:
            # Calling Adam with zero non-None gradients advances its moments
            # and can move parameters using old momentum. Do not call it.
            return torch.zeros((), device=device)
        return original_step()
    require(not any(key in fields['tensors'] for key in ('rollout_log_probs','rollout_is_weights')),
            'token diagnostics are incompatible with explicit event scalar callback')
    _register(name, loss)
    actor.config = config; actor._forward_micro_batch = forward; actor._optimizer_step = optimizer_step
    try:
        # Separate dropout masks per candidate do not define a single policy.
        # Native update_policy may call train(); p=0 holds through checkpoint backward.
        if finite is not None:
            for _,module in active:module.p=0.
            if split_groups:actor.actor_module.train()
            split_probe()
        metrics = actor.update_policy(data)
        require(cursor == len(schedule) and backward_complete, 'incomplete native loop')
        require(gradient_signal is not None, 'native actor never reached optimizer seam')
        # HCCL cannot all-reduce doubles on Ascend. The detached scalar totals
        # are already CPU doubles; sum the tiny per-rank report in stable order.
        import math
        loss_sums=report_components(owned_scalars,loss_names)
        reports=[None]*world
        dist.all_gather_object(reports,[*[loss_sums[n] for n in loss_names],
                                      float(split_max_replay_error) if split_max_replay_error is not None else 0.])
        objective={name:math.fsum(row[i] for row in reports) for i,name in enumerate(loss_names)}
        objective['total']=objective['policy_total']+sum(objective[n] for n in plan.counts)
        observation=dict(schema='owned-global-true-objective-v1',components=objective,
            global_episode_denominator=plan.base.denominator,task_denominators=plan.counts,
            component_semantics=dict(policy='original rl surrogate; actual objective uses minus rl, included in policy_total',kl='unweighted original KL; beta is in snapshot',task='coefficient times original loss divided by observed term count'),
            snapshot=copy.deepcopy(plan.base.snapshot),snapshot_sha256=fields['meta_info'].get('snapshot_sha256'),
            sidecar_sha256=plan.sidecar_sha256,owned_rows=plan.base.rows,padding_included=False,
            pair_value='weighted_original_softplus_once_per_owned_preferred',extra_forward=split_probe_waves,
            reduction='sum_ranks_already_global_normalized',optimizer_step=gradient_signal)
        if finite is not None:
            pg=getattr(finite,'mode',None)=='finite_policy_gradient'
            observation.update(schema=('recording-weighted-finite-policy-gradient-v1' if pg else
                                       'recording-weighted-finite-event-kl-v1'),
                component_semantics={'policy_total':('negative centered expected utility + anchor reverse KL' if pg
                                                      else 'absolute known + residual forward KL'),
                                     'policy':'unused legacy term','kl':'unused legacy term'},
                recording_denominator=finite.denominator,loss_mix=finite.mix,
                finite_support_sha256=finite.digest)
            if pg:
                observation['recordings_by_task']=finite.recordings_by_task
                observation['split_states']=len(split_groups)
                if split_groups:observation['split_factor_replay_max_abs_error']=max(row[-1] for row in reports)
        return dict(objective_observation=observation,metrics=metrics, layout=layout, local_owned_rows=indices, events=trace,
                    scalar_probes=probes, pair_loss_values={str(k):float(v['value']) for k,v in pairs.items()},
                    native_update_policy=True, native_optimizer_step=gradient_signal,
                    status='updated' if gradient_signal else 'no_gradient',
                    optimizer_step=gradient_signal, advance_successful_step=gradient_signal,
                    gradient_decision='collective_actual_objective_gradient_nonzero')
    finally:
        if finite is not None:
            for _,module in active:module.p=lora_dropout
        actor.config = saved_config
        if had_forward: actor._forward_micro_batch = saved_forward
        else: del actor._forward_micro_batch
        if had_step: actor._optimizer_step = saved_step
        else: del actor._optimizer_step
        if POLICY_LOSS_REGISTRY.get(name) is loss:
            del POLICY_LOSS_REGISTRY[name]
