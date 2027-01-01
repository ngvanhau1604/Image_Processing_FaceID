import numpy as np
from smartdoor.enrollment import pose_bin, _archive_excess
from smartdoor.storage import Store, now_ms
from smartdoor.vision import PROFILE, build_gallery

def vec(i=0):
 v=np.zeros(128,dtype='<f4')
 v[i]=1
 return v.tobytes()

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
  rows=db.execute("SELECT * FROM enrollment_sessions").fetchall()
  assert len(rows)==1 and rows[0]['source']=='migration'
  for label in ('kinh','khong-kinh','kinh'):
   sid=db.execute("INSERT INTO enrollment_sessions(person,created_at,label,profile,sample_count,active) VALUES(?,?,?,?,1,1)",(pid,now_ms()+len(label),label,PROFILE)).lastrowid
   db.execute("INSERT INTO templates(person,profile,vector,session) VALUES(?,?,?,?)",(pid,PROFILE,vec(),sid))
  _archive_excess(db,pid)
  active=db.execute("SELECT label FROM enrollment_sessions WHERE active=1").fetchall()
  assert len(active)==3
  # unique no-glasses session preserved
  assert 'khong-kinh' in [r[0] for r in active]
  gallery=build_gallery(db,None,None)
  assert gallery is not None

def test_session_weights_no_recency_penalty(tmp_path):
 from smartdoor.vision import SESSION_WEIGHTS, session_weights, rank_many
 assert SESSION_WEIGHTS==(1.00,1.00,1.00)
 store=Store(tmp_path)
 with store.transaction() as db:
  pid=db.execute("INSERT INTO people(code,name,consent) VALUES('A','An',1)").lastrowid
  sids=[]
  for i in range(3):
   sid=db.execute("INSERT INTO enrollment_sessions(person,created_at,label,profile,sample_count,active) VALUES(?,?,?,?,1,1)",(pid,1000+i,'thuong',PROFILE)).lastrowid
   db.execute("INSERT INTO templates(person,profile,vector,session) VALUES(?,?,?,?)",(pid,PROFILE,vec(i),sid))
   sids.append(sid)
  weights=session_weights(db)
  assert weights[sids[2]]==1.00 and weights[sids[1]]==1.00 and weights[sids[0]]==1.00
  # probe matching only the newest session: full score
  assert rank_many(db,[vec(2)])[0].score==1.00
  # Alternating appearance states (glasses / no glasses): a probe matching
  # only an older active session must score in full, never discounted for
  # being enrolled earlier.
  assert rank_many(db,[vec(1)])[0].score==1.00
  assert rank_many(db,[vec(0)])[0].score==1.00
