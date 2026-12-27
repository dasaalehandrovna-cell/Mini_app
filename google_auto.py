"""Optional weekly scheduler and independent incremental all-data lane.
No Telegram handler waits on Sheets; one bounded worker per active chat job.
"""
from contextlib import closing
from datetime import datetime,date
from html import escape
import threading
import json
from render_memory import capacity_available
import time
import google_sheets as gs
import google_live as live
import ui
import usd_rate

HOME='⚙️ Авто Google'; WEEK='📅 Google · Постоянная неделя'; REFRESH='🔄 Google · Обновить неделю'
ENABLE='🟢 Включить авто Google'; DISABLE='🔴 Выключить авто Google'
MODES={'✋ Только вручную':'manual','⚡ После изменений':'change','🕒 Каждые 15 минут':'15m','🕐 Каждый час':'1h','🌙 Ежедневно 00:01':'0001','🌅 Ежедневно 05:01':'0501'}
BUTTONS={HOME,WEEK,REFRESH,ENABLE,DISABLE,*MODES};SCREENS={'google_auto','google_week'}
ENABLE_KEY='google_auto_enabled';MODE_KEY='google_auto_mode'
# New keys independent of the legacy toggle and the mode-wide permission.
NATIVE_KEYS={1:'google_native_1_enabled',2:'google_native_2_enabled'}

class NativePaused(gs.GoogleError):pass

def own_scope(bot,cid):
    import google_menu as gm
    return gm.eligible(bot,cid) and (not hasattr(bot.STORE,'finance_id') or bot.STORE.finance_id(cid)==cid)

def native_enabled(bot,cid,lane):
    import google_menu as gm
    return gm.mode_enabled(bot,cid,lane) and bot.tenant_rules(cid).get_setting(cid,NATIVE_KEYS[lane],'1')=='1'

def write_settings(db,values):
    db.executemany('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE settings.value!=excluded.value',values.items())

def pause_lanes_db(db,lanes):
    # Part of the same critical transaction as the parent switch. Keep periods,
    # workbook bindings and appearance; only switch off automatic activity.
    import google_selected as selected
    import secrets
    values={NATIVE_KEYS[n]:'0' for n in lanes if n in NATIVE_KEYS}
    if 3 in lanes:values['google_technical_enabled']='0'
    if set(lanes)>={1,2}:values.update(google_auto_enabled='0',google_auto_mode='manual')
    write_settings(db,values)
    import google_production as production
    production.pause_lanes_db(db,lanes)
    try:rows=selected._read(db)
    except gs.GoogleError:return  # invalid data already fails closed, never erase it
    changed=False
    for r in rows:
        if r['lane'] in lanes and r['enabled']:
            r.update(enabled=False,revision=secrets.token_hex(12));changed=True
    if changed:write_settings(db,{selected.KEY:json.dumps(rows,separators=(',',':'))})

def cancel_requests(cid,lanes):
    for lane in lanes:CANCEL_EPOCH[(cid,lane)]=object()
    if 1 in lanes:ALL_REQUESTS.pop(cid,None)
    if 2 in lanes:REQUESTS.pop(cid,None)

def set_mode(bot,cid,lane,enabled):
    import google_menu as gm
    import mini_app
    if type(enabled) is not bool or lane not in (1,2,3) or not mini_app.feature_enabled(bot,cid,'google'):raise PermissionError('Модуль Google выключен.')
    rules=bot.tenant_rules(cid)
    # Old disabled modes may carry stale native and selected subscriptions.
    # On explicit re-enable pause them before opening the parent.
    with rules.connection(cid) as db:
        db.execute('BEGIN IMMEDIATE')
        old=db.execute('SELECT value FROM settings WHERE key=?',(gm.MODE_KEYS[lane],)).fetchone()
        if not enabled or (old and old[0]=='0' and lane in NATIVE_KEYS):pause_lanes_db(db,(lane,))
        write_settings(db,{gm.MODE_KEYS[lane]:'1' if enabled else '0'})
    cancel_requests(cid,(lane,));bot.MEGA.mark_dirty(cid,'forwarding');wake()
    return enabled

def set_native(bot,cid,lane,enabled):
    if not own_scope(bot,cid):raise PermissionError('Автообновление доступно в собственном финансовом контуре.')
    if type(lane) is not int or lane not in NATIVE_KEYS or type(enabled) is not bool:raise ValueError('Неверная настройка автообновления.')
    import google_menu as gm
    if not gm.mode_enabled(bot,cid,lane):raise PermissionError('Сначала включите режим Google.')
    bot.tenant_rules(cid).set_setting(cid,NATIVE_KEYS[lane],'1' if enabled else '0')
    bot.MEGA.mark_dirty(cid,'forwarding');wake()
    return enabled

