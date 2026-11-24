"""Stable release protocol v1: signed manifest and fixed asset names."""
import re, hashlib, json
VERSION = re.compile(r'(?:0|[1-9][0-9]{0,3})\.(?:0|[1-9][0-9]{0,3})\.(?:0|[1-9][0-9]{0,3})')
TARGET = re.compile(r'([^@]+)@([a-f0-9]{64})')
ASSETS = ('codepug-agent.zip','codepug-hub.zip')
def version_tuple(v):
    if not isinstance(v,str) or not VERSION.fullmatch(v): raise ValueError('Ongeldige releaseversie (x.y.z)')
    return tuple(map(int,v.split('.')))
def parse_target(t):
    m=TARGET.fullmatch(t) if isinstance(t,str) else None
    if not m: raise ValueError('Doel: x.y.z@sha256 (64 hextekens)')
    version_tuple(m[1]); return m[1],m[2]
def digest(data): return hashlib.sha256(data).hexdigest()
def manifest(data, target):
    v,h=parse_target(target)
    if digest(data)!=h: raise ValueError('Manifestchecksum wijkt af')
    d=json.loads(data)
    if not isinstance(d,dict) or d.get('schema')!=1 or d.get('version')!=v or d.get('updater_protocol')!=1: raise ValueError('Manifestprotocol of versie onjuist')
    a=d.get('assets')
    if not isinstance(a,dict) or set(a)!=set(ASSETS): raise ValueError('Onjuiste assets')
    for x in a.values():
        if not isinstance(x,dict) or not re.fullmatch('[a-f0-9]{64}',str(x.get('sha256',''))) or type(x.get('size')) is not int or not 0<x['size']<=32*1024*1024: raise ValueError('Ongeldige assetmetadata')
    return d
