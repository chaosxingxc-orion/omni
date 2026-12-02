"""Per-package CAS/outbox and ordinal inbox. No model, launcher or optimizer here.
The archive/index is written only by the separately admitted archive client.
Trusted roots are deployment bindings, never supplied by messages. All indexes
are immutable, small, and replayable. No pickle or shell in the transport.
"""
import errno
import hashlib
import json
import os
import tempfile
from pathlib import Path
from contextlib import contextmanager
from finite_groups import identity
from reward_kernel import check


def encode(obj):
    return (json.dumps(obj,separators=(',',':'),sort_keys=True,ensure_ascii=False,allow_nan=False)+'\n').encode()


def read(path):return json.loads(path.read_bytes())


def check_ceph_quotas(dest, required_bytes):
    """Inspect limits at the destination and every parent on a full CephFS mount."""
    from multimodal_jev.local_runtime_storage import mount_for

    path = Path(dest).resolve()
    mountinfo = Path('/proc/self/mountinfo').read_text()
    mount = mount_for(path, mountinfo)
    check(mount['filesystem'] in ('ceph', 'fuse.ceph'), 'archive inode availability unknown')
    mountpoint = Path(mount['mount'])
    # A subtree mount can hide a quota on an ancestor outside the mount.
    from multimodal_jev.local_runtime_storage import _unescape
    matching = [line.split(' - ', 1)[0].split() for line in mountinfo.splitlines()]
    matching = [row for row in matching if Path(_unescape(row[4])) == mountpoint]
    check(max(matching, key=lambda row: int(row[0]))[3] == '/', 'CephFS quota ancestry not visible')

    def quota(directory, name):
        try:
            value = int(os.getxattr(directory, name))
        except OSError as exc:
            if exc.errno == errno.ENODATA:
                return 0
            raise
        check(value >= 0, 'invalid CephFS quota')
        return value

    for directory in (path, *path.parents):
        if not directory.is_relative_to(mountpoint):
            break
        file_limit = quota(directory, 'ceph.quota.max_files')
        byte_limit = quota(directory, 'ceph.quota.max_bytes')
        if file_limit:
            entries = int(os.getxattr(directory, 'ceph.dir.rentries'))
            check(entries >= 0 and (file_limit - entries) * 20 >= file_limit,
                  'CephFS file quota reserve insufficient')
        if byte_limit:
            used = int(os.getxattr(directory, 'ceph.dir.rbytes'))
            check(used >= 0 and byte_limit - used >= required_bytes,
                  'CephFS byte quota reserve insufficient')


