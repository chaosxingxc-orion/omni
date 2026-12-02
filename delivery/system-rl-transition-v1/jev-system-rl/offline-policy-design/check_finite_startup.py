"""Read-only audit of the initial consecutive updates of a new two-host run."""
import argparse
from hashlib import file_digest
import json
import math
from pathlib import Path

from finite_groups import identity
from package_flow import Flow, read
from reward_kernel import check
from stream_cursor import StreamCursor


def sha(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def inspect(config, count, producer_boot):
    cfg=read(config);spec=cfg['finite_stream'];hot=Path(cfg['hot']);run=hot/'resident'
    check(spec['transport']=='shared_archive' and config.parent/'hot'==hot and cfg['continuation']['prior_step']==0,
          'startup audit must use the original fresh worker')
    def sealed(ref):
        target=Path(ref['path']);path=config.parent/target.name
        check(target.parent==Path('/sealed') and path==path.resolve() and path.stat().st_size==ref['bytes']
              and sha(path)==ref['sha256'],'sealed startup input changed')
        return read(path)
    flow=Flow(sealed(spec['generation_ref']));g=flow.g;run_id=cfg['continuous_actor']['run_id']
    check(g['purpose']=='fresh_generation' and g['run']==run_id and g['generation']==0
          and 0<count<=len(g['slots']) and g['capture_sources'] and producer_boot!=cfg['boot_id']
          and {s['boot_id'] for s in g['capture_sources'].values()}=={producer_boot},'wrong fresh producer or run')
    archive=Path(spec['archive_root']);cursor=StreamCursor(flow,sealed(spec['settings_ref']),tail=spec['tail'])
    profile = sealed(spec['profile_ref'])
    expected_schema = ('recording-weighted-finite-policy-gradient-v1'
                       if g.get('supply') == 'teacher_forced' else 'recording-weighted-finite-event-kl-v1')
    found=[];attempted=0
    while ordinals := cursor.next_ordinals():
        n=ordinals[-1]
        observation=run/'results'/f'{n:06d}'/'OBSERVATION.json'
        if not observation.is_file():break
        if attempted==0:
            owner=read(run/'OWNER.json');start=read(run/'READY.json');intent=read(hot/'INTENT.json')
            check(start==dict(clock=cursor.state,generation=flow.key) and owner['run_id']==run_id
                  and owner['generation']==flow.key and owner['boot']==intent['boot_id']==cfg['boot_id']
                  and intent['config_sha256']==sha(config) and len(set(intent['devices']))==8
                  and intent['devices']==cfg['devices'] and bool(read(hot/'CONTAINER.json')['container_id']),
                  'startup receipts come from a different worker or recovery')
        obs=read(observation);manifests=[];receipts=[]
        for ordinal in ordinals:
            manifest=read(flow.index(archive,'ready',ordinal));key={k:manifest[k] for k in ('content','contract','validator')}
            manifest_id=identity(manifest)
            check(read(flow.index(run,'inbox',ordinal))==dict(manifest=manifest_id,key=key)
                  and read(flow.archive_proof(archive,ordinal,manifest))==dict(content=manifest['content'],bytes=manifest['bytes']),
                  'observed optimizer receipt is not tied to the verified package')
            manifests.append(manifest);receipts.append(dict(ordinal=ordinal,manifest=manifest_id))
        check((obs.get('manifest')==manifest_id if cursor.packages_per_step==1 else obs.get('packages')==receipts),
              'optimizer receipt does not bind the full macro batch')
        updated=obs['optimizer_updated'];cursor.advance_batch(manifests,updated);attempted+=len(manifests)
        objective=obs['objective'];loss=objective['components']['total']
        recordings=len({s['recording'] for ordinal in ordinals for s in flow.slot(ordinal)})
        check(cursor.recordings_per_step is None or recordings == cursor.recordings_per_step,
              'receipt recording count differs from the configured macro batch')
        check(obs['clock']==cursor.state and objective['schema']==expected_schema
              and objective['loss_mix']==profile['loss_mix']
              and objective['optimizer_step'] is updated and type(loss) in (int,float) and math.isfinite(loss)
              and objective['recording_denominator']==recordings and objective['padding_included'] is False,
              'optimizer, global loss or recording denominator changed')
        if updated:
            found.append(dict(sequence=cursor.first+n,step=cursor.state['successful_optimizer_steps'],loss=loss,
                              recordings=recordings,manifest=manifest_id,packages=len(ordinals),
                              receipt_sha256=sha(observation)))
            if len(found)==count:break
        else:
            found.clear()
    status='passed' if len(found)==count else 'ended_before_acceptance' if (hot/'EXIT.json').exists() else 'waiting'
    return dict(schema='finite-startup-audit-v1',run=run_id,generation=flow.key,status=status,
                required=count,observed_packages=attempted,consecutive_updates=found)


if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--config',type=Path,required=True)
    cli.add_argument('--producer-boot',required=True)
    cli.add_argument('--steps',type=int,required=True)
    args=cli.parse_args()
    result=inspect(args.config.resolve(),args.steps,args.producer_boot)
    print(json.dumps(result,sort_keys=True))
    raise SystemExit({'passed':0,'waiting':2,'ended_before_acceptance':3}[result['status']])
