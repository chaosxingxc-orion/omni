"""Reject any weight or publication drift at the producer/trainer first-use seam."""
import json
import tempfile
from pathlib import Path

from finite_groups import identity
from finite_initial import initial_anchor
from reward_kernel import check


def put(root,name,value):
    p=root/name;p.parent.mkdir(parents=True,exist_ok=True)
    p.write_text(json.dumps(value,sort_keys=True));return dict(path=str(p),sha256=identity(value),bytes=p.stat().st_size)


def run():
    with tempfile.TemporaryDirectory() as d:
        root=Path(d);assets={n:dict(path='/adapter/'+n,sha256=(n[0]*64),bytes=11) for n in
            ('adapter_config.json','adapter_model.safetensors')}
        branch_ref=put(root,'branch.json',dict(schema='expanded-policy-branch-v1',step=0,optimizer_inherited=False))
        initial=dict(assets=assets,version='initial-sha256:'+assets['adapter_model.safetensors']['sha256'],
                     branch_ref=branch_ref)
        policy=dict(schema='fresh-policy-version-v1',role='current',kind='branch_initial',step=0,
            version=initial['version'],artifact_version=initial['version'],model='qwen3-omni-30b-a3b-instruct',
            thinking=False,assets=list(assets.values()),publication_ref=dict(path='/publication',sha256='a'*64))
        seal=dict(status='CLOSED_IMMUTABLE',assets=policy['assets'],publication_ref=policy['publication_ref'])
        admission=dict(schema='expanded-training-publication-v1',status='published_for_fresh_sampling',
            assets=policy['assets'],branch_ref=branch_ref,initial_publication_ref=policy['publication_ref'],
            artifact_version=initial['version'],step=0)
        docs={branch_ref['path']:dict(policy_ref=put(root,'policy.json',policy),step=0,
            optimizer_inherited=False,clock_ref=dict(path='/clock',sha256='b'*64))}
        initial['clock_ref']=docs[branch_ref['path']]['clock_ref']
        docs[initial['clock_ref']['path']]={'successful_optimizer_steps':0}
        pubref=put(root,'published.json',dict(policy,admission_ref=put(root,'admission.json',admission),
            asset_manifest_ref=put(root,'assets.json',seal)))
        docs.update({pubref['path']:json.loads(Path(pubref['path']).read_text()),
                     docs[branch_ref['path']]['policy_ref']['path']:policy})
        docs[docs[pubref['path']]['admission_ref']['path']]=admission
        docs[docs[pubref['path']]['asset_manifest_ref']['path']]=seal
        def read(ref):return docs[ref['path']]
        initial_anchor(initial,docs[branch_ref['path']],pubref['sha256'],pubref,read)
        exact=dict(docs[branch_ref['path']]['policy_ref'])
        initial_anchor(initial,docs[branch_ref['path']],exact['sha256'],None,read)
        bad=dict(docs);bad_policy=dict(docs[pubref['path']],step=1)
        bad[pubref['path']]=bad_policy
        try:initial_anchor(initial,docs[branch_ref['path']],pubref['sha256'],pubref,
                           lambda ref: bad.get(ref['path'],read(ref)))
        except (ValueError,AssertionError):rejected=True
        else:raise AssertionError('mutated policy was accepted')
        changed=dict(initial,assets=dict(assets,**{'adapter_model.safetensors':dict(assets['adapter_model.safetensors'],sha256='c'*64)}))
        try:initial_anchor(changed,docs[branch_ref['path']],pubref['sha256'],pubref,read)
        except (ValueError,AssertionError):changed_bytes_rejected=True
        else:raise AssertionError('changed adapter bytes were accepted')
        bad_seal=dict(seal,status='OPEN')
        docs[docs[pubref['path']]['asset_manifest_ref']['path']]=bad_seal
        try:initial_anchor(initial,docs[branch_ref['path']],pubref['sha256'],pubref,read)
        except (ValueError,AssertionError):unsealed_rejected=True
        else:raise AssertionError('open assets were accepted')
    return dict(exact_branch=1,registered_publication_derivation=1,
                changed_policy_rejected=rejected,changed_adapter_rejected=changed_bytes_rejected,
                unsealed_assets_rejected=unsealed_rejected)


if __name__=='__main__':
    print(json.dumps(run(),sort_keys=True))
