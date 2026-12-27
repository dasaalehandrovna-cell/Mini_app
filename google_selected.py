"""Independent, opt-in fixed-period Google reports. Native live lanes remain intact."""
from contextlib import closing
from datetime import date, datetime
import hashlib
import json
import secrets
import threading
import time
import google_sheets as gs
import google_live as live
import usd_rate
from render_memory import Cache, capacity_available

KEY='google_selected_reports_v1'
LAST=Cache(512)
STATUS=Cache(512)
RETRY=Cache(512)
CONTENT=Cache(256)
RUNNING={}
ACTIVE={}
ROTATE=0


def spec(lane,kind,a,b,style=0):
    if lane not in (1,2) or not 0<=style<=20 or lane==1 and style:
        raise ValueError('Неверный формат отчёта.')
    if kind=='all':variant='all';a,b='0001-01-01','9999-12-31'
    else:
        if date.fromisoformat(a)>date.fromisoformat(b):raise ValueError('Неверный период.')
        variant='thu' if lane==2 and style==0 and kind=='thu' else 'custom'
    return dict(id=f'{lane}|{variant}|{a}|{b}|{style}',lane=lane,kind=variant,start=a,end=b,style=style)


def _read(db):
    row=db.execute('SELECT value FROM settings WHERE key=?',(KEY,)).fetchone()
    if not row:return []
    try:
        entries=json.loads(row[0])
        if not isinstance(entries,list) or len(entries)>64:raise ValueError()
        for r in entries:
            if spec(r['lane'],r['kind'],r['start'],r['end'],r['style'])['id']!=r['id'] or type(r['enabled']) is not bool or not isinstance(r['sid'],str) or not isinstance(r['revision'],str):raise ValueError()
        return entries
    except (ValueError,TypeError,KeyError):raise gs.GoogleError('Настройки автоотчётов повреждены. Запись остановлена.') from None


def allowed(bot,cid):
    import google_menu as gm
    return gm.eligible(bot,cid) and (not hasattr(bot.STORE,'finance_id') or bot.STORE.finance_id(cid)==cid)


def entries(bot,cid):
    if not allowed(bot,cid):return []
    with bot.tenant_rules(cid).connection(cid) as db:return _read(db)


def find(bot,cid,s,sid):
    return next((r for r in entries(bot,cid) if r['id']==s['id'] and r['sid']==sid),None)


