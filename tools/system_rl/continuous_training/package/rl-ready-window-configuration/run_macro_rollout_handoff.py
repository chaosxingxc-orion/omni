"""Time-share the existing guard at a verified CLOSED boundary, and resume its cursor."""
import argparse,json,os,subprocess,sys,time
from pathlib import Path
from stage_macro_continuation import read,sha,pinned,stage
from handoff_resident_after_close import wait

def main(site):
    c=read(site);base=site.parent.parent;release=site.parent
    owner,bench,baseline,macro=[base/c[k] for k in ('owner','bench','baseline','macro')]
    if any(p.parent!=base for p in (owner,bench,baseline,macro)) or baseline.exists() or macro.exists():
        raise ValueError('requires fresh same-host destinations')
    src=read(owner/'TRAIN.local.json');test=read(bench/'TRAIN.local.json')
    if any(src[k]!=test[k] for k in ('boot_id','devices','image','existing_guard')) or src['boot_id']!=Path('/proc/sys/kernel/random/boot_id').read_text().strip():
        raise ValueError('resource grant differs')
    proof=read(base.joinpath(c['restore_preflight'],'CAPTURE-PREFLIGHT.json'))
    if proof['dataset_sha256']!=src['generation']['dataset_ref']['sha256'] or not proof['prepared_first_window']:
        raise ValueError('restore inputs not validated')
    cid=read(owner/'hot/CONTAINER.json')['container_id'];seq=c['sequence'];h=owner/'hot'
    root=h/'resident/results'/f'{seq:06d}'; deadline=src['continuous_actor']['deadline_epoch']
    pending=h/'windows'/f'{seq+1:06d}'/'cohort/RESIDENT-GENERATION-INTENT.json'
    wait(root/'CLOSED.json',deadline)
    closed=read(root/'CLOSED.json');result=pinned(closed['result_ref']);ck=pinned(result['checkpoint_ref'])
    if (pending.exists() or closed['run_id']!=owner.name or closed['sequence']!=seq or
            not ck['recoverable'] or ck['step']!=ck['clock']['successful_optimizer_steps'] or
            subprocess.check_output(['docker','inspect','-f','{{.Name}} {{.State.Running}}',cid],text=True).strip()!='/'+owner.name+' true'):
        raise ValueError('missed drained checkpoint; original training retains ownership')
    subprocess.run(['docker','stop','-t','2',cid],check=True)
    wait(h/'EXIT.json',time.time()+180)
    if pending.exists() or read(h/'EXIT.json')['container_id']!=cid:raise ValueError('unreconciled actions after close')
    print('old actor drained',ck['step'],flush=True)
    def check(target):
        subprocess.run([sys.executable,'-B',str(target/'launch_retained_hf_fsdp.py'),'--config',str(target/'TRAIN.local.json'),'--check-capture'],check=True)
    stage(owner,seq,baseline,release,None);check(baseline);target=baseline
    try:
        subprocess.run([sys.executable,'-B',str(bench/'launch_retained_hf_fsdp.py'),'--config',str(bench/'TRAIN.local.json')],check=True)
        stage(owner,seq,macro,release,bench);check(macro);target=macro
    except Exception as exc:
        print('candidate not promoted:',repr(exc),flush=True)
    print('continuing',target.name,'checkpoint',ck['step'],flush=True)
    os.execv(sys.executable,[sys.executable,'-B',str(target/'launch_retained_hf_fsdp.py'),'--config',str(target/'TRAIN.local.json')])

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('site',type=Path);main(p.parse_args().site.resolve())
