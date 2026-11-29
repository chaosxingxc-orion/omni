"""Start a prepared no-update diagnostic after the previous guarded run terminates."""
import argparse,os,sys,time
from pathlib import Path
from handoff_resident_after_close import wait,load
def run(before,after):
    a,b=[load(p/'TRAIN.local.json') for p in (before,after)]
    if (before==after or before.parent!=after.parent or 'observed_action_eval' not in b or
            any(a[k]!=b[k] for k in ('existing_guard','boot_id','devices','image'))):
        raise ValueError('different diagnostic owners')
    wait(before/'hot/EXIT.json',time.time()+a['timeout_seconds']+300)
    if load(before/'hot/EXIT.json')['container_id']!=load(before/'hot/CONTAINER.json')['container_id']:
        raise ValueError('wrong terminal container')
    os.execv(sys.executable,[sys.executable,'-B',str(after/'launch_retained_hf_fsdp.py'),'--config',str(after/'TRAIN.local.json')])
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('before',type=Path);p.add_argument('after',type=Path)
    a=p.parse_args();run(a.before.resolve(),a.after.resolve())
