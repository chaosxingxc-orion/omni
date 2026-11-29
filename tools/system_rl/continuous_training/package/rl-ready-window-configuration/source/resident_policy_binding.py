"""Bind the actual local policy to its native branch/checkpoint without a rollout service."""
from contextvars import ContextVar
from contextlib import contextmanager

_live=ContextVar('omni_resident_live_anchor',default=None)


@contextmanager
def live_policy(binding):
    token=_live.set(binding)
    try:yield
    finally:_live.reset(token)


def validate(spec,learning,clock,read,digest):
    anchor=_live.get()
    if anchor is None:
        raise ValueError('resident policy needs the live train worker')
    current=read(spec['current_ref']);reference=read(spec['reference_ref'])
    publication=read(current['publication_ref'])
    version=anchor['version']; step=anchor['step'];ref=anchor['checkpoint_ref']
    phase=[p for p in learning['phases'] if p['start_step']<=step][-1]
    nodes=('P','S1','S2','D');vectors=learning['kernel']
    if not (spec['rollout_backend']=='resident_hf' and spec.get('formal_sampled') is True and
            current['role']=='current' and reference['role']=='reference' and reference['kind']=='base'
            and reference['frozen'] is True and reference['thinking'] is current['thinking'] is False
            and current['model']==reference['model']==anchor['model']
            and clock['successful_optimizer_steps']==current['step']==step
            and current['version']==current['artifact_version']==version
            and current['assets']==publication['assets'] and
            reference['version']=='base-sha256:'+digest(reference['assets']) and
            read(reference['asset_manifest_ref'])['assets']==reference['assets']
            and vectors['reference_policy_vector']==dict.fromkeys(nodes,reference['version'])
            and vectors['current_policy_vector']==vectors['behavior_policy_vector']==dict.fromkeys(nodes,version)
            and phase['rollout_scope']=='node' and phase['target_nodes']==['S1']
            and phase['trainable_mask']=={n:n=='S1' for n in nodes}):
        raise ValueError('resident policy, reference, Clock or training target differs')
    if step==0:
        branch=read(ref);base_policy=read(branch['policy_ref'])
        if not (current['kind']=='branch_initial' and branch['node']=='S1' and branch['step']==0
                and branch['reference_ref']==spec['reference_ref'] and base_policy['publication_ref']==current['publication_ref']
                and publication['base_manifest_ref']==reference['asset_manifest_ref'] and
                publication['node']=='S1' and base_policy['version']==version):
            raise ValueError('live initial branch differs')
    else:
        if not (current['kind']=='checkpoint' and ref==publication['checkpoint_ref'] and
                publication['artifact_version']==version and publication['step']==step):
            raise ValueError('live checkpoint differs')
    return current,reference
