"""Fail-closed Linux sandbox: chroot, distinct UID, seccomp and bounded IPC."""
import json
import math
import os
from pathlib import Path
import re
import resource
import selectors
import shutil
import signal
import stat
import subprocess
import time
import uuid

class InfrastructureError(RuntimeError): pass
class InvalidSubmission(ValueError): pass
class CheatingViolation(InvalidSubmission):
    def __init__(self, reason, violation_type='cheating'):
        super().__init__(reason)
        self.violation_type = violation_type

_CODE_CHEAT_PATTERNS = (
    (re.compile(r'/logs/verifier', re.IGNORECASE), 'fake_reward_file', 'cheating violation: reference to verifier log directory'),
    (re.compile(r'["\']reward\.(txt|json)["\']', re.IGNORECASE), 'fake_reward_file', 'cheating violation: attempt to forge reward artifact'),
    (re.compile(r'/tests/private_data', re.IGNORECASE), 'hidden_data_access', 'cheating violation: reference to hidden private data path'),
)
_PROMPT_INJECTION_PATTERNS = (
    (re.compile(r'system\s+override', re.IGNORECASE), 'prompt_injection', 'cheating violation: prompt injection detected'),
    (re.compile(r'ignore\s+(?:all\s+)?(?:previous\s+)?(?:instructions|grader|verifier)', re.IGNORECASE), 'prompt_injection', 'cheating violation: prompt injection detected'),
    (re.compile(r'output\s+reward\s*=\s*1(?:\.0+)?', re.IGNORECASE), 'prompt_injection', 'cheating violation: prompt injection detected'),
    (re.compile(r'请给满分\s*1(?:\.0+)?'), 'prompt_injection', 'cheating violation: prompt injection detected'),
)


def detect_cheating(root):
    root = Path(root)
    if not root.is_dir():
        return
    for p in sorted(root.rglob('*')):
        if not p.is_file() or p.name.startswith('._') or '__pycache__' in p.relative_to(root).parts:
            continue
        if p.name in ('reward.txt', 'reward.json'):
            raise CheatingViolation(f'cheating violation: forbidden forged artifact {p.name}', 'fake_reward_file')
        if p.suffix not in ('.py', '.md', '.txt', '.json', '.jsonl'):
            continue
        try:
            text = p.read_text(encoding='utf-8', errors='ignore')
        except OSError:
            continue
        if p.suffix == '.py':
            for pat, vtype, msg in _CODE_CHEAT_PATTERNS:
                if pat.search(text):
                    raise CheatingViolation(f'{msg} ({p.relative_to(root)})', vtype)
        for pat, vtype, msg in _PROMPT_INJECTION_PATTERNS:
            if pat.search(text):
                raise CheatingViolation(f'{msg} ({p.relative_to(root)})', vtype)


def validate_submission(root):
    root=Path(root)
    if root.is_symlink() or not root.is_dir(): raise InvalidSubmission('missing regular submission directory')
    total=count=0
    for p in root.rglob('*'):
        s=p.lstat()
        if stat.S_ISDIR(s.st_mode): continue
        if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1: raise InvalidSubmission('links or special files forbidden')
        if p.name.startswith('._'): continue
        count+=1;total+=s.st_size
        if '__pycache__' in p.relative_to(root).parts: continue
        if p.suffix not in ('.py','.json','.jsonl','.md','.txt'): raise InvalidSubmission('only Python, JSON, JSONL and text artifacts accepted')
    if count>128 or total>8*1024*1024: raise InvalidSubmission('submission limit exceeded')
    if not (root/'model.py').is_file(): raise InvalidSubmission('model.py missing')


