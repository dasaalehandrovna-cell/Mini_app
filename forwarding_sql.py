"""Per-source-chat SQL forwarding and linked finance. No global data/cache locks.

Inspired by A/B routing toggles in FinStart 96 and 109.8. This is a new,
independent implementation: forwarding.sqlite3 per chat; controlling account chat stores the
row-based known-chat registry. Network calls are NEVER inside SQL transactions.
"""
import logging
import json
import sqlite3
import threading
from render_memory import capacity_available,Cache
import time
import re
import uuid
from finance_parser import Transaction
from finance_business import parse_financial_message, encode_saved_finance, parse_saved_finance, PAYLOAD_PREFIX
from contextlib import contextmanager, closing
from critical_sql import install as install_critical
from google_technical import install as install_google_technical
from pathlib import Path

LOG = logging.getLogger('finance25.forward')


def as_transactions(tx):
    if tx is None:return ()
    return tuple(tx) if isinstance(tx,(list,tuple)) else (tx,)


# Shared action list: a new critical WebApp action must be added here once.
WEB_FINANCE_WRITES=frozenset(('create','edit','delete','assign','category_save','category_delete','reserve_enabled','reserve_save','reserve_delete','currency_add','currency_remove'))

def valid_web_operation(key,value):
    # Do not allow arbitrary settings, payloads, or imported user data under
    # this reserved namespace. The finance API generates these receipts.
    if not isinstance(key,str) or not re.fullmatch(r'web_operation:[1-9][0-9]{0,15}:[0-9a-f]{32}',key):return False
    if int(key.split(':')[1])>=2**52 or not isinstance(value,str) or not 0<len(value)<=512:return False
    try:record=json.loads(value)
    except (ValueError,TypeError,RecursionError):return False
    if not isinstance(record,dict):return False
    fields={'action','created','fingerprint','state'}
    if set(record) not in (fields,fields|{'create_request'}):return False
    if not isinstance(record['action'],str) or record['action'] not in WEB_FINANCE_WRITES:return False
    if type(record['created']) is not int or not 0<record['created']<2**53:return False
    if not isinstance(record['fingerprint'],str) or not re.fullmatch(r'[0-9a-f]{64}',record['fingerprint']):return False
    if record['state'] not in ('prepared','confirmed'):return False
    if 'create_request' in record and (record['action']!='create' or not isinstance(record['create_request'],str) or not re.fullmatch(r'[0-9a-f]{32}',record['create_request'])):return False
    return True


