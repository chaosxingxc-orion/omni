"""Compile the resident actor start and node templates for a frozen dataset."""
import argparse,json,sys
from pathlib import Path
def main(site,out):
    cfg=json.loads(site.read_bytes())
    parents=Path(cfg['release'])/'tree/parents'
    sys.path[:0]=[str(parents/'jev-system-rl/implementation'),str(parents/'policy-iteration-successor')]
    from source import actor_start,initial_policy
    sys.modules['initial_policy']=initial_policy
    from run_package import read,pin,write
    ds=read(cfg['dataset']);br=read(cfg['branch']);n=br['node']
    start=actor_start.compile_start(pin(cfg['branch']),cfg['lineage'])
    phase,=read(br['learning_ref'])['phases']
    if not(n==ds['sampling']['node'] and phase['target_nodes']==[n] and
           br['system_ref']['sha256']==ds['sampling']['system_version'] and br['frozen_upstream_ref']==ds['phase_frozen_upstream_ref']):
        raise ValueError('branch does not train the selected frozen dataset')
    t=read(cfg['template']);ct=read(cfg['consumer'])
    t.update(policy=dict(current_ref=br['policy_ref'],reference_ref=br['reference_ref'],formal_sampled=True,rollout_backend='resident_hf'),
        phase_binding=dict(phase_id=phase['id'],entry_step=0,release_ref=br['frozen_upstream_ref']),
        phase_frozen_upstream_ref=br['frozen_upstream_ref'],sampling=ds['sampling'],screen_ref=ds['screen_ref'],
        cohort_id=cfg['lineage'],branch_initial_ref=pin(cfg['branch']),
        learning_config_ref=br['learning_ref'],clock_state_ref=br['clock_ref'])
    t.pop('sampled_window_ref',None);t['sampling_config_ref']=write(out/'SAMPLING.json',ds['sampling'])
    t['native']['attempt_id']=cfg['lineage']
    b=t['budget'];b['sampled_request_limit']=dict(node=n,max_tokens=b['completion_tokens_upper_by_node'][n])
    b['max_requests']=ds['specification']['queries_per_cohort']*read(br['learning_ref'])['kernel']['G']
    b['capture_logical_tokens_upper']=b['max_requests']*(b['prompt_tokens_upper_by_node'][n]+b['sampled_request_limit']['max_tokens'])
    ct.update(learning_config_ref=br['learning_ref'],clock_state_ref=br['clock_ref']);ct.pop('recording_map_ref',None)
    t['consumer_config_ref']=write(out/'CONSUMER-TEMPLATE.json',ct)
    write(out/'INPUT-TEMPLATE.json',t);write(out/'ACTOR-START.json',start)
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('site',type=Path);p.add_argument('out',type=Path);a=p.parse_args();main(a.site,a.out)
