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
