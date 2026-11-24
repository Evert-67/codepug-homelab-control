import os, shutil, sqlite3, subprocess, tempfile, unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
@unittest.skipUnless(os.geteuid()==0,'Isolated root-only installer test; Docker mocked')
class InstallerShell(unittest.TestCase):
    def simulate(self,fail):
        with tempfile.TemporaryDirectory() as t:
            t=Path(t); old=t/'old';src=t/'new';backup=t/'backup';bin=t/'bin'
            for d in (old,src,backup,bin):d.mkdir()
            for d,v in ((old,'1.2'),(src,'1.3.0')):
                (d/'hub').mkdir();(d/'hub/server.py').write_text('version '+v)
                for f in ('mcp_gateway.py','Dockerfile','Dockerfile.mcp'):(d/f).write_text(v)
            (old/'compose.yaml').write_text('services:\n  hub:\n    image: codepug-homelab-hub:1.2\n  mcp:\n    image: codepug-homelab-mcp:1.2\n')
            (old/'.env').write_text('PRESERVE_THIS=yes\n');(src/'VERSION').write_text('1.3.0\n')
            db=t/'original.sqlite3'
            with sqlite3.connect(db) as c:c.execute('CREATE TABLE history(value)');c.execute("INSERT INTO history VALUES('preserved')")
            mock=bin/'docker';mock.write_text('''#!/bin/bash
set -eu
printf '%s\\n' "$*" >> "$MOCK_LOG"
case "$*" in
  *'ps -q --status running mcp'*) echo 'mock-mcp';;
  *'exec -T hub python -c'*'serialize'*) cat "$MOCK_DB";;
  *' build '*) [[ "$MOCK_FAIL" == 0 ]];;
  *'exec -T mcp python -'*) cat >/dev/null;;
  *) :;;
esac
''');mock.chmod(0o755)
            r=subprocess.run(['bash',str(ROOT/'release/hub-install.sh'),str(src),str(old),str(backup),'1.3.0'],env={**os.environ,'PATH':str(bin)+':'+os.environ['PATH'],'MOCK_LOG':str(t/'calls'),'MOCK_DB':str(db),'MOCK_FAIL':str(int(fail))},capture_output=True,text=True,timeout=20)
            self.assertEqual(r.returncode==0,not fail,r.stdout+r.stderr)
            self.assertEqual((old/'.env').read_text(),'PRESERVE_THIS=yes\n')
            self.assertEqual((old/'hub/server.py').read_text(),'version '+('1.2' if fail else '1.3.0'))
            self.assertEqual((old/'VERSION').exists(),not fail)
            self.assertIn(':'+('1.2' if fail else '1.3.0'),(old/'compose.yaml').read_text())
            with sqlite3.connect(backup/'homelab.sqlite3') as c:self.assertEqual(c.execute('SELECT value FROM history').fetchone()[0],'preserved')
            self.assertIn('--no-build --wait',(t/'calls').read_text())
    def test_hub_installer_success_preserves_data(self): self.simulate(False)
    def test_hub_installer_build_failure_restores_source(self): self.simulate(True)
