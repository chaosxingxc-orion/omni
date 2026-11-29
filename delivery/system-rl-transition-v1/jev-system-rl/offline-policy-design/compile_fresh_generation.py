"""Register the original controller's reserved TRAIN draws, before any generated output exists."""
import argparse
from pathlib import Path
from curriculum import generation_slots
from finite_groups import identity
from native_package_stream import bind_capture_generation, NativeProducer
from package_flow import Flow, put
from package_roles import pinned, require_local
from reward_kernel import check
from stream_cursor import StreamCursor


def plan(c,read=pinned):
    check(c['schema']=='finite-capture-plan-v1','unknown producer plan')
    bindings=read(c['bindings_ref']);roster=read(c['roster_ref'])
    objective,profile,settings=(read(c[k+'_ref']) for k in ('objective','profile','settings'))
    policy=read(c['policy_ref'])
    check(policy['role']=='current' and policy['version']==policy['artifact_version'] and
          policy['model']==profile['model_inputs']['serving_model'] and policy['thinking'] is False,
          'wrong active policy')
    sessions={}
    for name,session in c['capture_sessions'].items():
        witness=read(session['endpoint_ref'])
        check(witness['schema']=='continuous-training-endpoints-v1' and witness['fixture'] is False
              and witness['passed'] is True and witness['policy_version']==policy['version'] and
              witness['asset_manifest_ref']==policy['asset_manifest_ref'] and witness['model']==policy['model']
              and witness['thinking'] is False and set(witness['lanes'])==set(session['lanes']) and
              len(set(session['lanes']))==len(session['lanes'])>0,'unverified serving roster')
        sessions[name]=dict(run_id=session['run_id'],boot_id=session['boot_id'],endpoint_witness=session['endpoint_ref']['sha256'])
    slots=generation_slots(roster,settings['packaging']['distinct_recordings_per_full_package'],bindings)
    geom=c['actor_geometry']
    check(set(geom)=={'world','micro','accumulation'} and all(type(i) is int and i>0 for i in geom.values()),
          'unregistered trainer capacity')
    g=dict(schema='finite-package-generation-v1',purpose='fresh_generation',generation=0,scope='mixed_node',
           slots=slots,roster_digest=identity(slots),source_digest=identity(bindings),nodes=c['nodes'],
           run=c['run'],stream=c['stream'],anchor=c['policy_ref']['sha256'],actor_geometry=geom,
           validator=c['validator'],publisher=c['publisher'],fence=c['fence'],
           environment_digest=c['environment_ref']['sha256'],upstream_vector_digest=c['upstream_ref']['sha256'],
           contract=identity([objective,profile]),capture_sources=sessions,
           registered_lanes=sorted({lane for session in c['capture_sessions'].values() for lane in session['lanes']}))
    if 'previous_generation_ref' in c:
        previous=Flow(read(c['previous_generation_ref']))
        clock=read(c['boundary_checkpoint_ref'])['clock']
        check(clock['generation']==previous.key and clock['through']==len(previous.g['slots'])-1
              and policy['step']==clock['successful_optimizer_steps'] and policy['kind']=='checkpoint'
              and read(policy['publication_ref'])['checkpoint_ref']==c['boundary_checkpoint_ref'],
              'new source is not the applied boundary policy')
        g.update(generation=previous.g['generation']+1,predecessor=dict(generation=previous.key,
            checkpoint=c['boundary_checkpoint_ref']['sha256'],successful_optimizer_steps=clock['successful_optimizer_steps'],
            package_chain=clock['package_chain'],next_sequence=previous.g.get('predecessor',{}).get('next_sequence',0)+len(previous.g['slots'])))
    # Authenticate the immutable input environment, not just the notification digest.
    read(c['environment_ref']); read(c['upstream_ref'])
    bind_capture_generation(g,bindings)
    flow=Flow(g)
    StreamCursor(flow,settings,tail=c['tail'])
    # Check *reserved* source addresses and geometry; no responses, tokenizer, or model access.
    NativeProducer(flow,bindings,{name:Path('.') for name in sessions},profile,objective,None)
    return g


if __name__=='__main__':
    from multimodal_jev.local_config import load_config
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--experiment',type=Path,required=True)
    p.add_argument('--site',type=Path,required=True)
    a=p.parse_args(); c,provenance=load_config(a.experiment,a.site)
    if c['schema']=='finite-experiment-v1':c=c['producer_plan']
    out=Path(c['output_root'])
    require_local(out,c['budget_bytes'])
    g=plan(c)
    put(out/'PLAN-PROVENANCE.json',provenance)
    put(out/'GENERATION.json',g)
    put(out/'REGISTERED.json',dict(plan=identity(c),generation=identity(g),provenance=provenance))
    print(identity(g))
