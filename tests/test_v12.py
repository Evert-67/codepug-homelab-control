import unittest
from unittest.mock import patch
from agent import agent
from hub import server

class V12(unittest.TestCase):
    def test_new_actions_default_deny(self):
        with patch.object(agent,'proc') as run:
            for a,t in [('docker_image_check','plex'),('docker_update','plex'),('service_restart','ssh.service'),('service_status','ssh.service'),('network_diagnosis',''),('schedule_reboot','10'),('maintenance_backup','')]:
                self.assertFalse(agent.execute(a,t,{})['ok'],a)
            run.assert_not_called()
    def test_service_status(self):
        with patch.object(agent,'proc',return_value={'ok':True,'output':'ActiveState=active'}) as run:
            self.assertTrue(agent.execute('service_status','ssh.service',{'services':['ssh.service']})['ok'])
            self.assertEqual(run.call_args.args[0],['systemctl','show','--property=ActiveState,SubState,UnitFileState','--','ssh.service'])
            self.assertFalse(agent.execute('service_status','--help',{'services':['--help']})['ok'])
    def test_reboot_bounds_and_backup(self):
        with patch.object(agent,'maintenance_backup',return_value={'ok':False}) as backup, patch.object(agent,'proc') as run:
            for t in ['0','121','-5','now','10']:
                self.assertFalse(agent.execute('schedule_reboot',t,{'allow_reboot':True})['ok'])
            backup.assert_called_once();run.assert_not_called()
    def test_network_fixed_argv(self):
        with patch.object(agent,'proc',return_value={'ok':True,'output':'sample'}) as run:
            self.assertTrue(agent.execute('network_diagnosis','',{'allow_network_diagnosis':True})['ok'])
            self.assertEqual([c.args[0] for c in run.call_args_list],[['ip','-brief','address'],['ip','route','show'],['ss','-lntu']])
    def test_hub_validation(self):
        with patch.object(server,'registered_names',return_value={'node'}):
            for a,t in [('docker_update','--help'),('schedule_reboot','0'),('network_diagnosis','anything')]:
                with self.assertRaises(ValueError):server.validate_action('node',a,t)
            server.validate_action('node','schedule_reboot','15')
    def test_update_requires_backup(self):
        with patch.object(agent,'maintenance_backup',return_value={'ok':False}),patch.object(agent,'proc') as run:
            self.assertFalse(agent.execute('apt_upgrade','',{'allow_apt_upgrade':True})['ok']);run.assert_not_called()
