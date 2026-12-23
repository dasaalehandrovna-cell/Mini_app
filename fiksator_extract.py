"""Shared deterministic classifier; no network, AI or implicit downloads."""
import re
from urllib.parse import urlsplit
from datetime import datetime, timezone

CATEGORIES={'maps':'Карты','addresses':'Адреса','phones':'Телефоны','contacts':'Контакты','sites':'Сайты','messengers':'Мессенджеры','email':'Почта','favorite':'Избранное'}
AUTO=tuple(k for k in CATEGORIES if k!='favorite')
URL=re.compile(r'(?i)(?:https?://|www\.|(?:maps\.app\.goo\.gl|goo\.gl/maps|t\.me|wa\.me|signal\.me)/)[^\s<>\[\]{}"«»]+')
EMAIL=re.compile(r'(?i)(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+')
PHONE=re.compile(r'(?<![\w\d])(?:\+\d[\d ()-]{7,22}\d|(?:\(\d{2,4}\)|\d{2,4})[ -]\d{3,5}[ -]\d{3,5})(?!\d)')
ADDRESS=re.compile(r'(?im)\b(?:ул(?:ица)?\.?|проспект|переулок|адрес\s*:|calle|avenida|av\.|direcci[oó]n\s*:|street|road|address\s*:|rua)\s+[^\n,;]{2,100}\d{1,6}\b[^\n;]{0,35}')
HANDLE=re.compile(r'(?<![\w.])@[A-Za-z][A-Za-z0-9_]{4,31}\b')
COORD=re.compile(r'(?<![\d.])(-?\d{1,2}\.\d{3,})\s*,\s*(-?\d{1,3}\.\d{3,})(?![\d.])')

def url_kind(url):
    try:
        u=urlsplit(url if '://' in url else 'https://'+url)
        h=(u.hostname or '').lower().rstrip('.');p=u.path.lower()
        def host(*names):return any(h==n or h.endswith('.'+n) for n in names)
        if host('maps.app.goo.gl','maps.apple.com','maps.google.com','openstreetmap.org','2gis.com','2gis.ru','waze.com','mapy.cz') or host('goo.gl') and p.startswith('/maps') or re.fullmatch(r'(?:[a-z0-9-]+\.)?google\.(?:com|[a-z]{2}|com\.[a-z]{2}|co\.[a-z]{2})',h) and p.startswith('/maps') or host('yandex.ru','yandex.com','ya.ru') and '/maps' in p:return 'maps'
        if host('t.me','telegram.me','wa.me','whatsapp.com','signal.me','signal.group','viber.com','discord.gg','discord.com','messenger.com','m.me','line.me','wechat.com'):return 'messengers'
        return 'sites'
    except ValueError:return 'sites'

def entity_text(text,e):
    try:
        b=text.encode('utf-16-le');off=int(e['offset'])*2;end=off+int(e['length'])*2
        if off<0 or end>len(b):return ''
        return b[off:end].decode('utf-16-le')
    except (KeyError,ValueError,TypeError,UnicodeError):return ''

