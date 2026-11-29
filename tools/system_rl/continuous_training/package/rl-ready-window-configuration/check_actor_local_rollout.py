"""CPU: use a model with history-dependent logits and independent full-sequence scoring."""
from pathlib import Path
import sys
from types import SimpleNamespace
import torch
sys.path.insert(0,str(Path(__file__).parent/'source'))
from actor_local_rollout import sample_group,sample_prompt_batch
from retained_attention_candidate import hf_cached_token_rows


class Cache:
    def __init__(self, ids): self.ids=ids
    def batch_select_indices(self,idx): self.ids=self.ids.index_select(0,idx)
    def get_seq_length(self): return self.ids.shape[-1]
    def batch_repeat_interleave(self, n): self.ids=self.ids.repeat_interleave(n,0)


class Probe(torch.nn.Module):
    def __init__(self):
        super().__init__()
        self.weight=torch.nn.Parameter(torch.linspace(-1,1,13))
        self.calls=[]
    def get_base_model(self): return self
    def get_rope_index(self,input_ids,**kw):
        pos=torch.arange(input_ids.shape[1])[None,None,:].expand(3,1,-1)
        return pos,torch.zeros((1,1))
    def logits(self,ids):
        return torch.sin(ids.cumsum(-1)[...,None].float()*self.weight)
    def forward(self,input_ids,position_ids,attention_mask,past_key_values=None,**kw):
        assert not self.training and not torch.is_grad_enabled()
        self.calls.append(tuple(input_ids.shape))
        if past_key_values is not None:
            assert input_ids.shape[-1]==1 and 'input_features' not in kw
            ids=torch.cat([past_key_values.ids,input_ids],dim=-1)
            assert (position_ids==(attention_mask.sum(-1)-1)[None,:,None]).all()
        else:
            assert 'input_features' in kw
            ids=input_ids.masked_fill(attention_mask==0,0)
        return SimpleNamespace(logits=self.logits(ids)[:,-input_ids.shape[1]:],past_key_values=Cache(ids))


def run():
    model=Probe()
    ids=torch.tensor([[3,4,1]])
    prep=dict(encoded=dict(input_ids=ids,attention_mask=torch.ones_like(ids),
              input_features=torch.ones(1,4,3),feature_attention_mask=torch.ones_like(ids)))
    worker=SimpleNamespace(actor=SimpleNamespace(actor_module=model,device_name='cpu',param_dtype=torch.bfloat16))
    rows=sample_group(worker,model,prep,seeds=[1,2,3,4],max_tokens=12,eos_ids=[0,12],temperature=1.)
    assert len(rows)==4 and model.calls[0]==(1,3) and set(model.calls[1:])=={(4,1)} and model.training
    assert len({len(r['token_ids']) for r in rows})>1
    for row in rows:
        seq=torch.tensor([ids[0].tolist()+row['token_ids']])
        lp=model.logits(seq)[:,ids.shape[1]-1:-1].log_softmax(-1)
        actual=lp.gather(-1,seq[:,ids.shape[1]:,None]).flatten()
        torch.testing.assert_close(torch.tensor(row['behavior_logprobs']),actual,atol=1e-8,rtol=0)
    other=dict(encoded=dict(prep['encoded'],input_ids=ids[:,:2],attention_mask=torch.ones_like(ids[:,:2])))
    prompts=[prep,other];seeds=[[1,2,3,4],[5,6,7,8]]
    expected=[sample_group(worker,model,p,seeds=ss,max_tokens=12,eos_ids=[0,12],temperature=1.)
              for p,ss in zip(prompts,seeds)]
    model.calls.clear()
    actual=sample_prompt_batch(worker,model,prompts,seeds=seeds,max_tokens=12,eos_ids=[0,12],
                               temperature=1.,pad_id=9)
    assert actual==expected and model.calls[0]==(2,3) and model.calls[-1][0]<8
    def oracle(q,k,v,ql,kl,scale):
        return torch.einsum('ht,thd->hd',torch.einsum('hd,td->ht',q[0],k[:,0]).mul(scale).softmax(-1),
                            v.expand(-1,q.shape[1],-1))[None]
    rng=torch.Generator().manual_seed(19)
    q=torch.randn((4,32,1,128),generator=rng)
    k,v=[torch.randn((4,4,17,128),generator=rng) for _ in range(2)]
    kr,vr=[x.repeat_interleave(8,dim=1) for x in (k,v)]
    with torch.no_grad():
        target=torch.nn.functional.scaled_dot_product_attention(q,kr,vr)
        for a,b,opt in [(k,v,dict(enable_gqa=True)),(kr,vr,dict(attn_mask=torch.ones(4,1,1,17,dtype=torch.bool)))]:
            torch.testing.assert_close(hf_cached_token_rows(q,a,b,opt,oracle),target)
        visible=torch.arange(17)[None,:]>=torch.tensor([0,3,7,13])[:,None]
        masked=visible[:,None,None,:]
        actual=hf_cached_token_rows(q,kr,vr,dict(attn_mask=masked),oracle)
        torch.testing.assert_close(actual,torch.nn.functional.scaled_dot_product_attention(q,kr,vr,attn_mask=masked))
        hole=masked.clone();hole[0,0,0,3]=False
        try: hf_cached_token_rows(q,kr,vr,dict(attn_mask=hole),oracle)
        except ValueError: pass
        else: raise AssertionError('interior hole admitted')
        try: hf_cached_token_rows(q,kr,vr,dict(attn_mask=torch.zeros(4,1,1,17,dtype=torch.bool)),oracle)
        except ValueError: pass
        else: raise AssertionError('hidden prefix admitted')
    print('CPU: shared prefill, sibling KV, EOS masking, mode restore, chosen-token replay and cached SDPA passed',
          [len(r['token_ids']) for r in rows])


if __name__=='__main__': run()
