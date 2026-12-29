import numpy as np
from smartdoor.enrollment import pose_bin, progress, _archive_excess
from smartdoor.storage import Store, now_ms
from smartdoor.vision import PROFILE, build_gallery

def vec(i=0):
 v=np.zeros(128,dtype='<f4');v[i]=1;return v.tobytes()

def test_pose_bins():
 assert pose_bin({'roll':0,'yaw':0,'pitch':.45})=='frontal'
 assert pose_bin({'roll':0,'yaw':-.3,'pitch':.45})=='turn_left'
 assert pose_bin({'roll':0,'yaw':.3,'pitch':.45})=='turn_right'
 assert pose_bin({'roll':-15,'yaw':0,'pitch':.45})=='tilt_left'
 assert pose_bin({'roll':15,'yaw':0,'pitch':.45})=='tilt_right'
 assert pose_bin({'roll':0,'yaw':0,'pitch':.2})=='up'
 assert pose_bin({'roll':0,'yaw':0,'pitch':.8})=='down'

def test_migration_archive_and_active_gallery(tmp_path):
 store=Store(tmp_path)
 with store.transaction() as db:
  pid=db.execute("INSERT INTO people(code,name,consent) VALUES('A','An',1)").lastrowid
  db.execute("INSERT INTO templates(person,profile,vector) VALUES(?,?,?)",(pid,PROFILE,vec()))
 # reopen triggers migration
 store=Store(tmp_path)
 with store.transaction() as db:
  rows=db.execute("SELECT * FROM enrollment_sessions").fetchall();assert len(rows)==1 and rows[0]['source']=='migration'
  for label in ('kinh','khong-kinh','kinh'):
   sid=db.execute("INSERT INTO enrollment_sessions(person,created_at,label,profile,sample_count,active) VALUES(?,?,?,?,1,1)",(pid,now_ms()+len(label),label,PROFILE)).lastrowid
   db.execute("INSERT INTO templates(person,profile,vector,session) VALUES(?,?,?,?)",(pid,PROFILE,vec(),sid))
  archived=_archive_excess(db,pid)
  active=db.execute("SELECT label FROM enrollment_sessions WHERE active=1").fetchall()
  assert len(active)==3
  # unique no-glasses session preserved
  assert 'khong-kinh' in [r[0] for r in active]
  gallery=build_gallery(db,None,None)
  assert gallery is not None