def set_enabled(bot,cid,s,enabled,ident=None):
    import google_menu as gm
    if not allowed(bot,cid):raise PermissionError('Автоотчёты доступны в собственном финансовом контуре.')
    if type(enabled) is not bool:raise ValueError('Неверное состояние автообновления.')
    sid=gm.target(bot,cid,s['lane']) if s else ''
    if enabled and (not sid or not gm.mode_enabled(bot,cid,s['lane'])):raise ValueError('Подключите таблицу и включите режим.')
    with bot.tenant_rules(cid).connection(cid) as db:
        db.execute('BEGIN IMMEDIATE')
        rows=_read(db)
        old=next((r for r in rows if r['id']==(ident if ident is not None else s['id'])),None)
        if not enabled and old is None:return None
        if not enabled and not s:s={k:old[k] for k in ('id','lane','kind','start','end','style')}
        if not enabled:sid=old['sid']
        if old and old['enabled']==enabled and old['sid']==sid:return old
        if enabled and sum(r['enabled'] for r in rows if r is not old)>=20:raise ValueError('Максимум 20 включённых автоотчётов.')
        if old is None and len(rows)>=64:
            stale=next((r for r in rows if not r['enabled']),None)
            if stale is None:raise ValueError('Слишком много автоотчётов.')
            rows.remove(stale)
        record={**s,'enabled':enabled,'sid':sid,'revision':secrets.token_hex(12)}
        rows=[r for r in rows if r is not old]+[record]
        db.execute('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(KEY,json.dumps(rows,separators=(',',':'))))
    bot.MEGA.mark_dirty(cid,'forwarding');gm.auto.wake()
    return record


def native_current(bot,cid,r):
    from google_auto import native_enabled
    return r['lane']==2 and r['kind']=='thu' and r['style']==0 and (r['start'],r['end'])==gs.period('thu',bot.today()) and native_enabled(bot,cid,2)


def public(bot,cid,r):
    import google_menu as gm
    result={k:r[k] for k in ('id','lane','kind','start','end','style','enabled')}
    try:matching=gm.target(bot,cid,r['lane'])==r['sid']
    except gs.GoogleError:matching=False
    result['target_matches']=matching
    if not matching:result['status']='Таблица изменилась; включите заново для новой таблицы.'
    elif not r['enabled']:result['status']='Выключено'
    elif not gm.mode_enabled(bot,cid,r['lane']):result.update(enabled=False,status='Приостановлено: режим выключен')
    elif native_current(bot,cid,r):
        result['status']='Штатное автообновление Чт–Ср'
        _,_,key=gs.operations_titles(gm.auto.scope_for(bot,cid),r['start'],r['end'],True,False)
        gid=live.binding(bot.STORE,cid,r['sid'],gm.auto.scope_for(bot,cid),key)
        if gid is not None:result['url']=f"https://docs.google.com/spreadsheets/d/{r['sid']}/edit#gid={gid}"
    else:result.update(STATUS.get((cid,r['id'],r['revision']),{'status':'Ожидает обновления'}))
    return result


def managed_report(client,store,cid,sid,scope,s,guard):
    a,b=s['start'],s['end'];key='report-v1:'+s['kind']+':'+a+':'+b
    title=(gs.period_title(a,b,'all' if s['kind']=='all' else None)+' · Автоотчёт · '+scope)[:100]
    admission=(sid,scope,key);token=object()
    if ACTIVE.setdefault(admission,token) is not token:raise gs.GoogleError('Этот отчёт уже обновляется.')
    try:
        rows=gs.report_rows(store,cid,a,b);guard()
        props=[x['properties'] for x in client.call(sid,'?fields=sheets(properties(sheetId,title,gridProperties(rowCount,columnCount)))').get('sheets',[])]
        prop=live.resolve_owned(client,sid,scope,key,title,title,props,live.binding(store,cid,sid,scope,key))
        gid=prop['sheetId'] if prop else secrets.randbelow(2_000_000_000)+1
        marker='Pereprava managed v1 '+hashlib.sha256(f'{sid}:{scope}:{key}'.encode()).hexdigest()[:24]
        body=gs.report_requests(gid,title,[('marker',[marker])]+rows)
        req=body['requests'];grid=req[0]['addSheet']['properties']['gridProperties'];grid['frozenRowCount']=2;grid['rowCount']=max(2,grid['rowCount'])
        if prop:
            old=prop.get('gridProperties',{});grid['rowCount']=max(grid['rowCount'],old.get('rowCount',0));grid['columnCount']=max(7,old.get('columnCount',0))
            req[:1]=[{'updateSheetProperties':{'properties':{'sheetId':gid,'gridProperties':grid},'fields':'gridProperties(rowCount,columnCount,frozenRowCount)'}},
                     {'clearBasicFilter':{'sheetId':gid}},
                     {'updateCells':{'range':{'sheetId':gid,'startRowIndex':0,'endRowIndex':grid['rowCount'],'startColumnIndex':0,'endColumnIndex':7},'fields':'userEnteredValue,note,userEnteredFormat','rows':[]}}]
        req.append({'updateDimensionProperties':{'range':{'sheetId':gid,'dimension':'ROWS','startIndex':0,'endIndex':1},'properties':{'hiddenByUser':True},'fields':'hiddenByUser'}})
        guard();reply=client.call(sid,':batchUpdate',body)
        if len(reply.get('replies',[]))!=len(req):raise gs.GoogleError('Google не подтвердил обновление отчёта.')
        guard();live.bind(store,cid,sid,scope,key,gid)
        gs.LOG.info('GOOGLE REPORT trigger=%s chat=%s mode=1 period=%s..%s style=0 gid=%s title=%r requests=%s',gs.REPORT_TRIGGER.get(),cid,a,b,gid,prop['title'] if prop else title,len(req))
        return f'https://docs.google.com/spreadsheets/d/{sid}/edit#gid={gid}'
    finally:ACTIVE.pop(admission,None)


def publish(bot,cid,sid,s,guard,trigger='manual',*,client=None,scope=None):
    """Same report writer and identity for manual and selected automatic calls."""
    import google_menu as gm
    import google_visual
    import google_weekly
    ctx=gs.API_CONTEXT.set('mode='+str(s['lane']));tr=gs.REPORT_TRIGGER.set(trigger)
    try:
        guard();client=client if client is not None else gm.report_client(bot,cid,s['lane']);scope=scope if scope is not None else gm.auto.scope_for(bot,cid);a,b=s['start'],s['end'];kind=s['kind']
        if s['lane']==1:return managed_report(client,bot.STORE,cid,sid,scope,s,guard)
        if s['style']:
            visual_kind='thu' if kind!='all' and gs.period('thu',a)==(a,b) else kind
            return google_visual.publish(client,bot.STORE,cid,sid,scope,visual_kind,a,b,s['style'],guard,bot.today())
        if kind=='all':
            with closing(bot.STORE.connect(cid)) as db:a,b=db.execute('SELECT MIN(day_key),MAX(day_key) FROM ledger').fetchone()
            a,b=a or bot.today(),b or bot.today()
        return google_weekly.sync_period(client,bot.STORE,cid,sid,a,b,guard,scope,weekly=kind=='thu',all_data=kind=='all')[0]
    finally:gs.REPORT_TRIGGER.reset(tr);gs.API_CONTEXT.reset(ctx)


def signature(bot,cid):
    with closing(bot.STORE.connect(cid)) as db:
        row=db.execute("SELECT seq FROM sqlite_sequence WHERE name='critical_events'").fetchone()
    path=bot.STORE._file(cid,'finance');st=path.stat();rate=usd_rate.cached()
    return (st.st_ino,row[0] if row else 0,bot.STORE.google_display(cid),(rate[0],usd_rate.label(rate)) if rate else None)


def period_digest(bot,cid,r):
    """Bounded read-only digest: include opening balances and all display inputs.
    No data is persisted here; on cold restart every subscription is reconciled.
    A changed source message ID alone is not a report change.
    """
    a,b=r['start'],r['end'];h=hashlib.sha256()
    def feed(value):
        h.update(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode());h.update(b'\n')
    with closing(bot.STORE.connect(cid)) as db:
        feed([bot.STORE._file(cid,'finance').stat().st_ino,r['id']])
        db.execute('BEGIN')
        for row in db.execute(live.SELECT+' WHERE l.day_key BETWEEN ? AND ? ORDER BY l.day_key,l.id LIMIT ?',(a,b,gs.MAX_ROWS+1)):
            feed(list(row))
        for row in db.execute('SELECT currency,SUM(net_minor) FROM daily_totals WHERE day_key<? GROUP BY currency ORDER BY currency',(a,)):feed(list(row))
        for row in db.execute('SELECT currency FROM finance_currencies ORDER BY currency'):feed(list(row))
        for row in db.execute('SELECT currency,name FROM categories ORDER BY currency,sort_order,id'):feed(list(row))
        feed(bot.STORE.reserve_config(cid,_db=db))
        db.execute('COMMIT')
    quote=usd_rate.cached()
    feed([bot.STORE.google_display(cid),(quote[0],usd_rate.label(quote)) if quote else None])
    return h.hexdigest()


def guard_for(bot,cid,r):
    import google_menu as gm
    def guard():
        if not allowed(bot,cid):raise gs.GoogleError('Контур владельца изменился.')
        if getattr(bot,'RESTORE_BUSY',None) or getattr(bot,'RESTORE_ACTIVE_JOBS',None):
            from mini_app import restore_scope_busy
            if restore_scope_busy(bot,cid):raise gs.GoogleError('Восстановление выполняется.')
        gm.mode_guard(bot,cid,r['sid'],r['lane'],expected_scope=cid)
        if native_current(bot,cid,r):raise gs.GoogleError('Обновление выполняет штатная неделя.')
        now=find(bot,cid,r,r['sid'])
        if not now or not now['enabled'] or now['revision']!=r['revision']:raise gs.GoogleError('Автообновление выключено или изменено.')
    return guard


def schedule(bot,ids,blocked):
    """One low-priority optional job per process; coalesce finance revisions."""
    global ROTATE
    import google_menu as gm
    if RUNNING or not ids or not capacity_available():return
    candidates=[]
    for cid in ids:
        try:
            for r in entries(bot,cid):
                if not r['enabled'] or native_current(bot,cid,r):continue
                if (cid,'all' if r['lane']==1 else 'week') in blocked or cid in gm.JOBS or cid in gm.PERIOD_JOBS:continue
                if gm.mode_enabled(bot,cid,r['lane']) and gm.target(bot,cid,r['lane'])==r['sid']:candidates.append((cid,r))
        except gs.GoogleError:continue
    if not candidates:return
    offset=ROTATE%len(candidates);ROTATE+=1
    signatures={}
    for cid,r in candidates[offset:]+candidates[:offset]:
        key=(cid,r['id'],r['revision']);retry,fail=RETRY.get(key,(0,0))
        if time.monotonic()<retry:continue
        if cid not in signatures:signatures[cid]=signature(bot,cid)
        sig=signatures[cid]
        if LAST.get(key)==sig:continue
        with gm.BIND_LOCK:
            if gm.target(bot,cid,r['lane'])!=r['sid'] or RUNNING:continue
            RUNNING[key]=True
        def work(cid=cid,r=r,key=key,sig=sig,fail=fail):
            from storage import BUSINESS_SCOPE
            token=BUSINESS_SCOPE.set((bot.STORE,cid,cid))
            try:
                guard=guard_for(bot,cid,r);guard()
                content_key=(*key,r['sid'])
                digest=period_digest(bot,cid,r)
                if CONTENT.get(content_key)==digest and STATUS.get(key,{}).get('url'):
                    LAST[key]=sig;RETRY.pop(key,None);return
                CONTENT.pop(content_key,None)
                url=publish(bot,cid,r['sid'],r,guard,'auto-selected')
                LAST[key]=sig;RETRY.pop(key,None);STATUS[key]={'status':'Обновлено '+datetime.now(bot.TZ).strftime('%d.%m %H:%M'),'url':url}
                if signature(bot,cid)==sig:CONTENT[content_key]=digest
            except Exception as exc:
                RETRY[key]=(time.monotonic()+gs.retry_delay(exc,fail+1),fail+1)
                STATUS[key]={'status':'Не обновлено: '+(str(exc) if isinstance(exc,gs.GoogleError) else type(exc).__name__)}
                bot.LOG.warning('Google selected report failed chat=%s mode=%s style=%s type=%s',cid,r['lane'],r['style'],type(exc).__name__)
            finally:
                BUSINESS_SCOPE.reset(token);RUNNING.pop(key,None)
        try:threading.Thread(target=work,daemon=True,name='google-selected').start()
        except Exception:RUNNING.pop(key,None);raise
        return
