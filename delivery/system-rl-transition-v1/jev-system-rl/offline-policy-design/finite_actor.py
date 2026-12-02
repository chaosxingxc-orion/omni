"""Finite policy objectives attached to the existing verl optimizer step."""
from collections import Counter
import math
from finite_groups import execution_geometry,identity,pack_groups,pack_pg_groups
from reward_kernel import batched_event_kl,check,finite_policy_gradient


def objective_mode(mix):
    old={'policy_target_kl','anchor_replay_kl'}
    pg={'policy_gradient','anchor_reverse_kl'}
    check(set(mix) in (old,pg) and all(type(w) in (int,float) and math.isfinite(w) and w>=0
                                       for w in mix.values()),'invalid loss mix')
    if set(mix)==old:
        check(abs(sum(mix.values())-1)<1e-12,'invalid KL loss mix')
        return 'finite_event_kl'
    check(mix['policy_gradient']>0,'no policy gradient term')
    return 'finite_policy_gradient'


class ActorEvents:
    def __init__(self,states,fields,mix,*,node_weights=None,loss_compute_backend='device_fp32'):
        # Called once on CPU data. Payload was ingested through trusted archive; verify
        # actual tensor row correspondence, not the hash of the archive a second time.
        self.mode=objective_mode(mix);self.mix=mix;self.states=states
        check(loss_compute_backend in ('device_fp32','cpu_fp64'), 'unsupported finite-loss compute backend')
        self.loss_compute_backend=loss_compute_backend
        nodes={s['node'] for s in states}
        if node_weights is None:
            check(len(nodes)==1,'mixed tasks require configured relative node weights')
            node_weights=dict.fromkeys(nodes,1.)
        check(nodes<=node_weights.keys() and all(type(w) in (int,float) and math.isfinite(w) and w>0
                                              for w in node_weights.values()),'invalid node weights')
        self.node_weights=dict(node_weights)
        # Consensus binds all loss inputs; large immutable feature blobs have already been admitted.
        self.digest=identity(dict(states=[{k:v for k,v in s.items() if k!='model_input'} for s in states],
                                  mix=mix,node_weights=node_weights))
        ids=list(fields['non_tensors']['record_identity'])
        mapping={(m['group_id'],m['episode_id'],m['request_identity']['request_id']):i for i,m in enumerate(ids)}
        check(len(mapping)==len(ids),'duplicate actor identity')
        tt=fields['tensors'];pm=tt['attention_mask'][:,:tt['prompts'].shape[1]].bool();am=tt['response_mask'].bool()
        self.groups=[];self.assigned=[];self.event_parts=[]
        for state in states:
            ev=state['events']; members=[]; unique={}
            if self.mode=='finite_policy_gradient':
                check(state.get('probability_source')=='teacher_forced' and ev
                      and all(type(v.get('anchor_logp')) in (int,float) and math.isfinite(v['anchor_logp'])
                              and v['anchor_logp']<=0 and type(v.get('reward')) in (int,float)
                              and 0<=v['reward']<=1 for v in ev),
                      'direct PG requires fixed anchor teacher-forcing scores and verified rewards')
            factors=state.get('factors')
            if factors is not None:
                check(self.mode=='finite_policy_gradient' and state['node']=='system' and factors,
                      'factored paths require the system PG scope')
                from pg_paths import disjoint_paths
                disjoint_paths(ev, factors)
                parts=[e['factors'] for e in ev]
                for e,part in zip(ev,parts,strict=True):
                    check(math.isclose(e['anchor_logp'],math.fsum(factors[j]['anchor_logp'] for j in part),
                                       abs_tol=1e-10,rel_tol=0),'system anchor is not the conditional path probability')
            else:
                check(state['node']!='system','system state lacks conditional path factors')
                parts=[[j] for j in range(len(ev))]
            for row in state['rows']:
                i=mapping.pop((state['group'],row['episode'],row['request']))
                j=row['factor'] if factors is not None else row['event']
                event=factors[j] if factors is not None else ev[j]
                node=event['node'] if factors is not None else state['node']
                prompt=event['prompt'] if factors is not None else state['prompt']
                check(ids[i]['node']==node and tt['responses'][i][am[i]].tolist()==event['tokens']
                      and identity(tt['prompts'][i][pm[i]].tolist())==prompt,'changed action or prompt')
                members.append(i);unique.setdefault(j,i)
            count=len(factors) if factors is not None else len(ev)
            check(set(unique)==set(range(count)),'incomplete support')
            if self.mode=='finite_policy_gradient':
                check(len(members)==count,'teacher-forced factor row occurs more than once')
            self.groups.append([unique[i] for i in range(count)]);self.assigned.append(members)
            self.event_parts.append(parts)
        check(states and not mapping,'actor cohort/finite support mismatch')
        self.record_counts=Counter(s['recording'] for s in states)
        self.denominator=len(self.record_counts)
        per_node=Counter((s['recording'],s['node']) for s in states)
        self.recordings_by_task=dict(Counter(node for _,node in per_node))
        if self.mode=='finite_policy_gradient':
            normalizer=math.fsum(node_weights[n] for n in nodes)
            self.weights=[node_weights[s['node']]/(normalizer*self.recordings_by_task[s['node']]
                          *per_node[s['recording'],s['node']]) for s in states]
        else:
            totals=Counter()
            for rid,node in per_node:totals[rid]+=node_weights[node]
            self.weights=[node_weights[s['node']]/(self.denominator*totals[s['recording']]*per_node[s['recording'],s['node']])
                          for s in states]
    def layout(self,fields,world,micro,accumulation,*,padded_tokens_per_rank=None):
        check(type(micro) is int and micro>0 and world>0 and accumulation>0,'invalid finite actor geometry')
        lengths=fields['tensors']['attention_mask'].sum(-1).tolist()
        owners=[None]*len(lengths)
        cost=[[lengths[i] for i in rows] for rows in self.groups]
        geometry=dict(world=world,micro=micro,accumulation=accumulation)
        if self.mode=='finite_policy_gradient':
            check(len(lengths) <= world*micro*accumulation, 'finite PG package exceeds registered row capacity')
            if padded_tokens_per_rank is not None:
                geometry = execution_geometry(dict(geometry,padded_tokens_per_rank=padded_tokens_per_rank),
                                              fields['tensors']['input_ids'].shape[-1])
                micro,accumulation = geometry['micro'],geometry['accumulation']
            positions,load,split=pack_pg_groups(cost,geometry)
        else:
            placement,load=pack_groups(cost,geometry)
            positions=[[p]*len(rows) for p,rows in zip(placement,self.groups,strict=True)]
            split=[]
        bins=[[[] for _ in range(accumulation)] for _ in range(world)]
        # Preserve the same within-wave ordering as the original actor.
        for g,rows in sorted(enumerate(self.groups),key=lambda p:(-len(p[1]),-max(lengths[i] for i in p[1]),p[0])):
            if self.mode!='finite_policy_gradient':
                for i in self.assigned[g]:owners[i]=positions[g][0][0]
            for j,(i,(r,b)) in enumerate(zip(rows,positions[g],strict=True)):
                owners[i]=r
                bins[r][b].append(dict(kind='finite',row=i,group=g,event=j,owned=True))
        donor=next(w[0] for lane in bins for w in lane if w)
        schedules=[[] for _ in range(world)]
        for b in range(accumulation):
            if not any(lane[b] for lane in bins):continue
            for r,out in enumerate(schedules):
                wave=bins[r][b];pad=[dict(donor,owned=False)]*(micro-len(wave))
                start=len(out);out.extend(dict(e,slot=start+j) for j,e in enumerate(wave+pad))
        check(None not in owners,'orphaned source row')
        return dict(owners=owners,loads=load,schedules=schedules,real_rows=len(lengths),split_groups=split,
                    execution_microbatch=micro, execution_accumulation=accumulation,
                    slots_per_rank=len(schedules[0]),global_episode_denominator=len(lengths),
                    recordings=self.denominator,finite_support_sha256=self.digest)
    def factor_scores(self,logp,response_mask):
        import torch
        if self.loss_compute_backend=='cpu_fp64':
            # The action log-prob tensor is small compared with logits. Ascend's
            # FP32 expm1 VJP is outside the accepted 1e-8 envelope; move only these
            # per-token scalars and their mask to CPU, preserve autograd, and compute
            # the finite KL in FP64. The copy backward returns gradients to the actor.
            lp=logp.cpu().double()
            mask=response_mask.to(device='cpu',dtype=torch.bool)
        else:
            lp=logp.to(torch.float64 if logp.dtype==torch.float64 and logp.device.type=='cpu' else torch.float32)
            mask=response_mask.bool()
        return lp.masked_fill(~mask,0.).sum(-1)

    def wave_loss(self,logp,response_mask,wave):
        return self.state_loss(self.factor_scores(logp,response_mask),wave)

    def state_loss(self,x,wave):
        import torch
        by={}
        for i,e in enumerate(wave):
            if e['owned']:by.setdefault(e['group'],[]).append((e['event'],i))
        if not by:return x.masked_fill(torch.ones_like(x,dtype=torch.bool),0.).sum()
        width=max(len(self.event_parts[g]) for g in by)
        depth=max(len(part) for g in by for part in self.event_parts[g])
        cols=[];pieces=[];ms=[];qs=[];ps=[];ws=[];rs=[]
        for g,items in by.items():
            s=self.states[g];values=s['events']
            check([j for j,_ in items]==list(range(len(self.groups[g]))),'split/incomplete finite state')
            locations=[i for _,i in items]
            parts=self.event_parts[g];gap=width-len(parts)
            cols.append([[locations[j] for j in part]+[0]*(depth-len(part)) for part in parts]+[[0]*depth]*gap)
            pieces.append([[True]*len(part)+[False]*(depth-len(part)) for part in parts]+[[False]*depth]*gap)
            ms.append([True]*len(parts)+[False]*gap)
            if self.mode=='finite_policy_gradient':
                qs.append([v['reward'] for v in values]+[0.]*gap)
                ps.append([v['anchor_logp'] for v in values]+[0.]*gap)
            else:
                qs.append([v['q'] for v in values]+[0.]*gap);ps.append([v['p'] for v in values]+[0.]*gap)
                rs.append(s['residual'])
            ws.append(self.weights[g])
        t=lambda v:torch.as_tensor(v,device=x.device)
        prob=x[t(cols)].masked_fill(~t(pieces),0.).sum(-1);mask=t(ms)
        if self.mode=='finite_policy_gradient':
            scale=self.mix['policy_gradient']
            v=finite_policy_gradient(prob,x.new_tensor(ps),x.new_tensor(qs),mask,
                                     self.mix['anchor_reverse_kl']/scale)*scale
        else:
            r=x.new_tensor(rs)
            v=batched_event_kl(prob,x.new_tensor(qs),mask,r)*self.mix['policy_target_kl']
            if self.mix['anchor_replay_kl']:
                v=v+batched_event_kl(prob,x.new_tensor(ps),mask,r)*self.mix['anchor_replay_kl']
        loss=(v*x.new_tensor(ws)).sum()
        return loss

    def split_vjp(self,groups,scores,*,device,dtype):
        """Evaluate exact loss and d(loss)/d(factor logp) on detached scalars.

        Reuses the same objective as a whole state. Autograd for any shared
        factor sums contributions from all its mutually exclusive paths.
        """
        import torch
        check(self.mode=='finite_policy_gradient' and groups,'invalid split PG objective')
        wave=[dict(row=i,group=g,event=j,owned=True) for g in groups for j,i in enumerate(self.groups[g])]
        order=[e['row'] for e in wave]
        check(len(order)==len(scores) and set(order)==set(scores),'missing or duplicate split factor score')
        with torch.enable_grad():
            x=torch.tensor([scores[i] for i in order],device=device,dtype=dtype,requires_grad=True)
            loss=self.state_loss(x,wave)
            grad,=torch.autograd.grad(loss,x)
        check(bool(loss.isfinite() & grad.isfinite().all()),'nonfinite split PG coefficient')
        return loss.detach(),dict(zip(order,grad.detach().cpu().tolist(),strict=True))


