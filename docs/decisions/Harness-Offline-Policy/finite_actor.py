"""Adapter at the existing verl actor's loss seam. One microbatch holds whole finite states."""
from collections import Counter
from finite_groups import identity
from reward_kernel import batched_event_kl,check


class ActorEvents:
    def __init__(self,states,fields,mix,*,node_weights=None):
        # Called once on CPU data. Payload was ingested through trusted archive; verify
        # actual tensor row correspondence, not the hash of the archive a second time.
        check(set(mix)=={'policy_target_kl','anchor_replay_kl'} and all(0<=a<=1 for a in mix.values())
              and abs(sum(mix.values())-1)<1e-12,'invalid loss mix')
        self.mix=mix;self.states=states
        import math
        nodes={s['node'] for s in states}
        if node_weights is None:
            check(len(nodes)==1,'mixed tasks require configured relative node weights')
            node_weights=dict.fromkeys(nodes,1.)
        check(nodes<=node_weights.keys() and all(type(w) in (int,float) and math.isfinite(w) and w>0
                                              for w in node_weights.values()),'invalid node weights')
        self.node_weights=dict(node_weights)
        self.digest=identity(dict(states=states,mix=mix,node_weights=node_weights))
        ids=list(fields['non_tensors']['record_identity'])
        mapping={(m['group_id'],m['episode_id'],m['request_identity']['request_id']):i for i,m in enumerate(ids)}
        check(len(mapping)==len(ids),'duplicate actor identity')
        tt=fields['tensors'];pm=tt['attention_mask'][:,:tt['prompts'].shape[1]].bool();am=tt['response_mask'].bool()
        self.groups=[];self.assigned=[]
        for state in states:
            ev=state['events']; members=[]; unique={}
            for row in state['rows']:
                i=mapping.pop((state['group'],row['episode'],row['request'])); j=row['event']
                check(ids[i]['node']==state['node'] and tt['responses'][i][am[i]].tolist()==ev[j]['tokens']
                      and identity(tt['prompts'][i][pm[i]].tolist())==state['prompt'],'changed action or prompt')
                members.append(i);unique.setdefault(j,i)
            check(set(unique)==set(range(len(ev))),'incomplete support')
            self.groups.append([unique[i] for i in range(len(ev))]);self.assigned.append(members)
        check(states and not mapping,'actor cohort/finite support mismatch')
        self.record_counts=Counter(s['recording'] for s in states)
        self.denominator=len(self.record_counts)
        per_node=Counter((s['recording'],s['node']) for s in states)
        totals=Counter()
        for rid,node in per_node:totals[rid]+=node_weights[node]
        self.weights=[node_weights[s['node']]/(self.denominator*totals[s['recording']]*per_node[s['recording'],s['node']])
                      for s in states]
    def layout(self,fields,world,micro,accumulation):
        check(type(micro) is int and micro>0 and world>0 and accumulation>0,'invalid finite actor geometry')
        lengths=fields['tensors']['attention_mask'].sum(-1).tolist()
        owners=[None]*len(lengths);bins=[[[] for _ in range(accumulation)] for _ in range(world)]
        load=[0]*world
        for g,rows in sorted(enumerate(self.groups),key=lambda p:(-len(p[1]),-max(lengths[i] for i in p[1]),p[0])):
            candidates=[(load[r],b,r) for r in range(world) for b,w in enumerate(bins[r]) if len(w)+len(rows)<=micro]
            check(candidates,'whole state does not fit configured microbatch/accumulation; resize before dispatch')
            _,b,r=min(candidates)
            for i in self.assigned[g]:owners[i]=r
            for j,i in enumerate(rows):bins[r][b].append(dict(kind='finite',row=i,group=g,event=j,owned=True))
            load[r]+=sum(lengths[i] for i in rows)
        donor=next(w[0] for lane in bins for w in lane if w)
        schedules=[[] for _ in range(world)]
        for b in range(accumulation):
            if not any(lane[b] for lane in bins):continue
            for r,out in enumerate(schedules):
                wave=bins[r][b];pad=[dict(donor,owned=False)]*(micro-len(wave))
                start=len(out);out.extend(dict(e,slot=start+j) for j,e in enumerate(wave+pad))
        check(None not in owners,'orphaned source row')
        return dict(owners=owners,loads=load,schedules=schedules,real_rows=len(lengths),
                    slots_per_rank=len(schedules[0]),global_episode_denominator=len(lengths),
                    recordings=self.denominator,finite_support_sha256=self.digest)
    def wave_loss(self,logp,response_mask,wave):
        import torch
        lp=logp.to(torch.float64 if logp.dtype==torch.float64 and logp.device.type=='cpu' else torch.float32)
        x=lp.masked_fill(~response_mask.bool(),0.).sum(-1)
        by={}
        for i,e in enumerate(wave):
            if e['owned']:by.setdefault(e['group'],[]).append((e['event'],i))
        if not by:return x.masked_fill(torch.ones_like(x,dtype=torch.bool),0.).sum()
        width=max(map(len,by.values()))
        cols=[];ms=[];qs=[];ps=[];ws=[];rs=[]
        for g,items in by.items():
            s=self.states[g];values=s['events'];size=len(items);gap=width-size
            check([j for j,_ in items]==list(range(len(values))),'split/incomplete finite state')
            cols.append([i for _,i in items]+[0]*gap);ms.append([True]*size+[False]*gap)
            qs.append([v['q'] for v in values]+[0.]*gap);ps.append([v['p'] for v in values]+[0.]*gap)
            rs.append(s['residual']);ws.append(self.weights[g])
        t=lambda v:torch.as_tensor(v,device=x.device)
        prob=x[t(cols)];mask=t(ms);r=x.new_tensor(rs)
        v=batched_event_kl(prob,x.new_tensor(qs),mask,r)*self.mix['policy_target_kl']
        if self.mix['anchor_replay_kl']:
            v=v+batched_event_kl(prob,x.new_tensor(ps),mask,r)*self.mix['anchor_replay_kl']
        return (v*x.new_tensor(ws)).sum()


def update_package(actor,fields,states,profile,phase,score,*,snapshot,native,world,rank,before_step=None):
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
          len({s['anchor'] for s in states})==1,'shared adapter requires one frozen producer policy')
    finite=ActorEvents(states,fields,profile['loss_mix'],node_weights=phase['node_loss_weights'])
    check(not any(snapshot['auxiliary_coefficients'].values()) and
          set(snapshot['target_nodes'])==set(phase['nodes']) and
          set(k for k,v in snapshot['trainable_mask'].items() if v)==set(phase['nodes']),
          'legacy auxiliary or trainable mask differs')
    ids=list(fields['non_tensors']['record_identity'])
    base=SimpleNamespace(rows=len(ids),identities=ids,denominator=len(ids),snapshot=snapshot,
                         routes=list(fields['non_tensors']['adapter_route']))
    plan=task.TaskPlan(base,[[] for _ in ids],dict.fromkeys(task.TERMS,0),[],finite.digest)
    return run_existing_actor(actor,fields,plan,None,score,finite=finite,world=world,rank=rank,
            before_step=before_step,actor_sha256=native['actor_sha256'],forward_api=native['forward_api'],
            micro_batch=native['micro'],accumulation=native['accumulation'],lora_dropout=native['lora_dropout'])
