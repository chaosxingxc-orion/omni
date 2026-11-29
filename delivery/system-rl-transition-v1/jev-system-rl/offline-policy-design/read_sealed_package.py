"""Read only the configured producer's immutable package index and allowlisted object."""
import json
import os
import re
import sys
from pathlib import Path


def require(ok, why):
    if not ok:
        raise ValueError(why)


def regular(path):
    require(path==path.resolve() and path.is_file(),'missing or redirected sealed member')
    return path


def document(path):
    with regular(path).open('rb') as f:
        data=f.read(16385)
    require(len(data)<=16384,'unexpected index document size')
    return json.loads(data)


def serve(root, producer, order, request, output, max_bytes):
    root=Path(root)
    generation=producer['generation']
    require(root.is_absolute() and root==root.resolve() and root.is_dir() and re.fullmatch('[a-f0-9]{64}',generation)
            and type(order) is int and order>0 and type(max_bytes) is int and max_bytes>0,
            'invalid configured source, generation or bound')
    require(Path('/proc/sys/kernel/random/boot_id').read_text().strip()==producer['source_boot'],
            'producer boot changed; reconcile before pulling')
    directory=root/generation
    owner=directory/'PRODUCER.json'
    if request['mode']=='index' and not owner.exists():
        return {'producer':None,'sealed':{}}
    require(document(owner)==producer,'sealed source identity differs')
    def get(n):
        require(type(n) is int and 0<=n<order,'ordinal outside registered source')
        p=directory/'sealed'/f'{n:08d}.json'
        if not p.exists():return None
        m=document(p)
        require(all(m[k]==producer[k] for k in ('generation','publisher','fence')) and m['ordinal']==n and
                type(m['bytes']) is int and 0<m['bytes']<=max_bytes and re.fullmatch('[a-f0-9]{64}',m['content']),
                'invalid closed package metadata')
        return m
    if request['mode']=='index':
        return {'producer':producer,'sealed':{str(n):m for n in request['ordinals'] if (m:=get(n)) is not None}}
    require(request['mode']=='object','unknown sealed reader operation')
    m=get(request['ordinal']);require(m==request['manifest'],'sealed source changed during pull')
    with regular(root/'payload'/m['content']).open('rb') as stream:
        require(os.fstat(stream.fileno()).st_size==m['bytes'],'sealed source size differs')
        remaining=m['bytes']
        while remaining:
            block=stream.read(min(remaining,1<<20));require(block,'short sealed source')
            output.write(block);remaining-=len(block)
        require(not stream.read(1),'sealed source grew during pull')


if __name__=='__main__':
    root,producer,order,request,limit=sys.argv[1:]
    result=serve(root,json.loads(producer),int(order),json.loads(request),sys.stdout.buffer,int(limit))
    if result is not None:
        print(json.dumps(result,separators=(',',':'),sort_keys=True))
