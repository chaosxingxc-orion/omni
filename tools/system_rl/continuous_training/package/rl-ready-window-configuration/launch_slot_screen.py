"""Own the existing device guard for a local-only frozen dataset screen."""
import argparse,fcntl,hashlib,json,os,subprocess,sys,time,urllib.request
from pathlib import Path

def run(site):
    c=json.loads(site.read_bytes());p=site.parent;out=p/'out';inp=p/'input';cfg=json.loads((inp/'CONFIG.json').read_bytes())
    def verify(lane,s):
        a=json.loads(subprocess.check_output(['docker','inspect',lane['container']]))[0]
        assert a['Id']==lane['id'] and a['State']['Running'] and a['Image']==c['image'] and a['HostConfig']['ReadonlyRootfs']
        assert sorted(i['PathOnHost'] for i in a['HostConfig']['Devices'] if i['PathOnHost'].removeprefix('/dev/davinci').isdigit())==['/dev/davinci'+str(i) for i in lane['cards']]
        activation=Path(next(x['Source'] for x in a['Mounts'] if x['Destination']=='/activation' and not x['RW']))
        conf=json.loads((activation/'config.json').read_bytes())
        assert conf['guard']==c['guard'] and 'policy_overlay' not in conf and '--enable-prefix-caching' in conf['serve_args'] and '--enable-lora' not in conf['serve_args']
        assert s['endpoint']=='http://127.0.0.1:'+str(conf['port']) and conf['served_model_name']==cfg['model'] and conf['host_boot_id']==Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        return s['endpoint']
    guard=Path(c['guard']).open('r+');fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
    for src in (out, inp):
        assert subprocess.check_output(['findmnt','-T',str(src),'-no','FSTYPE'],text=True).strip() in ('ext4','xfs','btrfs')
        v=os.statvfs(src);assert v.f_bavail*v.f_frsize>=max(20<<30,.1*v.f_blocks*v.f_frsize) and v.f_favail>=.05*v.f_files
    start=time.monotonic()
    for lane,s in zip(c['services'],cfg['lanes'],strict=True):
        url=verify(lane,s)
        while True:
            try:
                with urllib.request.urlopen(url+'/health',timeout=5) as resp:assert resp.status==200
                break
            except OSError:
                if time.monotonic()-start>c['startup_timeout'] or subprocess.check_output(['docker','inspect','--format','{{.State.Running}}',lane['id']],text=True).strip()!='true':raise
                time.sleep(3)
    args=['docker','run','--name',c['name'],'--read-only','--network','host','--cap-drop','ALL','--security-opt','no-new-privileges',
        '--user',f'{os.getuid()}:{os.getgid()}','--workdir','/out','-v',str(inp)+':/input:ro','-v',str(out)+':/out','-v',c['material']+':/dataset:ro']
    for key in ('HOME','TMPDIR','XDG_CACHE_HOME','HF_HOME','TORCHINDUCTOR_CACHE_DIR','TRITON_CACHE_DIR','ASCEND_WORK_PATH','ASCEND_CACHE_PATH','ASCEND_PROCESS_LOG_PATH','LOG_DIR'):
        (out/'env'/key).mkdir(parents=True,exist_ok=True);args+=['-e',key+'=/out/env/'+key]
    (out/'env/HOME/ascend/log').mkdir(parents=True,exist_ok=True)
    (out/'logs').mkdir(exist_ok=True);args+=['--entrypoint',c['python'],c['image'],'-B','/input/screen_slot_outputs.py','/input/CONFIG.json','/out']
    subprocess.run(args,check=True)
    if (out/'SAMPLED.json').is_file():
        # Do not stop other jobs on the host or containers identified only by mutable names.
        for lane,s in zip(c['services'],cfg['lanes'],strict=True):
            verify(lane,s);subprocess.run(['docker','stop','-t','60',lane['id']],check=True)
if __name__=='__main__':
    a=argparse.ArgumentParser();a.add_argument('site',type=Path);run(a.parse_args().site.resolve())
