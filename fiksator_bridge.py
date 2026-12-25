"""Optional Fiksator connector. Durable MEGA inbox, not an in-memory task queue.

Only opted-in messages are projected. Telegram acknowledges them after confirmed
cloud inbox upload; independent worker deletes after confirmed collector write.
The existing finance MEGA snapshots/journal format is untouched.
"""
import hashlib, json, logging, os, re, subprocess, tempfile, threading, time, urllib.request
from pathlib import Path
from fiksator_extract import AUTO, CATEGORIES, project

URL=os.getenv('FIKSATOR_URL','').rstrip('/')
KEY=os.getenv('FIKSATOR_KEY','')
LOG=logging.getLogger('fiksator.bridge')
_WAKE=threading.Event()
_LOCK=threading.Lock()
_STARTED=False
_CURSOR=0
NAME=re.compile(r'^[0-9a-f]{64}\.json$')
def selected_categories(cfg):
    try:cats=json.loads(cfg['mini_fiksator_categories'])
    except (ValueError,TypeError,KeyError):return []
    return [k for k in AUTO if k in cats] if isinstance(cats,list) else []
def configured():return URL.startswith('https://') and len(KEY)>=32
def enable_bot_sources(bot):
    # Official Telegram Bot API setting. Do not change Group Privacy Mode:
    # admins or already privacy-disabled receiving bots can see ordinary posts.
    if not configured():return False
    try:
        result=bot.TG.call('setMySettings',{'can_communicate_with_bots':True},timeout=8)
        if result is not True:raise RuntimeError('Telegram did not confirm setting')
        LOG.info('FIKSATOR bot-to-bot communication enabled')
        return True
    except Exception as exc:
        LOG.warning('FIKSATOR bot-to-bot setting not confirmed; check BotFather type=%s',type(exc).__name__)
        return False

