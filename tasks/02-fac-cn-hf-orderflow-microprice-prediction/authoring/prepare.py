"""Import audited canonical real-event files; refuse incomplete or unauthorised releases."""
import argparse
import hashlib
import datetime
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'environment/tools'))
from core import labeled


def prepare(manifest, out):
    manifest=Path(manifest);m=json.loads(manifest.read_text())
    if m.get('synthetic') is not False: raise ValueError('explicit real-data declaration required')
    if m.get('authorization',{}).get('evaluation') is not True or m['authorization'].get('delivery') is not True or m['authorization'].get('archive') is not True:
        raise ValueError('evaluation, archive and delivery authorisation required')
    evidence=(manifest.parent/m['authorization']['evidence']).resolve(strict=True)
    if hashlib.sha256(evidence.read_bytes()).hexdigest()!=m['authorization']['sha256']:
        raise ValueError('authorisation evidence hash mismatch')
    if not m.get('reviewer') or m.get('reviewer')==m.get('author') or not m.get('author'):
        raise ValueError('distinct author and independent reviewer required')
    days=m['days']
    for d in days:
        if datetime.date.fromisoformat(d['date']).isoformat()!=d['date']: raise ValueError('ISO date required')
    keys=[(d['date'],d['symbol']) for d in days]
    if len(keys)!=len(set(keys)): raise ValueError('duplicate security day')
    partitions={k:{d['date'] for d in days if d['partition']==k} for k in ('train','validation','test')}
    if set(d['partition'] for d in days)!=set(partitions): raise ValueError('invalid split')
    if any(len(partitions[k])<n for k,n in [('train',10),('validation',4),('test',20)]):
        raise ValueError('need at least 10 train, 4 validation, 20 test dates')
    if not max(partitions['train'])<min(partitions['validation']) or not max(partitions['validation'])<min(partitions['test']):
        raise ValueError('date splits overlap or are not chronological')
    seen={d['symbol'] for d in days if d['partition']=='train'}
    if len({d['symbol'] for d in days})<10: raise ValueError('need at least 10 securities')
    if any(d['symbol'] not in seen for d in days if d['partition']=='validation'):
        raise ValueError('holdout securities must not enter development validation')
    if {d['symbol'] in seen for d in days if d['partition']=='test'}!={False,True}:
        raise ValueError('test must include seen and unseen securities')
    # Validate every source before writing any release files.
    packed=[]
    for i,d in enumerate(sorted(days,key=lambda d:(d['date'],d['symbol']))):
        if d.get('source_reviewed') is not True or not d.get('source_description'):
            raise ValueError('missing raw-to-canonical semantic audit')
        f=(manifest.parent/d['file']).resolve(strict=True)
        if hashlib.sha256(f.read_bytes()).hexdigest()!=d['sha256']: raise ValueError('source hash mismatch')
        events=[json.loads(line) for line in f.read_text().splitlines() if line.strip()]
        result=labeled(events)
        valid_count=sum(y is not None for y in result['labels'])
        min_req=1000 if d['partition']=='train' else 1
        if valid_count<min_req: raise ValueError('insufficient valid observations in security day')
        result.update(session_id=f'd{i:05d}',group='seen' if d['symbol'] in seen else 'unseen')
        packed.append((d,result))
    out=Path(out)
    if out.exists(): raise ValueError('output must be a fresh directory')
    out.mkdir(parents=True)
    for part in partitions: (out/part).mkdir()
    inventory=[]
    for d,result in packed:
        rel=f"{d['partition']}/{result['session_id']}.json"
        p=out/rel;p.write_text(json.dumps(result,separators=(',',':'))+'\n')
        inventory.append({'path':rel,'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),
                          'session_id':result['session_id'],'partition':d['partition'],'group':result['group']})
    record={'schema':1,'files':inventory,'source_manifest_sha256':hashlib.sha256(manifest.read_bytes()).hexdigest(),
            'dates':{k:len(v) for k,v in partitions.items()},'securities':len({d['symbol'] for d in days}),
            'authorization_evidence_sha256':m['authorization']['sha256'],'author':m['author'],'reviewer':m['reviewer']}
    (out/'inventory.json').write_text(json.dumps(record,indent=2)+'\n')
    return record

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('manifest');p.add_argument('output')
    args=p.parse_args();print(json.dumps(prepare(args.manifest,args.output),indent=2))
