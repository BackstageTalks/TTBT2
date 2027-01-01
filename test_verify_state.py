import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).parent/'scripts/verify-state.sh'


@unittest.skipUnless(os.name == 'posix' and shutil.which('bash') and shutil.which('git'), 'needs bash and git')
class VerifyState(unittest.TestCase):
    """A real bare repository; only the token wrapper and the waiting are replaced."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.git('init', '-q', '--bare', 'origin', at=self.root)
        self.git('init', '-q', '-b', 'ttbt-state', 'writer', at=self.root)
        self.writer = self.root/'writer'
        self.git('remote', 'add', 'origin', (self.root/'origin').as_uri())
        self.commit(2)
        self.git('clone', '-q', '--depth=1', '-b', 'ttbt-state', (self.root/'origin').as_uri(), 'state', at=self.root)
        (self.root/'scripts').mkdir()
        shutil.copy(SCRIPT, self.root/'scripts')
        (self.root/'scripts/private-git.sh').write_text('exec git "$@"\n')
        (self.root/'bin').mkdir()
        (self.root/'bin/sleep').write_text('#!/bin/sh\n')
        (self.root/'bin/sleep').chmod(0o755)

    def git(self, *args, at=None):
        subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', *args], cwd=at or self.writer, check=True,
                       capture_output=True)

    def commit(self, count):
        for _ in range(count):
            self.git('commit', '-q', '--allow-empty', '-m', 'x')
        self.git('push', '-q', '-f', 'origin', 'ttbt-state')

    def verify(self):
        env = dict(os.environ, PATH=f"{self.root/'bin'}{os.pathsep}{os.environ['PATH']}")
        return subprocess.run(['bash', '-c', 'exec 3>/dev/null; bash ../scripts/verify-state.sh'], cwd=self.root/'state', env=env,
                              capture_output=True).returncode

    def test_own_commit_at_the_tip_or_below_other_writers(self):
        self.assertEqual(self.verify(), 0)
        for more in (1, 14):
            self.commit(more)
            self.assertEqual(self.verify(), 0)

    def test_lost_commit_fails(self):
        self.git('reset', '-q', '--hard', 'HEAD~1')
        self.commit(1)
        self.git('commit', '-q', '--amend', '--allow-empty', '-m', 'other')
        self.commit(0)
        self.assertEqual(self.verify(), 1)

    def test_too_deep_or_unreachable_fails(self):
        self.commit(40)
        self.assertEqual(self.verify(), 1)
        shutil.rmtree(self.root/'origin')
        self.assertEqual(self.verify(), 1)


if __name__ == '__main__':
    unittest.main()
