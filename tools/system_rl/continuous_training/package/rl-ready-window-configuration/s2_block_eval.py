"""Fixed-image worker for bounded S2 block evaluation on the model host."""
import argparse
import asyncio
import base64
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import time
import urllib.request
from urllib.parse import urlsplit


def canonical(o):
    return json.dumps(o, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':')).encode()


def sha(b):
    return hashlib.sha256(b).hexdigest()


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def seal(path, obj):
    path = Path(path)
    tmp = path.with_name('.'+path.name)
    with tmp.open('xb') as f:
        f.write(canonical(obj))
        f.flush()
        os.fsync(f.fileno())
    os.link(tmp, path)
    tmp.unlink()
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def open_block(path, expected, stage='S2'):
    raw = path.read_bytes()
    require(sha(raw) == expected, 'S2 block changed')
    block = json.loads(raw)
    rows = []
    for sid, rec in block['recordings'].items():
        data = rec['audio']
        for p in rec['packets']:
            wire = p['wire']
            audio = [x['input_audio'] for msg in wire['messages'] if isinstance(msg['content'], list)
                     for x in msg['content'] if x['type'] == 'input_audio']
            require(p['sample_id'] == sid and p['stage'] == stage, 'foreign node packet')
            if stage in ('P','S1','S2'):
                a, = audio
                require(a['data'] is None, 'S2 audio must be stored once')
                a['data'] = data
            else:
                require(stage == 'D' and data is None, 'wrong D block input')
            raw = canonical(wire)
            require(sha(raw) == p['wire_sha256'], 'S2 request differs from frozen renderer')
            require(wire['model'] == block['model'] and wire.get('stream') is not True, 'foreign S2 model')
            rows.append((p['provider_request_id'], sid, p['wire_sha256'], raw))
    require(rows and len({r[0] for r in rows}) == len(rows), 'missing or duplicate S2 request')
    return rows


def lease(c):
    import subprocess
    g = c['guard']
    for k in ('config', 'agent'):
        p = Path(g[k]['path'])
        require(sha(p.read_bytes()) == g[k]['sha256'], 'S2 guard source drift')
    cfg = json.loads(Path(g['config']['path']).read_bytes())
    state = json.loads(Path(cfg['lease_state']).read_bytes())
    p = Path('/proc') / str(state['pid'])
    stat = (p/'stat').read_text().rsplit(')', 1)[1].split()
    require(state['status'] == 'held' and state['owner'] == cfg['owner'] and state['boot'] == c['boot']
            and stat[0] != 'Z' and not Path(cfg['release_path']).exists()
            and not (Path(cfg['hot_root'])/'CAPACITY-STOP.json').exists(), 'S2 guard released or unavailable')
    args = (p/'cmdline').read_bytes().split(b'\0')
    require(os.fsencode(g['config']['path']) in args and os.fsencode(g['agent']['path']) in args, 'S2 guard process drift')
    key = Path(cfg['guard_path']).stat()
    identity = dict(state, start_ticks=int(stat[19]), guard_inode=key.st_ino, guard_device=key.st_dev)
    require(all(identity[k] == g['state'][k] for k in ('pid','owner','boot','start_ticks','guard_inode','guard_device')),
            'S2 guard identity drift')
    lock = '%02x:%02x:%d' % (os.major(key.st_dev), os.minor(key.st_dev), key.st_ino)
    require(any(len(x) >= 8 and x[1:6] == ['FLOCK','ADVISORY','WRITE',str(state['pid']),lock]
                for line in Path('/proc/locks').read_text().splitlines() if (x := line.split())),
            'original S2 guard lock not held')
    mount = subprocess.check_output(['findmnt','-T','/out','-no','FSTYPE'], text=True).strip()
    st = os.statvfs('/out')
    require(mount in ('ext4','xfs','btrfs') and st.f_bavail*st.f_frsize >= max(20*1024**3, .1*st.f_blocks*st.f_frsize)
            and st.f_favail >= .05*st.f_files, 'S2 output lacks host-local storage headroom')