def update_package(actor,fields,states,profile,phase,score,*,snapshot,native,world,rank,before_step=None,prepared=None,prepared_layout=None):
    """Single optimizer entry for a shared adapter; no second backward or optimizer.
    Caller supplies the accepted response tensors and task snapshot on this resident actor.
    """
    from types import SimpleNamespace
    from dependencies import upstream
    from events import run_existing_actor
    task=upstream()
    check(set(phase['nodes'])==set(phase['node_loss_weights']) and
          set(s['node'] for s in states)<=set(phase['nodes']),'wrong learning phase')
    check(set(fields['non_tensors']['adapter_route'])=={'default'} and
          len({s['anchor'] for s in states})==1,'shared adapter requires one frozen anchor policy')
    finite=prepared if prepared is not None else ActorEvents(states,fields,profile['loss_mix'],
            node_weights=phase['node_loss_weights'],loss_compute_backend=profile['loss_compute_backend'])
    routes = set(phase['nodes']) - {'system'}
    if 'system' in phase['nodes']:
        routes.update(('P','S1','S2','D'))
    check(not any(snapshot['auxiliary_coefficients'].values()) and
          set(snapshot['target_nodes'])==set(phase['nodes']) and
          set(k for k,v in snapshot['trainable_mask'].items() if v)==routes,
          'legacy auxiliary or trainable mask differs')
    ids=list(fields['non_tensors']['record_identity'])
    base=SimpleNamespace(rows=len(ids),identities=ids,denominator=len(ids),snapshot=snapshot,
                         routes=list(fields['non_tensors']['adapter_route']))
    plan=task.TaskPlan(base,[[] for _ in ids],dict.fromkeys(task.TERMS,0),[],finite.digest)
    layout = prepared_layout
    if layout is None and native.get('padded_tokens_per_rank') is not None:
        layout = finite.layout(fields,world,native['micro'],native['accumulation'],
                               padded_tokens_per_rank=native['padded_tokens_per_rank'])
    return run_existing_actor(actor,fields,plan,None,score,finite=finite,finite_layout=layout,world=world,rank=rank,
            before_step=before_step,actor_sha256=native['actor_sha256'],forward_api=native['forward_api'],
            micro_batch=native['micro'] if layout is None else layout['execution_microbatch'],
            accumulation=native['accumulation'] if layout is None else layout['execution_accumulation'],
            lora_dropout=native['lora_dropout'])
