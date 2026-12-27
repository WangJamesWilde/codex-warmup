"""Windows-only no-model lifecycle fixture: a kill-on-close parent job."""
import ctypes
from ctypes import wintypes as w
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from engine import Store
import server


class Basic(ctypes.Structure):
    _fields_ = [('process_time',ctypes.c_longlong),('job_time',ctypes.c_longlong),
                ('flags',w.DWORD),('min_ws',ctypes.c_size_t),('max_ws',ctypes.c_size_t),
                ('active_limit',w.DWORD),('affinity',ctypes.c_size_t),('priority',w.DWORD),('scheduling',w.DWORD)]


class Limits(ctypes.Structure):
    _fields_ = [('basic',Basic),('io',ctypes.c_ulonglong*6),('process_mem',ctypes.c_size_t),
                ('job_mem',ctypes.c_size_t),('peak_process_mem',ctypes.c_size_t),('peak_job_mem',ctypes.c_size_t)]


if __name__ == '__main__':
    k=ctypes.WinDLL('kernel32',use_last_error=True)
    k.CreateJobObjectW.restype=w.HANDLE
    k.SetInformationJobObject.argtypes=[w.HANDLE,ctypes.c_int,ctypes.c_void_p,w.DWORD]
    k.AssignProcessToJobObject.argtypes=[w.HANDLE,w.HANDLE]
    k.GetCurrentProcess.restype=w.HANDLE
    job=k.CreateJobObjectW(None,None)
    limits=Limits(); limits.basic.flags=0x2000|0x800  # kill on close, allow breakaway
    if not k.SetInformationJobObject(job,9,ctypes.byref(limits),ctypes.sizeof(limits)):
        raise ctypes.WinError(ctypes.get_last_error())
    if not k.AssignProcessToJobObject(job,k.GetCurrentProcess()):
        raise ctypes.WinError(ctypes.get_last_error())
    server.worker_script=lambda:Path(__file__).with_name('no-model-worker.py')
    print(server.launch(Store(sys.argv[1]))['started_pid'],flush=True)
    # Keep the job handle open. The test kills only this fixture, closing it.
    time.sleep(30)
