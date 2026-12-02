"""Immutable task-specific TRAIN shards and replayable source draws for the finite producer."""
from collections import Counter

from finite_groups import identity
from reward_kernel import check


SCOPES = ('P', 'S1', 'S2', 'D', 'system')
DISPOSITIONS = ('admitted', 'unreachable', 'missing_label', 'unresolved', 'no_signal')


def checked_source(node, source, read):
    check(node in SCOPES, 'unknown TRAIN scope')
    doc = read(source)
    check(doc.get('schema') == 'omni-task-train-source-v1' and doc.get('scope') == node
          and doc.get('split') == 'TRAIN' and doc.get('version') and doc.get('shards'), 'wrong task source or split')
    digests = []
    for shard in doc['shards']:
        check(type(shard['count']) is int and shard['count'] > 0, 'empty source shard')
        digests.append(shard['ref']['sha256'])
    check(len(set(digests)) == len(digests) and doc['recordings'] == sum(sh['count'] for sh in doc['shards']),
          'ambiguous or incomplete TRAIN source shard index')
    return doc


def source_document(scope, version, shard_refs, read):
    """Assemble the ordered index for one task from its sealed TRAIN shards."""
    check(scope in SCOPES and version and isinstance(shard_refs,list) and shard_refs,
          'explicit task version and ordered TRAIN shards required')
    recordings=set()
    shards=[]
    for ref in shard_refs:
        shard=read(ref)
        check(shard['schema']=='omni-task-train-shard-v1' and shard['scope']==scope
              and shard['version']==version and shard['split']=='TRAIN' and shard['rows'],
              'cannot publish a shard from a different task, split or version')
        for row in shard['rows']:
            rid=row['recording']
            check(row['scope']==scope and row['split']=='TRAIN' and rid and rid not in recordings
                  and row['input_ref'], 'duplicate or foreign task TRAIN recording')
            recordings.add(rid)
        shards.append(dict(ref=ref,count=len(shard['rows'])))
    return dict(schema='omni-task-train-source-v1',scope=scope,version=version,split='TRAIN',
                recordings=len(recordings),shards=shards)