def native_guard(bot,cid,sid,lane,manual=False,epoch=None):
    import google_menu as gm
    if epoch is not None and CANCEL_EPOCH.get((cid,lane)) is not epoch:raise NativePaused('Задание отменено при выключении режима.')
    gm.mode_guard(bot,cid,sid,lane,expected_scope=cid)
    if not manual and not native_enabled(bot,cid,lane):
        raise NativePaused('Штатное автообновление выключено.')

from render_memory import Cache
CANCEL_EPOCH=Cache(512);STATUS=Cache(256);REQUESTS={};ALL_REQUESTS={};SESSIONS={};ALL_SESSIONS={};RUNNING=set();STARTED=False;ROTATE=0
WAKE=threading.Event()

def wake():
    WAKE.set()
    # The accounting projection has an independent, coalesced event lane.
    import google_production
    google_production.wake()

def settings(bot,cid):
    import google_menu as gm
    return gm.mode_enabled(bot,cid,2) and native_enabled(bot,cid,2),'change'

def view(bot,cid,screen):
    status=STATUS.get(cid,{})
    on,_=settings(bot,cid)
    desc='📅 <b>Постоянная неделя Google</b>\n\nАвтообновление: '+('🟢 ВКЛ' if on else '🔴 ВЫКЛ')+'. Google не задерживает финансы.\n'
    for key,label in [('all','Вся база'),('week','Неделя')]:
        if status.get(key):desc+=f'\n{label}: {escape(status[key])}'
    return desc,ui.keyboard([[REFRESH],['⬅️ Google Excel','🏠 Сегодня']])

def handle(bot,cid,uid,txt):
    if txt not in BUTTONS:return False
    if int(cid)<=0 or int(uid)!=int(cid):return True
    cid=int(cid);screen=bot.STORE.panel(cid).get('view_screen')
    if txt==HOME:
        import google_technical as tech
        return tech.handle(bot,cid,uid,tech.HOME)
    if txt==WEEK:
        import google_menu as gm
        return gm.handle(bot,cid,uid,gm.MODE2)
    if txt==REFRESH and screen in ('google_week','google_auto'):
        import google_menu as gm
        try:sid=gm.target(bot,cid,2)
        except gs.GoogleError:sid=''
        if not sid or not gs.service_email():
            STATUS.setdefault(cid,{})['week']='❌ Подключите таблицу Google';bot.set_screen(cid,'google_week');return True
        if not gm.mode_enabled(bot,cid,2):return True
        day=bot.STORE.panel(cid).get('view_date') or bot.today();start=gs.period('thu',day)[0]
        REQUESTS[bot.STORE.finance_id(cid) if hasattr(bot.STORE,'finance_id') else cid]=start
        bot.set_screen(cid,'google_week');return True
    # Obsolete 2.7.24 financial toggle captions are consumed, never change finance.
    return True

def request_week(cid,start):
    REQUESTS[int(cid)]=start;wake()

def request_all(cid):
    ALL_REQUESTS[int(cid)]=object();wake()

def due(mode,last,now,dirty,current):
    if mode=='manual':return False
    if mode=='change':return dirty or current!=last.get('week')
    if mode in ('15m','1h'):return now.timestamp()-last.get('ts',0)>=(900 if mode=='15m' else 3600)
    if mode in ('0001','0501'):
        threshold=(0 if mode=='0001' else 5)*60+1
        return now.hour*60+now.minute>=threshold and last.get('day')!=now.date().isoformat()
    return False

class Session:
    def __init__(self,sid):self.sid=sid;self.client=gs.Client();self.all=None;self.week_cache=Cache(2048);self.last={};self.retry_all=0;self.retry_week=0;self.control_ready=False;self.week_bootstrapped=False;self.pending_weeks=set();self.known_weeks=set();self.opening_seen={};self.fail_all=0;self.fail_week=0

def scope_for(bot,cid):
    botid=str(getattr(bot,'BOT_TOKEN','')).partition(':')[0]
    namespace=botid if botid.isdecimal() else getattr(bot,'BUILD_NAME','mini')
    cid=bot.STORE.finance_id(cid) if hasattr(getattr(bot,'STORE',None),'finance_id') else cid
    return f'{namespace}_{cid}'

