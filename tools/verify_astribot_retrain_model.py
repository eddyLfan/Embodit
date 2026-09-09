#!/usr/bin/env python3
"""Load one Embodit model config and infer on synthetic RGB observations only.

Run with that model config's python_executable. This never imports robot SDKs,
opens a robot connection, or publishes actions.
"""
import argparse,json,os,sys,time
from pathlib import Path

parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--config',required=True,type=Path)
parser.add_argument('--report',type=Path)
args=parser.parse_args()
root=Path('/home/acting/Embodit')
config=json.loads(args.config.read_text())['model']
os.environ.update(config.get('environment',{}))
sys.path.insert(0,config['workdir'])
sys.path.insert(0,str(root/'backend/deploy/assets'))
from model_runner import ModelProvider
kwargs=dict(config.get('load_kwargs',{}))
kwargs['action_horizon']=config['action_horizon']
entrypoint=config.get('entrypoint')
if config['provider']=='openpi':
    entrypoint='model_adapters:OpenPIAdapter'
    kwargs['source_path']=config['source_path']
provider=ModelProvider({**config,'entrypoint':entrypoint,'load_kwargs':kwargs})
start=time.monotonic();provider.load();load_s=time.monotonic()-start
obs={'observation/state':[0.0]*16,'prompt':kwargs['default_prompt']}
for key in ['observation/image','observation/wrist_image','observation/right_wrist_image']:
    obs[key]={'encoding':'rgb8','width':1280,'height':720,'data':bytes(1280*720*3)}
times=[]
for _ in range(4):
    start=time.monotonic();result=provider.predict(obs);times.append(time.monotonic()-start)
    rows=result['action']['values']
    assert len(rows)==50 and all(len(row)==16 for row in rows)
report={'config':args.config.name,'load_s':load_s,'first_infer_s':times[0],
        'warm_infer_s':times[1:],'output_shape':[50,16],'finite':True,
        'input':'synthetic RGB, not robot observation','robot_actions_sent':False}
if args.report:
    args.report.parent.mkdir(parents=True,exist_ok=True)
    args.report.write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report,indent=2))
