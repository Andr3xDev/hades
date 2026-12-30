import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
ROLES = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROLES / "apps/files"), str(ROLES / "gitops/files"), str(ROLES / "gitops/tests")]

import apps  # noqa: E402
import gitops  # noqa: E402
import test_gitops  # noqa: E402

TOKEN = "apps-token-value"
# Records its arguments, and fails for the projects listed in FAKE_DOCKER_FAILS.
FAKE_DOCKER = """#!/bin/sh
echo "$PORT $TAG $*" >> "$FAKE_DOCKER_LOG"
env >> "$FAKE_DOCKER_LOG.env"
case "$*" in *" up "*) case " $FAKE_DOCKER_FAILS " in *" $3 "*) echo broken; exit 1 ;; esac ;; esac
case "$*" in *"config --images") echo "$3:$TAG"; echo redis:7 ;; esac
"""


def setUpModule():
    test_gitops.setUpModule()


def tearDownModule():
    test_gitops.tearDownModule()


class DeployTest(test_gitops.RepositoryTest):
    """Real git and fetch from local upstreams; Docker and GitHub are fakes."""

    def setUp(self):
        super().setUp()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.home = root / "home"
        self.home.mkdir()
        (self.home / "github_token").write_text(f"{TOKEN}\n")
        docker = root / "docker"
        docker.write_text(FAKE_DOCKER)
        docker.chmod(0o755)
        self.docker_log = root / "docker.log"
        self.config = root / "apps.json"
        patcher = mock.patch.dict(
            os.environ,
            {
                "PATH": f"{root}{os.pathsep}{os.environ['PATH']}",
                "APPS_HOME": str(self.home),
                "APPS_CONFIG": str(self.config),
                "GITOPS_FINGERPRINT": test_gitops.OWNER,
                "FAKE_DOCKER_LOG": str(self.docker_log),
                "FAKE_DOCKER_FAILS": "",
                # Environment config outranks the disabled user config: github.com is the upstream.
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": f"url.{self.repo}.insteadOf",
                "GIT_CONFIG_VALUE_0": "https://github.com/me/web.git",
            },
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.statuses = []
        github = mock.patch.object(gitops, "github", self.github)
        github.start()
        self.addCleanup(github.stop)
        self.declare(web=8081)

    def github(self, _token, path, body=None):
        self.statuses.append((os.environ["GITOPS_REPOSITORY"], path, body["state"], body["description"]))
        return {}

    def declare(self, **ports):
        declared = {name: {"repo": f"me/{name}", "port": port} for name, port in ports.items()}
        self.config.write_text(json.dumps(declared))

    def run_once(self):
        with contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(output):
            apps.run_once()
        return output.getvalue()

    def deploys(self):
        """(app, port, commit) of every `compose up`."""
        if not self.docker_log.exists():
            return []
        lines = (line.split() for line in self.docker_log.read_text().splitlines())
        return [(words[4], int(words[0]), words[1]) for words in lines if "up" in words]

    def state(self, name):
        return json.loads((self.home / name / "state.json").read_text())

    def states(self):
        return [status[2] for status in self.statuses]

    def test_first_run_deploys_a_head_that_is_trusted_on_its_own(self):
        main = self.commit("change", test_gitops.OWNER)

        self.run_once()

        self.assertEqual(self.deploys(), [("web", 8081, main)])
        self.assertEqual(self.states(), ["pending", "success"])
        self.assertEqual(self.statuses[0][:2], ("me/web", f"statuses/{main}"))

    def test_first_run_accepts_a_github_merge_of_a_signed_head_over_unsigned_history(self):
        self.commit("unsigned")
        merge = self.github_merge(self.branch_commit("one", test_gitops.OWNER))

        self.run_once()

        self.assertEqual(self.deploys(), [("web", 8081, merge)])

    def test_first_run_refuses_an_unsigned_head_over_a_signed_one(self):
        self.commit("unsigned")

        self.run_once()

        self.assertEqual(self.deploys(), [])
        self.assertEqual(self.states(), ["failure"])
        self.assertIn("rejected", self.statuses[0][3])

    def test_first_run_refuses_an_unsigned_root_commit(self):
        self.git("checkout", "--quiet", "--orphan", "fresh")
        self.commit("root")
        self.git("branch", "--quiet", "--force", "main", "HEAD")

        self.run_once()

        self.assertEqual(self.deploys(), [])
        self.assertIn("unsigned first commit", self.statuses[0][3])

    def test_refuses_a_main_forced_back_to_an_older_commit(self):
        newer = self.commit("change", test_gitops.OWNER)
        self.run_once()
        self.git("reset", "--quiet", "--hard", self.base)

        self.run_once()

        self.assertEqual(self.deploys(), [("web", 8081, newer)])
        self.assertEqual(self.states()[-1], "failure")
        self.assertIn("descend", self.statuses[-1][3])

    def test_accept_trusts_a_rewritten_main_and_keeps_the_images_to_remove(self):
        newer = self.commit("change", test_gitops.OWNER)
        self.run_once()
        self.git("reset", "--quiet", "--hard", self.base)

        apps.main(["accept", "web", self.base])
        self.run_once()

        self.assertEqual(self.deploys(), [("web", 8081, newer), ("web", 8081, self.base)])
        images = [entry["images"] for entry in self.state("web")["images"]]
        self.assertEqual(images, [[f"web:{newer}"], [f"web:{self.base}"]])

    def test_a_rejection_wins_over_the_stored_result_of_the_same_commit(self):
        newer = self.commit("change", test_gitops.OWNER)
        self.run_once()
        self.git("reset", "--quiet", "--hard", self.base)
        state = self.state("web")
        state["result"]["commit"] = self.base
        (self.home / "web/state.json").write_text(json.dumps(state))
        self.statuses.clear()

        self.run_once()

        self.assertEqual(self.states(), ["failure"])
        self.assertEqual(self.deploys(), [("web", 8081, newer)])

    def test_deploys_again_after_an_interrupted_deploy(self):
        with mock.patch.object(apps, "compose_up", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.run_once()

        self.run_once()

        self.assertEqual(self.deploys(), [("web", 8081, self.base)])

    def test_images_of_failed_deploys_are_removed_after_later_successes(self):
        self.run_once()
        os.environ["FAKE_DOCKER_FAILS"] = "web"
        broken = self.commit("broken", test_gitops.OWNER)
        self.run_once()
        os.environ["FAKE_DOCKER_FAILS"] = ""
        for message in ("one", "two", "three"):
            self.commit(message, test_gitops.OWNER)
            self.run_once()

        removed = [line for line in self.docker_log.read_text().splitlines() if "image rm" in line]
        self.assertEqual([line.split()[-1] for line in removed], [f"web:{self.base}", f"web:{broken}"])

    def test_a_malformed_app_does_not_stop_the_others(self):
        self.config.write_text(json.dumps({"bad": {"port": 1}, "web": {"repo": "me/web", "port": 8081}}))

        output = self.run_once()

        self.assertIn("bad: not updated", output)
        self.assertEqual(self.deploys(), [("web", 8081, self.base)])

    def test_deploys_again_only_for_a_new_commit_or_port_or_after_retry(self):
        self.run_once()
        self.run_once()
        self.declare(web=9000)
        self.run_once()
        apps.retry()
        self.run_once()

        self.assertEqual(self.deploys(), [("web", port, self.base) for port in (8081, 9000, 9000)])

    def test_a_failing_app_is_retried_a_few_times_without_stopping_the_others(self):
        os.environ["GIT_CONFIG_COUNT"] = "3"
        for index, name in ((1, "broken"), (2, "gone")):
            os.environ[f"GIT_CONFIG_KEY_{index}"] = f"url.{self.repo}{'' if name == 'broken' else '-gone'}.insteadOf"
            os.environ[f"GIT_CONFIG_VALUE_{index}"] = f"https://github.com/me/{name}.git"
        os.environ["FAKE_DOCKER_FAILS"] = "broken"
        self.declare(gone=1, broken=2, web=8081)

        for _ in range(gitops.MAX_ATTEMPTS + 2):
            output = self.run_once()

        self.assertIn("gone: not updated", output)
        projects = [name for name, _, _ in self.deploys()]
        self.assertEqual(projects, ["broken", "web"] + ["broken"] * (gitops.MAX_ATTEMPTS - 1))
        broken = [status[2] for status in self.statuses if status[0] == "me/broken"]
        self.assertEqual((broken[-1], broken.count("failure")), ("failure", 1))

    def test_token_reaches_git_but_no_argument_log_or_file(self):
        calls = []

        class Recorded(subprocess.Popen):
            def __init__(self, args, *rest, **kwargs):
                calls.append(args)
                super().__init__(args, *rest, **kwargs)

        with mock.patch.object(subprocess, "Popen", Recorded):
            output = self.run_once()

        with apps.environment(apps.git_auth(TOKEN)):
            header = gitops.git(
                self.repo, "config", "--get-urlmatch", "http.extraHeader", "https://github.com/me/web.git"
            ).stdout
        self.assertEqual(header, f"Authorization: Basic {apps.git_credential(TOKEN)}\n")
        written = [path for path in self.home.rglob("*") if path.is_file() and path.name != "github_token"]
        docker_environment = Path(f"{self.docker_log}.env").read_text()
        seen = "\n".join([output, str(calls), self.docker_log.read_text(), docker_environment])
        for secret in (TOKEN, apps.git_credential(TOKEN)):
            self.assertNotIn(secret, seen)
            for path in written:
                self.assertNotIn(secret.encode(), path.read_bytes(), path)


class RotateImagesTest(unittest.TestCase):
    def test_keeps_the_last_three_deploys_and_counts_a_redeploy_once(self):
        history, removed = [], []
        for commit in ("a", "b", "c", "a", "d"):
            history, stale = apps.rotate_images(history, commit, [f"web:{commit}"])
            removed += stale

        self.assertEqual([entry["commit"] for entry in history], ["c", "a", "d"])
        self.assertEqual(removed, ["web:b"])


if __name__ == "__main__":
    unittest.main()
