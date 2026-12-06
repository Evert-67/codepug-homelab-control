"""Release protocol, local updater and real hub API tests. No real host actions."""
import hashlib, io, json, os, sqlite3, subprocess, tempfile, threading, unittest, zipfile
from pathlib import Path
from http.server import ThreadingHTTPServer
from urllib.request import Request, build_opener, HTTPCookieProcessor
from urllib.error import HTTPError
from http.cookiejar import CookieJar, DefaultCookiePolicy
from unittest.mock import patch
from hub import server as hub
from agent import agent
from release import updater, protocol

major,minor,patch_number=map(int,hub.VERSION.split('.')); V=f'{major}.{minor}.{patch_number+1}'; TARGET=V+'@'+'a'*64
NODES=hub.RELEASE_NODES

class ReleaseAPI(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.patches=patch.multiple(hub,DATA_PATH=Path(self.tmp.name)/'db.sqlite3',TOKEN_MAP={n:'token-'+n for n in NODES},MCP_KEY='bridge',PASSWORD_HASH='pbkdf2_sha256$'+('ab'*16)+'$'+hashlib.pbkdf2_hmac('sha256',b'password123456',bytes.fromhex('ab'*16),600000).hex())
        self.patches.start();self.addCleanup(self.patches.stop)
        env=patch.dict(os.environ,{'COOKIE_SECURE':'true'});env.start();self.addCleanup(env.stop)
        hub.init_db()
        with hub.db() as c:
            for n in NODES:c.execute('INSERT INTO nodes VALUES(?,?,?)',(n,hub.now(),json.dumps({'agent_version':hub.VERSION,'updater_ready':True})))
            hub.event(c,'','legacy','Existing audit survives')
        self.srv=ThreadingHTTPServer(('127.0.0.1',0),hub.HubHandler); self.t=threading.Thread(target=self.srv.serve_forever,daemon=True);self.t.start()
        self.addCleanup(self.close)
        self.client=build_opener(HTTPCookieProcessor(CookieJar(policy=DefaultCookiePolicy(secure_protocols=("https","http")))));self.csrf=''
    def close(self): self.srv.shutdown();self.srv.server_close();self.t.join(timeout=2)
    def req(self,path,body=None,headers=None,expected=200):
        req=Request('http://127.0.0.1:'+str(self.srv.server_port)+path,data=None if body is None else json.dumps(body).encode(),headers={**({'Content-Type':'application/json'} if body is not None else {}),**(headers or {})})
        try:
            with self.client.open(req,timeout=5) as r: code=r.status;d=json.load(r)
        except HTTPError as e:code=e.code;d=json.load(e)
        self.assertEqual(code,expected,d);return d
    def login(self): self.csrf=self.req('/api/login',{'password':'password123456'})['csrf']
    def owner(self,path,body={},expected=200): return self.req(path,body,{'X-CSRF-Token':self.csrf},expected)
    def proposal(self): return self.req('/api/mcp/release-request',{'target':TARGET,'reason':'test'},{'X-MCP-Key':'bridge'},201)['id']
    def poll(self,node): return self.req('/api/agent/next',headers={'X-Node':node,'Authorization':'Bearer token-'+node})['job']
    def result(self,node,j,ok): return self.req('/api/agent/result',{'node':node,'id':j['id'],'ok':ok,'result':{'summary':'test'}},{'X-Node':node,'Authorization':'Bearer token-'+node})
    def state(self): return self.req('/api/mcp/releases',headers={'X-MCP-Key':'bridge'})['rollouts'][0]
    def test_approval_and_full_order(self):
        rid=self.proposal();self.assertEqual(self.state()['status'],'pending')
        for n in NODES:self.assertIsNone(self.poll(n))
        self.req('/api/releases/'+rid+'/approve',{}, {'X-MCP-Key':'bridge'},401)
        self.login();self.req('/api/releases/'+rid+'/approve',{},expected=403)
        self.owner('/api/releases/'+rid+'/approve')
        self.owner('/api/releases/'+rid+'/approve',expected=409)
        for pos,node in enumerate([*NODES,'EB-UBU-HOME']):
            for n in NODES:
                if n!=node:self.assertIsNone(self.poll(n))
            j=self.poll(node);self.assertIsNotNone(j);self.assertEqual(j['action'],'release_agent' if pos<4 else 'release_hub');self.assertEqual(j['target'],TARGET)
            self.assertIsNone(self.poll(node));self.result(node,j,True)
        self.assertEqual(self.state()['status'],'completed')
        with hub.db() as c:self.assertTrue(c.execute("SELECT 1 FROM events WHERE kind='legacy'").fetchone())
    def test_failure_stops_remaining(self):
        rid=self.proposal();self.login();self.owner('/api/releases/'+rid+'/approve');j=self.poll(NODES[0]);self.result(NODES[0],j,False)
        r=self.state();self.assertEqual(r['status'],'failed');self.assertEqual([x['status'] for x in r['steps']],['failed']+['cancelled']*4)
        for n in NODES:self.assertIsNone(self.poll(n))
    def test_stop_does_not_interrupt_current(self):
        rid=self.proposal();self.login();self.owner('/api/releases/'+rid+'/approve');j=self.poll(NODES[0]);self.owner('/api/releases/'+rid+'/stop')
        self.assertEqual(self.state()['status'],'stopping');self.result(NODES[0],j,True);self.assertEqual(self.state()['status'],'cancelled')
        for n in NODES:self.assertIsNone(self.poll(n))
    def test_no_generic_release_job_or_unsafe_target(self):
        self.req('/api/mcp/request',{'node':NODES[0],'action':'release_agent','target':TARGET},{'X-MCP-Key':'bridge'},400)
        self.req('/api/mcp/release-request',{'target':'https://evil.test/a'},{'X-MCP-Key':'bridge'},400)
        self.req('/api/mcp/release-request',{'target':'1.2.0@'+'a'*64},{'X-MCP-Key':'bridge'},400)
    def test_preflight_rechecked_and_expiration(self):
        rid=self.proposal();self.login()
        with hub.db() as c:c.execute('UPDATE nodes SET seen_at=0 WHERE name=?',(NODES[0],))
        self.owner('/api/releases/'+rid+'/approve',expected=409)
        with hub.db() as c:c.execute('UPDATE nodes SET seen_at=?',(hub.now(),))
        self.owner('/api/releases/'+rid+'/approve')
        with hub.db() as c:c.execute('UPDATE rollouts SET approved_at=?',(hub.now()-7300,))
        self.assertIsNone(self.poll(NODES[1]));self.assertEqual(self.state()['status'],'failed')
    def test_no_parallel_maintenance(self):
        rid=self.proposal();self.login();self.owner('/api/profiles',{'node':NODES[0],'profile':'standard'});j=self.owner('/api/requests',{'node':NODES[0],'action':'apt_upgrade'},201)['id']
        self.owner('/api/releases/'+rid+'/approve');self.owner('/api/requests/'+j+'/approve',expected=409)
    def test_denial(self):
        rid=self.proposal();self.login();self.owner('/api/releases/'+rid+'/deny');self.assertEqual(self.state()['status'],'denied')
        self.assertTrue(all(x['status']=='denied' for x in self.state()['steps']))

    def test_newly_enrolled_agent_in_release_plan(self):
        node='NEW-LINUX'
        with hub.db() as c:
            c.execute('INSERT INTO enrolled_agents VALUES(?,?,?)',(node,'hash',hub.now()))
            c.execute('INSERT INTO nodes VALUES(?,?,?)',(node,hub.now(),json.dumps({'agent_version':hub.VERSION,'updater_ready':True})))
        rid=self.proposal()
        steps=self.state()['steps']
        self.assertIn(node,[j['node'] for j in steps])
        self.assertEqual(len(steps),len(NODES)+2)
        self.assertEqual(steps[-1]['action'],'release_hub')
        self.assertEqual(steps[-1]['node'],'EB-UBU-HOME')
        self.login()
        self.owner('/api/releases/'+rid+'/approve')

    def test_changed_membership_requires_new_approval(self):
        rid=self.proposal()
        self.login()
        with hub.db() as c:
            c.execute('INSERT INTO enrolled_agents VALUES(?,?,?)',('NEW-LINUX','hash',hub.now()))
            c.execute('INSERT INTO nodes VALUES(?,?,?)',('NEW-LINUX',hub.now(),json.dumps({'agent_version':hub.VERSION,'updater_ready':True})))
        self.owner('/api/releases/'+rid+'/approve',expected=409)
        self.assertEqual(self.state()['status'],'pending')
        for n in NODES:self.assertIsNone(self.poll(n))

class ReleaseVerification(unittest.TestCase):
    def test_target_validation(self):
        self.assertEqual(protocol.parse_target(TARGET),(V,'a'*64))
        for bad in ['1.4@'+'a'*64,'01.4.0@'+'a'*64,'1.4.0@'+'z'*64,'../../x','1.4.0@'+'a'*64+'\n']:
            with self.assertRaises(ValueError): protocol.parse_target(bad)
    def test_zip_fixed_paths(self):
        with tempfile.TemporaryDirectory() as t:
            for name in ('../agent.py','/etc/shadow','agent/extra.py'):
                b=io.BytesIO()
                with zipfile.ZipFile(b,'w') as z:z.writestr(name,'oops')
                with self.assertRaises(ValueError):updater.extract(b.getvalue(),Path(t),'agent')
    def test_signature_asset_and_tamper(self):
        # A real ephemeral RSA key and OpenSSL verification. Never package test key.
        with tempfile.TemporaryDirectory() as t:
            p=Path(t); key=p/'private.pem';pub=p/'public.pem'
            subprocess.run(['openssl','genpkey','-algorithm','RSA','-pkeyopt','rsa_keygen_bits:2048','-out',str(key)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            subprocess.run(['openssl','pkey','-in',str(key),'-pubout','-out',str(pub)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            data=b'test release asset'; manifest=json.dumps({'schema':1,'updater_protocol':1,'version':V,'assets':{a:{'sha256':protocol.digest(data),'size':len(data)} for a in protocol.ASSETS}}).encode()
            (p/'sign.json').write_bytes(manifest)
            subprocess.run(['openssl','dgst','-sha256','-sign',str(key),'-out',str(p/'sign.sig'),str(p/'sign.json')],check=True)
            sig=(p/'sign.sig').read_bytes();target=V+'@'+protocol.digest(manifest)
            assets=[{'name':n,'id':i,'state':'uploaded'} for i,n in enumerate(('manifest.json','manifest.sig',*protocol.ASSETS),1)]
            meta=json.dumps({'tag_name':'v'+V,'assets':assets}).encode()
            responses={1:manifest,2:sig,3:data,4:data}
            def fetch(url,*args):return meta if '/tags/' in url else responses[int(url.rsplit('/',1)[1])]
            with patch.object(updater,'settings',return_value={'repository':'test/private','token':'read-only'}),patch.object(updater,'KEY',pub),patch.object(updater,'fetch',side_effect=fetch):
                self.assertEqual(updater.verified_asset(target,'agent',p),data)
                responses[3]=b'x'*len(data)
                with self.assertRaises(ValueError):updater.verified_asset(target,'agent',p)
                responses[3]=data;responses[2]=b'bad signature'
                with self.assertRaises(subprocess.CalledProcessError):updater.verified_asset(target,'agent',p)
                responses[2]=sig;responses[1]=manifest+b' '
                with self.assertRaises(ValueError):updater.verified_asset(target,'agent',p)
    def test_redirect_drops_token(self):
        req=Request('https://api.github.com/repos/a/b/releases/assets/1',headers={'Authorization':'Bearer secret'})
        redirect=updater.SafeRedirect();r=redirect.redirect_request(req,None,302,'',{},'https://release-assets.githubusercontent.com/a')
        self.assertIsNone(r.get_header('Authorization'))
        with self.assertRaises(ValueError):redirect.redirect_request(req,None,302,'',{},'https://attacker.test/a')
    def test_agent_downgrade_rejected_before_changes(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);(p/'VERSION').write_text('1.4.0')
            with patch.object(updater,'AGENT',p),patch.object(updater,'run') as run:
                with self.assertRaises(ValueError):updater.agent_install(p,'1.3.0',p)
                run.assert_not_called()
    def test_agent_rollback_on_restart_failure(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t); installed=p/'installed';installed.mkdir();src=p/'src';(src/'agent').mkdir(parents=True);b=p/'backup';b.mkdir()
            for n in ('agent.py','release_protocol.py'):(installed/n).write_text('old');(src/'agent'/n).write_text('new')
            (installed/'VERSION').write_text('1.3.0');(src/'VERSION').write_text(V)
            with patch.object(updater,'AGENT',installed),patch.object(updater,'ROOT',p),patch.object(updater,'run',side_effect=[None,subprocess.CalledProcessError(1,'restart'),None]):
                with self.assertRaises(subprocess.CalledProcessError):updater.agent_install(src,V,b)
            self.assertEqual((installed/'VERSION').read_text(),'1.3.0');self.assertEqual((installed/'agent.py').read_text(),'old')
    def test_agent_requires_https_and_optin(self):
        with patch.object(agent,'HUB','http://lan'),patch.object(agent,'policy',return_value={'allow_release_updates':True}):self.assertFalse(agent.updater_ready())
        with patch.object(agent,'updater_ready',return_value=False):self.assertFalse(agent.queue_release({'action':'release_agent','target':TARGET,'id':'a'*24})['ok'])
    def test_durable_queue_no_overwrite(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);q=p/'job.json';j={'action':'release_agent','target':TARGET,'id':'a'*24}
            with patch.object(agent,'UPDATER_ROOT',p),patch.object(agent,'QUEUE',q),patch.object(agent,'updater_ready',return_value=True):
                self.assertIsNone(agent.queue_release(j));self.assertFalse(agent.queue_release({**j,'id':'b'*24})['ok']);self.assertEqual(json.loads(q.read_text())['id'],'a'*24)
    def test_interrupted_worker_does_not_reexecute(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);q=p/'job.json';q.write_text(json.dumps({'state':'working','id':'a'*24}))
            with patch.object(updater,'ROOT',p),patch.object(updater,'QUEUE',q),patch.object(updater,'work') as work,patch.object(updater,'send_result') as send:
                updater.main();work.assert_not_called();self.assertFalse(send.call_args.args[0]['result']['ok']);self.assertFalse(q.exists());self.assertTrue((p/'history'/('a'*24+'.json')).exists())