def week_signature(bot,cid,start,db):
    end=gs.period('thu',start)[1]
    opening=[list(r) for r in db.execute('SELECT currency,SUM(net_minor) FROM daily_totals WHERE day_key<? GROUP BY currency ORDER BY currency',(start,))]
    currencies=[r[0] for r in db.execute('SELECT currency FROM finance_currencies ORDER BY currency')]
    cats=[list(r) for r in db.execute('SELECT currency,name FROM categories ORDER BY currency,sort_order,id')]
    quote=usd_rate.cached();rate=(quote[0],usd_rate.label(quote)) if quote else None
    display=bot.STORE.google_display(cid)
    reserves=bot.STORE.reserve_config(cid,_db=db)
    return json.dumps([opening,currencies,cats,reserves,rate,display],ensure_ascii=False,sort_keys=True,separators=(',',':'))


def week_state(db,sid,scope,start):
    _,_,kind=gs.operations_titles(scope,start,gs.period('thu',start)[1],True,False)
    row=db.execute('SELECT signature FROM google_report_state WHERE spreadsheet=? AND scope=? AND kind=?',(sid,scope,kind)).fetchone()
    return kind,row[0] if row else None


def sync_chat(bot,cid,sid,lane=None):
    from storage import BUSINESS_SCOPE
    if hasattr(bot.STORE,'finance_id') and bot.STORE.finance_id(cid)!=cid:return
    token=BUSINESS_SCOPE.set((bot.STORE,int(cid),int(cid)))
    begun=time.perf_counter();context=gs.API_CONTEXT.set('mode='+('1' if lane=='all' else '2' if lane=='week' else '1+2'))
    try:return _sync_chat(bot,cid,sid,lane)
    finally:
        from mini_diag import sample
        sample('worker',(time.perf_counter()-begun)*1000);gs.API_CONTEXT.reset(context);BUSINESS_SCOPE.reset(token)


