"""Trace actual cached and full actor forwards on an identified recorded action."""
import hashlib
from contextlib import ExitStack,contextmanager
def compare(worker,adapted,items,cache,observations,wires,cfg,root,rank):
    import torch
    from storage import commit
    from actor_local_rollout import sample_group,text_eos_ids
    from reference_batch import collate
    from bounded_actor_step import compact_scores
    from validate_npu import inputs_for
    def unwrap(m):
        while type(m).__name__ in ('CheckpointWrapper','FullyShardedDataParallel'):
            m=m.module if type(m).__name__=='FullyShardedDataParallel' else m._checkpoint_wrapped_module
        return m
    model=adapted.get_base_model();text=model.model
    j=cfg['row_in_rank'];t=cfg['action_index'];g=cfg['siblings'];start=j//g*g
    obs=observations[j];wire=wires[j]; group=wires[start:start+g]
    if len(obs['tokens'])<=t or len(group)!=g or any(x['wire']['messages']!=wire['wire']['messages'] for x in group):raise ValueError('unsupported trace target')
    mode='decode';state={};records={'decode':{},'full':{}}
    @contextmanager
    def observe():
        with ExitStack() as s:
            def pre(m,args,kw):
                ids=kw['input_ids'];state['step']=state.get('step',-1)+1
                state['capture']=mode=='full' or state['step']==t
                state['shape']=tuple(ids.shape)
                state['row']=j if mode=='full' else (j-start if t else 0)
                state['column']=max(len(r['prompt']) for r in observations)-1+t if mode=='full' else ids.shape[1]-1
                for key in ('input_ids','position_ids'):
                    if state['capture']:
                        v=kw[key];b=state['row'];c=state['column'];records[mode][key]=(v[b,c:c+1] if key=='input_ids' else v[:,b,c]).detach().clone()
            s.callback(model.register_forward_pre_hook(pre,with_kwargs=True).remove)
            def keep(key,v):
                if not state.get('capture'):return
                if isinstance(v,(list,tuple)):v=v[0]
                n,length=state['shape'];row=state['row'];col=state['column']
                if torch.is_tensor(v):
                    if v.ndim==3 and tuple(v.shape[:2])==(n,length):a=v[row,col]
                    elif v.ndim==2 and v.shape[0]==n*length:a=v[row*length+col]
                    else:return
                    records[mode][key]=a.detach().clone()
            def hook(mod,key):s.callback(unwrap(mod).register_forward_hook(lambda m,a,v:keep(key,v)).remove)
            if cfg.get('attention_layers'):
                import retained_attention_candidate as attention
                wanted=set(cfg['attention_layers']);current=[None]
                def set_layer(i):
                    def enter(*a):current[0]=i
                    return enter
                for li,layer in enumerate(text.layers):
                    m=unwrap(unwrap(layer).self_attn)
                    s.callback(m.register_forward_pre_hook(set_layer(li)).remove)
                    if li in wanted:
                        for proj in ('q_proj','k_proj','v_proj','o_proj'):
                            hook(getattr(m,proj),f'layer.{li:02d}.'+proj)
                            # Nested projection sees either a full batch or
                            # one trimmed row; select the same predictor token
                            # from the actual A, B and base operands/results.
                            site=unwrap(getattr(m,proj))
                            for part,leaf in [('base',site.base_layer),('A',site.lora_A['default']),('B',site.lora_B['default'])]:
                                def trace_leaf(leaf,tag):
                                    counter=[-1,0]
                                    def record(mod,args,value):
                                        if not state.get('capture'):return
                                        if counter[0]!=state['step']:counter[:]=[state['step'],0]
                                        count=counter[1];counter[1]+=1
                                        n,length=state['shape'];row=state['row'];col=state['column']
                                        source=args[0]
                                        if source.ndim!=3:return
                                        if source.shape[:2]==(n,length):r,c=row,col
                                        elif source.shape[0]==1 and count==row:
                                            r=0;c=(len(obs['prompt'])-1+t if mode=='full' else col)
                                        else:return
                                        if not 0<=c<source.shape[1]:return
                                        records[mode][tag+'.input']=source[r,c].detach().clone()
                                        records[mode][tag+'.output']=value[r,c].detach().clone()
                                    s.callback(unwrap(leaf).register_forward_hook(record).remove)
                                trace_leaf(leaf,f'layer.{li:02d}.{proj}.{part}')
                def probe_rows(original):
                    def wrapped(q,k,v,kw,use):
                        if not state.get('capture') or current[0] not in wanted:
                            return original(q,k,v,kw,use)
                        calls=[0]; absolute=len(obs['prompt'])-1+t
                        def traced(qq,kk,vv,ql,kl,**kwargs):
                            row,gidx=divmod(calls[0],4);calls[0]+=1
                            ret=use(qq,kk,vv,ql,kl,**kwargs)
                            if row==state['row']:
                                n=absolute+1
                                if len(kk)<n:raise ValueError('prefix shorter than predictor')
                                pos=0 if mode=='decode' else absolute
                                base=f'layer.{current[0]:02d}.g{gidx}.'
                                for nm,value in [('q',qq[pos]),('k_prefix',kk[:n]),('v_prefix',vv[:n]),('attention',ret[pos])]:
                                    records[mode][base+nm]=value.detach().clone()
                            return ret
                        return original(q,k,v,kw,traced)
                    return wrapped
                for name in ('hf_prefill_rows','hf_cached_token_rows'):
                    old=getattr(attention,name);setattr(attention,name,probe_rows(old));s.callback(setattr,attention,name,old)
            for i,wrapped in enumerate(text.layers):
                layer=unwrap(wrapped);name=f'layer.{i:02d}.'
                hook(layer.input_layernorm,name+'input_norm')
                hook(layer.self_attn,name+'attention')
                hook(layer.post_attention_layernorm,name+'post_norm')
                hook(layer.mlp,name+'mlp')
                hook(layer,name+'output')
            hook(text.norm,'final_norm');hook(model.lm_head,'lm_head')
            yield
    with observe():
        prep=cache.prepare(wire)
        out=sample_group(worker,adapted,prep,seeds=[x['wire']['seed'] for x in group],max_tokens=group[0]['wire']['max_tokens'],
                         eos_ids=text_eos_ids(model,worker.tokenizer),temperature=1.)
        captured=out[j-start]
        if captured['token_ids']!=obs['tokens'] or captured['behavior_logprobs']!=obs['log_probs']:
            commit(root/'REPLAY-DIFFERENCE.json',dict(tokens_match=captured['token_ids']==obs['tokens'],
                scores_match=captured['behavior_logprobs']==obs['log_probs'],
                common_prefix=next((i for i,(a,b) in enumerate(zip(captured['token_ids'],obs['tokens'])) if a!=b),min(len(captured['token_ids']),len(obs['tokens'])))))
            raise ValueError('diagnostic decode differs from recorded action')
        mode='full';values=compact_scores(worker.actor,collate(items,worker.tokenizer.pad_token_id))
        measured=float(values[j,t].item())
    a,b=records['decode'],records['full'];required={'input_ids','position_ids','lm_head','final_norm'}|{f'layer.{i:02d}.{name}' for i in range(len(text.layers)) for name in ('input_norm','attention','post_norm','mlp','output')}
    if not required<=a.keys() or a.keys()!=b.keys():raise ValueError('incomplete predictor boundary trace: '+str(required-(a.keys()&b.keys())))
    details=[]
    for k in a:
        l=a[k].cpu();r=b[k].cpu();delta=(l.double()-r.double()).abs()
        details.append(dict(site=k,different=int((delta!=0).sum()),max_abs=float(delta.max()),
                        left=hashlib.sha256(l.contiguous().view(torch.uint8).numpy().tobytes()).hexdigest(),
                        right=hashlib.sha256(r.contiguous().view(torch.uint8).numpy().tobytes()).hexdigest()))
    commit(root/'PREDICTOR.json',dict(request_id=obs['request_id'],action=t,width=len(items),logp_decode=captured['behavior_logprobs'][t],logp_full=measured,observations=details))