def extract(message):
    text=str(message.get('text') or message.get('caption') or '')[:4096]
    out={}
    def add(kind,val):
        v=str(val or '').strip()[:500]
        if v and v not in out.setdefault(kind,[]) and len(out[kind])<30:out[kind].append(v)
    def link(v):
        v=str(v).rstrip('.,;:!?)')
        if v and (re.match(r'(?i)^https?://',v) or '://' not in v and not re.match(r'(?i)^[a-z][a-z0-9+.-]*:',v)):
            k=url_kind(v);add(k,v if '://' in v else 'https://'+v)
    for m in URL.finditer(text):link(m.group())
    bare_amount=bool(re.fullmatch(r'[+−–-]?\d+(?:[.,]\d+)?',text.strip()))
    for e in (message.get('entities') or message.get('caption_entities') or [])[:100]:
        if not isinstance(e,dict):continue
        t=e.get('type');v=entity_text(text,e)
        if t in ('url','text_link'):link(e.get('url') if t=='text_link' else v)
        elif t=='email':add('email',v)
        elif t=='phone_number' and not bare_amount:add('phones',v)
        elif t=='mention':add('messengers',v)
        elif t=='text_mention' and isinstance(e.get('user'),dict):
            user=e['user'];add('contacts',' '.join(str(user.get(k) or '') for k in ('first_name','last_name')).strip())
    for m in EMAIL.finditer(text):add('email',m.group())
    for m in PHONE.finditer(text):
        v=m.group();n=len(re.sub(r'\D','',v))
        if 8<=n<=15 and not bare_amount:add('phones',v)
    for m in ADDRESS.finditer(text):add('addresses',m.group().strip())
    for m in HANDLE.finditer(text):
        if not any(x.start()<=m.start()<x.end() for x in EMAIL.finditer(text)):add('messengers',m.group())
    for m in COORD.finditer(text):
        if abs(float(m[1]))<=90 and abs(float(m[2]))<=180:add('maps','https://www.google.com/maps?q='+m[1]+','+m[2])
    location=message.get('location') or (message.get('venue') or {}).get('location') or {}
    if isinstance(location,dict):
        lat,lon=location.get('latitude'),location.get('longitude')
        if type(lat) in (int,float) and type(lon) in (int,float) and abs(lat)<=90 and abs(lon)<=180:add('maps',f'https://www.google.com/maps?q={lat},{lon}')
    venue=message.get('venue') or {}
    if isinstance(venue,dict):add('addresses',venue.get('address'))
    c=message.get('contact') or {}
    if isinstance(c,dict) and c:
        add('contacts',' '.join(str(c.get(k) or '') for k in ('first_name','last_name')).strip() or c.get('phone_number'))
        add('phones',c.get('phone_number'))
    return {k:v for k,v in out.items() if v}

def project(message,allowed=AUTO,*,edited=False,manual=False):
    if message.get('has_protected_content') or (message.get('chat') or {}).get('has_protected_content'):
        return None
    cats={k:v for k,v in extract(message).items() if k in allowed}
    if not cats and not (edited or manual):return None
    text=str(message.get('text') or message.get('caption') or '')[:4096] if cats or manual else ''
    if manual:cats['favorite']=['Ручная фиксация']
    chat=message.get('chat') or {};sender=message.get('from') or {}
    if type(chat.get('id')) is not int or type(message.get('message_id')) is not int or type(message.get('date')) is not int:return None
    if chat.get('type') not in ('private','group','supergroup','channel'):return None
    title=next((line.strip() for line in text.splitlines() if line.strip()),'')
    if not title:title=next((v[0] for v in cats.values()),'Сообщение')
    username=str(chat.get('username') or '')
    mid=message['message_id'];cid=chat['id'];link=''
    if chat['type'] in ('supergroup','channel'):
        if re.fullmatch('[A-Za-z0-9_]{5,32}',username):link=f'https://t.me/{username}/{mid}'
        elif str(cid).startswith('-100'):link=f'https://t.me/c/{str(cid)[4:]}/{mid}'
    sender_name=' '.join(str(sender.get(k) or '') for k in ('first_name','last_name')).strip()
    if sender.get('is_bot') is True:
        handle=str(sender.get('username') or '')
        sender_name='🤖 '+(sender_name or 'Бот')+(' (@'+handle+')' if re.fullmatch(r'[A-Za-z0-9_]{5,32}',handle) else '')
    return {'source_chat':cid,'message_id':mid,'date':message['date'],'revision':int(message.get('edit_date') or message['date']),
            'chat_title':str(chat.get('title') or chat.get('first_name') or ('Личный чат' if cid>0 else 'Группа'))[:160],
            'sender':sender_name[:120],
            'title':title[:160],'text':text,'categories':cats,'link':link}
