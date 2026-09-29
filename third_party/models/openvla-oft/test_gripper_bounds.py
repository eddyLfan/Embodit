import sys,unittest
from pathlib import Path
import numpy as np
sys.path.insert(0,'/home/acting/Embodit/third_party/models/openvla-oft')
from openvla_oft_embodit import OpenVLAOFTAdapter,DEFAULT_OBSERVATION_MAP
class BoundsTests(unittest.TestCase):
 def make(self,raw,enabled=True):
  a=OpenVLAOFTAdapter();a.observation_map=DEFAULT_OBSERVATION_MAP;a.action_dim=16;a.action_horizon=len(raw);a.default_prompt='test';a.clip_astribot_grippers=enabled
  for k in ['cfg','vla','processor','action_head','proprio_projector']:setattr(a,k,None)
  a.get_vla_action=lambda *args,**kwargs:raw
  obs={v:np.zeros(16) if k=='state' else np.zeros((8,8,3),np.uint8) for k,v in DEFAULT_OBSERVATION_MAP.items()}
  return a,obs
 def test_bounds(self):
  for horizon in [25,50]:
   raw=np.zeros((horizon,16),np.float32);values=[-1000,-.78125,-.390625,0,20,100,100.01,105,1000]
   raw[:len(values),7]=values;raw[:len(values),15]=values[::-1];raw[:,0]=-.8;raw[:,8]=110
   original=raw.copy()
   for enabled in [True,False]:
    a,obs=self.make(raw,enabled);out=a.predict(obs);expected=raw.copy()
    if enabled:expected[:,[7,15]]=np.clip(expected[:,[7,15]],0,100)
    np.testing.assert_array_equal(out,expected);np.testing.assert_array_equal(raw,original)
 def test_nonfinite(self):
  for index in [0,7,15]:
   for bad in [np.nan,np.inf,-np.inf]:
    raw=np.zeros((25,16),np.float32);raw[0,index]=bad;a,obs=self.make(raw)
    with self.assertRaises(ValueError):a.predict(obs)
 def test_wrong_shape(self):
  a,obs=self.make(np.zeros((25,16)));a.action_horizon=50
  with self.assertRaises(ValueError):a.predict(obs)
if __name__=='__main__':unittest.main()
