"""Validate runtime payload and reject contamination from another bot's files."""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent


def contract():
    docker = (ROOT / 'Dockerfile').read_text().replace('\\\n', ' ')
    args = shlex.split(next(line for line in docker.splitlines() if line.startswith('COPY ')))
    assert args[-1] == './'
    names = args[1:-1]
    assert all(Path(n).name == n and not any(c in n for c in '*?[]') for n in names)
    assert len(names) == len(set(names))
    rules = [s.strip() for s in (ROOT / '.dockerignore').read_text().splitlines()
             if s.strip() and not s.strip().startswith('#')]
    assert rules[0] == '**' and all(s.startswith('!') for s in rules[1:])
    allowed = {s[1:] for s in rules[1:]}
    preflight = next(line[4:] for line in docker.splitlines()
                     if line.startswith('RUN python -m compileall'))
    return set(names), allowed, preflight


class DockerPayload(unittest.TestCase):
    def test_clean_release_complete(self):
        names, allowed, _ = contract()
        runtime = {p.name for p in ROOT.glob('*.py') if not p.name.startswith(('test_', 'fake_'))}
        self.assertEqual(names, runtime | {'requirements.txt'})
        self.assertEqual(allowed, names | {'Dockerfile', '.dockerignore', 'mini_assets/', 'mini_assets/**'})
        self.assertIn('usd_rate.py', names)
        self.assertIn('mini_migration.py', names)
        self.assertIn('google_production.py', names)

    def test_dirty_context_preflight(self):
        names, allowed, preflight = contract()
        with tempfile.TemporaryDirectory() as tmp:
            ctx = Path(tmp) / 'repo'; ctx.mkdir()
            app = Path(tmp) / 'app'; app.mkdir()
            for p in ROOT.iterdir():
                if p.is_file(): shutil.copy2(p, ctx / p.name)
            (ctx / '00_core_runtime.py').write_text('import deliberately_missing_foreign_dependency\n')
            (ctx / 'old_bot.py').write_text('raise RuntimeError("foreign runtime")\n')
            (ctx / 'test_foreign.py').write_text('raise RuntimeError("foreign test")\n')
            (ctx / 'fake_foreign.py').write_text('raise RuntimeError("foreign fake")\n')
            (ctx / 'foreign').mkdir()
            (ctx / 'foreign' / 'bot.py').write_text('raise RuntimeError("foreign nested runtime")\n')
            # Exact COPY remains safe even if an old Dockerfile-specific ignore overrides .dockerignore.
            for n in names:
                self.assertIn(n, allowed)
                shutil.copy2(ctx / n, app / n)
            self.assertEqual({p.name for p in app.iterdir()}, names)
            self.assertNotIn('00_core_runtime.py', allowed)
            shutil.copytree(ROOT / 'mini_assets', app / 'mini_assets')
            env = {k: os.environ[k] for k in ('PATH', 'SYSTEMROOT', 'LANG', 'LC_ALL') if k in os.environ}
            env.update(HOME=tmp, DATA_DIR=str(Path(tmp) / 'data'), PYTHONDONTWRITEBYTECODE='1')
            for command in preflight.split(' && '):
                argv = shlex.split(command)
                self.assertEqual(argv[0], 'python')
                result = subprocess.run([sys.executable, *argv[1:]], cwd=app, env=env,
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('BUILD_PREFLIGHT_OK_2799_', result.stdout)
            # 2.7.129 incident: a lazy import inside the Google route was absent
            # in the actual image even though source-tree tests passed. Execute
            # that route with only the exact Docker COPY payload on sys.path.
            smoke=r'''
import os
from unittest.mock import patch
from storage import Storage
import bot, mini_app, google_production
cid=123456
bot.OWNER_ID=cid
bot.STORE=Storage(os.environ['DATA_DIR'])
bot.BOOT_READY.set()
bot.tenant_rules(cid).remember(cid,'Owner','private')
for raw,expected in (('',False),('https://[',False),('sheet_'+'x'*30,True)):
    with patch.dict(os.environ, {google_production.ENV:raw}):
        r=mini_app.data(bot,cid,{'action':'google','chat':cid})
        assert r['connection']['fixed']
        assert r['production']['configured'] is expected, r
        assert r['links']
print('GOOGLE_ROUTE_CONTAINER_PAYLOAD_OK')
'''
            result=subprocess.run([sys.executable,'-c',smoke],cwd=app,env=env,
                                  capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            self.assertIn('GOOGLE_ROUTE_CONTAINER_PAYLOAD_OK',result.stdout)



if __name__ == '__main__':
    unittest.main()
