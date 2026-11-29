"""Initial branch and serving admission must identify the exact same model bytes."""
from pathlib import Path
from reward_kernel import check


def initial_anchor(initial, branch, anchor, serving_ref, read):
    policy=read(branch['policy_ref'])
    assets=policy['assets']
    check(len(assets)==len(initial['assets']) and
          {Path(r['path']).name:r for r in assets}==initial['assets'] and
          policy['step']==0 and policy['role']=='current' and policy['kind']=='branch_initial'
          and policy['version']==initial['version']==policy['artifact_version']
          =='initial-sha256:'+initial['assets']['adapter_model.safetensors']['sha256'],
          'initial policy/adapter identity differs')
    if branch['policy_ref']['sha256']==anchor:
        check(serving_ref is None or serving_ref==branch['policy_ref'],'extra serving identity')
        return
    check(serving_ref and serving_ref['sha256']==anchor,'behavior anchor is not registered')
    published=read(serving_ref)
    extra={'admission_ref','asset_manifest_ref'}
    check(not extra.intersection(policy) and set(published)==set(policy)|extra
          and all(published[k]==v for k,v in policy.items()),'serving policy differs beyond publication evidence')
    seal=read(published['asset_manifest_ref']);accept=read(published['admission_ref'])
    check(seal['status']=='CLOSED_IMMUTABLE' and accept['status']=='published_for_fresh_sampling'
          and accept['schema'] in ('expanded-training-publication-v1','configured-node-training-publication-v1')
          and seal['assets']==accept['assets']==assets and accept['branch_ref']==initial['branch_ref']
          and accept['initial_publication_ref']==seal['publication_ref']==policy['publication_ref']
          and accept['artifact_version']==policy['version'] and accept['step']==0,
          'inconsistent initial publication receipts')
