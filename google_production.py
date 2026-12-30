"""Opt-in primary-owner accounting projection. No startup/network dependency.

All writes pass through a workbook- and sheet-ID-scoped allowlist. Only tabs
created atomically by this path (PROJECT metadata + regular A1 marker) qualify.
Never adopt, repair, delete, or rearrange existing human tabs.
"""
import copy
import hashlib
import json
import os
import secrets
import threading
import time
import urllib.parse
from contextvars import ContextVar
from datetime import datetime, date, timedelta
import google_sheets as gs
import google_selected as selected
from render_memory import Cache, capacity_available

ENV='GOOGLE_PRODUCTION_SHEET_URL'
KEY='google_production_v1'
META='START_PRODUCTION_REPORT_V1'
FIELDS='?fields=sheets(properties(sheetId,title,index,gridProperties(rowCount,columnCount)),developerMetadata(metadataKey,metadataValue,visibility,location),charts(chartId))'
LAST=Cache(128)
STATUS=Cache(128)
RETRY=Cache(128)
ROTATE=0
RUNNING=set()
WAKE=threading.Event()
STARTED=False
PENDING_SINCE=None
PENDING_LATEST=None
PENDING_COUNT=0
SIGNAL_LOCK=threading.Lock()
CONTENT=Cache(128)
CLOSED=Cache(128)
AUTO_SESSION=None
AUTO_SESSION_KEY=None
VISUAL_LAYOUT=Cache(64)  # hashes only; never persist financial cells
TIMING=ContextVar("production_timing", default=None)
DELTA_CELL_LIMIT=12000

def wake():
    global PENDING_SINCE,PENDING_LATEST,PENDING_COUNT
    with SIGNAL_LOCK:
        now=time.monotonic()
        if PENDING_SINCE is None:PENDING_SINCE=now
        PENDING_LATEST=now;PENDING_COUNT+=1
        WAKE.set()

def clear_idle_wake(expected):
    global PENDING_SINCE,PENDING_LATEST,PENDING_COUNT
    with SIGNAL_LOCK:
        if PENDING_LATEST==expected:
            PENDING_SINCE=None;PENDING_LATEST=None;PENDING_COUNT=0

def start(bot):
    global STARTED
    if STARTED:return
    STARTED=True
    def loop():
        # Poll remains the recovery path for lost signals and changes in date/rate.
        while not bot.MEGA.stop.is_set():
            WAKE.clear()
            schedule(bot)
            WAKE.wait(10)
    threading.Thread(target=loop,daemon=True,name='google-production-scheduler').start()

def auto_session(sid,scope):
    global AUTO_SESSION,AUTO_SESSION_KEY
    key=(sid,scope,gs.service_email())
    if AUTO_SESSION_KEY!=key or AUTO_SESSION is None:
        if AUTO_SESSION is not None:AUTO_SESSION.transport.close()
        AUTO_SESSION=gs.Client();AUTO_SESSION_KEY=key
    return AUTO_SESSION

def configured():
    raw=os.getenv(ENV,'').strip()
    if not raw:return '', 'Не задана'
    try:
        sid=gs.sheet_id(raw)
        if any(sid==gs.owner_target(n) for n in (1,2)):
            return '', 'Совпадает с обычной таблицей; нужен отдельный файл'
        return sid, 'Задана; доступ не проверен'
    except (ValueError,TypeError,gs.GoogleError):return '', 'Некорректная ссылка'

def reserved():
    # Even a valid URL that is unusable due to overlap stays reserved.
    try:return gs.sheet_id(os.getenv(ENV,''))
    except (ValueError,TypeError,gs.GoogleError):return ''

def primary(bot,uid,cid):
    return bool(bot.OWNER_ID and int(uid)==int(cid)==int(bot.OWNER_ID) and selected.allowed(bot,cid)
                and (not hasattr(bot,'business_id') or bot.business_id(cid)==cid))

def _read(db):
    row=db.execute('SELECT value FROM settings WHERE key=?',(KEY,)).fetchone()
    if not row:return {}
    try:
        cfg=json.loads(row[0])
        if not isinstance(cfg,dict) or gs.sheet_id(cfg['sid'])!=cfg['sid']:raise ValueError()
        if not isinstance(cfg['placement'],dict) or not isinstance(cfg['reports'],list) or len(cfg['reports'])>64:raise ValueError()
        for lane,pos in cfg['placement'].items():
            if lane not in ('1','2') or pos.get('position') not in ('start','end','after') or (pos['position']=='after' and (type(pos.get('anchor')) is not int or not 0<=pos['anchor']<=2147483647)):raise ValueError()
        for r in cfg['reports']:
            if selected.spec(r['lane'],r['kind'],r['start'],r['end'],r['style'])['id']!=r['id'] or type(r['enabled']) is not bool or not isinstance(r['revision'],str):raise ValueError()
        rule=cfg.get('recurring')
        if rule is not None: validate_rule(rule)
        return cfg
    except (ValueError,TypeError,KeyError,AttributeError,gs.GoogleError):raise gs.GoogleError('Повреждены настройки рабочей таблицы. Запись остановлена.') from None

