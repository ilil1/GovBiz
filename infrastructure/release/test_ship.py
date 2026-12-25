"""Exercise the ship boundary with real local Git and no GitHub writes."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ship


class ShipTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = root / "work"
        self.remote = root / "origin.git"
        self.body = root / "body.md"
        self.body.write_text("검색 검증 결과", encoding="utf-8")
        self.enterContext(patch.object(ship, "ROOT", self.repo))
        subprocess.run(["git", "init", "--quiet", "--bare", "-b", "main", self.remote], check=True)
        subprocess.run(["git", "init", "--quiet", "-b", "main", self.repo], check=True)
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "commit.gpgSign", "false")
        self.git("remote", "add", "origin", str(self.remote))
        self.git("commit", "--allow-empty", "-m", "base")
        self.git("push", "origin", "main")
        self.base = self.git("rev-parse", "HEAD")
        self.git("switch", "-c", "fix/search")
        (self.repo / "work.txt").write_text("updated\n")
        self.git("add", "work.txt")
        self.git("commit", "-m", "검색 수정")
        self.sha = self.git("rev-parse", "HEAD")
        self.gh = self.enterContext(patch.object(ship, "gh"))
        self.pr = {"url": "https://github.com/ilil1/GovBiz/pull/17", "headRefOid": self.sha,
                   "headRefName": "fix/search", "baseRefName": "main", "state": "OPEN",
                   "isCrossRepository": False}

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, text=True,
                              capture_output=True, check=True).stdout.strip()

    def publish(self):
        # Only replace the URL guard. Fetch and push still have to work on a real remote.
        with patch.object(ship, "check_origin"):
            return ship.publish(self.sha, "검색 수정", self.body)

    def test_preflight_is_local_and_never_publishes(self):
        self.assertEqual(ship.preflight(), ("fix/search", self.sha))
        self.assertEqual(self.git("ls-remote", "--heads", "origin", "fix/search"), "")
        self.gh.assert_not_called()

    def test_reject_main_deploy_branches_detached_head_and_uncommitted_edits(self):
        for branch in ("main", "deploy/eks/prometheus", "deploy/values/eks/mysql"):
            self.git("switch", "-C", branch, self.sha)
            with self.subTest(branch=branch), self.assertRaises(ValueError):
                ship.preflight()
        self.git("switch", "--detach", self.sha)
        with self.assertRaises(ValueError):
            ship.preflight()
        self.git("switch", "fix/search")
        (self.repo / "work.txt").write_text("unverified\n")
        with self.assertRaises(ValueError):
            ship.preflight()

    def test_wrong_push_remote_is_rejected(self):
        self.git("remote", "set-url", "origin", "https://github.com/ilil1/GovBiz.git")
        ship.check_origin()
        self.git("remote", "set-url", "--push", "origin", "git@github.com:other/GovBiz.git")
        with self.assertRaises(ValueError):
            ship.check_origin()

    def test_changed_commit_or_moved_main_stops_before_push(self):
        self.git("commit", "--allow-empty", "-m", "new head")
        with self.assertRaises(ValueError):
            self.publish()
        self.sha = self.git("rev-parse", "HEAD")
        self.git("switch", "main")
        self.git("commit", "--allow-empty", "-m", "new base")
        self.git("push", "origin", "main")
        self.git("switch", "fix/search")
        with self.assertRaises(ValueError):
            self.publish()
        self.assertEqual(self.git("ls-remote", "--heads", "origin", "fix/search"), "")
        self.gh.assert_not_called()

    def test_push_only_verified_commit_then_open_one_pr_and_reuse_on_retry(self):
        self.git("tag", "-a", "unrelated", "-m", "test")
        self.git("config", "push.followTags", "true")
        self.gh.side_effect = ["[]", self.pr["url"], json.dumps(self.pr),
                               json.dumps([self.pr]), json.dumps(self.pr)]
        self.assertEqual(self.publish(), self.pr["url"])
        self.assertEqual(self.publish(), self.pr["url"])
        self.assertEqual(self.git("ls-remote", "--tags", "origin"), "")
        self.assertEqual(self.git("ls-remote", "--heads", "origin").splitlines(),
                         [self.sha + "\trefs/heads/fix/search", self.base + "\trefs/heads/main"])
        self.assertEqual([call.args[:2] for call in self.gh.call_args_list],
                         [("pr", "list"), ("pr", "create"), ("pr", "view"), ("pr", "list"), ("pr", "view")])
        create = self.gh.call_args_list[1].args
        self.assertEqual(create[create.index("--base") + 1], "main")
        self.assertEqual(create[create.index("--head") + 1], "fix/search")

    def test_ambiguous_or_cross_repo_pr_and_unverified_result_are_not_success(self):
        for prs in ([self.pr, self.pr], [{**self.pr, "isCrossRepository": True}],
                    [{**self.pr, "baseRefName": "other"}]):
            self.gh.return_value = json.dumps(prs)
            with self.assertRaises(ValueError):
                self.publish()
        self.assertEqual(self.git("ls-remote", "--heads", "origin", "fix/search"), "")
        self.gh.side_effect = [json.dumps([self.pr]), json.dumps({**self.pr, "headRefOid": self.base})]
        with self.assertRaises(ValueError):
            self.publish()
