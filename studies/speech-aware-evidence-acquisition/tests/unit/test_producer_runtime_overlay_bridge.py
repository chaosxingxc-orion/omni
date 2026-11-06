import copy
import hashlib
import json
from pathlib import Path

import pytest

from test_producer_workspace_bridge import producer, write
from test_producer_asset_bridge import seal_launch
from speech_aware_evidence_acquisition.core.config import compose, protocol_hash
from speech_aware_evidence_acquisition.core.flight.checkpoint_compatibility import (
    CheckpointCompatibility, CheckpointCompatibilityError, authenticated_old_config)
from speech_aware_evidence_acquisition.core.flight.factory import load_external_runtime_config
from speech_aware_evidence_acquisition.core.flight.runtime_overlay import apply_runtime_overlay


@pytest.fixture
def runtime_producer(producer, tmp_path):
    doc, header, workspace = producer
    evidence = doc['evidence']['producer_workspace']
    launch = json.loads(Path(evidence['launch']['path']).read_bytes())
    container = json.loads(Path(evidence['container']['path']).read_bytes())[0]
    config_dir = tmp_path/'config'; config_dir.mkdir()
    pin = write(config_dir/'runtime.json', {'schema':'saea-request-pipeline-v1','request_pipeline':{'enabled':False}})
    launch['container_name']='producer'
    container.update(Id='a'*64, Name='/producer')
    launch['argv']=['python','script','--runtime-config','/config/runtime.json']
    container['Args']=launch['argv'][1:]
    launch['environment'].update(SPEECHRL_DATA_DIR='/old',SAEA_RUNTIME_CONFIG_SHA256=pin['sha256'])
    launch['mounts'].append({'source':str(config_dir),'target':'/config','readonly':True})
    container['Mounts'].append({'Source':str(config_dir),'Destination':'/config','RW':False,'Type':'bind'})
    seal_launch(doc, tmp_path, launch, container)
    doc['evidence']['producer_runtime']={'logical_path':'/config/runtime.json','config':pin}
    overlay=dict(load_external_runtime_config(Path(pin['path'])))
    overlay['_external_runtime_config']['path']='/config/runtime.json'
    c=compose(workspace,**doc['predecessor_fragments'],data_root='/old')
    values=apply_runtime_overlay(c.values,overlay)
    h=hashlib.sha256(json.dumps(values,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    header.update(config_hash=h,protocol_hash=protocol_hash(h,values['arm'],header['split_identity_hash']))
    return doc,header,launch,container


def test_producer_overlay_reconstructs_factory_hash(runtime_producer):
    doc,header,_,_=runtime_producer;bridge=CheckpointCompatibility.from_document(doc)
    files=bridge.old_source(run_id='run',predecessor_attempt_id='old')
    overlay=bridge.runtime_overlay(files,run_id='run',predecessor_attempt_id='old')
    _,composed=authenticated_old_config(files,bridge.predecessor_fragments,header,'/old',overlay)
    assert composed.config_hash==header['config_hash']
    with pytest.raises(CheckpointCompatibilityError):authenticated_old_config(files,bridge.predecessor_fragments,header,'/old')


@pytest.mark.parametrize('fault',['bytes','pin','logical','root','rw','launch','workspace'])
def test_producer_overlay_refuses_identity_drift(runtime_producer,tmp_path,fault):
    doc,header,launch,container=runtime_producer
    if fault=='bytes':Path(doc['evidence']['producer_runtime']['config']['path']).write_text('{}')
    elif fault=='pin':doc['evidence']['producer_runtime']['config']['sha256']='0'*64
    elif fault=='logical':doc['evidence']['producer_runtime']['logical_path']='/config/other.json'
    elif fault=='root':doc['evidence']['startup_data_root']='/wrong'
    elif fault=='rw':container['Mounts'][-1]['RW']=True;seal_launch(doc,tmp_path,launch,container)
    elif fault=='launch':launch['argv'][-1]='/config/other.json';seal_launch(doc,tmp_path,launch,container)
    else:doc['evidence']['producer_workspace']['manifest']['sha256']='0'*64
    with pytest.raises((ValueError,KeyError,OSError)):
        bridge=CheckpointCompatibility.from_document(doc);files=bridge.old_source(run_id='run',predecessor_attempt_id='old')
        bridge.runtime_overlay(files,run_id='run',predecessor_attempt_id='old')