def _sync_chat(bot,cid,sid,lane=None):
    import google_menu as gm
    if hasattr(bot.STORE,'finance_id') and bot.STORE.finance_id(cid)!=cid:return
    st=STATUS.setdefault(cid,{})
    # Stable per-bot namespace; never expose the token itself.
    scope=scope_for(bot,cid)
    one=gm.mode_enabled(bot,cid,1) and (native_enabled(bot,cid,1) or cid in ALL_REQUESTS)
    two=gm.mode_enabled(bot,cid,2) and (native_enabled(bot,cid,2) or cid in REQUESTS)
    if (lane=='all' and not one) or (lane=='week' and not two) or (not one and not two):return
    sessions=ALL_SESSIONS if lane=='all' else SESSIONS
    session=sessions.get(cid)
    if session is None or session.sid!=sid:session=sessions[cid]=Session(sid)
    if not session.control_ready:
        gm.mode_guard(bot,cid,sid,2 if lane=='week' else 1 if one else 2,expected_scope=cid)
        with closing(bot.STORE.connect(cid)) as db:
            db.execute('INSERT INTO google_live_control VALUES(1,1) ON CONFLICT(id) DO UPDATE SET enabled=1 WHERE enabled!=1')
        session.control_ready=True
    all_due=False
    if lane!='week' and one and time.monotonic()>=session.retry_all:
        with closing(bot.STORE.connect(cid)) as db:all_dirty=bool(db.execute('SELECT 1 FROM google_live_dirty LIMIT 1').fetchone())
        quote=usd_rate.cached();rate_signature=(quote[0],usd_rate.label(quote)) if quote else None
        all_due=session.all is None or all_dirty or cid in ALL_REQUESTS or session.last.get('all_rate')!=rate_signature
    if all_due:
        all_epoch=CANCEL_EPOCH.setdefault((cid,1),object());manual_all=ALL_REQUESTS.pop(cid,None)
        try:
            all_guard=lambda:native_guard(bot,cid,sid,1,manual=manual_all is not None,epoch=all_epoch)
            gm.configure_placement(bot,cid,1,session.client)
            if session.all is None:
                all_guard();session.all=live.AllSheet(session.client,sid,cid,scope,store=bot.STORE,guard=all_guard)
            if session.all.initial:session.all.reconcile(bot.STORE,cid,all_guard)
            count=session.all.drain(bot.STORE,cid,all_guard)
            session.all.update_rate(usd_rate.cached(),all_guard)
            index=getattr(session.all,'index',None)
            if hasattr(index,'release_memory'):index.release_memory()
            session.fail_all=0;session.retry_all=0;session.last['all_rate']=rate_signature
            st['all']='✅ синхронизировано' if count<live.BATCH else '⏳ продолжается'
            gs.LOG.info('GOOGLE REPORT trigger=%s chat=%s mode=1 period=all style=0 gid=%s title=%r changes=%d','manual' if manual_all else 'auto-native',cid,session.all.sheet.gid,session.all.sheet.title,count)
            if manual_all and count<live.BATCH:
                manual_all=None
                if cid>0:gm._notify(bot,cid,'✅ Вся база Google\n'+session.all.sheet.url())
        except NativePaused:
            st['all']='⏸ Автообновление выключено'
        except Exception as exc:
            session.all=None;session.client=gs.Client();session.fail_all+=1;session.retry_all=time.monotonic()+gs.retry_delay(exc,session.fail_all)
            st['all']='❌ '+(str(exc) if isinstance(exc,gs.GoogleError) else type(exc).__name__)
            bot.LOG.warning('Google live all failed chat=%s type=%s',cid,type(exc).__name__)
        finally:
            if manual_all is not None and CANCEL_EPOCH.get((cid,1)) is all_epoch and gm.mode_enabled(bot,cid,1):ALL_REQUESTS.setdefault(cid,manual_all)
    if lane=='all' or not two or time.monotonic()<session.retry_week:return
    enabled,mode=settings(bot,cid)
    week_epoch=CANCEL_EPOCH.setdefault((cid,2),object());manual_week=REQUESTS.get(cid)
    if not manual_week and (not enabled or mode=='manual'):return
    now=datetime.now(bot.TZ);current=gs.period('thu',now.date().isoformat())[0]
    start=manual_week or current
    # Automatic work is confined to the current Thursday-Wednesday period.
    # Historical dirty keys are retained until that specific period is requested.
    with closing(bot.STORE.connect(cid)) as db:
        dirty=db.execute("SELECT day_key,version FROM google_week_dirty WHERE day_key BETWEEN ? AND date(?,'+6 days')",(start,start)).fetchall()
        signature=week_signature(bot,cid,start,db)
        state_kind,previous=week_state(db,sid,scope,start)
    if not manual_week and not dirty and signature==previous:return
    try:
        def week_guard():native_guard(bot,cid,sid,2,manual=manual_week is not None,epoch=week_epoch)
        gm.configure_placement(bot,cid,2,session.client)
        trigger=gs.REPORT_TRIGGER.set("manual" if manual_week else "auto-native")
        try:links=live.sync_week(session.client,bot.STORE,cid,sid,start,week_guard,session.week_cache,scope)
        finally:gs.REPORT_TRIGGER.reset(trigger)
        with closing(bot.STORE.connect(cid)) as db:
            db.executemany('DELETE FROM google_week_dirty WHERE day_key=? AND version=?',[(r[0],r[1]) for r in dirty])
        if manual_week and CANCEL_EPOCH.get((cid,2)) is week_epoch and REQUESTS.get(cid)==manual_week:REQUESTS.pop(cid,None)
        live.save_report_state(bot.STORE,cid,sid,scope,state_kind,signature)
        if start==current:session.last.update(ts=now.timestamp(),day=now.date().isoformat(),week=current)
        session.fail_week=0;session.retry_week=0
        st['week']='✅ обновлено '+now.strftime('%d.%m %H:%M')
        if manual_week and cid>0:gm._notify(bot,cid,'✅ Режим 2 · Неделя '+gm.fmt_period(*gs.period('thu',start))+'\n'+'\n'.join(links))
    except NativePaused:
        st['week']='⏸ Автообновление выключено'
    except Exception as exc:
        session.week_cache.clear();session.client=gs.Client();session.fail_week+=1
        delay=gs.retry_delay(exc,session.fail_week);session.retry_week=time.monotonic()+delay
        st['week']='❌ '+(str(exc) if isinstance(exc,gs.GoogleError) else type(exc).__name__)
        bot.LOG.warning('Google live week failed chat=%s retry_s=%s error=%s',cid,delay,gs.diagnostic(exc))

