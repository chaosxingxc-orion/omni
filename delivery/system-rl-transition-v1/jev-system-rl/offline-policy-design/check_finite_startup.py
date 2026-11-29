"""Read-only audit of the initial consecutive updates of a new two-host run."""
import argparse
import json
import math
from pathlib import Path

from finite_groups import identity
from package_flow import Flow, read
from reward_kernel import check
from stage_finite_actor import sha
from stream_cursor import StreamCursor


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
    found=[];attempted=0
    for n in range(cursor.size):
        observation=run/'results'/f'{n:06d}'/'OBSERVATION.json'
        if not observation.is_file():break
        if n==0:
            owner=read(run/'OWNER.json');start=read(run/'READY.json');intent=read(hot/'INTENT.json')
            check(start==dict(clock=cursor.state,generation=flow.key) and owner['run_id']==run_id
                  and owner['generation']==flow.key and owner['boot']==intent['boot_id']==cfg['boot_id']
                  and intent['config_sha256']==sha(config) and len(set(intent['devices']))==8
                  and intent['devices']==cfg['devices'] and bool(read(hot/'CONTAINER.json')['container_id']),
                  'startup receipts come from a different worker or recovery')
        obs=read(observation);manifest=read(flow.index(archive,'ready',n));key={k:manifest[k] for k in ('content','contract','validator')}
        manifest_id=identity(manifest)
        check(obs['manifest']==manifest_id and read(flow.index(run,'inbox',n))==dict(manifest=manifest_id,key=key)
              and read(archive/'verified'/(manifest['content']+'.json'))==dict(content=manifest['content'],bytes=manifest['bytes']),
              'observed optimizer receipt is not tied to the verified package')
        updated=obs['optimizer_updated'];cursor.advance(manifest,updated);attempted+=1
        objective=obs['objective'];loss=objective['components']['total']
        recordings=len({s['recording'] for s in g['slots'][n]})
        check(obs['clock']==cursor.state and objective['schema']=='recording-weighted-finite-event-kl-v1'
              and objective['optimizer_step'] is updated and type(loss) in (int,float) and math.isfinite(loss)
              and objective['recording_denominator']==recordings and objective['padding_included'] is False,
              'optimizer, global loss or recording denominator changed')
        if updated:
            found.append(dict(sequence=n,step=cursor.state['successful_optimizer_steps'],loss=loss,
                              recordings=recordings,manifest=manifest_id,receipt_sha256=sha(observation)))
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
