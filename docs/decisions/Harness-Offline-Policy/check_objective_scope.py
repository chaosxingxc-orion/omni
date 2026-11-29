import json
from pathlib import Path
from harness_objective import s1_training_state,terminal_unreachable

def run(cfg):
    on=dict(type_universe=['destination','date'])
    labels=dict(present_types=['destination'],annotated_types=on['type_universe'])
    val=lambda mark:s1_training_state(on,labels,dict(terminal='valid_final',present_types=mark),cfg)
    miss=val([]);extra=val(['destination','date']);exact=val(['destination','destination'])
    assert miss['reward']==0 and extra['reward']<exact['reward']==1 and extra['terminal_joint'] is None
    assert not any(row['required_descendants'] for row in (miss,extra,exact))
    args=dict(annotation_complete=True,closure_verified=True,d_can_only_select_supplied=True,scorer_requires_all_gold=True)
    required=[('destination','Paris')]
    assert terminal_unreachable(required,[{}],**args)==0
    assert terminal_unreachable(required,[{}, {('destination','Paris'):1}],**args) is None
    assert terminal_unreachable(required*2,[{('destination','Paris'):1}],**args)==0
    for k in args:
        assert terminal_unreachable(required,[{}],**dict(args,**{k:False})) is None
    try:val_missing=s1_training_state(on,None,dict(terminal='valid_final',present_types=[]),cfg)
    except ValueError:pass
    else:raise AssertionError(val_missing)
    return {'S1_reward_miss':miss['reward'],'S1_reward_extra':extra['reward'],'S1_reward_exact':exact['reward'],
            'S2_D_required_for_S1_training':False,'measured_system_score':None}

if __name__=='__main__':
    cfg=json.loads(Path(__file__).with_name('reward_profile.json').read_bytes())['tasks']['S1']
    print(json.dumps(run(cfg),indent=2))
