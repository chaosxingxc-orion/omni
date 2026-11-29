"""Run the same ABBA and original failed actions on the actual updated policy."""
import argparse,os,subprocess,shutil
from pathlib import Path
from stage_macro_continuation import read,sha,save

def main(base,replay,dest,release):
    if dest.exists() or base.parent!=dest.parent or replay.parent!=dest.parent:raise ValueError('fresh sibling needed')
    a=read(base/'TRAIN.local.json');b=read(replay/'TRAIN.local.json')
    if (not read(base/'hot/rank-0/RESULT.json')['passed'] or read(replay/'hot/EXIT.json')['exit_code'] or
            a['devices']!=b['devices'] or a['existing_guard']!=b['existing_guard'] or
            b['observed_action_eval']['policy_kind']!='checkpoint'):raise ValueError('missing paired qualification or original failure replay')
    dest.mkdir(mode=0o700);q=b['observed_action_eval'];exp=read(base/'EXPERIMENT.json')
    for n in a['files']:
        if n in ('WIRES.json','ACTIONS.json'):os.link(replay/n,dest/n)
        elif n=='actor_local_alignment.py':shutil.copyfile(release/'macro_rollout_ab.py',dest/n)
        elif n=='lora_row_precision.py':shutil.copyfile(release/n,dest/n)
        else:os.link(base/n,dest/n)
        a['files'][n]=sha(dest/n)
    for root,name in ((base,'tree'),(replay,'initial-adapter')):subprocess.run(['cp','-al',str(root/name),str(dest/name)],check=True)
    a['actor_local_alignment']=q;a['lora_row_geometry']['paired_b']=True;a.update(name=dest.name,hot=str(dest/'hot'))
    save(dest/'TRAIN.local.json',a)
if __name__=='__main__':
    p=argparse.ArgumentParser()
    for n in ('base','replay','dest','release'):p.add_argument(n,type=Path)
    a=p.parse_args();main(*(x.resolve() for x in (a.base,a.replay,a.dest,a.release)))
