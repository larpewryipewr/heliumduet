import json
import os
from pathlib import Path
import subprocess as sp
import sys
import tempfile
import unittest

APP = Path(__file__).resolve().with_name("duet.py")
FAKE = """
import os,sys,time
from pathlib import Path
name=sys.argv[1]
prompt=sys.stdin.read()
assert 'FAKE_API_TOKEN' not in os.environ
f=Path('target.txt')
if name=='slow':
    time.sleep(5)
if name=='bad':
    sys.exit(9)
if name=='review':
    assert f.read_text()=='draft'
    print('fix-42')
elif name=='write':
    if 'fix-42' in prompt:
        assert f.read_text()=='draft'
        f.write_text('done')
    else:
        f.write_text('draft')
    print(f.read_text())
else:
    Path('../'+name+'.ready').touch()
    for _ in range(150):
        if len(list(Path('..').glob('*.ready')))==2:
            break
        time.sleep(.02)
    else:
        sys.exit(7)
    f.write_text(name)
    print(name,prompt)
"""


class Tests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.repo = self.base / "test repo"
        self.repo.mkdir()
        self.file = self.repo / "target.txt"
        self.file.write_text("original")
        for cmd in [["init","-q"],["add","target.txt"],
                    ["-c","user.name=Test","-c","user.email=test@example.org",
                     "commit","-qm","init"]]:
            sp.run(["git",*cmd],cwd=self.repo,check=True)
        self.cfg = self.base / "agents.json"
        fake = self.base / "agent.py"
        fake.write_text(FAKE)
        self.cfg.write_text(json.dumps({n:[sys.executable,str(fake),n]
            for n in ("one","two","write","review","slow","bad")}))

    def call(self,*args):
        env = dict(os.environ, HOME=str(self.base), USERPROFILE=str(self.base),
                   FAKE_API_TOKEN="dummy", PYTHONUTF8="1", COLUMNS="110")
        r = sp.run([sys.executable,str(APP),"--config",str(self.cfg),*args],
                   cwd=self.repo,env=env,capture_output=True,encoding="utf-8",timeout=30)
        self.assertEqual(self.file.read_text(),"original")
        return r

    def test_parallel(self):
        r=self.call("parallel","Привет & $HOME","--agents","one","two")
        self.assertEqual(r.returncode,0,r.stderr+r.stdout)
        self.assertIn(" | ",r.stdout)
        self.assertEqual(r.stdout.count("Привет & $HOME"),2)
        for n in ("one","two"):
            self.assertEqual(next(self.base.glob(f".helium-duet/runs/*/{n}/target.txt")).read_text(),n)

    def office_run(self, fail=False, meeting=True, strict=False):
        agent = self.base / "office_agent.py"
        agent.write_text("""
import sys,time
from pathlib import Path
name = sys.argv[1]
prompt = sys.argv[2] if len(sys.argv)>2 else sys.stdin.read()
if not prompt.startswith('Helium Duet / Office'):
    assert name=='claude' and 'reply-codex' in prompt
    assert 'private-error' not in prompt
    print('summary-ok')
    sys.exit(0)
assert 'task & %TEST%' in prompt and name in prompt
Path('../'+name+'.ready').touch()
for _ in range(250):
    if len(list(Path('..').glob('*.ready')))==5:
        break
    time.sleep(.02)
else:
    sys.exit(7)
if name=='agy' and Path('../../../../fail').exists():
    print('private-error',file=sys.stderr)
    sys.exit(9)
Path('target.txt').write_text(name)
print('reply-'+name)
""", encoding="utf-8")
        if fail:
            (self.base / "fail").touch()
        profiles = json.loads(APP.with_name("agents.json").read_text())
        self.cfg.write_text(json.dumps({n:[sys.executable,str(agent),n]+
                    (["{prompt}"] if "{prompt}" in args else [])
                    for n,args in profiles.items()}))
        r = self.call("office","task & %TEST%",*(["--meeting"] if meeting else []), *(["--no-fallback"] if strict else []))
        board = next(self.base.glob(".helium-duet/runs/*/OFFICE.md"))
        for n in profiles:
            if not (fail and n=="agy"):
                self.assertEqual((board.parent/n/"target.txt").read_text(),n,r.stdout+r.stderr)
        return r,board.read_text(encoding="utf-8")

    def test_office_five(self):
        r, board = self.office_run()
        self.assertEqual(r.returncode,0,r.stderr+r.stdout)
        self.assertIn("summary-ok",board)
        self.assertEqual(board.count("reply-"),5)

    def test_office_local(self):
        r, board = self.office_run(meeting=False)
        self.assertEqual(r.returncode,0,r.stderr+r.stdout)
        self.assertNotIn("summary-ok",board)

    def test_office_partial_failure(self):
        r, board = self.office_run(fail=True, strict=True)
        self.assertEqual(r.returncode,1)
        self.assertIn("Ошибка",board)
        self.assertNotIn("private-error",board)
        self.assertIn("summary-ok",board)

    def test_worker_failure_reassigned(self):
        r, board = self.office_run(fail=True)
        self.assertEqual(r.returncode,0,r.stderr+r.stdout)
        self.assertIn("agy → helium",board)
        self.assertIn("summary-ok",board)
        self.assertEqual(next(self.base.glob(".helium-duet/runs/*/agy.retry/target.txt")).read_text(),"helium")

    def test_vacancy_and_meeting(self):
        self.cfg.write_text(json.dumps({"codex":[sys.executable,"-c",
              "import sys; print('team-reply '+sys.stdin.read()[:25])"],
              "claude":["missing-xy-123"],"agy":["missing-xy-456"]}))
        r=self.call("office","test","--meeting")
        self.assertEqual(r.returncode,0,r.stderr+r.stdout)
        self.assertIn("claude · В работе · codex",r.stdout)
        self.assertIn("@meeting · Готово · codex",r.stdout)

    def test_api_substitute(self):
        from unittest.mock import patch
        import duet, io, contextlib
        self.cfg.write_text(json.dumps({"claude":["absent-xyz-72349"]}))
        out=io.StringIO()
        with patch.dict(os.environ,{"HOME":str(self.base),"USERPROFILE":str(self.base),
                        "OPENAI_API_KEY":"fake-key","OPENROUTER_API_KEY":""}), \
             patch.object(sys,"argv",["duet","--config",str(self.cfg),"office","hello",
                                      "--repo",str(self.repo),"--api","openai","--agents","claude"]), \
             patch("workers.http.client.HTTPSConnection") as https, contextlib.redirect_stdout(out):
            resp=https.return_value.getresponse.return_value
            resp.status=200
            resp.read.return_value=b'{"choices":[{"message":{"content":"mock-help fake-key"}}]}'
            self.assertNotIn("OPENAI_API_KEY",duet.environment())
            self.assertEqual(duet.main(),0)
            req=https.return_value.request.call_args
            self.assertEqual(req.kwargs["headers"]["Authorization"],"Bearer fake-key")
            self.assertNotIn(b"fake-key",req.kwargs["body"])
            self.assertIn("mock-help",out.getvalue())
            self.assertNotIn("fake-key",out.getvalue())
            self.assertNotIn("fake-key",next(self.base.glob(".helium-duet/runs/*/OFFICE.md")).read_text(encoding="utf-8"))

    def test_api_error(self):
        import workers
        from unittest.mock import patch
        with patch.dict(os.environ,{"OPENROUTER_API_KEY":"fake-test"}), \
             patch("workers.http.client.HTTPSConnection") as https:
            https.return_value.getresponse.return_value.status=429
            with self.assertRaisesRegex(workers.WorkerError,"429"):
                workers.chat(workers.profiles()["router"],"test",5)
            self.assertEqual(https.call_args.args[0],"openrouter.ai")

    def test_chain(self):
        r=self.call("chain","task","--agents","write","review")
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertEqual(next(self.base.glob(".helium-duet/runs/*/chain/target.txt")).read_text(),"done")

    def test_timeout_and_error(self):
        r=self.call("parallel","task","--timeout","1","--agents","slow","bad")
        self.assertEqual(r.returncode,1)
        self.assertIn("Превышено",r.stdout)
        self.assertIn("Код выхода 9",r.stdout)

    def test_dirty(self):
        (self.repo/"new").touch()
        self.assertIn("незакоммиченные",self.call("chain","task","--agents","write","review").stderr)

    def test_doctor(self):
        self.assertEqual(self.call("doctor").returncode,0)
        self.cfg.write_text('{"missing":["no-such-exe-99187"]}')
        self.assertEqual(self.call("doctor").returncode,1)

    def test_limit(self):
        self.cfg.write_text(json.dumps({f"a{i}":["a"] for i in range(7)}))
        self.assertIn("до 6",self.call("doctor").stderr)


if __name__=="__main__":
    unittest.main()
