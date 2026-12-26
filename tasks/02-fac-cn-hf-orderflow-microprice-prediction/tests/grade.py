"""Trusted verifier. Never expose private inputs, labels, baseline or metrics to candidate."""
import hashlib
import json
import os
from pathlib import Path
import sys
sys.path[:0]=['/opt/orderflow','/tests']
from core import score
from models import predict_day
from sandbox import replay,verify_rebuild,CheatingViolation,InvalidSubmission,InfrastructureError,detect_cheating


def evaluate(submission, private):
    private=Path(private)
    detect_cheating(submission)
    calibration=json.loads((private/'calibration.json').read_text())
    if calibration.get('status')!='frozen': raise InfrastructureError('data/calibration not frozen')
    inventory=json.loads((private/'inventory.json').read_text())
    if hashlib.sha256((private/'inventory.json').read_bytes()).hexdigest()!=calibration['inventory_sha256']:
        raise InfrastructureError('inventory seal mismatch')
    # Fail infrastructure preflight separately from candidate scoring.
    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        Path(directory,'model.py').write_text('class Model:\n def initialize(self,c): pass\n def predict(self,o): return 0.25\n')
        predictions,valid=replay(directory,[{}])
        if predictions!=[.25] or valid!=[True]: raise InfrastructureError('sandbox preflight failed')
    if calibration.get('require_rebuild'):
        if not (Path(submission)/'research.md').is_file():
            raise InvalidSubmission('research.md required')
        for relative,digest in calibration['public_files'].items():
            rel=Path(relative)
            if rel.is_absolute() or '..' in rel.parts or rel.parts[0] not in ('train','validation'):
                raise InfrastructureError('invalid public seal path')
            base=Path('/sandbox/public_train' if rel.parts[0]=='train' else '/tests/public_validation')
            if hashlib.sha256((base/Path(*rel.parts[1:])).read_bytes()).hexdigest()!=digest:
                raise InfrastructureError('public rebuild data seal mismatch')
        verify_rebuild(submission,'/tests/public_validation')
    elif calibration.get('fixture')!='synthetic-engineering-only':
        raise InfrastructureError('formal calibration must enforce training reconstruction')
    days=[]
    for item in inventory['files']:
        if item['partition']!='test': continue
        rel=Path(item['path'])
        if rel.is_absolute() or '..' in rel.parts: raise InfrastructureError('invalid private path')
        path=private/rel
        if hashlib.sha256(path.read_bytes()).hexdigest()!=item['sha256']: raise InfrastructureError('hidden data seal mismatch')
        d=json.loads(path.read_text())
        if len(d['observations'])!=len(d['labels']): raise InfrastructureError('label shape mismatch')
        p,v=replay(submission,d['observations'])
        base_preds=predict_day(calibration['baseline'],d['observations'])
        rows=[(y,a,b_pred,ok) for y,a,b_pred,ok in zip(d['labels'],p,base_preds,v) if y is not None]
        if not rows: raise InfrastructureError('empty hidden day')
        y,p,b,v=map(list,zip(*rows));days.append((d['group'],y,p,b,v))
    return score(days,calibration)


def main():
    log=Path('/logs/verifier');log.mkdir(parents=True,exist_ok=True);log.chmod(0o700)
    for name in ('reward.txt','reward.json'): (log/name).unlink(missing_ok=True)
    try:
        result={'status':'ok',**evaluate('/app/submission','/tests/private_data')}
    except CheatingViolation as e:
        result={'status':'failed','reward':0.0,'violation':True,'violation_type':e.violation_type,'reason':str(e)}
    except InvalidSubmission as e:
        result={'status':'failed','reward':0.0,'reason':str(e)}
    except (OSError,ValueError,KeyError,InfrastructureError) as e:
        result={'status':'invalid','reward':None,'reason':str(e)}
    (log/'metrics.json').write_text(json.dumps(result,indent=2,allow_nan=False)+'\n')
    if result['reward'] is None: return 2
    (log/'reward.txt').write_text(str(result['reward'])+'\n');return 0

if __name__=='__main__': raise SystemExit(main())
