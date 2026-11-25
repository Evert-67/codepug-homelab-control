import json
import unittest
from unittest.mock import patch
from agent import agent

class DockerDiagnosticsTests(unittest.TestCase):
    def test_projection_and_path_opt_in(self):
        health = {'Status':'unhealthy','FailingStreak':2,'Log':[{'Start':'a','End':'b','ExitCode':1,'Output':'secret'}]}
        fields = [health,'project','service','/private/path','/private/compose.yaml','db:service_started:false',{'net':{'IPAddress':'172.18.0.2'}}]
        response = {'ok':True,'output':'\t'.join(json.dumps(x) for x in fields)}
        for allowed in (False, True):
            with patch.object(agent,'proc',return_value=response) as proc, patch.object(agent,'policy',return_value={'allow_compose_paths':allowed}):
                data = agent.docker_diagnostics([{'name':'example'}])
                row = data['containers'][0]
                self.assertEqual(row['health']['checks'][0]['exit_code'],1)
                self.assertNotIn('secret',json.dumps(data))
                self.assertNotIn('172.18.0.2',json.dumps(data))
                self.assertEqual(row['compose']['working_dir'],'/private/path' if allowed else None)
                self.assertEqual(row['networks'],['net'])
                self.assertEqual(proc.call_args.args[0][-1],'example')

    def test_failed_inspect_does_not_return_raw_error(self):
        with patch.object(agent,'proc',return_value={'ok':False,'output':'secret'}), patch.object(agent,'policy',return_value={}):
            data = agent.docker_diagnostics([{'name':'example'}])
            self.assertIn('error',data)
            self.assertNotIn('secret',json.dumps(data))

    def test_invalid_name_is_not_executed(self):
        with patch.object(agent,'proc') as proc, patch.object(agent,'policy',return_value={}):
            self.assertEqual(agent.docker_diagnostics([{'name':'--bad'}])['containers'],[])
            proc.assert_not_called()
