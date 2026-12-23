#!/usr/bin/env python3
"""Pixel Sync - trajet matinal Caen -> Lisieux, independent du flux horaire.
Les alertes textuelles sont indicatives. Seules les preuves structurees,
datees et liees au train (ou aux deux gares) motivent 'supprime'.
"""
import argparse
import json
import re
import sys
import unicodedata
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ZONE_NAME = "Europe/Paris"
SOURCE = "SNCF Voyageurs — GTFS et GTFS-RT, ODbL 1.0"
SOURCE_URL = "https://transport.data.gouv.fr/datasets/horaires-sncf"
BASE = "https://raw.githubusercontent.com/Korox007/pixel-sync/refs/heads/main/"
RT = "https://proxy.transport.data.gouv.fr/resource/sncf-gtfs-rt-"
UIC = ["87444000", "87444265"]
TARGET = 8*3600+26*60
TOL = 10*60
RT_MAX_AGE = 10*60
STATIC_MAX_AGE = 36*3600
MAX_FEED = 24*1024*1024
UTC = timezone.utc

def easter(y):
    # Gregorian computus.
    a=y%19;b=y//100;c=y%100;d=b//4;e=b%4;f=(b+8)//25
    g=(b-f+1)//3;h=(19*a+b-d-g+15)%30;i=c//4;k=c%4
    l=(32+2*e+2*i-h-k)%7;m=(a+11*h+22*l)//451
    x=h+l-7*m+114
    return date(y,x//31,x%31+1)

def holiday(d):
    fixed={(1,1),(5,1),(5,8),(7,14),(8,15),(11,1),(11,11),(12,25)}
    return (d.month,d.day) in fixed or d in {easter(d.year)+timedelta(days=n) for n in (1,39,50)}

def workday(d):
    return d.weekday()<5 and not holiday(d)

def seconds(dt):
    return dt.hour*3600+dt.minute*60+dt.second

def target_day(now):
    d=now.date()
    if seconds(now)>TARGET+TOL:d+=timedelta(days=1)
    while not workday(d):d+=timedelta(days=1)
    return d

def local_at(day,sec,zone):
    return datetime.combine(day,time(),tzinfo=zone)+timedelta(seconds=sec)

def stamp(dt):
    return dt.isoformat(timespec="seconds")

def clock(sec):
    return f"{sec//3600%24:02d}:{sec//60%60:02d}"

def read(url,maxbytes,timeout=35):
    req=urllib.request.Request(url,headers={"User-Agent":"Pixel-Sync-trajet/1.0"})
    with urllib.request.urlopen(req,timeout=timeout) as f:
        data=f.read(maxbytes+1)
    if len(data)>maxbytes:raise ValueError("flux trop grand")
    return data

def read_local(path,maxbytes):
    with path.open("rb") as f:b=f.read(maxbytes+1)
    if len(b)>maxbytes:raise ValueError("fichier trop grand")
    return b

def parse_stamp(s):
    if not isinstance(s,str):raise ValueError("date generation invalide")
    t=datetime.fromisoformat(s)
    if t.tzinfo is None:raise ValueError("date sans fuseau")
    return t

def schedule(payload,day,now):
    if payload.get("v")!=1 or payload.get("uics")!=UIC or payload.get("jour")!=day.isoformat():
        raise ValueError("horaire date ou trajet incoherent")
    gen=parse_stamp(payload["genere_le"])
    age=(now-gen).total_seconds()
    if not -300<=age<=STATIC_MAX_AGE:raise ValueError("horaires trop anciens/incoherents")
    rr=payload.get("trains")
    if not isinstance(rr,list) or len(rr)>80:raise ValueError("liste horaires invalide")
    out=[]
    for r in rr:
        n,d,a=r["n"],r["d"],r["a"]
        if not isinstance(n,str) or (n and not re.fullmatch(r"[0-9]{3,8}",n)) or type(d)!=int or type(a)!=int or not 0<=d<86400 or not 0<a-d<=10800:
            raise ValueError("horaire invalide")
        out.append({"n":n,"d":d,"a":a})
    if any(x["d"]>y["d"] for x,y in zip(out,out[1:])):raise ValueError("horaires non tries")
    return out,gen

def train_number(tid):
    m=re.match(r"^OCE[A-Z]{2}([0-9]{3,8})[FR](?:[0-9_:]|$)",tid or "")
    if m:return m[1]
    if re.fullmatch(r"[0-9]{3,8}",tid or ""):return tid
    return ""

def station(s):
    return next((u for u in UIC if re.search(r"(?<![0-9])"+u+r"(?![0-9])",s or "")),"")

def plain(s):
    return "".join(c for c in unicodedata.normalize("NFKD",s.lower()) if not unicodedata.combining(c))

def alert_kind(text):
    t=plain(text)
    # Texte libre : jamais une annulation certaine. Mots precis, eviter
    # les mentions de remboursement, d'annulation d'achat ou de services en gare.
    if re.search(r"\btrain[s]?(?:\s+(?:n°\s*)?\d{3,8})?\s+(?:est\s+|sont\s+|sera\s+|seront\s+)?(?:supprim|annul)|\bsuppression\s+(?:du|des|de ce|de ces|de votre|de vos)\s+train|\bne\s+circul(?:e|ent|era|eront)\s+pas\b|\btrain[s]?\s+non\s+assur",t):
        return "suppression_possible"
    if re.search(r"\b(?:perturbation|perturbations|travaux|retard|retards|interruption|circulation modifiee|adaptation|modification des horaires)\b",t):
        return "perturbation"
    return ""

@dataclass
class Update:
    number:str
    day:str
    relationship:str
    skipped:tuple=()
    served:tuple=()
    departures:tuple=()  # (heure Unix explicite ou None, retard secondes ou None)
    observed:int|None=None  # timestamp individuel; None si absent

@dataclass
class Alert:
    number:str
    day:str
    effect:str
    periods:tuple
    kind:str
    stop:str=""

@dataclass
class Realtime:
    sa_time:int=0
    tu_time:int=0
    alerts:tuple=()
    updates:tuple=()

def fresh(ts,now):
    return bool(ts) and -60<=int(now.timestamp())-int(ts)<=RT_MAX_AGE

def has(obj,k):
    return obj.HasField(k)

def enum_name(obj,field):
    # Fonctionne avec les enum du protobuf sans dependance aux valeurs numeriques.
    return obj.DESCRIPTOR.fields_by_name[field].enum_type.values_by_number[getattr(obj,field)].name

def translations(field):
    tr=field.translation
    fr=[x.text for x in tr if (x.language or "").lower().startswith("fr")]
    return " ".join(fr or [x.text for x in tr if not x.language])

def fetch_rt(kind,now):
    from google.transit import gtfs_realtime_pb2 as g
    f=g.FeedMessage()
    f.ParseFromString(read(RT+kind,MAX_FEED))
    if not f.IsInitialized() or not fresh(f.header.timestamp,now) or enum_name(f.header,"incrementality")!="FULL_DATASET":
        raise ValueError("flux temps reel incomplet, perime ou non integral")
    rows=[]
    for e in f.entity:
        if e.is_deleted:continue
        if kind=="service-alerts" and has(e,"alert"):
            a=e.alert
            effect=enum_name(a,"effect")
            kindtext=alert_kind(translations(a.header_text)+" "+translations(a.description_text))
            periods=tuple((p.start if has(p,"start") else 0,p.end if has(p,"end") else 0) for p in a.active_period)
            for x in a.informed_entity:
                if not has(x,"trip"):continue
                n=train_number(x.trip.trip_id)
                if n:rows.append(Alert(n,x.trip.start_date,effect,periods,kindtext,x.stop_id))
        elif kind=="trip-updates" and has(e,"trip_update"):
            u=e.trip_update;n=train_number(u.trip.trip_id)
            if not n:continue
            skipped=[];served=[];departures=[]
            for x in u.stop_time_update:
                code=station(x.stop_id)
                if not code:continue
                rel=enum_name(x,"schedule_relationship")
                if rel=="SKIPPED":skipped.append(code)
                elif rel=="SCHEDULED":
                    ev=x.departure if code==UIC[0] else x.arrival
                    if has(ev,"time") or has(ev,"delay"):
                        served.append(code)
                        if code==UIC[0]:
                            departures.append((ev.time if has(ev,"time") else None,ev.delay if has(ev,"delay") else None))
            rows.append(Update(n,u.trip.start_date,enum_name(u.trip,"schedule_relationship"),tuple(skipped),tuple(served),tuple(departures),u.timestamp if has(u,"timestamp") else None))
    return int(f.header.timestamp),tuple(rows),len(f.entity)

def get_rt(now):
    out=Realtime()
    for kind in ("service-alerts","trip-updates"):
        try:
            ts,rows,count=fetch_rt(kind,now)
            if kind=="service-alerts":out.sa_time=ts;out.alerts=rows
            else:out.tu_time=ts;out.updates=rows
            print(f"{kind}: {count} entites, {len(rows)} correspondances train")
        except Exception as e:
            print(f"{kind}: indisponible ({type(e).__name__})",file=sys.stderr)
    return out

def period_covers(periods,ts):
    return any((start or end) and (not start or start<=ts) and (not end or ts<end) for start,end in periods)

def classify(r,day,now,rt,unique):
    """Etat d'un train planifie. Le silence du RT ne signifie pas 'circule'."""
    n=r["n"];ds=day.strftime("%Y%m%d")
    if not n or not unique:return "prevu","identite_non_unique"
    positive=False;cancel=False;advisory=""
    if fresh(rt.tu_time,now):
        for u in rt.updates:
            if u.number!=n or u.day!=ds:continue
            if u.relationship=="CANCELED" or (u.relationship=="SCHEDULED" and any(x in UIC for x in u.skipped)):
                cancel=True
            if u.relationship=="SCHEDULED" and all(x in u.served for x in UIC):positive=True
    if fresh(rt.sa_time,now):
        dep=int(local_at(day,r["d"],now.tzinfo).timestamp())
        for a in rt.alerts:
            if a.number!=n or a.day not in ("",ds):continue
            if not period_covers(a.periods,dep):continue
            if a.stop and station(a.stop) not in UIC:continue
            # NO_SERVICE date et cible, ou restriction aux deux gares :
            # annulation du trajet uniquement si date explicite, pas sur alerte generique.
            if a.effect=="NO_SERVICE" and a.day==ds:cancel=True
            elif a.effect=="NO_SERVICE" or a.kind=="suppression_possible":advisory="suppression_possible"
            elif a.kind and not advisory:advisory="perturbation"
    if cancel and positive:return "a_verifier","sources_contradictoires"
    if cancel:return "supprime","suppression_structuree"
    if advisory:return "a_verifier",advisory
    if positive:return "renseigne","temps_reel_recu"
    return "prevu","horaire_theorique"

def departure_delay(r,day,now,rt,unique,status):
    """Retard PREVISIONNEL au depart de Caen.
    Aucun delai invente : presence explicite et coherence des champs.
    Une donnee individuelle perimee, un conflit, une identite ambigue ou
    une perturbation prioritaire ne produit pas de confirmation positive.
    """
    if status!="renseigne" or not unique or not r["n"] or not fresh(rt.tu_time,now):
        return None,None
    dep=int(local_at(day,r["d"],now.tzinfo).timestamp())
    matches=[u for u in rt.updates if u.number==r["n"] and u.day==day.strftime("%Y%m%d") and u.relationship=="SCHEDULED"]
    delays=[];stamps=[]
    for u in matches:
        if u.skipped or u.served.count(UIC[0])!=1 or u.served.count(UIC[1])!=1 or u.served.index(UIC[0])>=u.served.index(UIC[1]) or len(u.departures)!=1:
            return None,None
        ts=u.observed if u.observed is not None else rt.tu_time
        if not fresh(ts,now) or ts>rt.tu_time+60:return None,None
        t,d=u.departures[0]
        if t is not None and (type(t)!=int or t<=0):return None,None
        if d is not None and type(d)!=int:return None,None
        from_time=t-dep if t is not None else None
        if d is not None and from_time is not None and d!=from_time:return None,None
        value=d if d is not None else from_time
        if value is None or not -21600<=value<=21600:return None,None
        delays.append(value);stamps.append(ts)
    if not delays or len(set(delays))!=1:return None,None
    return delays[0],min(stamps)

def closest(rows):
    cand=[x for x in rows if abs(x["d"]-TARGET)<=TOL]
    return min(cand,key=lambda x:(abs(x["d"]-TARGET),x["d"],x["a"],x["n"])) if cand else None

def build(now,day,rows,gen,rt,prior=None):
    """Horloge du flux via UTC ; la fenetre d'alerte est Europe/Paris."""
    start=local_at(day-timedelta(days=1),20*3600,now.tzinfo)
    picked=closest(rows) if rows is not None else None
    end=local_at(day,picked["d"] if picked else TARGET+TOL,now.tzinfo)
    active=start<=now<=end
    state="inconnu";reason="horaires_indisponibles"
    before=after=chosen=None
    if rows is not None:
        counts={}
        for x in rows:counts[x["n"]]=counts.get(x["n"],0)+1
        def annotated(x):
            unique=counts[x["n"]]==1
            status,why=classify(x,day,now,rt,unique)
            delay,observed=departure_delay(x,day,now,rt,unique,status)
            return dict(x,etat=status,raison=why,retard_depart_s=delay,retard_depart_ts=observed)
        if picked:
            chosen=annotated(picked)
            state,reason=chosen["etat"],chosen["raison"]
            # Une suppression precedente ne disparait pas juste parce que le
            # flux temps reel ne l'annonce plus. Exiger un retour positif date.
            if prior and prior.get("jour")==day.isoformat() and isinstance(prior.get("train"),dict) and prior["train"].get("n")==picked["n"] and prior.get("raison") in ("suppression_structuree","suppression_possible","alerte_precedente","sources_contradictoires") and state=="prevu":
                state=chosen["etat"]="a_verifier";reason=chosen["raison"]="alerte_precedente"
                chosen["retard_depart_s"]=chosen["retard_depart_ts"]=None
        else:
            cutoff=local_at(day-timedelta(days=1),17*3600,now.tzinfo)
            if active and (not gen or gen<cutoff):
                state="inconnu";reason="horaires_non_actualises"
            else:
                state="non_prevu";reason="aucun_train_dans_plage"
        pivot=picked["d"] if picked else TARGET
        alternatives=[annotated(x) for x in rows if x is not picked and x["d"]!=pivot]
        alternatives=[x for x in alternatives if x["etat"]!="supprime"]
        before=next((x for x in reversed(alternatives) if x["d"]<pivot),None)
        after=next((x for x in alternatives if x["d"]>pivot),None)
    return {
        "v":1,"source":SOURCE,"source_url":SOURCE_URL,"uics":UIC,"jour":day.isoformat(),
        "genere_le":stamp(now),"theorique_genere_le":stamp(gen) if gen else None,
        "sa_ts":rt.sa_time if fresh(rt.sa_time,now) else 0,"tu_ts":rt.tu_time if fresh(rt.tu_time,now) else 0,
        "debut_surveillance":int(start.timestamp()),"fin_surveillance":int(end.timestamp()),
        "surveillance":active,"etat":state,"raison":reason,
        "train":chosen,"avant":before,"apres":after,
    }

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data-dir",type=Path,default=Path("data"))
    p.add_argument("--remote",action="store_true",help="Lire les horaires GitHub (test local)")
    p.add_argument("--sortie",type=Path,default=Path("trajet.json"))
    p.add_argument("--dependency-dir",type=Path,help="Dossier pip cible, PC de test")
    p.add_argument("--scheduled",action="store_true",help="Hors surveillance, publier seulement si changement de jour ou fichier absent")
    a=p.parse_args()
    if a.dependency_dir:sys.path.insert(0,str(a.dependency_dir))
    try:zone=ZoneInfo(ZONE_NAME)
    except ZoneInfoNotFoundError:
        print("Fuseau Europe/Paris indisponible : installer tzdata dans --dependency-dir.",file=sys.stderr);return 1
    now=datetime.now(zone);day=target_day(now)
    prior=None
    try:prior=json.loads(read_local(a.sortie,4096))
    except (OSError,ValueError):pass
    if not isinstance(prior,dict):prior=None
    rows=None;gen=None
    try:
        raw=read(BASE+"data/"+day.isoformat()+".json",16384) if a.remote else read_local(a.data_dir/(day.isoformat()+".json"),16384)
        rows,gen=schedule(json.loads(raw),day,now)
        print(f"Horaires {day}: {len(rows)} trains")
    except Exception as e: print(f"Horaires indisponibles : {type(e).__name__}",file=sys.stderr)
    tentative=build(now,day,rows,gen,Realtime(),prior)
    if a.scheduled and not tentative["surveillance"] and prior and prior.get("jour")==day.isoformat() and prior.get("train")==tentative["train"] and prior.get("etat")==tentative["etat"] and prior.get("theorique_genere_le")==tentative["theorique_genere_le"]:
        print("Hors surveillance, aucun changement de trajet");return 0
    rt=get_rt(now) if tentative["surveillance"] or a.remote or not a.scheduled else Realtime()
    out=build(now,day,rows,gen,rt,prior)
    a.sortie.parent.mkdir(parents=True,exist_ok=True)
    s=json.dumps(out,ensure_ascii=False,separators=(",",":"))+"\n"
    if len(s.encode("utf-8"))>4096:raise ValueError("trajet JSON trop grand")
    tmp=a.sortie.with_suffix(a.sortie.suffix+".tmp");tmp.write_text(s,encoding="utf-8");tmp.replace(a.sortie)
    print("Trajet :",out["jour"],"|",out["etat"],"|",out["raison"],"| surveillance :",out["surveillance"])
    for key in ("avant","train","apres"):
        x=out[key]
        print(key+":",f"{clock(x['d'])} -> {clock(x['a'])} ({x['etat']}) | retard depart (s): {x['retard_depart_s']}" if x else "aucun")
    print("Fichier :",a.sortie.resolve())
    return 0
if __name__=="__main__":sys.exit(main())
