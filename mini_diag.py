"""Bounded, process-local Mini App diagnostics. No user payloads or SQL text."""
import logging, os, sqlite3, time, threading
from collections import deque
from math import ceil
from contextvars import ContextVar
LOG=logging.getLogger('finance23.diagnostic')
BASE=os.getenv('DIAG_MODE','SMART').upper()
if BASE not in ('NORMAL','SMART'):BASE='SMART'
STATE=(BASE,0.0)
SAMPLES={k:deque(maxlen=256) for k in ('api','sql','commit','connect','google','mega','worker','mega_critical_upload','mega_critical_prepare','mega_critical_age_est','mega_critical_finance_age_est','mega_critical_forwarding_age_est','mega_critical_ui_age_est','mega_critical_queue_est')}
THRESHOLDS={'api':500,'sql':50,'commit':50,'connect':20,'google':1000,'mega':3000,'worker':1000,'mega_critical_upload':3000,'mega_critical_prepare':500,'mega_critical_age_est':5000,'mega_critical_finance_age_est':3000,'mega_critical_forwarding_age_est':5000,'mega_critical_ui_age_est':5000,'mega_critical_queue_est':1000}
RATE=(0,0)
LOCK=threading.Lock()
RESULTS={k:deque(maxlen=256) for k in SAMPLES}
WINDOWS={}
WINDOW_SECONDS=30
TRACE=ContextVar('mini_diag_trace',default=False)

def mode():return 'FULL' if STATE[1]>time.monotonic() else STATE[0]

def set_mode(value,minutes=0):
    global STATE
    if value=='FULL' and type(minutes) is int and minutes in (5,15,30,60):STATE=(STATE[0],time.monotonic()+minutes*60)
    elif value in ('NORMAL','SMART'):STATE=(value,0.0)
    else:raise ValueError('Недопустимый режим диагностики.')

def sample(key,ms,failed=False):
    global RATE
    value=float(ms);slow=value>=THRESHOLDS[key];now=time.monotonic()
    with LOCK:
        SAMPLES[key].append(value);RESULTS[key].append((slow,bool(failed)))
        # Aggregate successful slow operations by stage. Failed requests are
        # never suppressed and severe delays retain an immediate warning.
        bucket=WINDOWS.get(key)
        if bucket is not None and now-bucket[0]>=WINDOW_SECONDS:
            _,n,total,maximum=bucket
            if n:LOG.info('DIAG slow summary stage=%s n=%d avg_ms=%.1f max_ms=%.1f failed=0 window_s=%.0f',key,n,total/n,maximum,now-bucket[0])
            WINDOWS.pop(key,None);bucket=None
        if slow and not failed:
            if bucket is None:bucket=WINDOWS[key]=[now,0,0.0,0.0]
            bucket[1]+=1;bucket[2]+=value;bucket[3]=max(bucket[3],value)
        if failed:LOG.warning('DIAG stage=%s ms=%.1f failed=1',key,value)
        elif slow and value>=max(500,4*THRESHOLDS[key]):LOG.warning('DIAG severe slow stage=%s ms=%.1f failed=0',key,value)
        elif mode()=='FULL':
            sec=int(now);count=RATE[1] if RATE[0]==sec else 0
            if count<40:RATE=(sec,count+1);LOG.info('DIAG stage=%s ms=%.1f failed=0',key,value)

def status():
    result={}
    with LOCK:
        for key,buf in SAMPLES.items():
            v=sorted(buf);n=len(v)
            if n:
                counts=RESULTS[key]
                result[key]={'n':n,'avg':round(sum(v)/n,1),'p50':round(v[ceil(n*.50)-1],1),'p95':round(v[ceil(n*.95)-1],1),'max':round(v[-1],1),'slow':sum(x[0] for x in counts),'failed':sum(x[1] for x in counts)}
    return {'mode':mode(),'remaining_minutes':ceil(max(0,STATE[1]-time.monotonic())/60),'samples':result}

class MeasuredConnection(sqlite3.Connection):
    def _measure(self,key,fn,*args):
        t=time.perf_counter();failed=False
        try:return fn(*args)
        except Exception:failed=True;raise
        finally:sample(key,(time.perf_counter()-t)*1000,failed)
    def execute(self,sql,parameters=(),/):return self._measure('commit' if sql.lstrip().upper().startswith('COMMIT') else 'sql',super().execute,sql,parameters)
    def executemany(self,sql,parameters,/):return self._measure('sql',super().executemany,sql,parameters)
    def commit(self):return self._measure('commit',super().commit)
