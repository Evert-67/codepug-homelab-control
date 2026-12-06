"""Run with python3 -m unittest discover -s tests -v (stdlib only)."""
import hashlib
import http.cookiejar
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, build_opener, HTTPCookieProcessor

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hub import server as hub
from agent import agent


class HubIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        hub.DATA_PATH = Path(cls.temp.name) / 'test.sqlite3'
        hub.TOKEN_MAP = {'EB-UBU-HOME': 'our-test-agent-token'}
        hub.MCP_KEY = 'our-test-mcp-secret'
        pwd='sufficiently-long-pass'
        salt=b'fixed-test-salt0'
        digest=hashlib.pbkdf2_hmac('sha256',pwd.encode(),salt,600000)
        hub.PASSWORD_HASH='pbkdf2_sha256$'+salt.hex()+'$'+digest.hex()
        hub.init_db()
        cls.http=ThreadingHTTPServer(('127.0.0.1',0),hub.HubHandler)
        cls.url='http://127.0.0.1:'+str(cls.http.server_port)
        cls.thread=threading.Thread(target=cls.http.serve_forever,daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown()
        cls.http.server_close()
        cls.thread.join(timeout=3)
        cls.temp.cleanup()

    def setUp(self):
        self.cookiejar=http.cookiejar.CookieJar()
        self.client=build_opener(HTTPCookieProcessor(self.cookiejar))
        self.csrf=''

    def call(self,path,body=None,headers=None,expected=200):
        h=headers or {}
        if body is not None:
            h={**h,'Content-Type':'application/json'}
        req=Request(self.url+path, headers=h, data=json.dumps(body).encode() if body is not None else None)
        try:
            with self.client.open(req,timeout=3) as resp:
                status=resp.status
                obj=json.load(resp)
        except HTTPError as e:
            status=e.code
            obj=json.load(e)
        self.assertEqual(status,expected,(path,obj))
        return obj

    def login(self):
        res=self.call('/api/login',{'password':'sufficiently-long-pass'})
        self.csrf=res['csrf']

    def post_owner(self,path,value,expected=200):
        return self.call(path,value,{'X-CSRF-Token':self.csrf},expected)

    def headers_agent(self, valid=True):
        return {'Authorization':'Bearer '+('our-test-agent-token' if valid else 'revoked-token'),
                'X-Node':'EB-UBU-HOME'}

    def headers_mcp(self):
        return {'X-MCP-Key':'our-test-mcp-secret'}

    def test_01_authentication_and_csrf(self):
        self.call('/api/dashboard',expected=401)
        self.call('/api/login',{'password':'wrong-pass'},expected=401)
        self.login()
        self.call('/api/dashboard')
        self.call('/api/requests',{'node':'EB-UBU-HOME','action':'snapshot'},expected=403)

    def test_02_mcp_request_needs_human_approval(self):
        self.login()
        self.post_owner('/api/profiles',{'node':'EB-UBU-HOME','profile':'standard'})
        job=self.call('/api/mcp/request',{'node':'EB-UBU-HOME','action':'apt_upgrade'},self.headers_mcp(),201)
        self.assertEqual(job['status'],'pending')
        waiting=self.call('/api/agent/next',headers=self.headers_agent())
        self.assertIsNone(waiting['job'])
        self.call('/api/requests/'+job['id']+'/approve',{},self.headers_mcp(),403)
        self.login()
        self.post_owner('/api/requests/'+job['id']+'/approve',{})
        claimed=self.call('/api/agent/next',headers=self.headers_agent())
        self.assertEqual(claimed['job']['id'],job['id'])
        self.call('/api/agent/result',{'node':'EB-UBU-HOME','id':job['id'],
                    'ok':True,'result':{'summary':'Testcontrole voltooid'}},self.headers_agent())
        dashboard=self.call('/api/dashboard')
        self.assertEqual(next(r for r in dashboard['jobs'] if r['id']==job['id'])['status'],'completed')

    def test_03_revoked_agent_cannot_poll_or_report(self):
        self.call('/api/agent/next',headers=self.headers_agent(False),expected=403)
        self.call('/api/agent/heartbeat',{'node':'EB-UBU-HOME','snapshot':{}},
                  self.headers_agent(False),expected=403)
        self.call('/api/agent/heartbeat',{'node':'EB-UBU-HOME',
                  'snapshot':{'hostname':'EB-UBU-HOME','docker':{'containers':[]}}},self.headers_agent())
        self.login()
        self.assertFalse(self.call('/api/dashboard')['nodes']['EB-UBU-HOME']['offline'])

    def test_03b_health_logs_requires_approval(self):
        self.login()
        self.post_owner('/api/profiles',{'node':'EB-UBU-HOME','profile':'read'})
        job=self.call('/api/mcp/request',{'node':'EB-UBU-HOME','action':'docker_health_logs','target':'web'},self.headers_mcp(),201)
        self.assertEqual(job['status'],'pending')
        self.assertIsNone(self.call('/api/agent/next',headers=self.headers_agent())['job'])
        self.post_owner('/api/requests/'+job['id']+'/approve',{})
        claimed=self.call('/api/agent/next',headers=self.headers_agent())['job']
        self.assertEqual(claimed['id'],job['id'])
        self.call('/api/agent/result',{'node':'EB-UBU-HOME','id':job['id'],'ok':True,'result':{'summary':'Health logs test'}},self.headers_agent())
        self.post_owner('/api/profiles',{'node':'EB-UBU-HOME','profile':'standard'})

    def test_04_request_deny_and_invalid_action(self):
        self.login()
        self.post_owner('/api/requests',{'node':'EB-UBU-HOME','action':'shell','target':'rm -rf /'},400)
        self.post_owner('/api/requests',{'node':'nonexistent','action':'snapshot','target':''},400)
        self.post_owner('/api/profiles',{'node':'EB-UBU-HOME','profile':'standard'})
        requested=self.post_owner('/api/requests',{'node':'EB-UBU-HOME','action':'apt_upgrade'},201)
        self.post_owner('/api/requests/'+requested['id']+'/deny',{})
        self.assertEqual(next(r for r in self.call('/api/dashboard')['jobs']
                              if r['id']==requested['id'])['status'],'denied')

    def test_05_local_agent_policy_blocks_changes(self):
        p={'allow_apt_refresh':False,'allow_apt_upgrade':False,'restart_containers':[]}
        for action,target in [('apt_upgrade',''),('apt_refresh',''),('restart_container','homarr')]:
            r=agent.execute(action,target,p)
            self.assertFalse(r['ok'])
            self.assertIn('Geblokkeerd',r['summary'])

    def test_06_duplicate_completion_blocked(self):
        requested=self.call('/api/mcp/request',{'node':'EB-UBU-HOME','action':'apt_simulate'},self.headers_mcp(),201)
        self.assertEqual(requested['status'],'approved')
        self.call('/api/agent/next',headers=self.headers_agent())
        b={'node':'EB-UBU-HOME','id':requested['id'],'ok':True,'result':{'summary':'ok'}}
        self.call('/api/agent/result',b,self.headers_agent())
        self.call('/api/agent/result',b,self.headers_agent(),409)

    def test_08_report_and_large_snapshot(self):
        self.call('/api/mcp/report', {'report':'test'}, expected=403)
        self.call('/api/mcp/report', {'report':'test'}, self.headers_mcp(), 201)
        self.call('/api/mcp/report', {'report':'x'*601}, self.headers_mcp(), 400)
        self.call('/api/agent/heartbeat', {'node':'EB-UBU-HOME','snapshot':{'large':'x'*140000}}, self.headers_agent())
        self.assertTrue(any(e['kind']=='mcp_report' for e in self.call('/api/mcp/events',headers=self.headers_mcp())['events']))

    def test_07_read_endpoints_and_no_untrusted_mcp(self):
        self.call('/healthz')
        self.call('/api/mcp/status',expected=403)
        self.call('/api/mcp/status',headers=self.headers_mcp())
        self.call('/api/mcp/request',{'node':'EB-UBU-HOME','action':'snapshot'},expected=403)


    def test_09_profile_permissions(self):
        node='EB-UBU-HOME'
        self.login()
        self.post_owner('/api/profiles',{'node':node,'profile':'read'})
        self.call('/api/mcp/request',{'node':node,'action':'apt_upgrade'},self.headers_mcp(),400)
        self.call('/api/profiles',{'node':node,'profile':'extended'},self.headers_mcp(),403)
        self.post_owner('/api/profiles',{'node':node,'profile':'standard'})
        j=self.call('/api/mcp/request',{'node':node,'action':'restart_container','target':'example'},self.headers_mcp(),201)
        self.assertEqual(j['status'],'approved')
        self.post_owner('/api/profiles',{'node':node,'profile':'read'})
        self.assertIsNone(self.call('/api/agent/next',headers=self.headers_agent())['job'])
        self.assertEqual(next(x for x in self.call('/api/dashboard')['jobs'] if x['id']==j['id'])['status'],'cancelled')

    def test_10_plan_sequential_failure(self):
        node='EB-UBU-HOME'
        self.login()
        self.post_owner('/api/profiles',{'node':node,'profile':'standard'})
        p=self.call('/api/mcp/plan',{'node':node,'steps':[{'action':'disk_diagnosis'},{'action':'apt_upgrade'},{'action':'snapshot'}]},self.headers_mcp(),201)
        self.assertEqual(p['status'],'pending')
        self.assertIsNone(self.call('/api/agent/next',headers=self.headers_agent())['job'])
        self.call('/api/plans/'+p['id']+'/approve',{},self.headers_mcp(),403)
        self.post_owner('/api/plans/'+p['id']+'/approve',{})
        j=self.call('/api/agent/next',headers=self.headers_agent())['job']
        self.assertEqual(j['action'],'disk_diagnosis')
        self.assertIsNone(self.call('/api/agent/next',headers=self.headers_agent())['job'])
        self.call('/api/agent/result',{'node':node,'id':j['id'],'ok':True,'result':{}},self.headers_agent())
        j=self.call('/api/agent/next',headers=self.headers_agent())['job']
        self.assertEqual(j['action'],'apt_upgrade')
        self.call('/api/agent/result',{'node':node,'id':j['id'],'ok':False,'result':{}},self.headers_agent())
        self.assertIsNone(self.call('/api/agent/next',headers=self.headers_agent())['job'])
        plan=next(x for x in self.call('/api/dashboard')['plans'] if x['id']==p['id'])
        self.assertEqual(plan['status'],'failed')
        self.assertEqual([x['status'] for x in plan['steps']],['completed','failed','cancelled'])


    def test_11_installer_payload_and_https(self):
        for name,content in hub.INSTALLER_FILES.items():
            self.assertEqual((Path(__file__).resolve().parents[1]/name).read_text(),content,name)
        with self.assertRaises(ValueError):
            hub.enrollment_installer('NEW','secret','http://example.test')
        with self.assertRaises(ValueError):
            hub.enrollment_installer('NEW','secret','https://example.test/path')
        script=hub.enrollment_installer('NEW','secret','https://example.test')
        namespace={'__name__':'installer_test'}
        exec(compile(script,'installer.py','exec'),namespace)
        self.assertIn('CP_NODE=NEW\n',namespace['CONFIG'])
        self.assertIn('CP_TOKEN=secret\n',namespace['CONFIG'])
        self.assertEqual(namespace['FILES']['VERSION'].strip(),hub.VERSION)

    def test_12_generic_storage_request(self):
        node='EB-UBU-HOME'
        self.login()
        self.post_owner('/api/profiles',{'node':node,'profile':'read'})
        for directory in ('relative','/tmp/../etc','/tmp//data'):
            self.call('/api/mcp/request',{'node':node,'action':'file_inventory','target':directory},self.headers_mcp(),400)
        j=self.call('/api/mcp/request',{'node':node,'action':'file_inventory','target':'/var/lib/docker'},self.headers_mcp(),201)
        self.assertEqual(j['status'],'approved')
        claimed=self.call('/api/agent/next',headers=self.headers_agent())['job']
        self.assertEqual(claimed['target'],'/var/lib/docker')
        self.call('/api/agent/result',{'node':node,'id':j['id'],'ok':True,'result':{}},self.headers_agent())

class GenericStorageTests(unittest.TestCase):
    def test_inventory_excludes_links_and_reports_sizes(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'data';root.mkdir()
            (root/'sub').mkdir()
            (root/'sub'/'large').write_bytes(b'x'*100)
            (root/'small').write_bytes(b'x'*10)
            (root/'outside').symlink_to('/etc',target_is_directory=True)
            (root/'link').symlink_to(root/'small')
            with patch.object(agent,'storage_inventory',return_value=[]):
                result=agent.file_inventory(str(root))
            self.assertTrue(result['ok'])
            self.assertEqual(result['logical_bytes'],110)
            self.assertEqual(result['largest'][0]['relative_path'],'sub/large')
            self.assertEqual(result['directories'][0]['relative_path'],'sub')
            self.assertFalse(agent.file_inventory('/etc')['ok'])
            self.assertFalse(agent.file_inventory(str(root/'outside'))['ok'])

    def test_storage_discovery_excludes_pseudo_filesystems(self):
        payload={'filesystems':[{'target':'/','fstype':'ext4','size':100},{'target':'/media/share','fstype':'cifs','size':200},{'target':'/proc','fstype':'proc'}]}
        with patch.object(agent,'proc',return_value={'ok':True,'output':json.dumps(payload)}):
            result=agent.storage_inventory()
        self.assertEqual([x['path'] for x in result],['/','/media/share'])
        self.assertTrue(result[1]['remote'])

class NetAlertXTests(unittest.TestCase):
    def test_import_preserves_owner_fields_and_links(self):
        with tempfile.TemporaryDirectory() as d, patch.object(hub,'DATA_PATH',Path(d)/'db.sqlite'):
            hub.init_db()
            payload={'success':True,'devices':[{'devMAC':'02:11:22:33:44:55','devName':'NAS','devIP':'10.0.0.2','devType':'NAS','devVendor':'Vendor','devStatus':'online'}]}
            with hub.db() as c:
                c.execute('BEGIN IMMEDIATE')
                self.assertEqual(hub.import_netalertx(c,'site-a',payload),1)
                ident=c.execute('SELECT id FROM devices').fetchone()['id']
                c.execute("UPDATE devices SET label='My NAS',candidate=1,ignored=1 WHERE id=?",(ident,))
                c.execute("INSERT INTO device_agents VALUES('nas-agent',?,'nas')",(ident,))
                payload['devices'][0]['devName']='Changed'
                payload['devices'][0]['devStatus']='offline'
                hub.import_netalertx(c,'site-a',payload)
                hub.import_netalertx(c,'site-b',payload)
                c.commit()
            row=hub.network_devices()[0]
            self.assertEqual(row['label'],'My NAS')
            self.assertEqual(row['ignored'],1)
            self.assertEqual(row['candidate'],1)
            self.assertEqual(row['agents'][0]['node'],'nas-agent')
            self.assertEqual(len(row['netalertx']),2)
            self.assertEqual(row['netalertx'][0]['status'],'offline')
            self.assertEqual(row['seen_at'],0)

    def test_bad_payload_and_http_opt_in(self):
        with patch.dict(os.environ,{'NETALERTX_INSTANCES_JSON':json.dumps([{'name':'lan','url':'http://10.0.0.2:20212','token':'secret'}])}):
            with self.assertRaises(ValueError):hub.netalertx_instances()
        with patch.dict(os.environ,{'NETALERTX_INSTANCES_JSON':json.dumps([{'name':'lan','url':'http://10.0.0.2:20212','token':'secret','allow_http':True}])}):
            self.assertEqual(len(hub.netalertx_instances()),1)
        with self.assertRaises(ValueError):hub.import_netalertx(None,'lan',{'success':False})

    def test_sync_failure_keeps_previous_data(self):
        with tempfile.TemporaryDirectory() as d, patch.object(hub,'DATA_PATH',Path(d)/'db.sqlite'):
            hub.init_db()
            cfg={'name':'lan','url':'https://example.test','token':'secret'}
            with hub.db() as c:
                hub.import_netalertx(c,'lan',{'success':True,'devices':[{'devMAC':'02:11:22:33:44:55','devName':'router'}]})
            with patch.object(hub,'build_opener',side_effect=OSError('failure')):
                hub.sync_netalertx(cfg)
            self.assertEqual(len(hub.network_devices()[0]['netalertx']),1)
            with hub.db() as c:
                row=c.execute('SELECT * FROM netalertx_sync').fetchone()
                self.assertEqual(row['ok'],0)
                self.assertEqual(row['count'],1)

class WakeOnLanTests(unittest.TestCase):
    def test_exact_magic_packet_and_authorized_destination(self):
        mac='02:11:22:33:44:55'
        policy={'wol_targets':{mac:'10.0.0.255'}}
        with patch.object(agent.socket,'socket') as factory:
            sock=factory.return_value.__enter__.return_value
            self.assertTrue(agent.execute('wake_on_lan',mac,policy)['ok'])
            sock.sendto.assert_called_once_with(bytes([255])*6+bytes.fromhex(mac.replace(':',''))*16,('10.0.0.255',9))
        with patch.object(agent.socket,'socket') as factory:
            self.assertFalse(agent.execute('wake_on_lan','02:11:22:33:44:66',policy)['ok'])
            factory.assert_not_called()

    def test_reject_invalid_mac_and_destination(self):
        for mac in ('00:00:00:00:00:00','ff:ff:ff:ff:ff:ff','01:11:22:33:44:55','invalid'):
            self.assertFalse(agent.valid_wol_mac(mac))
        mac='02:11:22:33:44:55'
        for ip in ('127.0.0.1','224.0.0.1','0.0.0.0','invalid'):
            self.assertEqual(agent.wol_targets({'wol_targets':{mac:ip}}),{})

    def test_send_failure_is_not_boot_success(self):
        mac='02:11:22:33:44:55'
        with patch.object(agent.socket,'socket',side_effect=OSError('network unavailable')):
            self.assertFalse(agent.wake_device(mac,{'wol_targets':{mac:'10.0.0.255'}})['ok'])

class VerifiedCopyTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.src=self.root/'source';self.src.write_bytes(b'CodePug test data'*100)
        self.dst=self.root/'destination'
        self.target=json.dumps({'source':str(self.src),'destination':str(self.dst)})
        self.policy={'file_transfer_roots':[{'path':str(self.root),'mount':str(self.root),'source':'test-storage','read':True,'write':True}]}
        self.mount=patch.object(agent.os.path,'ismount',return_value=True)
        self.mount.start();self.addCleanup(self.mount.stop)
        self.find=patch.object(agent,'proc',return_value={'ok':True,'output':'test-storage'})
        self.find.start();self.addCleanup(self.find.stop)

    def test_verified_copy_keeps_original(self):
        result=agent.copy_verified(self.target,self.policy)
        self.assertTrue(result['ok'],result)
        self.assertEqual(self.src.read_bytes(),self.dst.read_bytes())
        self.assertEqual(result['sha256'],hashlib.sha256(self.src.read_bytes()).hexdigest())
        self.assertEqual(set(self.root.iterdir()),{self.src,self.dst})

    def test_existing_destination_never_overwritten(self):
        self.dst.write_bytes(b'existing')
        self.assertFalse(agent.copy_verified(self.target,self.policy)['ok'])
        self.assertEqual(self.dst.read_bytes(),b'existing')
        self.assertTrue(self.src.exists())

    def test_missing_mount_and_wrong_source(self):
        for mounted,source in ((False,'test-storage'),(True,'wrong-storage')):
            with patch.object(agent.os.path,'ismount',return_value=mounted),patch.object(agent,'proc',return_value={'ok':True,'output':source}):
                self.assertFalse(agent.copy_verified(self.target,self.policy)['ok'])
                self.assertFalse(self.dst.exists())
                self.assertTrue(self.src.exists())

    def test_no_authorization_and_symlink(self):
        self.assertFalse(agent.copy_verified(self.target,{})['ok'])
        link=self.root/'link';link.symlink_to(self.src)
        target=json.dumps({'source':str(link),'destination':str(self.dst)})
        self.assertFalse(agent.copy_verified(target,self.policy)['ok'])
        self.assertFalse(self.dst.exists())

    def test_failed_publication_cleans_temporary_file(self):
        with patch.object(agent.os,'link',side_effect=OSError('unsupported')):
            self.assertFalse(agent.copy_verified(self.target,self.policy)['ok'])
        self.assertEqual(set(self.root.iterdir()),{self.src})

    def test_corrupted_copy_detected(self):
        original_open=agent.os.open
        def corrupt_open(path,flags,*args,**kwargs):
            if isinstance(path,str) and path.startswith('.codepug-copy-') and flags & agent.os.O_ACCMODE == agent.os.O_RDONLY:
                fd=original_open(path,agent.os.O_WRONLY,dir_fd=kwargs['dir_fd'])
                try: agent.os.write(fd,b'CORRUPTED')
                finally: agent.os.close(fd)
            return original_open(path,flags,*args,**kwargs)
        with patch.object(agent.os,'open',side_effect=corrupt_open):
            self.assertFalse(agent.copy_verified(self.target,self.policy)['ok'])
        self.assertEqual(set(self.root.iterdir()),{self.src})

class VerifiedCopyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.src=self.root/'source.bin'
        self.dst=self.root/'destination.bin'
        self.src.write_bytes(b'CodePug data'*1024)
        self.spec=json.dumps({'source':str(self.src),'destination':str(self.dst)})

    def test_copy_verifies_content_and_retains_source(self):
        with patch.object(agent,'transfer_path',side_effect=lambda path,p,role:Path(path)):
            result=agent.copy_verified(self.spec,{})
        self.assertTrue(result['ok'],result)
        self.assertEqual(self.dst.read_bytes(),self.src.read_bytes())
        self.assertEqual(result['sha256'],hashlib.sha256(self.src.read_bytes()).hexdigest())
        self.assertEqual(sorted(x.name for x in self.root.iterdir()),['destination.bin','source.bin'])

    def test_existing_destination_never_overwritten(self):
        self.dst.write_bytes(b'existing')
        with patch.object(agent,'transfer_path',side_effect=lambda path,p,role:Path(path)):
            self.assertFalse(agent.copy_verified(self.spec,{})['ok'])
        self.assertEqual(self.dst.read_bytes(),b'existing')
        self.assertTrue(self.src.exists())

    def test_failed_publication_cleans_temp_and_retains_source(self):
        with patch.object(agent,'transfer_path',side_effect=lambda path,p,role:Path(path)), patch.object(agent.os,'link',side_effect=OSError('unsupported')):
            self.assertFalse(agent.copy_verified(self.spec,{})['ok'])
        self.assertEqual(list(self.root.iterdir()),[self.src])

    def test_missing_mount_and_unapproved_root_refuse(self):
        policy={'file_transfer_roots':[{'path':str(self.root),'mount':str(self.root),'source':'//nas/share','read':True,'write':True}]}
        with patch.object(agent.os.path,'ismount',return_value=False):
            self.assertFalse(agent.copy_verified(self.spec,policy)['ok'])
        with patch.object(agent.os.path,'ismount',return_value=True), patch.object(agent,'proc',return_value={'ok':True,'output':'wrong-source'}):
            self.assertFalse(agent.copy_verified(self.spec,policy)['ok'])
        self.assertFalse(agent.copy_verified(self.spec,{})['ok'])
        self.assertFalse(self.dst.exists())
        self.assertTrue(self.src.exists())


class V11Tests(unittest.TestCase):
    def test_docker_compose_metadata(self):
        row = {'Names':'web','Image':'example','State':'running','Status':'Up (unhealthy)',
               'Labels':'secret=hidden','project.working_dir':'/private/path','Networks':'demo_default','project':'demo','service':'web','depends_on':'db:service_healthy:false,cache:service_started:false'}
        with patch.object(agent, 'proc', return_value={'ok':True,'output':json.dumps(row)}):
            c=agent.docker_status()['containers'][0]
        self.assertEqual(c['health'],'unhealthy')
        self.assertEqual(c['compose']['project'],'demo')
        self.assertEqual(c['compose']['depends_on'],'db:service_healthy:false,cache:service_started:false')
        self.assertNotIn('hidden',json.dumps(c))
        self.assertNotIn('project.working_dir',c['compose'])
        self.assertEqual(c['networks'],['demo_default'])

    def test_inventory_long_output(self):
        rows = [json.dumps({'Names': 'container'+str(i), 'Image': 'x'*100, 'State':'running', 'Status':'Up'}) for i in range(60)]
        with patch.object(agent, 'proc', return_value={'ok':True,'output':'\n'.join(rows)}) as run:
            self.assertEqual(agent.docker_status()['count'], 60)
            self.assertIsNone(run.call_args.kwargs['limit'])

    def test_docker_health_logs_policy_and_bound(self):
        policy={'log_containers':['web']}
        with patch.object(agent,'proc') as run:
            self.assertFalse(agent.execute('docker_health_logs','other',policy)['ok'])
            self.assertFalse(agent.execute('docker_health_logs','--bad',policy)['ok'])
            run.assert_not_called()
        health={'Log':[{'ExitCode':1,'Output':'password=secret123','Start':str(i)} for i in range(8)]}
        with patch.object(agent,'proc',return_value={'ok':True,'output':json.dumps(health),'stderr':'secret123'}) as run:
            result=agent.execute('docker_health_logs','web',policy)
            self.assertTrue(result['ok'])
            self.assertNotIn('secret123',result['output'])
            self.assertEqual(len(json.loads(result['output'])),5)
            self.assertEqual(run.call_args.args[0][-2:],['--','web'])

    def test_log_policy_and_redaction(self):
        policy = {'log_containers':['fileflows']}
        self.assertFalse(agent.execute('docker_logs','other',policy)['ok'])
        with patch.object(agent,'proc',return_value={'ok':True,'output':'password=secret123 Bearer abc','stderr':'secret'}) as run:
            r=agent.execute('docker_logs','fileflows',policy)
            self.assertNotIn('secret123',r['output'])
            self.assertNotIn('abc',r['output'])
            self.assertNotIn('stderr',r)
            self.assertEqual(run.call_args.args[0][-1],'fileflows')


if __name__ == '__main__':
    unittest.main()
