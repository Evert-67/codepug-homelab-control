import sys, tempfile, threading, hashlib, os
from pathlib import Path
sys.path.insert(0,str(Path.cwd()))
from hub import server as h
from playwright.sync_api import sync_playwright
from http.server import ThreadingHTTPServer
with tempfile.TemporaryDirectory() as d:
 h.DATA_PATH=Path(d)/'test.db';h.TOKEN_MAP={'TEST-HOME':'token'};h.MCP_KEY='key';salt=b'test';h.PASSWORD_HASH='pbkdf2_sha256$'+salt.hex()+'$'+hashlib.pbkdf2_hmac('sha256',b'test-password',salt,600000).hex();h.init_db()
 import json
 with h.db() as c:c.execute('INSERT INTO nodes VALUES(?,?,?)',('TEST-HOME',h.now(),json.dumps({'agent_version':'1.2','docker':{'containers':[{'name':'plex','image':'plex:latest','state':'running','status':'Up'}]},'packages':{'count':1},'memory':{'total':100,'available':60},'disk':{'total':100,'free':60}})))
 http=ThreadingHTTPServer(('127.0.0.1',0),h.HubHandler);threading.Thread(target=http.serve_forever,daemon=True).start()
 with sync_playwright() as pw:
  browser=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM_PATH'),args=['--no-sandbox']);page=browser.new_page(viewport={'width':1440,'height':900});errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
  page.goto(f'http://127.0.0.1:{http.server_port}');page.locator('#password').fill('test-password');page.locator('#login-form button').click();page.locator('[data-server]').wait_for();assert page.locator('#docker').is_hidden();page.locator('[data-server]').click();page.locator('#server-detail').wait_for();page.locator('#detail-docker').click();page.locator('#inventory').wait_for();assert 'plex' in page.locator('#inventory').inner_text();page.locator('#docker-search').fill('no-match');assert '0 / 1' in page.locator('#inventory').inner_text();page.locator('#docker-search').fill('plex');page.locator('[data-log]').click();page.locator('#requests').wait_for();assert page.locator('#target').input_value()=='plex';assert page.locator('#action').input_value()=='docker_logs';page.locator('#theme').click();assert page.locator('html').get_attribute('data-theme')=='light';page.locator('a[href="#settings"]').click();assert 'homelab_capabilities' in page.locator('#capabilities').inner_text();assert not errors,errors;browser.close()
 http.shutdown()
print('Browser smoke test passed')