def run_once(bot):
    global ROTATE
    import google_menu as gm
    # Independent cabinets: groups require their own explicit Google binding.
    ids={int(bot.OWNER_ID)} if bot.OWNER_ID else set()
    for p in bot.STORE.root.glob('chat_*'):
        try:cid=int(p.name[5:])
        except ValueError:continue
        if (p/'forwarding.sqlite3').is_file() and gm.eligible(bot,cid):
            if cid<0 and cid not in SESSIONS and cid not in ALL_SESSIONS and cid not in REQUESTS and cid not in ALL_REQUESTS:
                vals=gm.binding_values(bot,cid)
                if not any(vals.get(k) for k in gm.LANE_KEYS.values()):continue
            ids.add(cid)
    ids=sorted(ids)
    if not ids:return
    offset=ROTATE%len(ids);ROTATE+=1
    for cid in ids[offset:]+ids[:offset]:
        if hasattr(bot.STORE,"finance_id") and bot.STORE.finance_id(cid)!=cid:
            SESSIONS.pop(cid,None);ALL_SESSIONS.pop(cid,None);REQUESTS.pop(cid,None);ALL_REQUESTS.pop(cid,None)
            continue
        targets={}
        for n in (1,2):
            try:targets[n]=gm.target(bot,cid,n)
            except gs.GoogleError as exc:
                targets[n]='';STATUS.setdefault(cid,{})['all' if n==1 else 'week']='❌ '+str(exc)
        if not any(targets.values()):
            active=any(k[0]==cid for k in RUNNING.copy())
            had=cid in SESSIONS or cid in ALL_SESSIONS
            if active:continue
            if had:
                with closing(bot.STORE.connect(cid)) as db:db.execute('UPDATE google_live_control SET enabled=0 WHERE id=1 AND enabled=1')
        for lane,n,sessions in [('all',1,ALL_SESSIONS),('week',2,SESSIONS)]:
            sid=targets[n]
            key=(cid,lane)
            on=bool(sid) and gm.mode_enabled(bot,cid,n)
            pending=ALL_REQUESTS if n==1 else REQUESTS
            if key in RUNNING:continue
            if not on:
                sessions.pop(cid,None)
                pending.pop(cid,None)
                continue
            if not native_enabled(bot,cid,n) and cid not in pending:
                # Keep durable dirty rows when paused. Manual requests still run.
                sessions.pop(cid,None)
                continue
            if not capacity_available():continue
            session=sessions.get(cid)
            if session and session.sid==sid and time.monotonic()<(session.retry_all if lane=='all' else session.retry_week):continue
            if session and session.sid==sid and session.control_ready:
                with closing(bot.STORE.connect(cid)) as db:
                    if lane=='all' and session.all is not None and not session.all.initial and cid not in ALL_REQUESTS:
                        quote=usd_rate.cached();rate=(quote[0],usd_rate.label(quote)) if quote else None
                        if session.last.get('all_rate')==rate and not db.execute('SELECT 1 FROM google_live_dirty LIMIT 1').fetchone():continue
                    if lane=='week' and cid not in REQUESTS:
                        current=gs.period('thu',datetime.now(bot.TZ).date().isoformat())[0]
                        if not db.execute("SELECT 1 FROM google_week_dirty WHERE day_key BETWEEN ? AND date(?,'+6 days') LIMIT 1",(current,current)).fetchone():
                            _,previous=week_state(db,sid,scope_for(bot,cid),current)
                            if previous==week_signature(bot,cid,current,db):continue
            with gm.BIND_LOCK:
                if gm.target(bot,cid,n)!=sid or key in RUNNING:continue
                RUNNING.add(key)
            def work(cid=cid,sid=sid,lane=lane,key=key):
                try:sync_chat(bot,cid,sid,lane)
                except Exception as exc:bot.LOG.warning('Google sync worker failed chat=%s type=%s',cid,type(exc).__name__)
                finally:
                    RUNNING.discard(key)
            try:threading.Thread(target=work,daemon=True,name=f'google-{lane}-{cid}').start()
            except Exception:
                RUNNING.discard(key)
                raise
        # Preserve coalesced dirties when a mode is paused. No cloud writes while off.
    import google_selected
    google_selected.schedule(bot,ids,RUNNING.copy())

def start(bot):
    global STARTED
    if STARTED or not gs.service_email():return
    usd_rate.start()
    STARTED=True
    import google_production
    google_production.start(bot)
    def loop():
        while True:
            WAKE.clear()
            try:run_once(bot)
            except Exception as exc:bot.LOG.warning('Google sync scheduler: %s',type(exc).__name__)
            WAKE.wait(10)
    threading.Thread(target=loop,daemon=True,name='google-live-scheduler').start()