class TaskTrainSources:
    """Read configured task datasets independently. The coordinator owns cursor commit.

    A reservation is pure relative to its predecessor cursor and adjudication
    evidence. It can be replayed before publishing the reservation or sealing it
    into the existing package ledger. No scan watermark is mutated by a read.
    """

    def __init__(self, refs, read):
        check(refs and set(refs) <= set(SCOPES)
              and len({ref['sha256'] for ref in refs.values()}) == len(refs),
              'independent TRAIN source required per scope')
        self.refs = refs
        self.read = read
        self.docs = {node: checked_source(node, ref, read) for node, ref in refs.items()}
        all_shards = [sh['ref']['sha256'] for doc in self.docs.values() for sh in doc['shards']]
        check(len(all_shards) == len(set(all_shards)), 'TRAIN scopes share an input shard')
        self.cached = {}

    @classmethod
    def from_config(cls, cfg, read):
        if 'shared_dataset_ref' not in cfg:
            return cls(cfg['sources'], read)
        check('sources' not in cfg, 'configure one official TRAIN dataset')
        nodes = cfg['cursor_scopes']
        check(isinstance(nodes, list) and nodes and len(set(nodes)) == len(nodes)
              and set(nodes) <= set(SCOPES), 'invalid independent TRAIN scopes')
        return SharedTrainSources(cfg['shared_dataset_ref'], nodes, read)

    def initial(self):
        return {node: dict(source=ref['sha256'], shard=0, offset=0) for node, ref in self.refs.items()}

    def _validate(self, node, cursor):
        sh = self.docs[node]['shards']
        i, j = cursor['shard'], cursor['offset']
        check(set(cursor) == {'source', 'shard', 'offset'} and cursor['source'] == self.refs[node]['sha256']
              and type(i) is int and type(j) is int and 0 <= i <= len(sh)
              and (0 <= j < sh[i]['count'] if i < len(sh) else j == 0), 'invalid task TRAIN cursor')
        return i, j

    def end(self, node, cursor):
        return self._validate(node, cursor)[0] == len(self.docs[node]['shards'])

    def _row(self, node, cursor):
        i, j = self._validate(node, cursor)
        sh = self.docs[node]['shards'][i]
        cached = self.cached.get(node)
        if cached is None or cached[0] != i:
            doc = self.read(sh['ref'])
            rows = doc['rows']
            check(doc['schema'] == 'omni-task-train-shard-v1' and doc['scope'] == node
                  and doc['version'] == self.docs[node]['version'] and doc['split'] == 'TRAIN'
                  and len(rows) == sh['count'] and len({r['recording'] for r in rows}) == len(rows)
                  and all(r['split'] == 'TRAIN' and r['scope'] == node and r['recording'] and r['input_ref']
                          for r in rows), 'foreign, repeated or incomplete task TRAIN rows')
            self.cached[node] = i, rows
        row = self.cached[node][1][j]
        following = dict(cursor, shard=i+1, offset=0) if j+1 == sh['count'] else dict(cursor, offset=j+1)
        return row, following

    def reserve(self, cursors, quotas, adjudicate, *, anchor, scan_limit, used=(),
                excluded_recordings=None):
        """Return selected rows with evidence and exact per-scope cursor deltas.

        An unresolved observation stops that scope on the same row. It never
        becomes a data exclusion or a fabricated negative. Partial work can be
        saved as a reservation and continued, or replayed from its input cursor.
        """
        check(set(cursors) == set(self.refs) and quotas and set(quotas) <= set(cursors)
              and all(type(v) is int and v > 0 for v in quotas.values())
              and type(scan_limit) is int and scan_limit > 0 and anchor, 'invalid TRAIN reservation settings')
        after = {node: dict(cursor) for node, cursor in cursors.items()}
        for node, cursor in after.items():
            self._validate(node, cursor)
        # A recording may legitimately belong to both P and S2 datasets. A
        # shared audio asset does not merge their supervision or TRAIN cursors.
        seen = {tuple(key) for key in used}
        distinct=excluded_recordings is not None
        excluded=set() if not distinct else set(excluded_recordings)
        check(all(len(key)==2 and key[0] in SCOPES for key in seen), 'invalid previously consumed TRAIN keys')
        accepted = {node: [] for node in quotas}
        counts = {node: Counter() for node in quotas}
        held = {}
        for node in SCOPES:
            if node not in quotas:
                continue
            for _ in range(scan_limit):
                if len(accepted[node]) == quotas[node] or self.end(node, after[node]):
                    break
                row, following = self._row(node, after[node])
                key = row['recording']
                if (node,key) in seen:
                    counts[node]['duplicate'] += 1
                    after[node] = following
                    continue
                verdict = adjudicate(node, row)
                check(verdict['scope'] == node and verdict['recording'] == key and verdict['anchor'] == anchor
                      and verdict['disposition'] in DISPOSITIONS and verdict['evidence_ref'],
                      'adjudication does not bind this task, recording and anchor')
                status = verdict['disposition']
                if status == 'unresolved':
                    counts[node][status] += 1
                    held[node] = verdict['evidence_ref']
                    break
                if status == 'admitted':
                    official=verdict.get('official_recording')
                    if distinct:
                        check(isinstance(official,str) and official.strip(),'official recording identity missing')
                    if distinct and official in excluded:
                        status='duplicate_recording'
                    else:
                        accepted[node].append(dict(recording=key, source=self.refs[node]['sha256'],
                                                   offset=after[node], input_ref=row['input_ref'],
                                                   evidence_ref=verdict['evidence_ref']))
                        seen.add((node,key))
                        if distinct:
                            excluded.add(official)
                counts[node][status] += 1
                after[node] = following
        body = dict(schema='omni-task-train-reservation-v1', anchor=anchor, before=cursors, after=after,
                    quotas=quotas, selected=accepted, counts={n: dict(c) for n, c in counts.items()},
                    exhausted={n: self.end(n, after[n]) for n in quotas}, held=held)
        return dict(body, digest=identity(body))