def validate_rule(rule):
    if (not isinstance(rule,dict) or rule.get('kind') not in ('thu','week','weekday','month')
        or type(rule.get('enabled')) is not bool or type(rule.get('style')) is not int
        or not 0<=rule['style']<=20 or type(rule.get('week_start')) is not int
        or type(rule.get('week_end')) is not int or not 0<=rule['week_start']<=6
        or not 0<=rule['week_end']<=6 or not isinstance(rule.get('revision'),str)):
        raise ValueError('Некорректное правило периодов.')
    for k in ('first_start','completed_start'):
        if k in rule and date.fromisoformat(rule[k]).isoformat()!=rule[k]:raise ValueError('Некорректная дата периода.')
    return rule


def recurring_report(rule,day):
    from mini_app import google_report_period
    import google_menu as gm
    validate_rule(rule)
    kind,_,a,b=google_report_period(gm,{**rule,'report_day':day},day)
    report=selected.spec(2,kind,a,b,rule['style'])
    return {**report,'enabled':rule['enabled'],'revision':rule['revision'],'recurring':True}


def pending_recurring(rule,day):
    current=recurring_report(rule,day)
    first=rule.get('first_start')
    completed=rule.get('completed_start')
    if completed:
        d=date.fromisoformat(completed)
        step=timedelta(days=32-d.day) if rule['kind']=='month' else timedelta(days=7)
        start=recurring_report(rule,(d+step).isoformat())['start']
    else:start=first
    # Existing rules without a cursor begin with the current period: never
    # infer old accounting periods and unexpectedly modify historical sheets.
    if start and start<current['start']:return recurring_report(rule,start)
    return current


def recurring_public(bot,cid,rule):
    if not rule:return None
    report=recurring_report(rule,bot.today())
    return {**rule,'start':report['start'],'end':report['end'],
            **STATUS.get((report['id'],report['revision']),{'status':'Ожидает обновления'})}


def blank(sid):return {'sid':sid,'placement':{},'reports':[]}