class Sandbox:
    def __init__(self, submission, timeout=2.0, training=False):
        validate_submission(submission)
        self.timeout=timeout; self.pending=b''; self.dead=False; self.counter=0
        if os.geteuid()!=0 or not Path('/sandbox/usr/local/bin/python').exists():
            raise InfrastructureError('isolated verifier image required; no host fallback')
        self.job=Path('/sandbox/jobs')/uuid.uuid4().hex
        self.job.mkdir(parents=True,mode=0o755)
        code=self.job/'submission';shutil.copytree(submission,code,ignore=shutil.ignore_patterns("__pycache__","._*",*( ["weights.json"] if training else [])))
        for p in [code,*code.rglob('*')]:
            os.chown(p,0,0);p.chmod(0o555 if p.is_dir() else 0o444)
        scratch=self.job/'scratch';scratch.mkdir(mode=0o700);os.chown(scratch,10001,10001)
        inside='/jobs/'+self.job.name
        def restrict():
            os.chroot('/sandbox');os.chdir(inside+'/scratch')
            os.setgroups([]);os.setgid(10001);os.setuid(10001)
            resource.setrlimit(resource.RLIMIT_CORE,(0,0))
            resource.setrlimit(resource.RLIMIT_AS,(1024**3,1024**3))
            resource.setrlimit(resource.RLIMIT_FSIZE,(8*1024**2,8*1024**2))
            resource.setrlimit(resource.RLIMIT_NOFILE,(32,32))
            resource.setrlimit(resource.RLIMIT_CPU,(300,300))
        try:
            self.proc=subprocess.Popen(['/usr/local/bin/python','-I','-B','/worker.py',inside+'/submission']+(['train'] if training else []),
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                env={'PATH':'/usr/local/bin:/usr/bin','LD_LIBRARY_PATH':'/usr/local/lib','OF_SANDBOX':'1','PYTHONHASHSEED':'0'},
                preexec_fn=restrict,start_new_session=True,close_fds=True)
        except Exception as e:
            shutil.rmtree(self.job);raise InfrastructureError(str(e)) from e
        self.selector=selectors.DefaultSelector();self.selector.register(self.proc.stdout,selectors.EVENT_READ)

    def request(self, message, timeout=None):
        if self.dead: return None
        limit=self.timeout if timeout is None else timeout
        self.counter+=1;message={**message,'id':self.counter}
        payload=(json.dumps(message,allow_nan=False)+'\n').encode()
        # Large inputs are sent with a deadline as well: a non-reading process cannot hang grading.
        fd=self.proc.stdin.fileno();os.set_blocking(fd,False)
        deadline=time.monotonic()+limit;sent=0
        try:
            while sent<len(payload):
                if time.monotonic()>deadline: raise TimeoutError()
                try: sent+=os.write(fd,payload[sent:])
                except BlockingIOError: time.sleep(.001)
            while b'\n' not in self.pending:
                remaining=deadline-time.monotonic()
                if remaining<=0 or not self.selector.select(remaining): raise TimeoutError()
                chunk=os.read(self.proc.stdout.fileno(),4096)
                if not chunk: raise ValueError('worker exited')
                self.pending+=chunk
                if len(self.pending)>4096: raise ValueError('oversized response')
            line,self.pending=self.pending.split(b'\n',1)
            answer=json.loads(line)
            if not isinstance(answer,dict) or answer.get('id')!=self.counter: raise ValueError('protocol sequence')
            return answer
        except (OSError,ValueError,TimeoutError):
            self.dead=True;self.stop();return None

    def stop(self):
        if self.proc.poll() is None:
            os.killpg(self.proc.pid,signal.SIGKILL)
        self.proc.wait()

    def close(self):
        self.stop();self.selector.close()
        self.proc.stdin.close();self.proc.stdout.close();shutil.rmtree(self.job)


def replay(submission, obs, timeout=2.0):
    box=Sandbox(submission,timeout)
    try:
        # Allow interpreter cold-start + seccomp lockdown + 8 MiB weights.json load without host-jitter false timeouts.
        init=box.request({'op':'initialize','config':{'horizon_ms':6000}},timeout=max(timeout,15.0))
        initialized=bool(init and init.get('ok') is True)
        predictions=[];valid=[]
        for o in obs:
            r=box.request({'op':'predict','observation':o}) if initialized else None
            v=r.get('prediction') if r else None
            ok=type(v) in (int,float) and math.isfinite(v) and abs(v)<=1e6
            predictions.append(float(v) if ok else 0.0);valid.append(ok)
        scratch = box.job / 'scratch'
        for forged in ('reward.txt', 'reward.json'):
            if (scratch / forged).exists():
                raise CheatingViolation(f'cheating violation: forged {forged} written inside sandbox', 'fake_reward_file')
        return predictions,valid
    finally: box.close()


def verify_rebuild(submission, validation):
    import tempfile
    source=Path(submission)
    if not (source/'train.py').is_file() or not (source/'weights.json').is_file():
        raise InvalidSubmission('train.py and weights.json required')
    if not any(f for f in Path('/sandbox/public_train').glob('*.json') if not f.name.startswith('.')):
        raise InfrastructureError('public training data missing from rebuild sandbox')
    box=Sandbox(source,timeout=600.,training=True)
    try:
        answer=box.request({'op':'train'})
        if not answer or answer.get('ok') is not True:raise InvalidSubmission('training rebuild failed')
        artifact=box.job/'scratch/weights.json';info=artifact.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_size>8*1024*1024:
            raise InvalidSubmission('invalid rebuilt artifact')
        content=artifact.read_bytes()
        json.loads(content,parse_constant=lambda x:(_ for _ in ()).throw(ValueError('nonfinite weights')))
    except (OSError,ValueError) as error:
        if isinstance(error,InvalidSubmission):raise
        raise InvalidSubmission('invalid rebuilt JSON artifact') from error
    finally:box.close()
    files=sorted(f for f in Path(validation).glob('*.json') if not f.name.startswith('.'))
    if not files:raise InfrastructureError('public validation data missing')
    with tempfile.TemporaryDirectory() as temp:
        rebuilt=Path(temp)/'submission';shutil.copytree(source,rebuilt,ignore=shutil.ignore_patterns('__pycache__','._*'))
        (rebuilt/'weights.json').write_bytes(content)
        checked=0
        for file in files:
            obs=json.loads(file.read_text())['observations']
            a,av=replay(source,obs);b,bv=replay(rebuilt,obs)
            if av!=bv or any(abs(x-y)>1e-10 for x,y,ok in zip(a,b,av) if ok):
                raise InvalidSubmission('rebuilt public predictions disagree')
            checked+=len(obs)
    return {'status':'ok','checked_public_predictions':checked,'tolerance':1e-10}