class SharedTrainSources(TaskTrainSources):
    """One immutable population. Each producer owns its position and deferred rows."""

    def __init__(self, ref, nodes, read):
        self.read = read
        self.dataset = read(ref)
        self.refs = dict.fromkeys(nodes, ref)
        ds = self.dataset
        shards = ds['shards']
        check(ds['schema'] == 'omni-shared-official-train-v1' and ds['split'] == 'TRAIN'
              and shards and all(type(s['count']) is int and s['count'] > 0 for s in shards)
              and len({s['ref']['sha256'] for s in shards}) == len(shards)
              and sum(s['count'] for s in shards) == ds['recordings'], 'invalid shared TRAIN inventory')
        self.docs = dict.fromkeys(nodes, ds)
        self.cached = {}

    def initial(self):
        return {n: dict(v, scope=n, deferred=[]) for n,v in super().initial().items()}

    def _validate(self, node, cursor):
        check(set(cursor) == {'source','scope','shard','offset','deferred'} and cursor['scope'] == node,
              'wrong shared TRAIN cursor owner')
        pos = super()._validate(node, {k:cursor[k] for k in ('source','shard','offset')})
        pending = cursor['deferred']
        check(isinstance(pending,list) and all(isinstance(p,list) and len(p)==2
              and all(type(i) is int for i in p) and 0 <= p[0] < len(self.dataset['shards'])
              and 0 <= p[1] < self.dataset['shards'][p[0]]['count'] and tuple(p)<pos for p in pending)
              and len(set(map(tuple,pending)))==len(pending), 'invalid deferred TRAIN rows')
        return pos

    def end(self,node,cursor):
        return self._validate(node,cursor)[0]==len(self.dataset['shards']) and not cursor['deferred']

    def item(self,node,i,j):
        shard = self.dataset['shards'][i]
        if i not in self.cached:
            doc = self.read(shard['ref'])
            check(doc['schema']=='omni-shared-train-shard-v1' and doc['split']=='TRAIN'
                  and len(doc['rows'])==shard['count'], 'wrong shared TRAIN shard')
            self.cached[i]=doc['rows']
        sample=self.cached[i][j]
        check(sample['split']=='TRAIN' and sample['reference_id'] and sample['sample_id'], 'invalid TRAIN row')
        return dict(split='TRAIN',scope=node,recording=sample['sample_id'],sample=sample,
                    input_ref=shard['ref'],row_index=j,business_ref=self.dataset['business_ref'])

    def reserve(self,cursors,quotas,adjudicate,*,anchor,scan_limit,used=(),excluded_recordings=None, cached_only=False):
        check(set(cursors)==set(self.refs) and quotas and set(quotas)<=set(cursors)
              and all(type(x) is int and x>0 for x in quotas.values())
              and type(scan_limit) is int and scan_limit>=0 and anchor, 'invalid shared TRAIN reservation')
        after={n:dict(c,deferred=list(c['deferred'])) for n,c in cursors.items()}
        seen=set(used); excluded=set(excluded_recordings or ())
        distinct=excluded_recordings is not None
        selected={};counts={};held={}
        for n,c in after.items():
            self._validate(n,c)
        for n in SCOPES:
            if n not in quotas:continue
            c=after[n]
            chosen=selected[n]=[]; count=Counter();counts[n]=count
            # Inspect carried rows once per reservation. A collision is a packing
            # decision only: commit its position with this producer, not as consumed.
            queue=list(c['deferred']); c['deferred']=[]
            scanned=0
            while len(chosen)<quotas[n]:
                pending=bool(queue)
                if pending:i,j=queue.pop(0)
                else:
                    i,j=c['shard'],c['offset']
                    if i==len(self.dataset['shards']) or scanned>=scan_limit:break
                    scanned+=1
                row=self.item(n,i,j); rid=row['sample']['reference_id']
                if distinct and rid in excluded:
                    c['deferred'].append([i,j]);status='deferred_recording'
                else:
                    key=n,row['recording']
                    check(key not in seen,'duplicate recording in official TRAIN scope')
                    v=adjudicate(n,row)
                    if cached_only and v is None:
                        c['deferred'].append([i,j])
                        if not pending:
                            if j+1==self.dataset['shards'][i]['count']:c.update(shard=i+1,offset=0)
                            else:c['offset']=j+1
                        continue
                    status=v['disposition']
                    check(v['scope']==n and v['recording']==key[1] and v['anchor']==anchor
                          and status in DISPOSITIONS and v['evidence_ref'], 'wrong task adjudication')
                    if status=='unresolved':
                        held[n]=v['evidence_ref'];count[status]+=1
                        if pending:c['deferred'].append([i,j])
                        break
                    if status=='admitted':
                        check(v['official_recording']==rid, 'task candidate for different official recording')
                        chosen.append(dict(recording=key[1],source=c['source'],
                                      offset=dict(scope=n,shard=i,offset=j,source=c['source']),
                                      input_ref=row['input_ref'],evidence_ref=v['evidence_ref']))
                        seen.add(key)
                        if distinct:excluded.add(rid)
                count[status]+=1
                if not pending:
                    if j+1==self.dataset['shards'][i]['count']:c.update(shard=i+1,offset=0)
                    else:c['offset']=j+1
            c['deferred'].extend(queue)
        body=dict(schema='omni-task-train-reservation-v1',anchor=anchor,before=cursors,after=after,
                  quotas=quotas,selected=selected,counts={n:dict(c) for n,c in counts.items()},
                  exhausted={n:self.end(n,after[n]) for n in quotas},held=held)
        return dict(body,digest=identity(body))
