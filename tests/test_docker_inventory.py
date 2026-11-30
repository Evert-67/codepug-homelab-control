import json
import unittest
from unittest.mock import patch

from agent import agent


class DockerInventoryTests(unittest.TestCase):
    def test_collects_only_inventory_metadata_and_preserves_partial_results(self):
        rows = [
            {'Names': 'web-1', 'Image': 'web', 'State': 'running', 'Status': 'Up'},
            {'Names': 'worker', 'State': 'exited', 'Status': 'Exited'},
            {'Names': 'removed', 'State': 'running'},
        ]
        inventory = {'ok': True, 'output': '\n'.join(map(json.dumps, rows))}
        metadata = {'ok': False, 'output': '\n'.join([
            '\t'.join(map(json.dumps, ['/web-1', 'healthy', 'shop', 'web',
                                         '/srv/shop', '/srv/shop/base.yml,/srv/shop/local.yml',
                                         'db:service_healthy:false,cache:service_started:false'])),
            '\t'.join(map(json.dumps, ['/worker', None])),
        ])}
        with patch.object(agent, 'proc', side_effect=[inventory, metadata]) as proc:
            result = agent.docker_status()
        web, worker, removed = result['containers']
        self.assertEqual(web['health'], 'healthy')
        self.assertEqual(web['compose'], {
            'project': 'shop', 'service': 'web', 'working_dir': '/srv/shop',
            'config_files': ['/srv/shop/base.yml', '/srv/shop/local.yml'],
            'depends_on': ['db', 'cache'],
        })
        self.assertIsNone(worker['health'])
        self.assertNotIn('compose', worker)
        self.assertNotIn('health', removed)
        self.assertEqual(proc.call_args.args[0][-4:], ['--', 'web-1', 'worker', 'removed'])

    def test_docker_unavailable_keeps_the_existing_error_response(self):
        with patch.object(agent, 'proc', return_value={'ok': False, 'output': 'Unavailable'}) as proc:
            self.assertEqual(agent.docker_status(), {'error': 'Unavailable', 'containers': []})
        proc.assert_called_once()