def canonical(p):return json.dumps(p,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
def name_for(raw):return hashlib.sha256(raw).hexdigest()+'.json'
def request(body):
    if not configured():raise RuntimeError('Фиксатор не подключён.')
    raw=canonical(body)
    req=urllib.request.Request(URL+'/v1/fiksator',data=raw,headers={'Content-Type':'application/json','Authorization':'Bearer '+KEY},method='POST')
    try:
        with urllib.request.urlopen(req,timeout=15) as response:r=json.load(response)
    except Exception:raise RuntimeError('Фиксатор временно недоступен. Повторите позже.') from None
    if not isinstance(r,dict) or r.get('ok') is not True:raise RuntimeError('Фиксатор не подтвердил запрос.')
    return r
def root(bot):
    # Same credentialed transport, independent subdirectory outside finance_2_6.
    mega=bot.MEGA
    if not mega.enabled or not mega.remote_dir or mega._rclone_env is None:raise RuntimeError('MEGA inbox not available')
    return 'finance24:'+mega.remote_dir+'/fiksator_outbox_v1'
def run(bot,*args,**kw):
    m=bot.MEGA
    return m._run_rclone([m.rclone,*args],env=m._rclone_env,check=True,timeout=min(30,m.timeout),**kw)
def enqueue(bot,body):
    raw=canonical(body)
    if len(raw)>100_000:raise ValueError('Fiksator event too large')
    name=name_for(raw)
    with tempfile.TemporaryDirectory(prefix='fiksator_outbox_') as tmp:
        p=Path(tmp)/name;p.write_bytes(raw)
        # The filename is the content hash. Repeated Telegram delivery writes
        # the very same object. No deletion before confirmed remote import.
        run(bot,'copyto',str(p),root(bot)+'/'+name,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    _WAKE.set()
    LOG.info('FIKSATOR inbox confirmed')
    return name
def drain(bot):
    import mini_app
    global _CURSOR
    prefix=root(bot);run(bot,'mkdir',prefix,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    listed=run(bot,'lsf','--files-only','--max-depth','1',prefix,capture_output=True,text=True).stdout
    names=listed.splitlines()
    if len(names)!=len(set(names)):raise RuntimeError('Fiksator inbox duplicate objects')
    done=0
    # Rotate through the durable inbox so a paused cabinet cannot block others.
    names=sorted(names);start=_CURSOR%max(1,len(names));batch=(names[start:]+names[:start])[:50]
    _CURSOR=(start+len(batch))%max(1,len(names))
    for name in batch:
        if not NAME.fullmatch(name):continue
        raw=run(bot,'cat',prefix+'/'+name,capture_output=True).stdout
        if len(raw)>100_000 or name_for(raw)!=name:raise RuntimeError('Fiksator inbox hash mismatch')
        p=json.loads(raw)
        # Accepted records remain durable, but do not reach the collector while
        # that source is switched off. Do not create new records in its pause.
        source=int(p['record']['source_chat'])
        if not mini_app.feature_enabled(bot,source,'fiksator'):continue
        if mini_app.scope_id(bot,source)!=p['chat'] or mini_app.restore_scope_busy(bot,source):continue
        cfg=mini_app.module_values(bot,source)
        if p.get('queue_generation','0')!=cfg.get('mini_fiksator_queue_generation','0') and cfg.get('mini_fiksator_queue_resume','0')!='1':continue
        if p.get('bot_source') and cfg.get('mini_fiksator_bot_to_bot')!='1':continue
        r=request(p)
        if r.get('confirmed') is not True or r.get('delivery_id')!=name[:-5] or not NAME.fullmatch(str(r.get('event',''))):raise RuntimeError('Fiksator import not confirmed')
        run(bot,'deletefile',prefix+'/'+name,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
        done+=1
    return done
def start(bot):
    global _STARTED
    if not configured():return
    with _LOCK:
        if _STARTED:return
        _STARTED=True
    def loop():
        delay=5
        while not bot.MEGA.stop.is_set():
            _WAKE.wait(delay);_WAKE.clear()
            try:
                count=drain(bot);delay=1 if count>=50 else 20
                if count:LOG.info('FIKSATOR inbox delivered count=%s',count)
            except Exception as ex:
                LOG.warning('FIKSATOR inbox retry type=%s',type(ex).__name__);delay=min(60,max(5,delay*2))
    threading.Thread(target=loop,daemon=True,name='fiksator-inbox').start()

def capture(bot,update):
    # When the module is disconnected nothing changes on the existing path.
    if not configured():return False
    import mini_app
    msg=update.get('message') or update.get('channel_post') or update.get('edited_message') or update.get('edited_channel_post')
    if not isinstance(msg,dict):return False
    edited='edited_message' in update or 'edited_channel_post' in update
    chat=msg.get('chat') or {};cid=chat.get('id');sender=msg.get('from') or {};uid=sender.get('id')
    if type(cid) is not int or chat.get('type') not in ('private','group','supergroup'):return False
    is_bot=sender.get('is_bot') is True
    # External bots are passive data sources in enabled groups only. The
    # receiver's own posts, private bot dialogs, and bot-origin controls are
    # never accepted as a new user or a management command.
    if bot._own_bot_post(msg) or (chat['type']=='private' and (is_bot or uid!=cid)):return False
    text=str(msg.get('text') or '').strip()
    manual=not is_bot and not edited and re.fullmatch(r'/fix_save(?:@[A-Za-z0-9_]+)?',text) is not None and not msg.get('forward_origin')
    if manual and '@' in text and text.rsplit('@',1)[1].lower()!=bot._bot_username().lower():return False
    if not is_bot and text.startswith('/') and not edited and not manual and not msg.get('forward_origin'):return False
    original=msg.get('reply_to_message') if manual else msg
    if not isinstance(original,dict):return False
    # Cheap classification first: unrelated plain-number finance updates have
    # no extra SQL or remote request. Edits may remove previous classifications.
    candidate=project(original,edited=edited,manual=manual)
    if candidate is None:return False
    if cid<0 and cid in bot.system_routes()._disabled():return False
    # Only an already-authorized, opted-in cabinet, never create group routes.
    if not bot.chat_rules(cid) or not mini_app.feature_enabled(bot,cid,'fiksator'):return False
    if mini_app.restore_scope_busy(bot,cid):raise RuntimeError('Fiksator scope restoring')
    if manual and (type(uid) is not int or mini_app.access_role(bot,uid,cid) not in ('owner','admin')):return False
    scope=mini_app.scope_id(bot,cid)
    cfg=mini_app.module_values(bot,cid)
    if is_bot and cfg['mini_fiksator_bot_to_bot']!='1':return False
    try:allowed=json.loads(cfg['mini_fiksator_categories'])
    except (ValueError,TypeError):allowed=[]
    if not isinstance(allowed,list):allowed=[]
    record=project(original,[k for k in AUTO if k in allowed],edited=edited,manual=manual)
    if record is None or record['source_chat']!=cid:return False
    update_id=update.get('update_id')
    if type(update_id) is not int or update_id<0:raise ValueError('Invalid Telegram update id')
    enqueue(bot,{'action':'capture','chat':scope,'record':record,'update_id':update_id,'queue_generation':cfg.get('mini_fiksator_queue_generation','0'),'bot_source':is_bot})
    if is_bot:LOG.info('FIKSATOR bot source confirmed chat=%s message=%s edited=%s',cid,record['message_id'],edited)
    if manual:
        bot.safe_call('sendMessage',{'chat_id':cid,'text':'📌 Фиксатор: сообщение сохранено в очереди MEGA.'})
    return manual

def api(bot,uid,cid,p,role):
    import mini_app
    if role not in ('owner','admin'):raise PermissionError('Нет доступа к фиксациям.')
    scope=mini_app.scope_id(bot,cid);action=p['action']
    if action=='fiksator_queue_resume':
        mini_app.require_directive_settings(bot,uid,cid)
        mini_app.require_unlocked(bot,uid,cid)
        if not mini_app.feature_enabled(bot,cid,'fiksator'):raise PermissionError('Фиксатор выключен.')
        cfg=mini_app.module_values(bot,cid)
        if p.get('generation')!=cfg.get('mini_fiksator_queue_generation','0'):raise ValueError('Настройки изменились; обновите экран.')
        rules=bot.chat_rules(scope)
        rules.set_setting(scope,'mini_fiksator_queue_resume','1')
        bot.MEGA.mark_dirty(scope,'forwarding')
        if getattr(bot.MEGA,'enabled',False) and not bot.forwarding_confirm(scope,'forwarding'):raise RuntimeError('Сохранение ещё не подтверждено.')
        _WAKE.set()
        return {'notice':'Ранее принятые записи разрешено обработать.'}
    if action=='fiksator_bot_to_bot_set':
        mini_app.require_directive_settings(bot,uid,cid)
        mini_app.require_unlocked(bot,uid,cid)
        enabled=p.get('enabled')
        if type(enabled) is not bool:raise ValueError('Неверный переключатель.')
        if not mini_app.feature_enabled(bot,cid,'fiksator'):raise PermissionError('Фиксатор выключен или недоступен.')
        rules=bot.chat_rules(scope)
        if not rules:raise PermissionError('Нет доступа.')
        rules.set_setting(scope,'mini_fiksator_bot_to_bot','1' if enabled else '0')
        bot.MEGA.mark_dirty(scope,'forwarding')
        if getattr(bot.MEGA,'enabled',False) and not bot.forwarding_confirm(scope,'forwarding'):raise RuntimeError('Настройка изменена, но сохранение ещё не подтверждено. Повторите позже.')
        return {'notice':'Bot-to-Bot '+('включён.' if enabled else 'выключен.'),'permissions':mini_app.module_permissions(bot,uid,cid,role)}
    if action=='fiksator_categories':
        mini_app.require_directive_settings(bot,uid,cid)
        mini_app.require_unlocked(bot,uid,cid)
        cats=p.get('categories')
        if not isinstance(cats,list) or any(not isinstance(k,str) or k not in AUTO for k in cats) or len(cats)!=len(set(cats)):raise ValueError('Неверные категории.')
        rules=bot.chat_rules(scope)
        if not rules:raise PermissionError('Нет доступа.')
        rules.set_setting(scope,'mini_fiksator_categories',json.dumps(cats,separators=(',',':')))
        bot.MEGA.mark_dirty(scope,'forwarding')
        return {'notice':'Категории сохранены.'}
    if action=='fiksator_list':
        data=request({'action':'list','chat':scope,'category':p.get('category',''),'month':p.get('month',''),'query':p.get('query',''),'page':p.get('page',0),'hidden':p.get('hidden',False)})
        if not mini_app.feature_enabled(bot,cid,'fiksator') or mini_app.scope_id(bot,cid)!=scope or mini_app.access_role(bot,uid,cid) not in ('owner','admin'):raise PermissionError('Доступ изменился.')
        cfg=mini_app.module_values(bot,cid)
        data['categories']=selected_categories(cfg)
        generation=cfg.get('mini_fiksator_queue_generation','0')
        data['queue_generation']=generation
        data['queue_held']=generation!='0' and cfg.get('mini_fiksator_queue_resume','0')!='1'
        perms=mini_app.module_permissions(bot,uid,cid,role)
        data['settings_editable']=perms['settings_editable']
        data['bot_to_bot']=perms['fiksator_bot_to_bot']
        data['directive_required']=perms['directive_required']
        data['managed_by_owner']=mini_app.is_owner(bot,uid) and cid!=uid
        return data
    if action=='fiksator_history':
        try:source=int(p['source']);mid=int(p['mid'])
        except (ValueError,TypeError,KeyError):raise ValueError('Неверная запись.')
        return request({'action':'history','chat':scope,'source':source,'mid':mid,'page':p.get('page',0)})
    if action=='fiksator_meta':
        try:source=int(p['source']);mid=int(p['mid'])
        except (ValueError,TypeError,KeyError):raise ValueError('Неверная запись.')
        data=request({'action':'meta','chat':scope,'source':source,'mid':mid,'fields':p.get('fields')})
        if not data.get('confirmed'):raise RuntimeError('Изменение не подтверждено.')
        return {'notice':'Сохранено.'}
    raise ValueError('Неизвестное действие.')