def metrics(endpoint, model, timeout):
    a = urlsplit(endpoint)
    require(a.hostname == '127.0.0.1' and a.scheme == 'http' and a.path == '/v1/chat/completions',
            'inference must use same-host frozen loopback')
    conn = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with conn.open('http://'+a.netloc+'/metrics', timeout=timeout) as res:
        lines = res.read().decode().splitlines()
    fields = ('num_requests_running', 'num_requests_waiting', 'request_success_total', 'kv_cache_usage_perc',
              'request_queue_time_seconds_sum', 'request_prefill_time_seconds_sum',
              'request_decode_time_seconds_sum', 'prefix_cache_queries_total', 'prefix_cache_hits_total')
    optional = ('time_to_first_token_seconds_sum', 'time_to_first_token_seconds_count',
                'inter_token_latency_seconds_sum', 'inter_token_latency_seconds_count',
                'iteration_tokens_total_sum', 'iteration_tokens_total_count',
                'request_prefill_kv_computed_tokens_sum', 'request_prefill_kv_computed_tokens_count',
                'mm_cache_queries_total', 'mm_cache_hits_total', 'num_preemptions_total')
    out = {}
    for k in (*fields, *optional):
        values = [float(s.rsplit(' ', 1)[1]) for s in lines if s.startswith('vllm:'+k+'{')
                  and 'model_name="'+model+'"' in s]
        require(values or k in optional, 'missing model metric '+k)
        if values:
            out[k] = sum(values)
    return out


