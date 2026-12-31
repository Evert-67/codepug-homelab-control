import json
import os
import runpy
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock
from urllib.error import HTTPError
from urllib.request import urlopen
from agent import agent
from hub import server


def gateway(url='http://localhost'):
    stub = MagicMock()
    stub.MCPServer.return_value.tool.return_value = lambda fn: fn
    with patch.dict(sys.modules, {'mcp.server': stub}), patch.dict(os.environ, MCP_BRIDGE_KEY='test', HUB_INTERNAL=url):
        return runpy.run_path('mcp_gateway.py')


class Operations(unittest.TestCase):
    def test_marker(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'marker'
            self.assertIsNone(agent.verified_backup(path))
            path.write_text('broken secret')
            self.assertIsNone(agent.verified_backup(path))
            path.write_text('2026-12-31T01:08:00+01:00 ' + 'c'*64)
            self.assertEqual(agent.verified_backup(path)['snapshot'], 'c'*12)

    def test_fixed_probes(self):
        with patch.object(agent, 'HTTPConnection') as conn, patch.object(agent, 'proc') as proc, patch.object(agent, 'verified_backup', return_value=None):
            response = conn.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"major":4,"minor":0,"patch":1,"private":"secret"}'
            proc.return_value = {'ok':True, 'output':'Result=success\nEnvironment=secret'}
            info = agent.home_checks()
            self.assertEqual(info['immich']['version'], '4.0.1')
            self.assertNotIn('secret', str(info))
            self.assertEqual([x.args for x in conn.call_args_list], [('127.0.0.1',2283),('127.0.0.1',7575)])
            conn.return_value.request.side_effect = TimeoutError()
            self.assertIsNone(agent.home_checks()['immich']['http'])

    def test_other_host(self):
        with patch.object(agent, 'NODE','MEDIA'), patch.object(agent,'home_checks') as home, patch.object(agent,'proc',return_value={'ok':True,'output':'problem'}):
            self.assertEqual(agent.operational_checks()['dpkg'],'attention')
            home.assert_not_called()

    def test_warning(self):
        warnings = gateway()['check_warnings']
        home = {'immich':{'version':'4.0.1'},'homarr':{'http':302},'immich-foto.service':{'ActiveState':'active'},
                'immich-qnap.timer':{'ActiveState':'active'},'immich-qnap.service':{'ActiveState':'inactive','Result':'success'},
                'last_verified':{'age_seconds':15}}
        self.assertEqual(warnings({'home':home}), [])
        home['last_verified']['age_seconds'] = 130000
        self.assertEqual(len(warnings({'home':home})), 1)

    def test_job_api(self):
        with tempfile.TemporaryDirectory() as root, patch.object(server,'DATA_PATH',Path(root)/'test.db'), patch.object(server,'MCP_KEY','test'):
            server.init_db()
            ident = 'a'*24
            with server.db() as c:
                c.execute("INSERT INTO jobs(id,node,action,created_by,status,created_at,result) VALUES(?,?,?,?,?,?,?)",
                          (ident,'HOME','snapshot','test','completed',1,json.dumps({'ok':True})))
            with server.ThreadingHTTPServer(('127.0.0.1',0),server.HubHandler) as http:
                url = 'http://127.0.0.1:'+str(http.server_port)
                thread = threading.Thread(target=http.serve_forever)
                thread.start()
                try:
                    get = gateway(url)['homelab_job_result']
                    self.assertIn('error', get('../status'))
                    self.assertIn('error', get('b'*24))
                    self.assertTrue(get(ident)['result']['ok'])
                    with self.assertRaises(HTTPError) as err:
                        urlopen(url+'/api/mcp/jobs/'+ident,timeout=2)
                    self.assertEqual(err.exception.code,403)
                finally:
                    http.shutdown()
                    thread.join()
