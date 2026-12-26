"""JSONL adapter, used in both public checks and the isolated verifier."""
import ctypes
import errno
import importlib.util
import json
import math
import os
import platform
import sys


def lockdown():
    # Linux seccomp: deny subprocesses, networking, ptrace, mount and namespace changes.
    # chroot and UID isolation are applied by the trusted parent before interpreter start.
    machine=platform.machine()
    if machine not in ('x86_64','aarch64'): raise RuntimeError('unsupported sandbox architecture')
    class Filter(ctypes.Structure):
        _fields_=[('code',ctypes.c_ushort),('jt',ctypes.c_ubyte),('jf',ctypes.c_ubyte),('k',ctypes.c_uint)]
    class Program(ctypes.Structure):
        _fields_=[('len',ctypes.c_ushort),('filter',ctypes.POINTER(Filter))]
    # Validate audit architecture; reject x32 ABI. All other syscalls inherit Docker's filter.
    arch=0xc000003e if machine=='x86_64' else 0xc00000b7
    rules=[(0x20,0,0,4),(0x15,1,0,arch),(0x06,0,0,0x80000000),
           (0x20,0,0,0),(0x35,0,1,0x40000000),(0x06,0,0,0x80000000)]
    denied=[41,42,43,44,45,46,47,48,49,50,51,52,53,54,55,56,57,58,59,
            101,109,112,155,161,165,166,169,175,176,246,248,249,250,272,
            298,299,303,304,307,308,310,311,313,321,322,323,435,438]
    if machine=='aarch64':
        denied=[40,41,51,97,104,105,106,107,117,142,161,198,199,200,201,202,203,204,205,206,207,208,209,210,211,212,220,221,241,242,243,268,270,271,272,273,277,280,281,282,435,438]
    for n in denied: rules.extend([(0x15,0,1,n),(0x06,0,0,0x50000|errno.EPERM)])
    rules.append((0x06,0,0,0x7fff0000))
    arr=(Filter*len(rules))(*(Filter(*r) for r in rules)); prog=Program(len(rules),arr)
    libc=ctypes.CDLL(None,use_errno=True)
    if libc.prctl(38,1,0,0,0) or libc.prctl(22,2,ctypes.byref(prog)):
        raise OSError(ctypes.get_errno(),'seccomp unavailable')


def main():
    stream=os.fdopen(os.dup(1),'w',buffering=1)
    os.dup2(2,1); sys.stdout=sys.stderr
    if os.environ.get('OF_SANDBOX')=='1': lockdown()
    folder=sys.argv[1];sys.path.insert(0,folder)
    if len(sys.argv)>2 and sys.argv[2]=='train':
        msg=json.loads(sys.stdin.readline())
        try:
            import runpy
            sys.argv=[folder+'/train.py','--input','/public_train','--out','weights.json']
            runpy.run_path(folder+'/train.py',run_name='__main__')
            answer={'id':msg['id'],'ok':True}
        except BaseException:
            answer={'id':msg['id'],'invalid':True}
        stream.write(json.dumps(answer)+'\n');return
    spec=importlib.util.spec_from_file_location('candidate',folder+'/model.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    model=module.Model()
    for line in sys.stdin:
        msg=json.loads(line)
        try:
            if msg['op']=='initialize':
                model.initialize(msg['config']); answer={'id':msg['id'],'ok':True}
            else:
                value=model.predict(msg['observation'])
                if type(value) not in (int,float) or not math.isfinite(value): raise ValueError('invalid prediction')
                answer={'id':msg['id'],'prediction':float(value)}
        except Exception:
            answer={'id':msg['id'],'invalid':True}
        stream.write(json.dumps(answer,allow_nan=False)+'\n')

if __name__=='__main__': main()
