import unittest
from datetime import datetime, date, timedelta
from zoneinfo import ZoneInfo
from trajet import *
Z=ZoneInfo("Europe/Paris")
D=date(2026,12,24)
ROWS=[{"n":"852027","d":29340,"a":30900},{"n":"3338","d":30360,"a":31680},{"n":"9999","d":33240,"a":34920}]
NOW=datetime(2026,12,23,20,30,tzinfo=Z)
GEN=NOW-timedelta(minutes=40)
TS=int(NOW.timestamp())
DEP=int(local_at(D,TARGET,Z).timestamp())
class Tests(unittest.TestCase):
 def render(self,rows=ROWS,rt=None,prior=None,now=NOW,gen=GEN,day=D):
    return build(now,day,rows,gen,rt or Realtime(),prior)
 def test_feries(self):
    for d in [date(2026,12,25),date(2026,4,6),date(2026,5,14),date(2026,5,25),date(2027,1,1)]:
        self.assertTrue(holiday(d))
    self.assertEqual(target_day(datetime(2026,12,24,9,tzinfo=Z)),date(2026,12,28))
    self.assertEqual(target_day(datetime(2026,12,27,20,tzinfo=Z)),date(2026,12,28))
 def test_plage(self):
    for sec in (TARGET-TOL,TARGET+TOL):
        self.assertEqual(closest([dict(ROWS[0],d=sec)])["d"],sec)
    self.assertIsNone(closest([dict(ROWS[0],d=TARGET-TOL-1),dict(ROWS[0],d=TARGET+TOL+1)]))
    self.assertEqual(closest(ROWS)["n"],"3338")
 def test_planned(self):
    o=self.render()
    self.assertEqual(o["etat"],"prevu")
    self.assertTrue(o["surveillance"])
    self.assertEqual(o["avant"]["n"],"852027")
    self.assertEqual(o["apres"]["n"],"9999")
    self.assertFalse(self.render(now=NOW.replace(hour=19))["surveillance"])
    self.assertFalse(self.render(now=local_at(D,TARGET+1,Z))["surveillance"])
 def test_absence(self):
    self.assertEqual(self.render([ROWS[0],ROWS[2]])["etat"],"non_prevu")
    self.assertEqual(self.render([ROWS[0],ROWS[2]],gen=NOW.replace(hour=6))["etat"],"inconnu")
    self.assertEqual(self.render(None,gen=None)["etat"],"inconnu")
 def test_id(self):
    self.assertEqual(train_number("OCESN3338F1187_F:IC:FR"),"3338")
    self.assertEqual(train_number("OCEEA847506F"),"847506")
    self.assertEqual(train_number("OCESN13338F"),"13338")
    self.assertEqual(train_number("xx3338"),"")
 def test_rt(self):
    c=Update("3338","20261224","CANCELED")
    self.assertEqual(self.render(rt=Realtime(tu_time=TS,updates=(c,)))["etat"],"supprime")
    for ts,u in [(TS,Update("3338","20261223","CANCELED")),(TS-601,c),(TS,Update("13338","20261224","CANCELED")),(TS,Update("3338","","CANCELED"))]:
        self.assertEqual(self.render(rt=Realtime(tu_time=ts,updates=(u,)))["etat"],"prevu")
    skip=Update("3338","20261224","SCHEDULED",("87444265",))
    self.assertEqual(self.render(rt=Realtime(tu_time=TS,updates=(skip,)))["etat"],"supprime")
    positive=Update("3338","20261224","SCHEDULED",(),tuple(UIC))
    self.assertEqual(self.render(rt=Realtime(tu_time=TS,updates=(positive,)))["etat"],"renseigne")
    self.assertEqual(self.render(rt=Realtime(tu_time=TS,updates=(positive,c)))["etat"],"a_verifier")
    self.assertEqual(self.render([*ROWS,dict(ROWS[1],d=40000,a=41680)],rt=Realtime(tu_time=TS,updates=(c,)))["etat"],"prevu")
 def test_alert(self):
    a=Alert("3338","","UNKNOWN_EFFECT",((DEP-3600,DEP+3600),),"suppression_possible")
    self.assertEqual(self.render(rt=Realtime(sa_time=TS,alerts=(a,)))["etat"],"a_verifier")
    self.assertEqual(self.render(rt=Realtime(sa_time=TS,alerts=(Alert("3338","20261223","NO_SERVICE",a.periods,""),)))["etat"],"prevu")
    self.assertEqual(self.render(rt=Realtime(sa_time=TS,alerts=(Alert("3338","20261224","NO_SERVICE",a.periods,""),)))["etat"],"supprime")
    self.assertEqual(alert_kind("Train 3338 supprimé"),"suppression_possible")
    self.assertEqual(alert_kind("Conditions particulières pour l'embarquement des vélos"),"")
    self.assertEqual(alert_kind("Annulation d'achat"),"")
 def test_previous_alert(self):
    c=Update("3338","20261224","CANCELED")
    o=self.render(rt=Realtime(tu_time=TS,updates=(c,)))
    self.assertEqual(self.render(prior=o)["raison"],"alerte_precedente")
 def test_alternatives(self):
    old=Update("852027","20261224","CANCELED")
    o=self.render(rt=Realtime(tu_time=TS,updates=(old,)))
    self.assertIsNone(o["avant"])
    self.assertEqual(o["apres"]["n"],"9999")
 def test_schedule(self):
    raw={"v":1,"uics":UIC,"jour":D.isoformat(),"genere_le":stamp(GEN),"trains":ROWS}
    self.assertEqual(schedule(raw,D,NOW)[0],ROWS)
    for k,v in [("jour","2026-12-25"),("uics",[]),("genere_le",stamp(NOW-timedelta(days=3))),("trains",[dict(ROWS[0],d=-1)])]:
        with self.assertRaises(ValueError):schedule(dict(raw,**{k:v}),D,NOW)
 def test_dst(self):
    d=date(2027,3,29);now=datetime(2027,3,28,20,1,tzinfo=Z)
    self.assertEqual(target_day(now),date(2027,3,30)) # lundi de Paques
    self.assertEqual(local_at(d,TARGET,Z).astimezone(UTC).hour,6)
if __name__=="__main__":unittest.main()