def archive_headroom(dest,incoming,*,min_free_bytes=None):
    check(type(incoming) is int and incoming>=0 and
          (min_free_bytes is None or type(min_free_bytes) is int and min_free_bytes>0),
          'invalid archive workload or reserve')
    fs=os.statvfs(dest)
    reserve=max(20<<30,(fs.f_blocks*fs.f_frsize+9)//10) if min_free_bytes is None else min_free_bytes
    check(fs.f_blocks > 0 and fs.f_bavail * fs.f_frsize >= reserve + incoming,
          'archive reserve insufficient')
    if min_free_bytes is not None and fs.f_favail < 0:
        check_ceph_quotas(dest, reserve + incoming)
    else:
        check(fs.f_files > 0 and fs.f_favail >= 0 and fs.f_favail * 20 >= fs.f_files,
              'archive inode reserve insufficient or unavailable')


def syncdir(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)


def mkdir(path):
    if path.is_dir():return
    mkdir(path.parent)
    path.mkdir(exist_ok=True);syncdir(path.parent)


@contextmanager
def temporary(parent):
    mkdir(parent);fd,name=tempfile.mkstemp(dir=parent,prefix='.pending-')
    try:
        with os.fdopen(fd,'wb') as f:yield Path(name),f
    finally:Path(name).unlink(missing_ok=True)


def install(tmp,path,*,authorize=None):
    mkdir(path.parent)
    if authorize is not None:
        authorize(tmp)
    try:os.link(tmp,path)
    except FileExistsError:return False
    syncdir(path.parent);return True


def put(path,doc,*,authorize=None):
    if not path.exists():
        with temporary(path.parent) as (tmp,f):
            f.write(encode(doc));f.flush();os.fsync(f.fileno());install(tmp,path,authorize=authorize)
    check(read(path)==doc,'immutable slot or receipt conflict')
    return doc


def validated_generation(g):
    required=('run','stream','generation','anchor','contract','validator','publisher','scope','slots','fence',
              'roster_digest','environment_digest','upstream_vector_digest')
    check(all(k in g for k in required) and type(g['generation'])==int and g['generation']>=0
          and all(isinstance(g[k],str) and g[k] for k in ('run','stream','scope','fence','validator','publisher')),
          'incomplete generation identity')
    for k in ('anchor','contract','roster_digest','environment_digest','upstream_vector_digest'):
        check(isinstance(g[k],str) and len(g[k])==64 and all(x in '0123456789abcdef' for x in g[k]),'invalid digest: '+k)
    mixed=g['scope']=='mixed_node'
    fields={'node','recording','group'} if mixed else {'recording','group'}
    check(g['roster_digest']==identity(g['slots']), 'roster digest changed')
    check('queue_retention' not in g or (g['queue_retention']=='after_archived_checkpoint'
          and g.get('purpose')=='fresh_generation'),'unsupported trajectory retention')
    direct=g.get('supply')=='teacher_forced'
    check('supply' not in g or (direct and mixed and g.get('purpose')=='fresh_generation'),
          'unregistered finite supply mode')
    if mixed:
        ns=g['nodes']
        check(isinstance(ns,list) and ns and len(set(ns))==len(ns)
              and set(ns)<=(set(('P','S1','S2','D','system')) if direct else set(('P','S1','S2','D')))
              and g['roster_digest']==identity(g['slots']), 'invalid mixed node manifest')
    check(g['slots'] and all(slot and all(type(s)==dict and set(s)==fields
                             and (not mixed or s['node'] in ns) for s in slot)
                             for slot in g['slots']),'missing recording roster')
    groups=[s['group'] for slot in g['slots'] for s in slot]
    check(len(set(groups))==len(groups),'state repeated across slots')
    recordings=[s for slot in g['slots'] for s in
                set((r['node'],r['recording']) if direct else r['recording'] for r in slot)]
    check(len(recordings)==len(set(recordings)),'one scoped recording split across packages')
    return identity(g)


class Flow:
    """Instantiate on an authenticated immutable generation. A single guard owns mutation per role."""
    def __init__(self,g):
        self.key=validated_generation(g);self.g=g
    def slot(self,n):
        check(type(n) is int and 0<=n<len(self.g['slots']),'slot outside manifest')
        return self.g['slots'][n]
    def index(self,root,kind,n):
        self.slot(n);return root/self.key/kind/('%08d.json'%n)
    def binding(self,n):
        return dict(generation=self.key,ordinal=n,anchor=self.g['anchor'],publisher=self.g['publisher'],
                    fence=self.g['fence'],contract=self.g['contract'],validator=self.g['validator'])
    def archive_payload(self,archive,n,manifest):
        self._check_manifest(manifest,n)
        if self.g.get('queue_retention'):
            return archive/self.key/'payload'/('%08d'%n)/manifest['content']
        return archive/'payload'/manifest['content']
    def archive_proof(self,archive,n,manifest):
        if self.g.get('queue_retention'):
            return self.index(archive,'verified',n)
        return archive/'verified'/(manifest['content']+'.json')
    def retired(self,archive,n,manifest):
        if not self.g.get('queue_retention'):return False
        marker=self.index(archive,'retired',n)
        if not marker.exists():return False
        ref=read(marker)
        check(ref['manifest']==identity(manifest) and ref['generation']==self.key and ref['ordinal']==n,
              'retired receipt differs from its slot')
        return True
    def seal(self,root,n,rows,*,fence,authorize=None):
        check(fence==self.g['fence'],'stale fence')
        path=self.index(root,'sealed',n);h=hashlib.sha256();length=0
        with temporary(root/'payload') as (tmp,f):
            for expected,state in zip(self.slot(n),rows,strict=True):
                check(all(state[k]==v for k,v in expected.items()) and state['anchor']==self.g['anchor']
                      and state['node']==expected.get('node',self.g['scope']),'foreign state or changed roster')
                check((state.get('probability_source')=='teacher_forced')==(self.g.get('supply')=='teacher_forced'),
                      'package probability source differs from the registered generation')
                raw=encode(state);h.update(raw);f.write(raw);length+=len(raw)
            f.flush();os.fsync(f.fileno());content=h.hexdigest()
            install(tmp,root/'payload'/content,authorize=authorize)
        return put(path,dict(**self.binding(n),content=content,bytes=length,states=len(self.slot(n))),
                   authorize=authorize)
    def archive(self,archive,n,manifest,open_source,*,admit_writer,authorize=None):
        # Site acceptance must run before any archive writes. Source stream can be
        # remote; reader and bound producer manifest come from the same sealed return.
        admit_writer()
        path=self.index(archive,'ready',n)
        self._check_manifest(manifest,n)
        obj=self.archive_payload(archive,n,manifest)
        proof=self.archive_proof(archive,n,manifest)
        if path.exists():
            check(read(path)==manifest,'archive slot conflict')
            check(read(proof)=={'content':manifest['content'],'bytes':manifest['bytes']},
                  'ready receipt without archive verification')
            try:
                present=obj.stat().st_size==manifest['bytes']
            except FileNotFoundError:
                present=False
            check(present or self.retired(archive,n,manifest),'ready receipt without intact verified object')
            return manifest
        if not obj.exists():
            with temporary(obj.parent) as (tmp,f):
                h=hashlib.sha256();size=0
                with open_source() as src:
                    for block in iter(lambda:src.read(1024*1024),b''):
                        size+=len(block)
                        check(size<=manifest['bytes'],'source exceeded sealed length')
                        h.update(block);f.write(block)
                # A streamed reader must exit successfully before any CAS member is installed.
                check(size==manifest['bytes'] and h.hexdigest()==manifest['content'],'incomplete/corrupt replica')
                f.flush();os.fsync(f.fileno());install(tmp,obj,authorize=authorize)
        check(obj.stat().st_size==manifest['bytes'],'archive object changed')
        receipt={'content':manifest['content'],'bytes':manifest['bytes']}
        if not proof.exists():
            with obj.open('rb') as f:check(hashlib.file_digest(f,'sha256').hexdigest()==manifest['content'],'archive readback differs')
        put(proof,receipt,authorize=authorize)
        return put(path,manifest,authorize=authorize)  # durable, replayable outbox.
    def _check_manifest(self,m,n):
        check(set(m)==set(self.binding(n))|{'content','states','bytes'} and
              all(m[k]==v for k,v in self.binding(n).items()) and m['states']==len(self.slot(n))
              and type(m['bytes']) is int and m['bytes']>0 and isinstance(m['content'],str)
              and len(m['content'])==64 and all(c in '0123456789abcdef' for c in m['content']),'delivery binding mismatch')
    def admit(self,archive,local,n,message=None):
        notice=self.index(archive,'ready',n)
        if not notice.exists():return None
        m=read(notice);self._check_manifest(m,n)
        check(message is None or message==identity(m),'message/manifest mismatch')
        check(not self.retired(archive,n,m),'trajectory retired; restore its archived checkpoint or a newer one')
        obj=self.archive_payload(archive,n,m)
        check(obj.is_file() and obj.stat().st_size==m['bytes'],'archive replica unavailable')
        proof=self.archive_proof(archive,n,m)
        check(proof.is_file() and read(proof)=={'content':m['content'],'bytes':m['bytes']},
              'archive receipt lacks first-copy content verification')
        key={k:m[k] for k in ('content','contract','validator')}
        put(local/'admitted'/(identity(key)+'.json'),key)
        put(self.index(local,'inbox',n),dict(manifest=identity(m),key=key))
        return m
    def next_package(self,archive,local,n):
        # Only the original controller supplies n from its live or restored Clock.
        # A notification arriving out of order never advances that cursor.
        m=self.admit(archive,local,n)
        if m is None:return None
        return m,self.archive_payload(archive,n,m)

    def retire_prefix(self,archive,clock,archive_ref):
        """Called only by the independent checkpoint archiver after committing the backup."""
        check(self.g.get('queue_retention')=='after_archived_checkpoint'
              and clock['generation']==self.key and clock['successful_optimizer_steps']>0,
              'no matching recoverable trajectory prefix')
        through=clock['through'];self.slot(through)
        check(archive==archive.resolve(),'redirected queue root')
        chain=self.g.get('predecessor',{}).get('package_chain',identity([]))
        rows=[]
        for n in range(through+1):
            manifest=read(self.index(archive,'ready',n))
            self._check_manifest(manifest,n)
            check(read(self.archive_proof(archive,n,manifest))==
                  {'content':manifest['content'],'bytes':manifest['bytes']},'missing trajectory archive proof')
            chain=identity([chain,identity(manifest)])
            path=self.archive_payload(archive,n,manifest)
            check(path==path.resolve() and
                  ((path.is_file() and path.stat().st_size==manifest['bytes']) or
                   self.retired(archive,n,manifest)),'missing or redirected queue payload')
            rows.append((n,manifest,path))
        check(chain==clock['package_chain'],'archived checkpoint and trajectory prefix differ')
        reclaimed=0
        for n,manifest,path in rows:
            if not self.retired(archive,n,manifest):
                put(self.index(archive,'retired',n),dict(generation=self.key,ordinal=n,
                    manifest=identity(manifest),checkpoint_archive=archive_ref))
            # The tombstone precedes unlink so a restart can retry without an unaccounted gap.
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            else:
                reclaimed+=manifest['bytes']
            # A previous attempt may have unlinked but stopped before syncing.
            if path.parent.is_dir():syncdir(path.parent)
        return reclaimed
    def record_boundary(self,local,n,checkpoint,step):
        self.slot(n)
        check(type(step)==int and step>=0 and isinstance(checkpoint,str) and len(checkpoint)==64
              and all(c in '0123456789abcdef' for c in checkpoint),'no checkpoint anchor')
        chain=[read(self.index(local,'inbox',i))['manifest'] for i in range(n+1)]
        return put(self.index(local,'committed',n),dict(generation=self.key,through=n,step=step,
                    checkpoint=checkpoint,package_chain=identity(chain)))