class ForwardStore:
    def __init__(self, data_dir, owner_id):
        self.root=Path(data_dir)
        self.owner_id=int(owner_id)
        self.ready=set()
        self.boot_locks={}
        self.known_cache=Cache(512)
        self._unregistered_cache=set()
        self.observed_cache=Cache(512)
        self._disabled_cache=None
        self.mode_cache=Cache(512)
        self._discovered_historical=None
        self.ui_feedback=''
        self._account_started=None
        self._owner_binding=None
        self._binding_epoch=object()
        self._shared_actor_cache=Cache(512)
        self.catalog_cache=Cache(512)  # only shared owner catalogue, not group-finance ownership

    def _path(self, cid):
        return self.root / f'chat_{int(cid)}' / 'forwarding.sqlite3'

    def connect(self,cid):
        cid=int(cid)
        p=self._path(cid)
        p.parent.mkdir(parents=True,exist_ok=True)
        from mini_diag import MeasuredConnection
        db=sqlite3.connect(str(p),isolation_level=None,timeout=1,factory=MeasuredConnection)
        db.row_factory=sqlite3.Row
        try:
            if cid not in self.ready:
                lock=self.boot_locks.setdefault(cid,threading.Lock())
                with lock:
                    if cid not in self.ready:
                        db.execute('PRAGMA journal_mode=WAL')
                        db.executescript('''
                        CREATE TABLE IF NOT EXISTS routes (
                            dest_chat INTEGER PRIMARY KEY,
                            normal_enabled INTEGER NOT NULL DEFAULT 0,
                            finance_enabled INTEGER NOT NULL DEFAULT 0,
                            modified_at TEXT DEFAULT CURRENT_TIMESTAMP
                        );
                        CREATE TABLE IF NOT EXISTS deliveries (
                            source_message INTEGER NOT NULL,
                            dest_chat INTEGER NOT NULL,
                            status TEXT NOT NULL DEFAULT 'claimed',
                            dest_message INTEGER,
                            finance_enabled INTEGER NOT NULL DEFAULT 0,
                            finance_done INTEGER NOT NULL DEFAULT 0,
                            tx_text TEXT NOT NULL DEFAULT '',
                            day_key TEXT NOT NULL DEFAULT '',
                            error TEXT NOT NULL DEFAULT '',
                            changed_at INTEGER NOT NULL DEFAULT 0,
                            delivery_uid TEXT NOT NULL DEFAULT '',
                            PRIMARY KEY(source_message,dest_chat)
                        ) WITHOUT ROWID;
                        CREATE INDEX IF NOT EXISTS deliveries_status ON deliveries(status,changed_at);
                        CREATE TABLE IF NOT EXISTS settings (
                            key TEXT PRIMARY KEY,value TEXT NOT NULL
                        ) WITHOUT ROWID;
                        CREATE TABLE IF NOT EXISTS known_chats (
                            chat_id INTEGER PRIMARY KEY,
                            title TEXT NOT NULL,
                            chat_type TEXT NOT NULL,
                            registered_at TEXT DEFAULT CURRENT_TIMESTAMP
                        );
                        CREATE TABLE IF NOT EXISTS observed_chats (
                            chat_id INTEGER PRIMARY KEY,
                            title TEXT NOT NULL,
                            chat_type TEXT NOT NULL,
                            status TEXT NOT NULL DEFAULT 'seen',
                            source TEXT NOT NULL DEFAULT 'message',
                            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                        );
                        CREATE TABLE IF NOT EXISTS disabled_chats (
                            chat_id INTEGER PRIMARY KEY,
                            reason TEXT NOT NULL DEFAULT 'bot_left'
                        );
                        CREATE TABLE IF NOT EXISTS catalog_chats (
                            chat_id INTEGER PRIMARY KEY,
                            title TEXT NOT NULL,
                            chat_type TEXT NOT NULL,
                            status TEXT NOT NULL DEFAULT 'seen',
                            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                        );
                        ''')
                        cols={r[1] for r in db.execute('PRAGMA table_info(deliveries)')}
                        if 'delivery_uid' not in cols:
                            db.execute("ALTER TABLE deliveries ADD COLUMN delivery_uid TEXT NOT NULL DEFAULT ''")
                            # Old triggers don't capture the newly added column.
                            for suffix in ('ai','au','ad'):
                                db.execute(f'DROP TRIGGER IF EXISTS crit_deliveries_{suffix}')
                        db.execute('''CREATE UNIQUE INDEX IF NOT EXISTS deliveries_uid
                            ON deliveries(delivery_uid) WHERE delivery_uid!='' ''')
                        install_critical(db, 'forwarding')
                        install_google_technical(db)
                        # Backfill old deliveries AFTER replacing triggers, so
                        # MEGA critical events contain the new permanent UID.
                        db.execute("UPDATE deliveries SET delivery_uid=lower(hex(randomblob(16))) WHERE delivery_uid='' ")
                        self.ready.add(cid)
            return db
        except Exception:
            db.close()
            raise

    @contextmanager
    def connection(self,cid):
        db=self.connect(cid)
        try:
            with db:
                yield db
        finally:
            db.close()

    def set_route(self,src,dst,kind,enabled):
        src,dst=int(src),int(dst)
        if not src or not dst or src==dst:raise ValueError('Исходный и целевой чаты должны различаться')
        if kind not in ('normal','finance'):raise ValueError('Неверный тип пересылки')
        col=kind+'_enabled'
        with self.connection(src) as db:
            db.execute(f'''INSERT INTO routes(dest_chat,{col}) VALUES(?,?)
                ON CONFLICT(dest_chat) DO UPDATE SET {col}=excluded.{col},modified_at=CURRENT_TIMESTAMP''',
                (dst,int(bool(enabled))))
            db.execute('DELETE FROM routes WHERE dest_chat=? AND normal_enabled=0 AND finance_enabled=0',(dst,))

        return bool(enabled)

    def get_route(self,src,dst):
        with self.connection(src) as db:
            r=db.execute('SELECT normal_enabled,finance_enabled FROM routes WHERE dest_chat=?',(int(dst),)).fetchone()
        return dict(r) if r else {'normal_enabled':0,'finance_enabled':0}

    def route_history(self,src,dst):
        path=self._path(src)
        if not path.is_file():return []
        with self.connection(src) as db:
            return [dict(r) for r in db.execute("SELECT source_message,status,dest_message,finance_done,changed_at,CASE WHEN error LIKE 'module_paused:%' THEN 1 ELSE 0 END AS paused FROM deliveries WHERE dest_chat=? ORDER BY changed_at DESC,source_message DESC LIMIT 5",(int(dst),))]

    def routes_fast(self,src):
        """Read existing route rows without initializing a never-routed chat.

        The owner catalogue may contain many private/group chats, but most have
        no routes. A read-only connection avoids creating SQLite files and
        competing with group registration's first PRAGMA journal_mode=WAL.
        On a temporary SQLite lock propagate failure for Telegram retry; never drop a route.
        """
        src=int(src)
        disabled=self._disabled()
        if src in disabled:return []
        path=self._path(src)
        if not path.is_file():return []
        try:
            with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=0.15)) as db:
                db.row_factory=sqlite3.Row
                rows=[dict(r) for r in db.execute('SELECT dest_chat,normal_enabled,finance_enabled '
                    'FROM routes WHERE normal_enabled=1 OR finance_enabled=1 ORDER BY dest_chat')]
        except sqlite3.OperationalError as exc:
            if 'no such table: routes' in str(exc).lower():return []
            raise
        return [r for r in rows if int(r['dest_chat']) not in disabled]

    def routes(self,src):
        disabled=self._disabled()
        if int(src) in disabled:return []
        with self.connection(src) as db:
            rows=[dict(r) for r in db.execute('''SELECT dest_chat,normal_enabled,finance_enabled
                FROM routes WHERE normal_enabled=1 OR finance_enabled=1 ORDER BY dest_chat''')]
        return [r for r in rows if int(r['dest_chat']) not in disabled]

    def clear_pair(self,a,b):
        a,b=int(a),int(b)
        for src,dst in ((a,b),(b,a)):
            with self.connection(src) as db:db.execute('DELETE FROM routes WHERE dest_chat=?',(dst,))


    def _disabled(self):
        # One owner-registry lookup per process, not per incoming message.
        if self._disabled_cache is None:
            with self.connection(self.owner_id) as db:
                self._disabled_cache={int(r[0]) for r in db.execute('SELECT chat_id FROM disabled_chats')}
        return self._disabled_cache

    def account_started(self):
        """True only after actual personal /start, not merely owner_id matching."""
        if self._account_started is None:
            with self.connection(self.owner_id) as db:
                self._account_started=bool(db.execute(
                    "SELECT 1 FROM known_chats WHERE chat_id=? AND chat_type='private'",
                    (self.owner_id,)).fetchone())
        return self._account_started

    def catalog_seen(self,cid,title,kind,status='seen'):
        """ONE global OWNER_ID catalogue. No route activation or finance ownership.

        Idempotent, row-based, indexed; no scan/serialization per message.
        Only call for Telegram-confirmed updates (or an owner-chosen group
        after Telegram verifies the bot is in it).
        """
        cid=int(cid)
        if kind not in ('private','group','supergroup','channel'):return False
        title=str(title or f'Чат {cid}')[:110]
        status='left' if status=='left' else 'seen'
        value=(title,kind,status)
        if self.catalog_cache.get(cid)==value:return False
        with self.connection(self.owner_id) as db:
            old=db.execute('SELECT title,chat_type,status FROM catalog_chats WHERE chat_id=?',(cid,)).fetchone()
            # A bot-presence update cannot undo an administrator-rights suspension.
            suspended=db.execute('SELECT reason FROM disabled_chats WHERE chat_id=?',(cid,)).fetchone() if status=='seen' and cid in self._disabled() else None
            keep_suspended=bool(suspended and suspended[0]=='owner_not_admin')
            if old and tuple(old)==value and (not suspended or keep_suspended):
                self.catalog_cache[cid]=value
                return False
            if status=='seen' and not keep_suspended:
                db.execute('DELETE FROM disabled_chats WHERE chat_id=?',(cid,))
            db.execute("INSERT INTO catalog_chats(chat_id,title,chat_type,status) "
               "VALUES(?,?,?,?) ON CONFLICT(chat_id) DO UPDATE SET "
               "title=excluded.title,chat_type=excluded.chat_type,status=excluded.status, "
               "updated_at=CURRENT_TIMESTAMP",(cid,title,kind,status))
        self.catalog_cache[cid]=value
        if status=='seen' and not keep_suspended:self._disabled().discard(cid)
        self._unregistered_cache.discard(cid)
        return True

    def catalog_status(self,cid):
        cached=self.catalog_cache.get(int(cid))
        if cached:return cached[2]
        with self.connection(self.owner_id) as db:
            row=db.execute('SELECT title,chat_type,status FROM catalog_chats WHERE chat_id=?',(int(cid),)).fetchone()
        if row:self.catalog_cache[int(cid)]=tuple(row)
        return row['status'] if row else 'seen'

    def legacy_registered(self,chat_id):
        """Pre-multiuser owner group fallback ONLY; never reads shared catalog."""
        cid=int(chat_id)
        if cid in self._disabled():return False
        with self.connection(self.owner_id) as db:
            return bool(db.execute('SELECT 1 FROM known_chats WHERE chat_id=?',(cid,)).fetchone())

    def registered(self,chat_id):
        cid=int(chat_id)
        if cid==self.owner_id:return True
        if cid in self._disabled():return False
        if cid in self.known_cache:return True
        cached=self.catalog_cache.get(cid)
        if cached is not None:return cached[2]=='seen'
        if cid in self._unregistered_cache:return False
        with self.connection(self.owner_id) as db:
            row=db.execute('SELECT title,chat_type FROM known_chats WHERE chat_id=?',(cid,)).fetchone()
            catalog=db.execute('SELECT title,chat_type,status FROM catalog_chats WHERE chat_id=?',(cid,)).fetchone()
        if row:self.known_cache[cid]=(row['title'],row['chat_type'])
        elif catalog and catalog['status']=='seen':
            self.catalog_cache[cid]=(catalog['title'],catalog['chat_type'],catalog['status'])
        else:
            if len(self._unregistered_cache)>=512:self._unregistered_cache.clear()
            self._unregistered_cache.add(cid)
        return bool(row or (catalog and catalog['status']=='seen'))

    def remember(self,cid,title,chat_type,*,onboard=False):
        cid=int(cid)
        title=str(title or cid)[:110]
        chat_type=str(chat_type or 'group')[:24]
        if self.known_cache.get(cid)==(title,chat_type) and cid not in self._disabled():return False
        with self.connection(self.owner_id) as db:
            if onboard and cid==self.owner_id and chat_type=='private':
                db.execute('BEGIN IMMEDIATE')
                if not db.execute("SELECT 1 FROM known_chats WHERE chat_id=? AND chat_type='private'",(cid,)).fetchone():
                    db.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('mini_onboarding','pending')")
            db.execute('''INSERT INTO known_chats(chat_id,title,chat_type) VALUES(?,?,?)
                ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title,chat_type=excluded.chat_type
                WHERE known_chats.title!=excluded.title OR known_chats.chat_type!=excluded.chat_type''',
                (cid,title,chat_type))
            db.execute('DELETE FROM disabled_chats WHERE chat_id=?',(cid,))
        self._disabled().discard(cid)
        self._unregistered_cache.discard(cid)
        self.known_cache[cid]=(title,chat_type)
        if cid==self.owner_id and chat_type=='private':self._account_started=True
        self.observed_cache[cid]=(title,chat_type,'seen')
        return True

    def observe(self,cid,title,chat_type,status='seen',source='message'):
        # Discover once; never authorize finance or routes without owner approval.
        if chat_type not in ('group','supergroup'):return False
        cid=int(cid)
        supplied_title=bool(title)
        title=str(title or self.observed_cache.get(cid,('',))[0] or f'Чат {cid}')[:110]
        status=status if status in ('seen','left') else 'seen'
        value=(title,chat_type,status)
        if self.observed_cache.get(cid)==value:return False
        with self.connection(self.owner_id) as db:
            prior=db.execute('SELECT title,chat_type,status FROM observed_chats WHERE chat_id=?',(cid,)).fetchone()
            if prior and not supplied_title:
                title=prior['title'];value=(title,chat_type,status)
            if prior and tuple(prior)==value:
                self.observed_cache[cid]=value
                return False
            db.execute('''INSERT INTO observed_chats(chat_id,title,chat_type,status,source)
                VALUES(?,?,?,?,?) ON CONFLICT(chat_id) DO UPDATE SET
                title=excluded.title,chat_type=excluded.chat_type,status=excluded.status,
                source=excluded.source,updated_at=CURRENT_TIMESTAMP''',
                (cid,title,chat_type,status,str(source)[:24]))
            # A group rename updates the existing authorized card only when
            # the title actually differs; no extra write on ordinary messages.
            if status=='seen' and supplied_title:
                db.execute('''UPDATE known_chats SET title=?,chat_type=?
                    WHERE chat_id=? AND (title!=? OR chat_type!=?)''',
                    (title,chat_type,cid,title,chat_type))
        self.observed_cache[cid]=value
        if cid in self.known_cache and status=='seen':
            self.known_cache[cid]=(title,chat_type)
        return True

    def suspend(self,cid,reason='bot_left'):
        cid=int(cid)
        if cid==self.owner_id:return False
        if cid in self._disabled():return False
        with self.connection(self.owner_id) as db:
            db.execute('INSERT OR REPLACE INTO disabled_chats(chat_id,reason) VALUES(?,?)',
                (cid,str(reason)[:60]))
        self._disabled().add(cid)
        self.catalog_cache.pop(cid,None)
        self.known_cache.pop(cid,None)
        self._unregistered_cache.add(cid)

        return True

    def refresh_historical(self):
        self._discovered_historical=None
        self._owner_binding=None;self._binding_epoch=object();self._shared_actor_cache.clear()

    def _historical_ids(self):
        # Rare owner-menu discovery; no hot-path scans.
        found=set()
        for suffix in ('finance.sqlite3','forwarding.sqlite3'):
            for path in self.root.glob('chat_*/'+suffix):
                try:
                    cid=int(path.parent.name.removeprefix('chat_'))
                    # Historical scanning must never reveal someone else's
                    # personal finance DB to the owner or another tenant.
                    if cid<0:
                        group_db=self._path(cid)
                        owner_ok=False
                        if group_db.exists():
                            try:
                                with sqlite3.connect(group_db.resolve().as_uri()+'?mode=ro',uri=True,timeout=0.25) as reg:
                                    row=(reg.execute("SELECT value FROM settings WHERE key='tenant_owner_id'").fetchone()
                                         if reg.execute("SELECT 1 FROM sqlite_master WHERE name='settings'").fetchone() else None)
                                    if row:
                                        owner_ok=int(row[0])==self.owner_id
                                    else:
                                        # Never expose a tenant's new, unclaimed empty group.
                                        # Legacy route data still remains recoverable.
                                        owner_ok=bool(reg.execute("SELECT 1 FROM routes LIMIT 1").fetchone()) if reg.execute(
                                            "SELECT 1 FROM sqlite_master WHERE name='routes'").fetchone() else False
                            except (sqlite3.Error,ValueError):owner_ok=False
                        if not group_db.exists() and suffix=='finance.sqlite3':
                            # Historical unbound finance archives can be inspected offline.
                            owner_ok=True
                        if owner_ok:found.add(cid)
                except (TypeError,ValueError):pass
                if suffix=='forwarding.sqlite3' and (cid==self.owner_id or (cid<0 and owner_ok)):
                    try:
                        # Read ONLY our own source routes. Other users' private
                        # registry/route DBs must never be scanned into our menu.
                        from contextlib import closing
                        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=0.25)) as db:
                            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='routes'").fetchone():
                                found.update(int(r[0]) for r in db.execute('SELECT dest_chat FROM routes') if int(r[0])<0)
                    except (OSError,sqlite3.Error):pass
        # Route destinations may be foreign-owned; the historical UI must not
        # list groups assigned to another account, even if an old route exists.
        visible=set()
        for cid in found:
            path=self._path(cid)
            if path.is_file():
                try:
                    with sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=0.25) as db:
                        row=(db.execute("SELECT value FROM settings WHERE key='tenant_owner_id'").fetchone()
                             if db.execute("SELECT 1 FROM sqlite_master WHERE name='settings'").fetchone() else None)
                    if row and int(row[0])!=self.owner_id:continue
                except (sqlite3.Error,ValueError):continue
            visible.add(cid)
        return visible

    def known_chats(self):
        with self.connection(self.owner_id) as db:
            registered=[dict(r) for r in db.execute('SELECT chat_id,title,chat_type FROM known_chats ORDER BY title COLLATE NOCASE,chat_id')]
            seen_rows=[dict(r) for r in db.execute('SELECT chat_id,title,chat_type,status FROM observed_chats ORDER BY title COLLATE NOCASE,chat_id')]
            catalog_rows=[dict(r) for r in db.execute('SELECT chat_id,title,chat_type,status FROM catalog_chats ORDER BY title COLLATE NOCASE,chat_id')]
        disabled=self._disabled()
        result={int(row['chat_id']):({**row,'chat_type':'inactive'} if int(row['chat_id']) in disabled else row) for row in registered}
        for row in catalog_rows:
            cid=int(row['chat_id'])
            self.catalog_cache[cid]=(row['title'],row['chat_type'],row['status'])
            if cid not in result:
                result[cid]={'chat_id':cid,'title':row['title'],
                             'chat_type':'inactive' if row['status']=='left' else row['chat_type']}
            elif row['status']=='left':
                result[cid]['chat_type']='inactive'
        if self.owner_id and self.owner_id not in result:
            result[self.owner_id]={'chat_id':self.owner_id,'title':'Личный чат владельца','chat_type':'private'}
        for row in seen_rows:
            cid=int(row['chat_id'])
            self.observed_cache[cid]=(row['title'],row['chat_type'],row['status'])
            if cid not in result:
                kind='inactive' if row['status']=='left' else 'discovered'
                result[cid]={'chat_id':cid,'title':row['title'],'chat_type':kind}
        if self._discovered_historical is None:
            # Legacy owner may need old group files, but regular tenants may
            # only see groups that explicitly belong to them.
            self._discovered_historical=(self._historical_ids() if getattr(self,'include_historical',True) else set())
        for cid in self._discovered_historical:
            if cid not in result:
                result[cid]={'chat_id':cid,'title':f'Чат {cid} (архив)', 'chat_type':'historical'}
        for cid in disabled:
            if cid in result:result[cid]['chat_type']='inactive'
        # Keep owner after groups, as in the original lower-menu ordering.
        owner=result.pop(self.owner_id,None)
        result_rows=sorted(result.values(),key=lambda r:(r['title'].casefold(),int(r['chat_id'])))
        if owner:result_rows.append(owner)
        return result_rows

    def owner_binding(self):
        # Only two scalar settings are cached; an invalidation during the
        # SELECT must not republish an obsolete co-owner authorization.
        while True:
            epoch=self._binding_epoch
            cached=self._owner_binding
            if cached is not None and cached[0] is epoch:return cached[1]
            with self.connection(self.owner_id) as db:
                data=dict(db.execute("SELECT key,value FROM settings WHERE key IN ('additional_owner_id','unified_owner_id')"))
            other=int(data.get('additional_owner_id','0') or 0)
            unified=int(data.get('unified_owner_id','0') or 0)
            result=(other,other if other and unified==other else 0)
            self._owner_binding=(epoch,result)
            if self._binding_epoch is epoch:return result

    def was_shared_actor(self,actor):
        actor=int(actor)
        if actor==self.owner_id or actor<=0:return False
        if actor==self.owner_binding()[1]:return True
        cached=self._shared_actor_cache.get(actor)
        if cached is not None:return cached
        result=self.get_setting(self.owner_id,f'unified_actor:{actor}','0')=='1'
        self._shared_actor_cache[actor]=result
        return result

    def set_unified_owner(self,actor,enabled):
        actor=int(actor)
        with self.connection(self.owner_id) as db:
            db.execute('BEGIN IMMEDIATE')
            other=db.execute("SELECT value FROM settings WHERE key='additional_owner_id'").fetchone()
            if not other or int(other[0])!=actor or actor==self.owner_id:
                raise ValueError('Дополнительный владелец изменился')
            db.execute("INSERT INTO settings VALUES('unified_owner_id',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(str(actor if enabled else 0),))
            if enabled:db.execute("INSERT OR IGNORE INTO settings VALUES(?,'1')",(f'unified_actor:{actor}',))
        if enabled:self._shared_actor_cache[actor]=True
        self._binding_epoch=object();self._owner_binding=None

    def get_setting(self,cid,key,default=''):
        with self.connection(cid) as db:
            row=db.execute('SELECT value FROM settings WHERE key=?',(key,)).fetchone()
        return row[0] if row else default

    def get_settings(self,cid,defaults):
        if not defaults:return {}
        with self.connection(cid) as db:
            rows=db.execute('SELECT key,value FROM settings WHERE key IN ('+','.join('?' for _ in defaults)+')',tuple(defaults))
            return {**defaults,**dict(rows)}

    def set_setting(self,cid,key,value):
        validators = {
            **{'mini_acl_'+k: (lambda v: v in ('0','1')) for k in ('finance','reminder','fiksator','google','forward','export','restore')},
            'mini_finance_previous_mode': lambda v: v in ('visible','compact','silent'),
            'mini_directive_enabled': lambda v: v in ('0','1'),
            'mini_directive_lock': lambda v: v in ('0','1'),
            **{'google_sheet_position_'+str(n): (lambda v: v in ('start','end') or bool(re.fullmatch(r'after:[A-Za-z0-9_-]{20,150}:[0-9]{1,10}',v))) for n in (1,2)},
            **{k: (lambda v: v in ('0','1')) for k in ('mini_google_enabled','mini_forward_enabled','mini_export_enabled','mini_restore_enabled','mini_reminder_pause_pending','mini_reminder_pause_confirmed')},
            'mini_reminder_enabled': lambda v: v in ('0','1'),
            'mini_fiksator_enabled': lambda v: v in ('0','1'),
            'mini_fiksator_bot_to_bot': lambda v: v in ('0','1'),
            'mini_fiksator_categories': lambda v: bool(re.fullmatch(r'\[(?:"(?:maps|addresses|phones|contacts|sites|messengers|email)"(?:,"(?:maps|addresses|phones|contacts|sites|messengers|email)")*)?\]',v)),
            'finance_mode': lambda v: v in ('off','visible','silent','compact'),
            'forward_bot_messages': lambda v: v in ('0','1'),
            **{'mini_group:'+k: (lambda v: v in ('0','1')) for k in ('publish','pin','direct','quick_add','public_balance','receipt','telegram_input','auto_operator')},
            **{'mini_group:'+k: (lambda v: v.isascii() and v.isdecimal() and 0 <= int(v) < 2**52) for k in ('message_id','pinned_id')},
            'unified_owner_id': lambda v: v.isascii() and v.isdecimal() and 0 <= int(v) < 2**52,
            'additional_owner_id': lambda v: v.isascii() and v.isdecimal() and 0 <= int(v) < 2**52,
            'peer_enabled': lambda v: v in ('0','1'),
            'peer_interval_seconds': lambda v: v.isdecimal() and 1 <= int(v) <= 86400,
            'peer_url': lambda v: not v or (len(v)<=255 and v.startswith('https://')),
            'google_auto_enabled': lambda v: v in ('0','1'),
            'google_technical_enabled': lambda v: v in ('0','1'),
            'google_native_1_enabled': lambda v: v in ('0','1'),
            'google_native_2_enabled': lambda v: v in ('0','1'),
            'google_mode_1_enabled': lambda v: v in ('0','1'),
            'google_mode_2_enabled': lambda v: v in ('0','1'),
            'google_auto_mode': lambda v: v in ('manual','change','15m','1h','0001','0501'),
            **{'google_spreadsheet_id_'+str(n): (lambda v: not v or bool(re.fullmatch(r'[A-Za-z0-9_-]{20,150}',v))) for n in (1,2)},
            **{'mini_google_operator_'+k: (lambda v: v in ('0','1')) for k in ('view','report')},
            'google_spreadsheet_id': lambda v: not v or bool(re.fullmatch(r'[A-Za-z0-9_-]{20,150}',v)),
        }
        if isinstance(key,str) and key.startswith('web_operation:'):
            if not valid_web_operation(key,value):raise ValueError('Некорректная квитанция финансовой операции. Запрос не принят.')
        elif key not in validators or not validators[key](str(value)):
            raise ValueError('Недопустимое значение постоянной настройки.')
        with self.connection(cid) as db:
            if int(cid)==self.owner_id and key=='additional_owner_id':
                db.execute('BEGIN IMMEDIATE')
                old=db.execute("SELECT value FROM settings WHERE key='additional_owner_id'").fetchone()
                if not old or str(old[0])!=str(value):
                    db.execute("DELETE FROM settings WHERE key='unified_owner_id'")
            db.execute('''INSERT INTO settings(key,value) VALUES(?,?)
             ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE settings.value!=excluded.value''',(key,value))
        if int(cid)==self.owner_id and key in ('additional_owner_id','unified_owner_id'):
            self._binding_epoch=object();self._owner_binding=None
        if key=='finance_mode':
            self.mode_cache[int(cid)]=value

    def compare_additional_owner(self,expected,value):
        # Compare and clear the old unified binding in one short transaction.
        if not isinstance(value,str) or not re.fullmatch(r'0|[1-9][0-9]{0,15}',value) or int(value)>=2**52 or int(value)==self.owner_id:raise ValueError('Invalid additional owner')
        with self.connection(self.owner_id) as db:
            db.execute('BEGIN IMMEDIATE')
            old=db.execute("SELECT value FROM settings WHERE key='additional_owner_id'").fetchone()
            if (str(old[0]) if old else '0')!=expected:return False
            if expected!=value:db.execute("DELETE FROM settings WHERE key='unified_owner_id'")
            db.execute("INSERT INTO settings VALUES('additional_owner_id',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(value,))
        self._binding_epoch=object();self._owner_binding=None
        return True

    def finance_mode(self,cid):
        # Owner private finance is enabled by default, groups opt in explicitly.
        cid=int(cid)
        mode=self.mode_cache.get(cid)
        if mode is None:
            mode=self.get_setting(cid,'finance_mode','visible');self.mode_cache[cid]=mode
        return mode

    def reserve_batch(self,src,mid,routes,tx_text='',day=''):
        """One short SQL transaction persists all planned copies before HTTP 200."""
        if not routes:return
        now=int(time.time())
        values=[(int(mid),int(r['dest_chat']),'queued',int(bool(r['finance_enabled'] and tx_text)),
                 tx_text if r['finance_enabled'] and tx_text else '',day,now,uuid.uuid4().hex)
                for r in routes]
        with self.connection(src) as db:
            db.execute('BEGIN IMMEDIATE')
            db.executemany('''INSERT OR IGNORE INTO deliveries(
              source_message,dest_chat,status,finance_enabled,tx_text,day_key,changed_at,delivery_uid)
              VALUES(?,?,?,?,?,?,?,?)''',values)

    def hold_pending(self,src,dests=None,financial_only=False,normal_only=False):
        if not self._path(src).is_file():return 0
        with self.connection(src) as db:
            sql="UPDATE deliveries SET error='module_paused:'||substr(COALESCE(error,''),1,230) WHERE error NOT LIKE 'module_paused:%' AND (status='queued' OR (finance_enabled=1 AND finance_done=0 AND tx_text!=''))"
            args=[]
            if financial_only:sql+=" AND finance_enabled=1"
            if normal_only:sql+=" AND finance_enabled=0"
            if dests is not None:
                if not dests:return 0
                # Query one target at a time to avoid oversized SQLite parameters.
                return sum(db.execute(sql+" AND dest_chat=?",(int(d),)).rowcount for d in dests)
            return db.execute(sql,args).rowcount
    def paused_count(self,src,dst):
        if not self._path(src).is_file():return 0
        with self.connection(src) as db:return db.execute("SELECT COUNT(*) FROM deliveries WHERE dest_chat=? AND error LIKE 'module_paused:%'",(int(dst),)).fetchone()[0]
    def resume_pending(self,src,dst,normal,finance):
        if not self._path(src).is_file() or not (normal or finance):return 0
        with self.connection(src) as db:
            return db.execute("UPDATE deliveries SET error=substr(error,15) WHERE (source_message,dest_chat) IN (SELECT source_message,dest_chat FROM deliveries WHERE dest_chat=? AND error LIKE 'module_paused:%' AND ((finance_enabled=0 AND ?) OR (finance_enabled=1 AND ?)) ORDER BY source_message LIMIT 100)",(int(dst),int(normal),int(finance))).rowcount

    def queued(self,src,limit=200,financial_only=False,dst=None):
        if not self._path(src).is_file():return []
        with self.connection(src) as db:
            return [dict(r) for r in db.execute("SELECT * FROM deliveries WHERE status='queued' AND error NOT LIKE 'module_paused:%'"+(" AND finance_enabled=1 AND tx_text!=''" if financial_only else "")+(" AND dest_chat=?" if dst is not None else "")+" ORDER BY source_message,dest_chat LIMIT ?",((int(dst),int(limit)) if dst is not None else (int(limit),)))]

    def claim(self,src,mid,dst,fin,text='',day=''):
        """Persist one claim before network copy. Duplicate webhook never copies twice.

        A stale 'claimed' state is uncertain: no blind retries, because Telegram
        copyMessage could have succeeded just before a process crash.
        """
        with self.connection(src) as db:
            cur=db.execute('''INSERT OR IGNORE INTO deliveries(
              source_message,dest_chat,status,finance_enabled,tx_text,day_key,changed_at,delivery_uid)
              VALUES(?,?,?,?,?,?,?,?)''',(int(mid),int(dst),'claimed',int(bool(fin)),text,day,int(time.time()),uuid.uuid4().hex))
            if cur.rowcount:
                row=db.execute('SELECT delivery_uid FROM deliveries WHERE source_message=? AND dest_chat=?',
                               (int(mid),int(dst))).fetchone()
                return {'status':'claimed','fresh':True,'delivery_uid':row[0]}
            # Durable queued job has not contacted Telegram; one caller wins.
            claimed=db.execute('''UPDATE deliveries SET status='claimed',changed_at=?
                WHERE source_message=? AND dest_chat=? AND status='queued' AND error NOT LIKE 'module_paused:%' ''',
                (int(time.time()),int(mid),int(dst)))
            if claimed.rowcount:
                row=db.execute('SELECT delivery_uid FROM deliveries WHERE source_message=? AND dest_chat=?',
                               (int(mid),int(dst))).fetchone()
                return {'status':'claimed','fresh':True,'delivery_uid':row[0]}
            row=db.execute('''SELECT * FROM deliveries WHERE source_message=? AND dest_chat=?''',(int(mid),int(dst))).fetchone()
            return {**dict(row),'fresh':False}

    def release_unsent(self,src,mid,dst):
        with self.connection(src) as db:
            db.execute("UPDATE deliveries SET status='queued',changed_at=? WHERE source_message=? AND dest_chat=? AND status='claimed'",(int(time.time()),int(mid),int(dst)))

    def record_copy(self,src,mid,dst,dest_mid):
        with self.connection(src) as db:
            db.execute('''UPDATE deliveries SET status='sent',dest_message=?,error=CASE WHEN error LIKE 'module_paused:%' THEN 'module_paused:' ELSE '' END,changed_at=?
               WHERE source_message=? AND dest_chat=? AND status='claimed' ''',
               (int(dest_mid),int(time.time()),int(mid),int(dst)))

    def failed(self,src,mid,dst,error):
        # Claim remains as a failed row for explicit manual retry: not silently lost.
        with self.connection(src) as db:
            db.execute('''UPDATE deliveries SET status='failed',error=CASE WHEN error LIKE 'module_paused:%' THEN 'module_paused:'||? ELSE ? END,changed_at=?
                WHERE source_message=? AND dest_chat=? AND status='claimed' ''',
                (str(error)[:230],str(error)[:250],int(time.time()),int(mid),int(dst)))

    def retry_failed(self,src,mid,dst):
        with self.connection(src) as db:
            return db.execute('''UPDATE deliveries SET status='claimed',error='',changed_at=?
                WHERE source_message=? AND dest_chat=? AND status='failed' ''',
                (int(time.time()),int(mid),int(dst))).rowcount>0

    def undelivered(self,src,limit=20):
        with self.connection(src) as db:
            return [dict(r) for r in db.execute('''SELECT * FROM deliveries
                WHERE status='failed' ORDER BY changed_at LIMIT ?''',(int(limit),))]

    def delivery(self,src,mid,dst):
        with self.connection(src) as db:
            row=db.execute('SELECT * FROM deliveries WHERE source_message=? AND dest_chat=?',(int(mid),int(dst))).fetchone()
            return dict(row) if row else None

    def finance_deliveries(self,src,mid):
        with self.connection(src) as db:
            return [dict(r) for r in db.execute('SELECT * FROM deliveries WHERE source_message=? AND finance_enabled=1 ORDER BY dest_chat',(int(mid),))]

    def pending_finance(self,src,limit=20):
        if not self._path(src).is_file():return []
        with self.connection(src) as db:
            return [dict(r) for r in db.execute('''SELECT * FROM deliveries
                WHERE error NOT LIKE 'module_paused:%' AND (status IN ('queued','claimed','sent') OR (status='failed' AND error LIKE 'finance_pending:%')) AND finance_enabled=1 AND finance_done=0 AND tx_text!=''
                ORDER BY changed_at LIMIT ?''',(int(limit),))]

    def missing_finance(self,src,dst,limit=20):
        if not self._path(src).is_file():return []
        with self.connection(src) as db:
            return [dict(r) for r in db.execute('''SELECT * FROM deliveries WHERE dest_chat=? AND status='failed' AND finance_enabled=1 AND finance_done=0 AND tx_text!='' ORDER BY changed_at DESC LIMIT ?''',(int(dst),int(limit)))]

    def deliveries(self,src,mid):
        with self.connection(src) as db:
            return [dict(r) for r in db.execute('''SELECT * FROM deliveries
                WHERE source_message=? AND status='sent' ORDER BY dest_chat''',(int(mid),))]

    def update_finance_payload(self,src,mid,text,day):
        # Existing delivery rows only. Retry must not replay the pre-edit amount.
        with self.connection(src) as db:
            return db.execute("""UPDATE deliveries SET tx_text=?,day_key=COALESCE(?,day_key)
                WHERE source_message=? AND finance_enabled=1 AND (tx_text!=? OR (? IS NOT NULL AND day_key!=?))""",
                (text,day,int(mid),text,day,day)).rowcount

    def linked_reply(self,src,reply_mid,dst):
        with self.connection(src) as db:
            r=db.execute('''SELECT dest_message FROM deliveries
                WHERE source_message=? AND dest_chat=? AND status='sent' ''',
                (int(reply_mid),int(dst))).fetchone()
            return int(r[0]) if r and r[0] else None

    def mark_finance(self,src,mid,dst):
        with self.connection(src) as db:
            db.execute('''UPDATE deliveries SET finance_done=1 WHERE source_message=? AND dest_chat=?''',
                       (int(mid),int(dst)))

    def pair_list(self):
        """Only for owner settings UI, never inbound hot path."""
        chats={int(x['chat_id']) for x in self.known_chats()
               if x.get('chat_type') not in ('historical','discovered','inactive')}|{self.owner_id}
        pairs={}
        for a in chats:
            if not self._path(a).is_file():continue
            for r in self.routes(a):
                b=r['dest_chat']
                key=tuple(sorted((a,b)))
                pairs[key]=True
        return sorted(pairs)


class ForwardEngine:
    @staticmethod
    def _fallback_uid(src,mid,part):
        return uuid.uuid5(uuid.NAMESPACE_URL,f'pereprava:tg:{int(src)}:{int(mid)}:p{part}').hex

    def _source_uids(self,src,mid,count):
        rows=self.fin.source_event_rows(src,f'tg:{int(src)}:{int(mid)}')
        by_slot={int(r['event_key'].rsplit(':p',1)[1]) if re.search(r':p[2-4]$',r['event_key']) else 1:r['uid'] for r in rows}
        existing=tuple(by_slot.get(i,'') for i in range(1,count+1))
        return tuple(item or self._fallback_uid(src,mid,i)
                     for i,item in enumerate(existing,1))

    def __init__(self,route_store,finance_store,telegram,mark_dirty=None,panel_changed=None,permission_guard=None,confirm=None,route_active=None,normal_route_active=None):
        self.rules=route_store
        self.fin=finance_store
        self.tg=telegram
        self.mark_dirty=mark_dirty or (lambda:None)
        self.panel_changed=panel_changed or (lambda _cid:None)
        self.permission_guard=permission_guard or (lambda _src,_dst,_finance:True)
        self.confirm=confirm or (lambda _cid,_module:True)
        self.route_active=route_active or (lambda _src,_dst:True)
        self.normal_route_active=normal_route_active or (lambda _src,_dst:True)
        self._finance_locks=[threading.RLock() for _ in range(64)]
        # A minimal synchronization primitive for concurrent album arrivals;
        # it is NEVER held during SQL or Telegram. Normal messages are separate.
        self._album_guard=threading.Lock()
        self._albums={}
        self.album_delay=0.35

    def _finance_lock(self,src,mid,dst):
        return self._finance_locks[hash((src,mid,dst))%len(self._finance_locks)]

    def _active(self,src,dst,finance):
        return self.route_active(src,dst) if finance else self.normal_route_active(src,dst)

    def _ensure_finance(self,src,mid,dst):
        # Independent finance lane; no Telegram request and no synthetic message ID.
        # 0 denotes a ledger row whose Telegram copy is not yet confirmed.
        with self._finance_lock(src,mid,dst):
            row=self.rules.delivery(src,mid,dst)
            if not row or not row['finance_enabled'] or not row['tx_text']:return True
            if str(row.get('error') or '').startswith('module_paused:'):return False
            if row['finance_done']:
                if row['dest_message']:self._bind_copy(src,mid,dst,int(row['dest_message']))
                return True
            if src in self.rules._disabled() or dst in self.rules._disabled() or not self.permission_guard(src,dst,True) or not self.route_active(src,dst):return False
            text=row['tx_text']
            txs=parse_saved_finance(text)
            if not text.startswith(PAYLOAD_PREFIX) and (len(txs)>1 or re.search(r'; [+-][0-9]+\.[0-9]{2} [A-Z]{3,8}(?:\s|$)',text)):
                source=self.fin.source_event_rows(src,f'tg:{src}:{mid}')
                if not source:raise ValueError('Legacy multi-part finance payload requires source review')
                parts=self.source_parts(source)
                if sorted(parts)!=list(range(1,len(parts)+1)):raise ValueError('Legacy finance parts require source review')
                txs=tuple(v[0] for _,v in sorted(parts.items()))
            if not txs:raise ValueError('Invalid durable finance payload')
            raw=self.fin.physical_storage();base=f'fwd:{src}:{mid}:{dst}'
            origins=self._source_uids(src,mid,len(txs))
            inserted,_=raw.add_transactions(dst,base,row['day_key'],txs,int(row['dest_message'] or 0),origin_chat_id=src,origin_uids=origins)
            if inserted<len(txs):raw.attach_origin_uids(dst,base,src,origins)
            self.mark_dirty()
            # Never persist finance_done before the destination's journal is
            # acknowledged. A crash before that leaves an idempotent pending job.
            if not self.confirm(dst,'finance'):
                LOG.warning('FORWARD finance awaiting MEGA src=%s msg=%s dst=%s',src,mid,dst)
                return False
            self.rules.mark_finance(src,mid,dst);self.mark_dirty()
            if inserted:self.panel_changed(dst)
            LOG.info('FORWARD finance recorded src=%s msg=%s dst=%s inserted=%s independent=True',src,mid,dst,inserted)
            return True

    def _failed_delivery(self,src,mid,dst,exc):
        row=self.rules.delivery(src,mid,dst)
        pending=bool(row and row['finance_enabled'] and row['tx_text'] and not row['finance_done'])
        self.rules.failed(src,mid,dst,('finance_pending:' if pending else '')+str(exc))
        self.mark_dirty()

    def _bind_copy(self,src,mid,dst,dm):
        raw=self.fin.physical_storage()
        if raw._file(dst).is_file() and raw.bind_forward_message(dst,f'fwd:{src}:{mid}:{dst}',int(dm)):
            self.mark_dirty()

    def _reserve_confirm(self,src,mid,targets,txs,day):
        self.rules.reserve_batch(src,mid,targets,encode_saved_finance(txs) if txs else '',day)
        self.mark_dirty()
        # Before acknowledging a financial route, cloud journal must contain
        # the queue reservation. No dependence on successful Telegram copying.
        if not self.confirm(src,'forwarding'):
            raise RuntimeError('Forwarding queue not confirmed; retry webhook')

    def schedule(self,msg,tx=None,day='',on_complete=None,*,routes=None):
        cid=int(msg['chat']['id']);mid=int(msg['message_id'])
        if routes is None:routes=self.rules.routes(cid)
        txs=as_transactions(tx)
        disabled=self.rules._disabled()
        if cid in disabled:return False
        targets=[r for r in routes if int(r['dest_chat']) not in disabled and self.permission_guard(cid,int(r['dest_chat']),bool(r['finance_enabled'] and txs)) and (r['normal_enabled'] or ((r['finance_enabled'] or r.get('finance_mirror')) and txs))]
        if not targets:return False
        if not capacity_available():raise RuntimeError('Forwarding resource pressure; retry webhook')
        # Only genuine Telegram media groups require a coalescing window.
        batch_id=msg.get('media_group_id')
        if batch_id:
            msg['_batch_group_id']=str(batch_id)
            # Persist each message separately first. The album's short
            # coalescing window collapses many rapid webhook requests into a
            # single copyMessages/forwardMessages request per destination.
            self._reserve_confirm(cid,mid,targets,txs,day)
            self._collect_album(msg,txs,day,targets,on_complete)
            return True
        self._reserve_confirm(cid,mid,targets,txs,day)
        LOG.info('FORWARD queued src=%s msg=%s targets=%s',cid,mid,len(targets))
        def work():
            # Finance-enabled destinations have priority, no separate ordered queues.
            all_ok=True
            for r in targets:
                if r['finance_enabled'] and txs:
                    try:self._ensure_finance(cid,mid,int(r['dest_chat']))
                    except Exception:LOG.exception('Forward finance deferred src=%s msg=%s dst=%s',cid,mid,r['dest_chat'])
            for r in sorted(targets,key=lambda x: -int(bool(x['finance_enabled']))):
                try:
                    if not self.deliver(msg,r,txs,day):all_ok=False
                except Exception:
                    all_ok=False
                    LOG.exception('Forward delivery error src=%s msg=%s dst=%s',cid,mid,r['dest_chat'])
            if on_complete and all_ok:on_complete()
        threading.Thread(target=work,daemon=True,name=f'fw-{cid}-{mid}').start()
        return True

    def _collect_album(self,msg,txs,day,targets,on_complete):
        src=int(msg['chat']['id']);group=str(msg.get('_batch_group_id') or msg.get('media_group_id'))
        key=(src,group)
        with self._album_guard:
            state=self._albums.get(key)
            if state is None:
                state={'messages':{},'timer':None}
                self._albums[key]=state
            state['messages'].setdefault(int(msg['message_id']),
                (msg,txs,day,targets,on_complete))
            if state['timer'] is not None:state['timer'].cancel()
            timer=threading.Timer(self.album_delay,self._flush_album,args=(key,))
            timer.daemon=True;state['timer']=timer
            timer.start()

    def _flush_album(self,key):
        with self._album_guard:
            state=self._albums.pop(key,None)
        if not state:return
        items=[v for _,v in sorted(state['messages'].items())]
        if not items:return
        src=key[0]
        targets={int(t['dest_chat']):t for msg,tx,day,rt,cb in items for t in rt}
        ok_by_mid={int(msg['message_id']):True for msg,*_ in items}
        for dst,rule in targets.items():
            if src in self.rules._disabled() or dst in self.rules._disabled() or not self.permission_guard(src,dst,bool(rule['finance_enabled'])) or not self._active(src,dst,bool(rule['finance_enabled'])):
                for msg,*_ in items:ok_by_mid[int(msg['message_id'])]=False
                continue
            batch=[item for item in items if any(int(t['dest_chat'])==dst for t in item[3])]
            if not batch:continue
            if len(batch)<2:
                msg,tx,day,_,_=batch[0]
                if not self.deliver(msg,rule,tx,day):ok_by_mid[int(msg['message_id'])]=False
                continue
            ids=[int(item[0]['message_id']) for item in batch]
            # IDs are unique, ordered; 2..100 is Telegram's batch API range.
            for start in range(0,len(batch),100):
                group=batch[start:start+100]
                group_ids=ids[start:start+100]
                claimed=[]
                for msg,tx,day,_,_ in group:
                    mid=int(msg['message_id'])
                    finflag=bool(rule['finance_enabled'] and tx)
                    if finflag:
                        try:self._ensure_finance(src,mid,dst)
                        except Exception:LOG.exception('Album finance deferred src=%s msg=%s dst=%s',src,mid,dst)
                    row=self.rules.claim(src,mid,dst,finflag,
                                          encode_saved_finance(tx) if finflag else '',day)
                    if row.get('fresh'):
                        if not self._confirm_claim(src,mid,dst):
                            ok_by_mid[mid]=False;continue
                        claimed.append((msg,tx,day))
                    elif row.get('status')=='sent':
                        # Duplicate webhook/replay: finish pending finance only.
                        self.deliver(msg,rule,tx,day)
                    else:
                        ok_by_mid[mid]=False
                if not claimed:continue
                permitted=[]
                for item in claimed:
                    mid=int(item[0]['message_id']);latest=self.rules.delivery(src,mid,dst)
                    if self.permission_guard(src,dst,bool(rule['finance_enabled'])) and self._active(src,dst,bool(rule['finance_enabled'])) and not str((latest or {}).get('error') or '').startswith('module_paused:'):permitted.append(item)
                    else:
                        self.rules.release_unsent(src,mid,dst);self.rules.hold_pending(src,[dst],financial_only=bool(rule['finance_enabled']),normal_only=not bool(rule['finance_enabled']));self.mark_dirty();ok_by_mid[mid]=False
                claimed=permitted
                if not claimed:continue
                if len(claimed)==1:
                    msg,tx,day=claimed[0]
                    try:
                        kwargs={'chat_id':dst,'from_chat_id':src,'message_id':int(msg['message_id'])}
                        res=self.tg.call('copyMessage',kwargs,timeout=15)
                        self.rules.record_copy(src,int(msg['message_id']),dst,int(res['message_id']))
                        self.deliver(msg,rule,tx,day)
                        self.mark_dirty()
                    except Exception as exc:
                        self._failed_delivery(src,int(msg['message_id']),dst,exc)
                        ok_by_mid[int(msg['message_id'])]=False
                    continue
                fresh_ids=[int(item[0]['message_id']) for item in claimed]
                all_forwarded=all(item[0].get('forward_origin') or item[0].get('forward_from')
                                  for item in claimed)
                method='forwardMessages' if all_forwarded else 'copyMessages'
                kwargs={'chat_id':dst,'from_chat_id':src,'message_ids':fresh_ids}
                try:
                    try:result=self.tg.call(method,kwargs,timeout=20)
                    except Exception as exc:
                        if method!='forwardMessages' or getattr(exc,'code',0) not in (400,403):raise
                        result=self.tg.call('copyMessages',kwargs,timeout=20)
                    if not isinstance(result,list) or len(result)!=len(fresh_ids):
                        # Telegram may skip some protected messages. Do not
                        # guess which returned message ID belongs to which source.
                        raise RuntimeError('PARTIAL_BATCH_COPY_AMBIGUOUS')
                    for (msg,tx,day),out in zip(claimed,result):
                        self.rules.record_copy(src,int(msg['message_id']),dst,int(out['message_id']))
                        self.mark_dirty()
                        if not self.deliver(msg,rule,tx,day):
                            ok_by_mid[int(msg['message_id'])]=False
                except Exception as exc:
                    for msg,_,_ in claimed:
                        self._failed_delivery(src,int(msg['message_id']),dst,exc)
                        ok_by_mid[int(msg['message_id'])]=False
                    LOG.warning('Album batch delivery failed src=%s dst=%s count=%s reason=%s',
                                src,dst,len(claimed),type(exc).__name__)
        for msg,tx,day,rt,callback in items:
            if callback and ok_by_mid[int(msg['message_id'])]:
                try:callback()
                except Exception:LOG.exception('Album on_complete failed')

    def _confirm_claim(self,src,mid,dst):
        self.mark_dirty()
        if self.confirm(src,'forwarding'):return True
        # No Telegram call was made; safe to return to queued for another attempt.
        self.rules.release_unsent(src,mid,dst);self.mark_dirty()
        return False

    def deliver(self,msg,rule,tx=None,day=''):
        cid=int(msg['chat']['id']);mid=int(msg['message_id']);dst=int(rule['dest_chat'])
        if cid in self.rules._disabled() or dst in self.rules._disabled():return False
        txs=as_transactions(tx)
        finflag=bool(rule['finance_enabled'] and txs)
        if not self.permission_guard(cid,dst,finflag) or not self._active(cid,dst,finflag):return False
        prior=self.rules.delivery(cid,mid,dst)
        if prior and str(prior.get('error') or '').startswith('module_paused:'):return False
        if prior is None:
            self._reserve_confirm(cid,mid,[rule],txs,day)
        finish_finance=True
        if finflag:
            try:finish_finance=self._ensure_finance(cid,mid,dst)
            except Exception:
                LOG.exception('Forward finance deferred src=%s msg=%s dst=%s',cid,mid,dst)
                finish_finance=False
        row=self.rules.claim(cid,mid,dst,finflag,encode_saved_finance(txs) if finflag else '',day)
        if row.get('fresh'):
            if not self._confirm_claim(cid,mid,dst):return False
            if not self.permission_guard(cid,dst,finflag) or not self._active(cid,dst,finflag):
                self.rules.release_unsent(cid,mid,dst);self.mark_dirty();return False
            latest=self.rules.delivery(cid,mid,dst)
            if latest and str(latest.get('error') or '').startswith('module_paused:'):
                self.rules.release_unsent(cid,mid,dst);self.mark_dirty();return False
            kwargs={'chat_id':dst,'from_chat_id':cid,'message_id':mid}
            reply=(msg.get('reply_to_message') or {}).get('message_id')
            if reply:
                linked=self.rules.linked_reply(cid,int(reply),dst)
                if linked:kwargs['reply_parameters']={'message_id':linked,'allow_sending_without_reply':True}
            try:
                # Preserve Telegram forward attribution whenever available.
                # When forwarding is prohibited, copy the content as fallback.
                method=('forwardMessage' if msg.get('forward_origin') or
                        msg.get('forward_from') or msg.get('forward_sender_name')
                        else 'copyMessage')
                try:result=self.tg.call(method,kwargs,timeout=15)
                except Exception as exc:
                    if method!='forwardMessage' or getattr(exc,'code',0) not in (400,403):raise
                    result=self.tg.call('copyMessage',kwargs,timeout=15)
                newmid=int(result['message_id'])
                self.rules.record_copy(cid,mid,dst,newmid)
                self.mark_dirty()
                LOG.info('FORWARD sent src=%s msg=%s dst=%s dest_msg=%s',cid,mid,dst,newmid)
            except Exception as exc:
                self.rules.failed(cid,mid,dst,('finance_pending:' if finflag and not finish_finance else '')+str(exc))
                self.mark_dirty()
                LOG.warning('FORWARD failed src=%s msg=%s dst=%s type=%s code=%s',cid,mid,dst,type(exc).__name__,getattr(exc,'code',0))
                return False
        elif row.get('status')=='sent':
            newmid=int(row.get('dest_message') or 0)
        else:
            # failed/claimed copies only through explicit retry; avoid duplicates.
            LOG.info('FORWARD skipped src=%s msg=%s dst=%s status=%s',cid,mid,dst,row.get('status'))
            return False
        if finflag or row.get('finance_enabled'):
            self._bind_copy(cid,mid,dst,newmid)
            # A sent copy may be awaiting finance confirmation, but no duplicate
            # Telegram transmission is needed to retry it.
        return bool(finish_finance)

    def recover_queued(self,limit=300,financial_only=False,only_src=None,only_dst=None):
        """Cold-start recovery for jobs not yet sent; claimed jobs stay manual."""
        count=0
        for chat in self.rules.known_chats():
            src=int(chat['chat_id'])
            # Historical restored directories alone never authorize sources.
            if (only_src is not None and src!=int(only_src)) or not self.rules.registered(src):continue
            for r in self.rules.queued(src,limit=max(0,limit-count),financial_only=financial_only,dst=only_dst):
                if count>=limit:return count
                try:
                    raw=r.get('tx_text') or ''
                    financial=bool(r['finance_enabled'] and raw)
                    if not self.permission_guard(src,int(r['dest_chat']),financial) or not self._active(src,int(r['dest_chat']),financial):continue
                    tx=parse_saved_finance(raw) if raw else ()
                    message={'chat':{'id':src},'message_id':int(r['source_message']), 'text':raw}
                    rule={'dest_chat':int(r['dest_chat']), 'finance_enabled':int(financial),
                          'normal_enabled':1}
                    self.deliver(message,rule,tx,r['day_key'])
                    count+=1
                except Exception:LOG.exception('Queued recovery failed src=%s message=%s',src,r['source_message'])
        return count

    def recover_finance(self,limit=100):
        count=0
        for chat in self.rules.known_chats():
            src=int(chat['chat_id'])
            if not self.rules.registered(src):continue
            for r in self.rules.pending_finance(src,max(0,limit-count)):
                dst=int(r['dest_chat'])
                if count>=limit:return count
                if not self.route_active(src,dst):continue
                try:
                    self._ensure_finance(src,int(r['source_message']),dst)
                    if r['dest_message']:self._bind_copy(src,int(r['source_message']),dst,int(r['dest_message']))
                except Exception:LOG.exception('Pending finance recovery src=%s msg=%s dst=%s',src,r['source_message'],dst)
                count+=1
        return count

    def repair_finance(self,src,dst,limit=20):
        if not self.route_active(src,dst) or not self.permission_guard(src,dst,True):return 0
        rows=self.rules.missing_finance(src,dst,min(100,limit))
        if not rows or not capacity_available():return 0
        def work():
            for row in rows:
                if not self.route_active(src,dst):break
                try:self._ensure_finance(src,int(row['source_message']),dst)
                except Exception:LOG.exception('Manual finance repair src=%s dst=%s',src,dst)
        threading.Thread(target=work,daemon=True,name=f'fw-finance-repair-{src}').start()
        return len(rows)

    def retry_errors(self,src,limit=20,dst=None):
        rows=list({(r['source_message'],r['dest_chat']):r for r in self.rules.undelivered(src,limit)+self.rules.pending_finance(src,limit)}.values())
        if dst is not None:rows=[r for r in rows if int(r['dest_chat'])==int(dst)]
        rows=[r for r in rows if int(src) not in self.rules._disabled() and int(r['dest_chat']) not in self.rules._disabled() and not str(r.get('error') or '').startswith('module_paused:')][:limit]
        if not rows or not capacity_available():return 0
        def work():
            for r in rows:
                mid,dst=int(r['source_message']),int(r['dest_chat'])
                if int(src) in self.rules._disabled() or dst in self.rules._disabled() or not self.permission_guard(src,dst,bool(r['finance_enabled'])):continue
                try:
                    if r['finance_enabled']:self._ensure_finance(src,mid,dst)
                    if r['status']=='sent':
                        self._bind_copy(src,mid,dst,int(r['dest_message']));continue
                    # Explicit operator retry only. An uncertain prior send
                    # can still duplicate the Telegram message, not the ledger.
                    if not self.rules.retry_failed(src,mid,dst):continue
                    if not self.confirm(src,'forwarding'):
                        self._failed_delivery(src,mid,dst,RuntimeError('Retry claim not confirmed'));continue
                    if not self.permission_guard(src,dst,bool(r['finance_enabled'])) or not self._active(src,dst,bool(r['finance_enabled'])):
                        self.rules.release_unsent(src,mid,dst);self.mark_dirty();continue
                    res=self.tg.call('copyMessage',{'chat_id':dst,'from_chat_id':int(src),'message_id':mid},timeout=15)
                    newmid=int(res['message_id']);self.rules.record_copy(src,mid,dst,newmid)
                    self._bind_copy(src,mid,dst,newmid);self.mark_dirty()
                except Exception as exc:
                    self._failed_delivery(src,mid,dst,exc)
                    LOG.warning('Forward retry failed %s:%s->%s: %s',src,mid,dst,type(exc).__name__)
        threading.Thread(target=work,daemon=True,name=f'fw-retry-{src}').start()
        return len(rows)

    @staticmethod
    def source_parts(rows):
        return {int(r['event_key'].rsplit(':p',1)[1]) if re.search(r':p[2-4]$',r['event_key']) else 1:
            (Transaction(r['amount_minor'],r['currency'],r['note'],bool(r['ambiguous'])),r['day_key'],r['uid']) for r in rows}

    def propagate_finance_change(self,src,source_mid,new_tx=None,day=None,delete=False,*,source_backed=False):
        """Sync only recorded deliveries; source ledger wins over local edits.

        Source-backed edits reread current rows, including gaps and per-part
        dates. A stale worker checks again after Telegram I/O, without a lock.
        """
        def current():
            if source_backed:
                rows=self.fin.source_event_rows(src,f'tg:{src}:{source_mid}')
                return self.source_parts(rows)
            txs=() if delete else as_transactions(new_tx)
            origins=self._source_uids(src,source_mid,len(txs)) if txs else ()
            return {i:(tx,day,origins[i-1]) for i,tx in enumerate(txs,1)}
        initial=current()
        if self.rules.update_finance_payload(src,source_mid,encode_saved_finance([v[0] for _,v in sorted(initial.items())]),day):self.mark_dirty()
        all_rows={r['dest_chat']:r for r in self.rules.deliveries(src,source_mid)}
        all_rows.update({r['dest_chat']:r for r in self.rules.finance_deliveries(src,source_mid)})
        for row in all_rows.values():
            dst=int(row['dest_chat']);dm=row['dest_message']
            if not self.permission_guard(src,dst,bool(row['finance_enabled'])) or str(row.get('error') or '').startswith('module_paused:'):continue
            event=f'fwd:{src}:{source_mid}:{dst}'
            try:
                # Recheck after network completion to reconcile an overlapping edit.
                for attempt in range(3):
                    if not self.permission_guard(src,dst,bool(row['finance_enabled'])):break
                    parts=current()
                    parts={i:(tx,d or row['day_key'],uid) for i,(tx,d,uid) in parts.items()}
                    if row['finance_enabled']:
                        with self._finance_lock(src,source_mid,dst):
                            parts=current()
                            parts={i:(tx,d or row['day_key'],uid) for i,(tx,d,uid) in parts.items()}
                            changed=self.fin.physical_storage().sync_linked_parts(dst,event,src,parts,int(dm or 0))
                            if changed:self.mark_dirty();self.panel_changed(dst)
                            if not row.get('finance_done',True) and self.confirm(dst,'finance'):
                                self.rules.mark_finance(src,source_mid,dst);self.mark_dirty()
                    if not dm:break
                    text=encode_saved_finance([v[0] for _,v in sorted(parts.items())])
                    try:
                        if parts:self.tg.call('editMessageText',{'chat_id':dst,'message_id':dm,'text':text})
                        elif delete or source_backed:self.tg.call('deleteMessage',{'chat_id':dst,'message_id':dm})
                    except Exception as exc:
                        reason=str(exc).lower()
                        if parts and ('no text' in reason or 'there is no text' in reason):
                            try:self.tg.call('editMessageCaption',{'chat_id':dst,'message_id':dm,'caption':text})
                            except Exception:LOG.warning('Finance copy caption not editable dst=%s mid=%s',dst,dm)
                        elif 'message is not modified' not in reason:
                            LOG.warning('Finance copy Telegram update failed dst=%s mid=%s type=%s',dst,dm,type(exc).__name__)
                    if not source_backed or parts==current():break
                else:LOG.warning('Finance source changed during copy reconciliation src=%s mid=%s dst=%s',src,source_mid,dst)
            except Exception:LOG.exception('Finance link update failed dst=%s',dst)
        if source_backed:
            latest=current()
            if latest!=initial and self.rules.update_finance_payload(src,source_mid,encode_saved_finance([v[0] for _,v in sorted(latest.items())]),day):self.mark_dirty()
