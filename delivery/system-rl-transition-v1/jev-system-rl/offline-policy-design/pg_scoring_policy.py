"""Bind a read-only scorer to the exact two files of a published checkpoint."""
from pathlib import Path

from reward_kernel import check


def fitted_assets(policy, publication, manifest, *, model):
    assets = {Path(ref['path']).name: ref for ref in policy['assets']}
    check(policy['schema']=='fresh-policy-version-v1' and policy['role']=='current'
          and policy['kind']=='checkpoint' and type(policy['step']) is int and policy['step']>0
          and policy['model']==model and policy['thinking'] is False
          and len(policy['assets'])==2 and set(assets)=={'adapter_config.json','adapter_model.safetensors'},
          'invalid checkpoint scoring policy')
    version = 'checkpoint-sha256:' + assets['adapter_model.safetensors']['sha256']
    check(policy['version']==policy['artifact_version']==publication['artifact_version']==version
          and publication['schema']=='omni-dp8-publication-v1'
          and publication['status'] in ('candidate_for_updated_parity','published_for_fresh_sampling')
          and publication['assets']==policy['assets'] and publication['step']==policy['step']
          and publication['scientific_contract']['schema']=='finite-package-optimizer-v1'
          and publication['scientific_contract']['purpose']=='fresh_generation'
          and manifest==dict(status='CLOSED_IMMUTABLE',assets=policy['assets'],
                             publication_ref=policy['publication_ref']),
          'checkpoint scoring assets do not match their immutable publication')
    return assets


def verify_scoring_policy(score_spec, behavior, flow, read, *, model):
    refs = score_spec['fitted_policy']
    check(set(refs)=={'policy','publication','manifest','weights'}, 'incomplete checkpoint scoring binding')
    policy, publication, manifest = (read(refs[k]) for k in ('policy','publication','manifest'))
    assets = fitted_assets(policy, publication, manifest, model=model)
    check(all(refs[k]['sha256']==policy[p]['sha256'] and refs[k]['bytes']==policy[p]['bytes']
              for k,p in (('publication','publication_ref'),('manifest','asset_manifest_ref')))
          and set(refs['weights'])==set(assets)
          and all(refs['weights'][n]==dict(ref,path='/sealed/scoring-adapter/'+n) for n,ref in assets.items()),
          'staged checkpoint scoring assets differ from the policy')
    anchor = flow.g['anchor']
    if refs['policy']['sha256']==anchor:
        predecessor = flow.g['predecessor']
        check(behavior['sha256']==anchor and publication['status']=='published_for_fresh_sampling'
              and publication['checkpoint_ref']['sha256']==predecessor['checkpoint']
              and publication['step']==predecessor['successful_optimizer_steps'],
              'next generation does not score its applied policy')
    else:
        check(publication['status']=='candidate_for_updated_parity',
              'boundary evaluation must name an unpublished candidate')
    return refs['policy']['sha256']