def _write(db,cfg):
    db.execute('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(KEY,json.dumps(cfg,separators=(',',':'))))

def load(bot,cid,sid):
    with bot.tenant_rules(cid).connection(cid) as db:cfg=_read(db)
    return cfg if cfg.get('sid')==sid else blank(sid)

def position(cfg,lane):return cfg['placement'].get(str(lane),{'position':'end'})

def pause_lanes_db(db,lanes):
    try:cfg=_read(db)
    except gs.GoogleError:return
    changed=False
    for r in cfg.get('reports',[]):
        if r['lane'] in lanes and r['enabled']:
            r.update(enabled=False,revision=secrets.token_hex(12));changed=True
    rule=cfg.get('recurring')
    if 2 in lanes and rule and rule['enabled']:
        rule.update(enabled=False,revision=secrets.token_hex(12));changed=True
    if changed:_write(db,cfg)

def save(bot,cid,sid,fn):
    import google_menu as gm
    with bot.tenant_rules(cid).connection(cid) as db:
        db.execute('BEGIN IMMEDIATE')
        cfg=_read(db)
        if cfg.get('sid')!=sid:cfg=blank(sid)
        result=fn(cfg)
        if configured()[0]!=sid:raise gs.GoogleError('Рабочая таблица изменилась.')
        _write(db,cfg)
    bot.MEGA.mark_dirty(cid,'forwarding');gm.auto.wake()
    return result

def public(bot,cid,r):
    import google_menu as gm
    return {**{k:r[k] for k in ('id','lane','kind','start','end','style','enabled')},
            'target_matches':True,
            **(STATUS.get((r['id'],r['revision']),{'status':'Ожидает обновления'})
               if r['enabled'] and gm.mode_enabled(bot,cid,r['lane']) else
               {'enabled':False,'status':'Выключено'})}

def view(bot,uid,cid):
    if not primary(bot,uid,cid):return None
    sid,status=configured()
    out={'configured':bool(sid),'status':status,'placement':{},'auto_reports':[]}
    if sid:
        try:
            cfg=load(bot,cid,sid)
            out.update(url='https://docs.google.com/spreadsheets/d/'+sid+'/edit',placement={n:position(cfg,n) for n in (1,2)},auto_reports=[public(bot,cid,r) for r in cfg['reports']],recurring=recurring_public(bot,cid,cfg.get('recurring')))
        except gs.GoogleError as exc:out.update(configured=False,status=str(exc))
    return out

class ClosedPeriod(gs.GoogleError):
    def __init__(self,sid,gid):
        super().__init__('Закрытый лист защищён. Исправления — только с подтверждением владельца.')
        self.url='https://docs.google.com/spreadsheets/d/'+sid+'/edit#gid='+str(gid)


def visual_plan(req,gid):
    """A bounded layout fingerprint, not a cache of financial values.
    Only chartless, rectangular visual snapshots can use row deltas.
    If any format/layout/geometry changes, use the original full writer.
    """
    cell_ops=[r['updateCells'] for r in req if 'updateCells' in r]
    props=[r.get('addSheet',r.get('updateSheetProperties',{})).get('properties') for r in req
           if 'addSheet' in r or 'updateSheetProperties' in r]
    if len(cell_ops)!=1 or len(props)!=1 or not props[0] or any('addChart' in r or 'deleteEmbeddedObject' in r for r in req):return None
    cells=cell_ops[0];rg=cells.get('range',{});p=props[0];grid=p.get('gridProperties',{})
    h,w=rg.get('endRowIndex'),rg.get('endColumnIndex')
    if (type(h) is not int or type(w) is not int or h<=0 or w<=0 or h*w>DELTA_CELL_LIMIT
        or rg.get('sheetId')!=gid or rg.get('startRowIndex',0)!=0 or rg.get('startColumnIndex',0)!=0
        or grid.get('rowCount')!=h or grid.get('columnCount')!=w
        or cells.get('fields')!='userEnteredValue,userEnteredFormat,note'
        or len(cells.get('rows',[]))!=h or any(len(r.get('values',[]))>w for r in cells['rows'])):return None
    # The addSheet and updateSheetProperties forms encode identical desired
    # layout; index is placement on creation only, never part of row diff.
    structural=[{k:v for k,v in p.items() if k!='index'}]
    structural.extend(r for r in req if not any(x in r for x in ('addSheet','updateSheetProperties','updateCells')))
    # Cell-level colors, number formats, wrapping, etc. can depend on data.
    # Never skip a layout rebuild when any desired cell formatting changes.
    structural.append([[c.get('userEnteredFormat',{}) for c in r.get('values',[])] for r in cells['rows']])
    digest=hashlib.sha256(json.dumps(structural,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()
    return digest,h,w,cells['rows']

def cell_value_note(cell):
    return {'userEnteredValue':cell.get('userEnteredValue') or {},'note':cell.get('note') or ''}

def changed_visual_rows(gid,plan,block,marker):
    """Compare the actual remote values/notes with the desired authoritative
    report. No assumption that the previous remote cells stayed unchanged.
    Missing trailing rows/cells in a valid Google grid response mean blank.
    """
    _,h,w,wanted=plan
    if not isinstance(block,dict) or block.get('properties',{}).get('sheetId')!=gid:raise gs.GoogleError('Рабочий лист не подтверждён.')
    data=block.get('data')
    if not isinstance(data,list) or len(data)!=1:raise gs.GoogleError('Не подтверждён диапазон рабочего листа.')
    chunk=data[0];rows=chunk.get('rowData',[])
    if chunk.get('startRow',0)!=0 or chunk.get('startColumn',0)!=0 or not isinstance(rows,list) or len(rows)>h:raise gs.GoogleError('Неверный диапазон рабочего листа.')
    def row_at(rr,i):
        v=rr[i].get('values',[]) if i<len(rr) else []
        if not isinstance(v,list) or len(v)>w or any(not isinstance(x,dict) for x in v):raise gs.GoogleError('Неверные ячейки рабочего листа.')
        return [cell_value_note(v[j] if j<len(v) else {}) for j in range(w)]
    if row_at(rows,0)[0]['userEnteredValue']!={'stringValue':marker}:raise gs.GoogleError('Маркер рабочего листа не подтверждён. Запись остановлена.')
    changed=[]
    for i in range(h):
        desired=row_at(wanted,i)
        if row_at(rows,i)!=desired:
            # Empty value/note fields are cleared by the field mask.
            values=[{k:v for k,v in c.items() if v} for c in desired]
            changed.append((i,{'values':values}))
    # A big change is cheaper and safer as the original full plan.
    if len(changed)>max(3,int(h*.65)):return None,len(changed)
    patches=[]
    for i,row in changed:
        if patches and patches[-1]['updateCells']['range']['endRowIndex']==i:
            u=patches[-1]['updateCells'];u['range']['endRowIndex']=i+1;u['rows'].append(row)
        else:
            patches.append({'updateCells':{'range':{'sheetId':gid,'startRowIndex':i,'endRowIndex':i+1,
                            'startColumnIndex':0,'endColumnIndex':w},'rows':[row],'fields':'userEnteredValue,note'}})
    return patches,len(changed)


class ProductionClient(gs.Client):
    """Client used for one report only. Additional checks are intentionally
    independent of the standard Google writer and do not affect ordinary lanes."""
    SAFE=frozenset(('addSheet','updateCells','repeatCell','updateDimensionProperties','appendDimension','deleteDimension','insertDimension','updateSheetProperties','clearBasicFilter','setBasicFilter','addChart','deleteEmbeddedObject','mergeCells','unmergeCells','updateBorders'))
    def __init__(self,sid,scope,guard,placement,session=None):
        super().__init__();self.sid=sid;self.scope=scope;self.guard=guard
        self.session=session;self._initial_tabs=None
        self.placement=placement;self.kind=None;self.gid=None;self.title=None;self.protect_closed=False
        self.visual_auto=False;self.last_visual_write=None
    def raw(self,sid,suffix='',body=None):
        t=TIMING.get();start=time.monotonic()
        try:return self.session.call(sid,suffix,body) if self.session is not None else super().call(sid,suffix,body)
        finally:
            if t is not None:
                phase='write' if suffix==':batchUpdate' else 'read'
                t[phase+'_ms']+=1000*(time.monotonic()-start)
                t[phase+'_calls']+=1
    def meta(self):
        return self.raw(self.sid,FIELDS).get('sheets',[])
    def tag(self,gid):
        return hashlib.sha256(f'{self.sid}:{self.scope}:{self.kind}:{gid}'.encode()).hexdigest()
    def owned(self,x):
        gid=x['properties']['sheetId']
        matches=[m for m in x.get('developerMetadata',[]) if m.get('metadataKey')==META and m.get('metadataValue')==self.tag(gid) and m.get('visibility')=='PROJECT' and m.get('location',{}).get('sheetId')==gid]
        return len(matches)==1
    def marker(self):
        return 'Pereprava managed v1 '+hashlib.sha256(f'{self.sid}:{self.scope}:{self.kind}'.encode()).hexdigest()[:24]
    def verify_marker(self,gid):
        import google_live as live
        marker=self.marker()
        block=self.grid_read(self.sid,gid,[{'startRowIndex':0,'endRowIndex':1,'startColumnIndex':0,'endColumnIndex':1}])
        if not block or live.grid_cell(block,0,0)!=marker:raise gs.GoogleError('Маркер рабочего листа не подтверждён. Запись остановлена.')
    def resolve_production(self,sid,scope,kind,title,legacy,properties,gid=None):
        if sid!=self.sid or scope!=self.scope or self.kind is not None:raise gs.GoogleError('Неверный контур рабочего отчёта.')
        self.guard();self.kind=kind;self.title=title
        tabs=self._initial_tabs if self._initial_tabs is not None else self.meta()
        self._initial_tabs=None
        owned=[x for x in tabs if self.owned(x)]
        if len(owned)>1:raise gs.GoogleError('Найдены дубли рабочего листа. Запись остановлена.')
        if gid is not None and any(x['properties']['sheetId']==gid and not self.owned(x) for x in tabs):
            raise gs.GoogleError('Привязанный рабочий лист больше не подтверждён.')
        if any(x['properties']['title']==title and not self.owned(x) for x in tabs):
            raise gs.GoogleError('Имя занято существующим листом бухгалтерии. Запись остановлена.')
        if owned:
            p=owned[0]['properties'];self.gid=p['sheetId']
            # Auto visual writer reads no other sheet cells before batchUpdate.
            # The mandatory fresh marker check occurs just before that write.
            # Closed/manual/native paths retain their original two checks.
            if not self.visual_auto or self.protect_closed:self.verify_marker(self.gid)
            if self.protect_closed:raise ClosedPeriod(self.sid,self.gid)
            return p
        return None
    @staticmethod
    def sheet_ids(obj):
        if isinstance(obj,dict):
            for k,v in obj.items():
                if k=='sheetId':yield v
                else:yield from ProductionClient.sheet_ids(v)
        elif isinstance(obj,list):
            for v in obj:yield from ProductionClient.sheet_ids(v)
    def call(self,sid,suffix='',body=None):
        if sid!=self.sid:raise gs.GoogleError('Запрещено обращаться к другой таблице.')
        if body is None or suffix.startswith(':getByDataFilter?'):
            # Read API only (grid filter is a POST).
            if body is not None and set(body)!= {'dataFilters'}:raise gs.GoogleError('Недопустимое чтение.')
            # The visual and mode-1 builders ask for sheet metadata just before
            # resolving ownership. Fetch the superset once, not twice. The
            # subsequent pre-WRITE metadata + A1 checks remain fresh.
            if self.kind is None and body is None and suffix in (
                '?fields=sheets(properties(sheetId,title,gridProperties(rowCount,columnCount)),charts(chartId))',
                '?fields=sheets(properties(sheetId,title,gridProperties(rowCount,columnCount)))'):
                tabs=self.meta();self._initial_tabs=tabs
                return {'sheets':tabs}
            return self.raw(sid,suffix,body)
        if suffix!=':batchUpdate' or self.kind is None:raise gs.GoogleError('Недопустимая запись рабочей таблицы.')
        self.guard()
        tabs=self.meta();req=copy.deepcopy(body.get('requests',[]))
        adds=[r['addSheet']['properties'] for r in req if 'addSheet' in r]
        new=self.gid is None
        if new:
            if len(adds)!=1 or any(self.owned(x) for x in tabs):raise gs.GoogleError('Рабочий лист уже существует; повторите проверку.')
            gid=adds[0].get('sheetId')
            if type(gid) is not int or adds[0].get('title')!=self.title or any(x['properties']['sheetId']==gid or x['properties']['title']==self.title for x in tabs):
                raise gs.GoogleError('Конфликт имени или ID рабочего листа.')
            p=self.placement
            if p['position']=='start':adds[0]['index']=0
            elif p['position']=='after':
                anchor=next((x['properties'] for x in tabs if x['properties']['sheetId']==p['anchor']),None)
                if anchor is None:raise gs.GoogleError('Лист-ориентир удалён. Выберите новое расположение.')
                adds[0]['index']=anchor['index']+1
            else:adds[0].pop('index',None)
            chart_ids=set()
        else:
            gid=self.gid
            owned=[x for x in tabs if self.owned(x)]
            tab=owned[0] if len(owned)==1 and owned[0]['properties']['sheetId']==gid else None
            if not tab or adds:raise gs.GoogleError('Принадлежность рабочего листа утрачена.')
            if not self.visual_auto:self.verify_marker(gid)
            chart_ids={c['chartId'] for c in tab.get('charts',[])}
        for r in req:
            if not isinstance(r,dict) or len(r)!=1:raise gs.GoogleError('Недопустимый запрос.')
            op,data=next(iter(r.items()))
            if op not in self.SAFE:raise gs.GoogleError('Запрещённый тип изменения рабочей таблицы.')
            refs=list(self.sheet_ids(data))
            if op=='deleteEmbeddedObject':
                if data.get('objectId') not in chart_ids:raise gs.GoogleError('Объект не принадлежит рабочему листу.')
            elif not refs or any(type(x) is not int or x!=gid for x in refs):
                raise gs.GoogleError('Изменение другого листа запрещено.')
            if op=='updateSheetProperties' and (set(data.get('properties',{})) - {'sheetId','title','gridProperties'} or 'index' in data.get('fields','') or data.get('fields')=='*'):
                raise gs.GoogleError('Перемещение листа запрещено.')
            if op=='addChart' and data.get('chart',{}).get('position',{}).get('newSheet'):raise gs.GoogleError('Отдельный лист диаграммы запрещён.')
        layout_key=(self.sid,self.scope,self.kind,gid)
        original_count=len(req);plan=visual_plan(req,gid) if self.visual_auto else None
        prior=VISUAL_LAYOUT.pop(layout_key,None)  # invalidate before any write, including unknown response
        delta=False;changed=None;marker_checked=False
        if self.visual_auto and not new:
            if plan and prior==plan[0] and not chart_ids:
                _,h,w,_=plan;dims=tab['properties'].get('gridProperties',{})
                if (dims.get('rowCount'),dims.get('columnCount'))==(h,w):
                    fields='sheets(properties(sheetId),data(startRow,startColumn,rowData(values(userEnteredValue,note))))'
                    filters={'dataFilters':[{'gridRange':{'sheetId':gid,'startRowIndex':0,'endRowIndex':h,'startColumnIndex':0,'endColumnIndex':w}}]}
                    try:
                        out=self.raw(sid,':getByDataFilter?fields='+urllib.parse.quote(fields,safe=''),filters)
                    except gs.GoogleError as exc:
                        if exc.reason!='GRID_TOO_LARGE':raise
                    else:
                        matches=[x for x in out.get('sheets',[]) if x.get('properties',{}).get('sheetId')==gid]
                        if len(matches)!=1:raise gs.GoogleError('Рабочий лист не подтверждён.')
                        patch,changed=changed_visual_rows(gid,plan,matches[0],self.marker());marker_checked=True
                        if patch is not None:req=patch;delta=True
            if not marker_checked:self.verify_marker(gid)
        if new:
            req.append({'createDeveloperMetadata':{'developerMetadata':{'metadataKey':META,'metadataValue':self.tag(gid),'visibility':'PROJECT','location':{'sheetId':gid}}}})
        self.guard()
        # Actual Google response count, never manufacture successful replies.
        reply=self.raw(sid,suffix,{'requests':req}) if req else {'replies':[]}
        if len(reply.get('replies',[]))!=len(req):raise gs.GoogleError('Google не подтвердил обновление рабочего листа.')
        if new:
            self.gid=gid
            self.verify_marker(gid)
            reply={**reply,'replies':reply['replies'][:-1]}
        if self.visual_auto:
            actual=len(req)-int(new)
            self.last_visual_write={'sent':actual,'planned':original_count,'delta':delta,'changed_rows':changed}
            if plan:VISUAL_LAYOUT[layout_key]=plan[0]
            timing=TIMING.get()
            if timing is not None:timing.update(self.last_visual_write)
            gs.LOG.info('GOOGLE production visual mode=%s requests=%d planned=%d changed_rows=%s',
                        'delta' if delta else 'full',actual,original_count,changed if changed is not None else 'n/a')
        return reply

def guard_for(bot,cid,sid,lane,record=None):
    import google_menu as gm
    from mini_app import module_permissions,restore_scope_busy
    def guard():
        if not primary(bot,cid,cid) or configured()[0]!=sid or not gm.mode_enabled(bot,cid,lane) or not module_permissions(bot,cid,cid)['google_report']:
            raise gs.GoogleError('Рабочая таблица или разрешения изменились.')
        if hasattr(bot,'BOOT_READY') and not bot.BOOT_READY.is_set():raise gs.GoogleError('Сервисные работы.')
        if restore_scope_busy(bot,cid):raise gs.GoogleError('Сервисные работы.')
        if record:
            cfg=load(bot,cid,sid)
            if record.get('recurring'):
                rule=cfg.get('recurring')
                now=pending_recurring(rule,bot.today()) if rule else None
            else:now=next((r for r in cfg['reports'] if r['id']==record['id']),None)
            if not now or not now['enabled'] or now['revision']!=record['revision'] or now['id']!=record['id']:raise gs.GoogleError('Автообновление выключено или изменено.')
    return guard

def publish(bot,cid,sid,s,record=None,*,confirm_closed=False):
    import google_menu as gm
    guard=guard_for(bot,cid,sid,s['lane'],record);guard()
    gm.assert_unclaimed(bot,cid,sid,allow_production=True)
    with bot.tenant_rules(cid).connection(cid) as db:
        cfg=_read(db)
    if cfg.get('sid')!=sid:save(bot,cid,sid,lambda c:None)
    scope=gm.auto.scope_for(bot,cid)
    client=ProductionClient(sid,scope,guard,position(load(bot,cid,sid),s['lane']),
                            session=auto_session(sid,scope) if record is not None else None)
    closed=s['kind']!='all' and s['end']<bot.today()
    client.protect_closed=closed and (record is not None or not confirm_closed)
    client.visual_auto=bool(record is not None and not closed and s['lane']==2 and s['style'])
    url=selected.publish(bot,cid,sid,s,guard,'production-auto' if record else 'production-manual',client=client,scope=scope)
    if closed and record is None and confirm_closed:
        def note(cfg):
            history=cfg.setdefault('closed_corrections',[])
            history.append({'id':s['id'],'at':datetime.now(bot.TZ).isoformat(),'actor':cid})
            del history[:-100]
        save(bot,cid,sid,note)
        bot.LOG.info('GOOGLE production closed period owner-confirmed chat=%s period=%s..%s',cid,s['start'],s['end'])
    return url

def api(bot,uid,cid,action,p):
    import google_menu as gm
    import mini_app as ma
    if not primary(bot,uid,cid):raise PermissionError('Рабочая таблица доступна только основному владельцу в собственном кабинете.')
    sid,_=configured()
    if not sid:raise ValueError('Рабочая таблица не задана или ссылка некорректна.')
    lane=ma._integer(p.get('lane',1 if action=='google_report' else 2),1,2)
    try:
        if action=='google_check':
            gm.assert_unclaimed(bot,cid,sid,allow_production=True)
            gs.Client().metadata(sid)
            return {'notice':'Чтение рабочей таблицы подтверждено. Запись не проверялась.'}
        if action=='google_sheet_tabs':
            gm.assert_unclaimed(bot,cid,sid,allow_production=True)
            return {'tabs':gm.sheet_tabs(gs.Client(),sid)}
        if action=='google_placement_set':
            pos=p.get('position')
            if pos not in ('start','end','after'):raise ValueError('Неверное расположение.')
            cfg={'position':pos}
            if pos=='after':
                anchor=ma._integer(p.get('anchor'),0,2147483647)
                if not any(x['id']==anchor for x in gm.sheet_tabs(gs.Client(),sid)):raise ValueError('Лист не найден.')
                cfg['anchor']=anchor
            save(bot,cid,sid,lambda c:c['placement'].update({str(lane):cfg}))
            return {'notice':'Расположение новых рабочих листов сохранено.'}
        if action=='google_auto_selected' and p.get('recurring') is True:
            if lane!=2 or type(p.get('enabled')) is not bool:raise ValueError('Неверное правило периодов.')
            enabled=p['enabled']
            if enabled:
                guard_for(bot,cid,sid,2)()
                gm.assert_unclaimed(bot,cid,sid,allow_production=True)
                rule=validate_rule({'enabled':True,'kind':p.get('kind'),'style':p.get('style'),
                                    'week_start':p.get('week_start',0),'week_end':p.get('week_end',6),
                                    'revision':secrets.token_hex(12)})
                rule['first_start']=recurring_report(rule,bot.today())['start']
            else:rule=None
            def change_rule(cfg):
                old=cfg.get('recurring')
                if rule is None:
                    if old:old.update(enabled=False,revision=secrets.token_hex(12))
                    return old
                cfg['recurring']=rule
                return rule
            rule=save(bot,cid,sid,change_rule)
            return {'notice':'Создание следующих периодов '+('включено.' if enabled else 'выключено.'),
                    'recurring':recurring_public(bot,cid,rule)}
        if action=='google_auto_selected':
            enabled=p.get('enabled')
            if type(enabled) is not bool:raise ValueError('Неверное состояние.')
            ident=p.get('id')
            if enabled or not isinstance(ident,str):
                kind,_,a,b=ma.google_report_period(gm,p,bot.today())
                s=selected.spec(lane,kind,a,b,ma._integer(p.get('style',0),0,20) if lane==2 else 0);ident=s['id']
            else:s=None
            if enabled:
                guard_for(bot,cid,sid,lane)()
                gm.assert_unclaimed(bot,cid,sid,allow_production=True)
            def change(cfg):
                rows=cfg['reports'];old=next((r for r in rows if r['id']==ident),None)
                if not enabled and not old:return None
                if enabled and sum(r['enabled'] for r in rows if r is not old)>=20:raise ValueError('Максимум 20 автоотчётов.')
                if not old and len(rows)>=64:raise ValueError('Лимит сохранённых рабочих отчётов.')
                r={**(s if s else old),'enabled':enabled,'revision':secrets.token_hex(12)}
                cfg['reports']=[x for x in rows if x is not old]+[r]
                return r
            r=save(bot,cid,sid,change)
            return {'notice':'Автообновление рабочей таблицы '+('включено.' if enabled else 'выключено.'),'auto_report':public(bot,cid,r) if r else None}
        if action not in ('google_report','google_period'):raise ValueError('Недопустимое действие рабочей таблицы.')
        lane=1 if action=='google_report' else 2
        kind,_,a,b=ma.google_report_period(gm,p,bot.today())
        s=selected.spec(lane,kind,a,b,ma._integer(p.get('style',0),0,20) if lane==2 else 0)
        if not capacity_available():raise gs.GoogleError('Сервис занят; повторите позже.')
        url=ma.google_inline_job(bot,cid,lambda:publish(bot,cid,sid,s,confirm_closed=p.get('confirm_closed') is True))
        return {'notice':'Рабочий отчёт обновлён.','url':url}
    except gs.GoogleError as exc:raise ValueError(str(exc)) from None

def schedule(bot):
    global ROTATE,PENDING_SINCE,PENDING_LATEST,PENDING_COUNT
    import google_menu as gm
    cid=bot.OWNER_ID;sid,_=configured()
    if not sid or not cid or RUNNING or not capacity_available():return
    try:
        from mini_app import restore_scope_busy
        if not primary(bot,cid,cid) or cid in gm.PERIOD_JOBS or restore_scope_busy(bot,cid):return
        if hasattr(bot,'BOOT_READY') and not bot.BOOT_READY.is_set():return
        with SIGNAL_LOCK:observed_signal=PENDING_LATEST
        cfg=load(bot,cid,sid)
        rows=[r for r in cfg['reports'] if r['enabled'] and gm.mode_enabled(bot,cid,r['lane'])]
        rule=cfg.get('recurring')
        if rule and rule['enabled'] and gm.mode_enabled(bot,cid,2):
            current=pending_recurring(rule,bot.today())
            duplicates=[r for r in rows if r['id']==current['id']]
            current={**current,'duplicates':duplicates}
            rows=[r for r in rows if r['id']!=current['id']]
            rows.insert(0,current)
        # Once verified, a closed fixed period is skipped before digest/SQL work.
        today=bot.today()
        rows=[r for r in rows if not (r['kind']!='all' and r['end']<today and CLOSED.get((sid,cid,r['id'],r['revision'])))]
        if not rows:clear_idle_wake(observed_signal);return
        waiting_retry=False
        sig=selected.signature(bot,cid);offset=ROTATE%len(rows);ROTATE+=1
        ordered=rows[offset:]+rows[:offset]
        if ROTATE%4:
            # Active recurring/current report first; every fourth pass retains
            # round-robin fairness, including historical catch-up and mode 1.
            ordered.sort(key=lambda r:0 if r['start']<=today<=r['end'] and r.get('recurring') else
                         1 if r['start']<=today<=r['end'] else 2)
        for r in ordered:
            key=(r['id'],r['revision']);retry,fail=RETRY.get(key,(0,0))
            content_key=(sid,cid,*key)
            closed=r['kind']!='all' and r['end']<bot.today()
            # A verified closed period is immutable for background work.
            # Recheck once per process/revision, not every five minutes.
            # A recurring rule still advances its catch-up cursor separately.
            if closed and CLOSED.get(content_key):continue
            if LAST.get(key)==sig and not closed:
                for duplicate in r.get('duplicates',[]):
                    k=(duplicate['id'],duplicate['revision']);LAST[k]=sig
                    if STATUS.get(key):STATUS[k]=STATUS.get(key)
                continue
            if time.monotonic()<retry:waiting_retry=True;continue
            token=object()
            with gm.BIND_LOCK:
                if cid in gm.PERIOD_JOBS or RUNNING:return
                gm.PERIOD_JOBS[cid]=token;RUNNING.add(key)
            with SIGNAL_LOCK:
                queued=PENDING_SINCE;latest_signal=PENDING_LATEST;signal_count=PENDING_COUNT
                PENDING_SINCE=None;PENDING_LATEST=None;PENDING_COUNT=0
            begun=time.monotonic()
            def work():
                from storage import BUSINESS_SCOPE
                scope_token=BUSINESS_SCOPE.set((bot.STORE,cid,cid))
                tm={'read_ms':0.0,'write_ms':0.0,'read_calls':0,'write_calls':0}
                timing_token=TIMING.set(tm)
                outcome='failed';digest_ms=0.0;publish_ms=0.0
                try:
                    protected=False
                    guard_for(bot,cid,sid,r['lane'],r)()
                    ts=time.monotonic();digest=selected.period_digest(bot,cid,r);digest_ms=(time.monotonic()-ts)*1000
                    if not closed and CONTENT.get(content_key)==digest and STATUS.get(key,{}).get('url'):
                        LAST[key]=sig;RETRY.pop(key,None);outcome='unchanged'
                        bot.LOG.info('GOOGLE production unchanged mode=%s period=%s..%s',r['lane'],r['start'],r['end'])
                        return
                    CONTENT.pop(content_key,None)
                    ts=time.monotonic()
                    try:url=publish(bot,cid,sid,r,r)
                    except ClosedPeriod as exc:
                        # A verified existing closed tab is not a missing period.
                        # Move the recurring cursor onward without writing it.
                        url=exc.url;protected=True
                        # Cache only after the recurring cursor is advanced.
                    finally:publish_ms=(time.monotonic()-ts)*1000
                    if r.get('recurring'):
                        def advance(cfg):
                            rule=cfg.get('recurring')
                            if rule and rule['enabled'] and rule['revision']==r['revision'] and pending_recurring(rule,bot.today())['id']==r['id'] and rule.get('completed_start','')<r['start']:
                                rule['completed_start']=r['start']
                        # Persist the cursor only after the protected Google write.
                        if load(bot,cid,sid).get('recurring',{}).get('completed_start','')<r['start']:
                            save(bot,cid,sid,advance)
                    if closed:CLOSED[content_key]=True
                    status={'status':'Закрытый лист защищён; ручное исправление с подтверждением' if closed else 'Обновлено '+datetime.now(bot.TZ).strftime('%d.%m %H:%M'),'url':url}
                    LAST[key]=sig;RETRY.pop(key,None);STATUS[key]=status
                    if not closed and selected.signature(bot,cid)==sig:CONTENT[content_key]=digest
                    outcome='closed' if protected else 'confirmed'
                    bot.LOG.info('GOOGLE production complete mode=%s period=%s..%s result=%s wake_age_ms_est=%s worker_ms=%.1f',r['lane'],r['start'],r['end'],outcome,round((begun-latest_signal)*1000) if latest_signal is not None else 'n/a',(time.monotonic()-begun)*1000)
                    for duplicate in r.get('duplicates',[]):
                        k=(duplicate['id'],duplicate['revision']);LAST[k]=sig;RETRY.pop(k,None);STATUS[k]=status
                        if closed:CLOSED[(sid,cid,*k)]=True
                except Exception as exc:
                    RETRY[key]=(time.monotonic()+gs.retry_delay(exc,fail+1),fail+1)
                    STATUS[key]={'status':'Не обновлено: '+(str(exc) if isinstance(exc,gs.GoogleError) else type(exc).__name__)}
                    bot.LOG.warning('GOOGLE production report failed mode=%s type=%s',r['lane'],type(exc).__name__)
                finally:
                    total=(time.monotonic()-begun)*1000
                    local_ms=max(0,total-tm['read_ms']-tm['write_ms'])
                    oldest_ms=max(0,(begun-queued)*1000) if queued is not None else None
                    latest_ms=max(0,(begun-latest_signal)*1000) if latest_signal is not None else None
                    for stage,val in (('wake_oldest_est',oldest_ms),('wake_latest_est',latest_ms),
                                      ('digest',digest_ms),('local_worker',local_ms),('api_read',tm['read_ms']),
                                      ('api_write',tm['write_ms']),('worker_total',total)):
                        if val is not None:gs.record_latency('production:'+stage,val)
                    bot.LOG.info('GOOGLE production timing result=%s signals=%d wake_oldest_ms_est=%s wake_latest_ms_est=%s digest_ms=%.1f local_worker_ms=%.1f publish_ms=%.1f api_read_ms=%.1f api_write_ms=%.1f api_reads=%d api_writes=%d total_ms=%.1f',
                         outcome,signal_count,round(oldest_ms) if oldest_ms is not None else 'n/a',
                         round(latest_ms) if latest_ms is not None else 'n/a',digest_ms,local_ms,publish_ms,
                         tm['read_ms'],tm['write_ms'],tm['read_calls'],tm['write_calls'],total)
                    TIMING.reset(timing_token)
                    BUSINESS_SCOPE.reset(scope_token);RUNNING.discard(key)
                    if gm.PERIOD_JOBS.get(cid) is token:gm.PERIOD_JOBS.pop(cid,None)
                    # Drain the next eligible report immediately; no ten-second
                    # gap between reports. Backoff still applies on failures.
                    WAKE.set()
            try:threading.Thread(target=work,daemon=True,name='google-production').start()
            except Exception:
                RUNNING.discard(key);gm.PERIOD_JOBS.pop(cid,None);raise
            return
        if not waiting_retry:clear_idle_wake(observed_signal)
    except Exception as exc:
        bot.LOG.warning('GOOGLE production scheduling skipped type=%s',type(exc).__name__)