async def evaluate(config, root, out, check=False):
    import aiohttp
    from importlib.metadata import version
    from recording_workflow import invoke_recording

    c = json.loads(config.read_bytes())
    stage_name = c['node']['id']
    predecessor = {'P':['gate'], 'S1':['gate'], 'S2':['S1'], 'D':['close_source']}
    queue_slots=c.get('diagnostic_queue_slots',0)
    require(type(queue_slots) is int and 0<=queue_slots<=c['lane_capacity'],'invalid diagnostic HTTP queue')
    client_inflight=c['inflight']+queue_slots
    require(c['schema'] == 's2-local-block-worker-v1' and stage_name in predecessor
            and c['node']['needs'] == predecessor[stage_name] and 0 < c['inflight'] <= c['lane_capacity']
            and c['block']['name'] == Path(c['block']['name']).name
            and version('openjiuwen') == c['sdk']['sdk_version']
            and sha(Path(invoke_recording.__code__.co_filename).read_bytes()) == c['sdk']['implementation_sha256'],
            'wrong S2 block configuration')
    block_id = c['block']['sha256']
    endpoint, model = c['endpoint'], c['model']
    require(check or c['boot'] == Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
            'evaluation host boot changed')
    if not check:
        await asyncio.to_thread(lease, c)
    out.mkdir(mode=0o700, exist_ok=True)
    require(not (out/'INTENT.json').exists() and not (out/'RESULT.json').exists(), 'block already attempted')
    events = []

    async def node(sid, stage, parents):
        require(sid == block_id and stage['id'] == stage_name and not parents, 'foreign assigned evaluation block')
        t0 = time.monotonic()
        rows = await asyncio.to_thread(open_block, root/c['block']['name'], block_id, stage_name)
        counts = dict(branches=len(rows), recordings=len({r[1] for r in rows}))
        require([r[0] for r in rows] == c['request_ids'], 'wrong S2 assignment order')
        prepare_seconds = time.monotonic()-t0
        if check:
            return dict(**counts, read_seconds=prepare_seconds, model_calls=0)
        before = await asyncio.to_thread(metrics, endpoint, model, c['metric_timeout'])
        require(not before['num_requests_running'] and not before['num_requests_waiting'], 'lane is occupied')
        require((root/'GO.json').exists() and
                json.loads((root/'GO.json').read_bytes())['configs'][c['lane']] == sha(config.read_bytes()),
                'no durable block reservation')
        seal(out/'INTENT.json', dict(config_sha256=sha(config.read_bytes()), block=block_id, requests=c['request_ids']))
        begin_wall = time.time()
        begin = time.monotonic()
        gate = asyncio.Semaphore(client_inflight)
        done = asyncio.Event()
        stop = asyncio.Event()

        async def sample():
            while not done.is_set():
                try:
                    row = await asyncio.to_thread(metrics, endpoint, model, c['metric_timeout'])
                    events.append(dict(seconds=time.monotonic()-begin, **row))
                except (OSError, ValueError) as exc:
                    events.append(dict(seconds=time.monotonic()-begin, error=type(exc).__name__))
                try:
                    await asyncio.wait_for(done.wait(), c['sample_seconds'])
                except TimeoutError:
                    pass

        async def watch_lease():
            while not done.is_set():
                try:
                    await asyncio.wait_for(done.wait(), c['lease_seconds'])
                except TimeoutError:
                    try:
                        await asyncio.to_thread(lease, c)
                    except Exception:
                        stop.set()
                        return

        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=client_inflight),
                                         cookie_jar=aiohttp.DummyCookieJar(), trust_env=False,
                                         timeout=aiohttp.ClientTimeout(total=c['request_timeout'])) as http:
            async def contact(row):
                key, sid, digest, wire = row
                async with gate:
                    started = time.monotonic()
                    try:
                        if stop.is_set() or (out/'STOP').exists() or time.time() >= c['expires_at']:
                            raise ValueError('S2 admission closed')
                        async with http.post(endpoint, data=wire, headers={'Content-Type':'application/json',
                                                                          'X-Request-Id':key},
                                             allow_redirects=False) as res:
                            raw = await res.read()
                            value = dict(http_status=res.status, response_sha256=sha(raw),
                                         response_b64=base64.b64encode(raw).decode())
                    except ValueError:
                        value = dict(error='admission_closed', contacted=False)
                    except (aiohttp.ClientError, TimeoutError, OSError) as exc:
                        value = dict(error=type(exc).__name__)
                    return dict(request_id=key, sample_id=sid, wire_sha256=digest, start=started-begin,
                                end=time.monotonic()-begin, **value)

            watcher = asyncio.create_task(sample())
            guard = asyncio.create_task(watch_lease())
            try:
                replies = []
                for item in asyncio.as_completed([contact(row) for row in rows]):
                    replies.append(await item)
                    if len(replies) % c['receipt_group'] == 0:
                        pos = len(replies)
                        await asyncio.to_thread(seal, out/f'RECEIPTS-{pos:06}.json',
                                                replies[pos-c['receipt_group']:pos])
                pos = len(replies)
                if pos % c['receipt_group']:
                    await asyncio.to_thread(seal, out/f'RECEIPTS-{pos:06}.json',
                                            replies[-(pos % c['receipt_group']):])
            finally:
                done.set()
                await asyncio.gather(watcher, guard)
        try:
            after = await asyncio.to_thread(metrics, endpoint, model, c['metric_timeout'])
        except (OSError, ValueError) as exc:
            after = dict(error=type(exc).__name__)
        committed = time.monotonic()
        counts.update(known=sum('response_sha256' in r for r in replies),
                      http_ok=sum(r.get('http_status') == 200 for r in replies),
                      unknown=sum('error' in r for r in replies))
        await asyncio.to_thread(seal, out/'RESULT.json', dict(schema='s2-local-block-results-v1', block=block_id, **counts,
             request_window_seconds=max(r['end'] for r in replies), read_seconds=prepare_seconds,
             request_start_wall=begin_wall,
             before=before, after=after, samples=events, replies=replies))
        return dict(**counts, commit_seconds=time.monotonic()-committed)

    started = time.monotonic()
    result = await invoke_recording({'dag':[dict(c['node'], needs=[])]}, block_id, node, c['workflow_timeout'])
    seal(out/('CHECK.json' if check else 'WORKFLOW.json'),
         dict(block=block_id, result=result[stage_name]['value'], wall_seconds=time.monotonic()-started))


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('config', 'root', 'out'):
        p.add_argument(name, type=Path)
    p.add_argument('--check', action='store_true')
    p.add_argument('--check-guard', action='store_true')
    a = p.parse_args()
    if a.check_guard:
        c = json.loads(a.config.read_bytes())
        lease(c)
        print(metrics(c['endpoint'], c['model'], c['metric_timeout']))
    else:
        asyncio.run(evaluate(a.config, a.root, a.out, a.check))
