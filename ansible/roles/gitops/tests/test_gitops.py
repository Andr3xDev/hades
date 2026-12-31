import contextlib
import http.server
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "files"))

import gitops  # noqa: E402
import infisical  # noqa: E402

GITHUB = {"GIT_COMMITTER_NAME": "GitHub", "GIT_COMMITTER_EMAIL": "noreply@github.com"}
REAL_DEPLOY = gitops.deploy


def generate_key(user_id):
    subprocess.run(
        ["gpg", "--batch", "--passphrase", "", "--quick-gen-key", user_id, "ed25519", "sign"],
        check=True,
        capture_output=True,
    )
    listing = subprocess.run(
        ["gpg", "--batch", "--list-keys", "--with-colons", user_id],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return next(line.split(":")[9] for line in listing.splitlines() if line.startswith("fpr:"))


def setUpModule():
    # A throwaway GNUPGHOME: the real keyring is never read or written.
    global gnupg_home, environment, OWNER, OTHER
    gnupg_home = tempfile.TemporaryDirectory()
    environment = mock.patch.dict(os.environ, {"GNUPGHOME": gnupg_home.name})
    environment.start()
    OWNER = generate_key("owner")
    OTHER = generate_key("other")


def tearDownModule():
    subprocess.run(["gpgconf", "--kill", "all"], check=True)
    environment.stop()
    gnupg_home.cleanup()


class RepositoryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repo = Path(directory.name) / "repo"
        # Same object format as the real repository.
        self.git(
            "init", "--quiet", "--object-format=sha256", "--initial-branch=main", str(self.repo),
            cwd=directory.name,
        )
        self.base = self.commit("base", OWNER)

    def git(self, *args, cwd=None, env=None):
        isolated = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        identity = {
            f"GIT_{role}_{field}": "test@localhost"
            for role in ("AUTHOR", "COMMITTER")
            for field in ("NAME", "EMAIL")
        }
        return subprocess.run(
            ["git", *args],
            cwd=cwd or self.repo,
            env=os.environ | isolated | identity | (env or {}),
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def commit(self, name, signer=None, env=None):
        (self.repo / name).write_text(name)
        self.git("add", name)
        signature = [f"-S{signer}"] if signer else ["--no-gpg-sign"]
        self.git("commit", "--quiet", *signature, "-m", name, env=env)
        return self.git("rev-parse", "HEAD")

    def branch_commit(self, name, signer):
        self.git("checkout", "--quiet", "-b", name, "main")
        commit = self.commit(name, signer)
        self.git("checkout", "--quiet", "main")
        return commit

    def github_merge(self, head):
        self.git("merge", "--quiet", "--no-ff", "--no-gpg-sign", "-m", "merge", head, env=GITHUB)
        return self.git("rev-parse", "HEAD")

    def pull_request(self, name, signer):
        head = self.branch_commit(name, signer)
        self.git("update-ref", f"refs/pull/{name}/head", head)
        return head

    def squash(self, head, env=GITHUB):
        self.git("merge", "--quiet", "--squash", head)
        self.git("commit", "--quiet", "--no-gpg-sign", "-m", "squash", env=env)
        return self.git("rev-parse", "HEAD")


class TrustRuleTest(RepositoryTest):
    def rejection(self, commit):
        return gitops.rejection(self.repo, commit, self.base, OWNER)

    def test_accepts_commit_signed_by_owner(self):
        self.assertIsNone(self.rejection(self.commit("change", OWNER)))

    def test_rejects_commit_signed_by_someone_else(self):
        self.assertIn("rejected", self.rejection(self.commit("change", OTHER)))

    def test_rejects_unsigned_commit(self):
        self.assertIn("rejected", self.rejection(self.commit("change")))

    def test_accepts_consecutive_github_merges_of_signed_heads(self):
        self.github_merge(self.branch_commit("one", OWNER))
        merge = self.github_merge(self.branch_commit("two", OWNER))

        self.assertIsNone(self.rejection(merge))

    def test_rejects_github_merge_of_unsigned_head(self):
        merge = self.github_merge(self.branch_commit("one", None))

        self.assertIn("head is not signed", self.rejection(merge))

    def test_rejects_merge_with_tampered_content(self):
        self.github_merge(self.branch_commit("one", OWNER))
        (self.repo / "injected").write_text("injected")
        self.git("add", "injected")
        self.git("commit", "--quiet", "--amend", "--no-edit", "--no-gpg-sign", env=GITHUB)

        self.assertIn("content differs", self.rejection(self.git("rev-parse", "HEAD")))

    def test_rejects_squash_of_a_signed_head_that_is_not_a_pull_request(self):
        self.git("merge", "--quiet", "--squash", self.branch_commit("one", OWNER))
        self.git("commit", "--quiet", "--no-gpg-sign", "-m", "squash", env=GITHUB)

        self.assertIn("squash", self.rejection(self.git("rev-parse", "HEAD")))

    def test_accepts_consecutive_squashes_and_merges_of_signed_heads(self):
        # All heads branch from base, so main has moved by the time the later ones land.
        one, two, three = (self.pull_request(name, OWNER) for name in ("one", "two", "three"))
        self.squash(one)
        self.squash(two)

        self.assertIsNone(self.rejection(self.github_merge(three)))

    def test_rejects_squash_of_a_head_without_the_owner_signature(self):
        for name, signer in (("unsigned", None), ("stranger", OTHER)):
            with self.subTest(name):
                self.git("checkout", "--quiet", "-B", "main", self.base)

                squash = self.squash(self.pull_request(name, signer))

                self.assertIn("rejected", self.rejection(squash))

    def test_rejects_squash_with_tampered_content(self):
        self.git("merge", "--quiet", "--squash", self.pull_request("one", OWNER))
        injected = self.commit("injected", env=GITHUB)

        self.assertIn("rejected", self.rejection(injected))

    def test_rejects_squash_from_another_committer(self):
        squash = self.squash(self.pull_request("one", OWNER), env=None)

        self.assertIn("rejected", self.rejection(squash))

    def test_rejects_unsigned_commit_under_a_valid_squash(self):
        self.commit("sneaked")
        squash = self.squash(self.pull_request("one", OWNER))

        self.assertIn("rejected", self.rejection(squash))

    def test_rejects_rollback_to_an_older_signed_commit(self):
        newer = self.commit("change", OWNER)

        self.assertIn("descend", gitops.rejection(self.repo, self.base, newer, OWNER))

    def test_rejects_unsigned_commit_under_a_valid_github_merge(self):
        self.commit("sneaked")
        merge = self.github_merge(self.branch_commit("one", OWNER))

        self.assertIn("squash", self.rejection(merge))

    def test_rejects_unsigned_merge_from_another_committer(self):
        head = self.branch_commit("one", OWNER)
        self.git("merge", "--quiet", "--no-ff", "--no-gpg-sign", "-m", "merge", head)

        self.assertIn("GitHub did not make", self.rejection(self.git("rev-parse", "HEAD")))


class HeadSignatureTest(RepositoryTest):
    def test_refuses_a_head_without_the_owner_signature_before_running_its_code(self):
        for name, signer in (("unsigned", None), ("stranger", OTHER)):
            head = self.branch_commit(name, signer)
            with (
                self.subTest(name),
                mock.patch.dict(os.environ, {"GITOPS_FINGERPRINT": OWNER}),
                mock.patch.object(gitops, "checkout") as checkout,
                mock.patch.object(gitops, "tofu_init") as tofu_init,
                mock.patch.object(gitops, "dry_run"),
            ):
                with self.assertRaisesRegex(gitops.DeployError, "not signed"):
                    gitops.check_head(self.repo, self.base, head, "token")
                checkout.assert_not_called()
                tofu_init.assert_not_called()

    def test_refuses_a_signed_head_that_conflicts_with_main(self):
        head = self.branch_commit("one", OWNER)
        (self.repo / "one").write_text("other")
        self.git("add", "one")
        self.git("commit", "--quiet", "--no-gpg-sign", "-m", "other")

        with mock.patch.dict(os.environ, {"GITOPS_FINGERPRINT": OWNER}):
            with self.assertRaisesRegex(gitops.DeployError, "conflicts with main"):
                gitops.check_head(self.repo, self.git("rev-parse", "HEAD"), head, "token")


class ExpiredKeyTest(RepositoryTest):
    def test_downloads_an_extended_owner_key_once_the_local_copy_expired(self):
        with tempfile.TemporaryDirectory() as machine:
            past = "--faked-system-time=20200101T000000!"

            def gpg(*args):
                command = ["gpg", "--batch", "--passphrase", "", *args]
                return subprocess.run(command, check=True, capture_output=True, text=True).stdout

            gpg(past, "--quick-gen-key", "aging", "ed25519", "sign", "1d")
            listing = gpg("--list-keys", "--with-colons", "aging")
            key = next(line.split(":")[9] for line in listing.splitlines() if line.startswith("fpr:"))
            expired = gpg("--armor", "--export", key)
            gpg("--quick-set-expire", key, "0")
            published = Path(machine) / "owner.asc"
            published.write_text(gpg("--armor", "--export", key))
            commit = self.commit("change", key)

            environment = {"GNUPGHOME": machine, "GITOPS_KEY_URL": published.as_uri()}
            with mock.patch.dict(os.environ, environment):
                subprocess.run(["gpg", "--batch", "--import"], input=expired.encode(), check=True, capture_output=True)
                self.assertFalse(gitops.signed_by(self.repo, commit, key))

                gitops.refresh_expired_owner_key(key)

                self.assertTrue(gitops.signed_by(self.repo, commit, key))
                subprocess.run(["gpgconf", "--kill", "all"], check=True)


class ApplyStateTest(RepositoryTest):
    def setUp(self):
        super().setUp()
        patchers = {
            "environment": mock.patch.dict(os.environ, {"GITOPS_HOME": str(self.repo.parent)}),
            "tofu_init": mock.patch.object(gitops, "tofu_init"),
            "deploy": mock.patch.object(gitops, "deploy", side_effect=gitops.DeployError("boom")),
            "github": mock.patch.object(gitops, "github"),
            "pulls": mock.patch.object(gitops, "check_pull_requests"),
        }
        # Not patch.stopall: it would also undo the module-wide GNUPGHOME.
        self.mocks = {}
        for name, patcher in patchers.items():
            self.mocks[name] = patcher.start()
            self.addCleanup(patcher.stop)
        self.deploy = self.mocks["deploy"]
        gitops.save_state({"accepted": self.base})

    def run_once(self):
        with (
            mock.patch.object(gitops, "fetch"),
            mock.patch.object(gitops, "git", self.local_git),
            mock.patch.object(gitops, "github_token", return_value="token"),
            mock.patch.dict(os.environ, {"GITOPS_FINGERPRINT": OWNER}),
        ):
            gitops.run_once()

    def statuses(self):
        return [call.args[2]["state"] for call in self.mocks["github"].call_args_list]

    def test_init_failure_is_retried_a_few_times_and_never_blocks_pull_requests(self):
        self.mocks["tofu_init"].side_effect = gitops.NotStarted("tofu init failed")

        for _ in range(gitops.MAX_ATTEMPTS + 2):
            self.run_once()

        self.assertEqual(self.mocks["tofu_init"].call_count, gitops.MAX_ATTEMPTS)
        self.assertEqual(self.mocks["pulls"].call_count, gitops.MAX_ATTEMPTS + 2)
        self.assertEqual(self.statuses(), ["error", "failure"])

    def test_untrusted_main_runs_nothing(self):
        self.commit("sneaked")

        self.run_once()

        self.mocks["tofu_init"].assert_not_called()
        self.deploy.assert_not_called()
        self.mocks["pulls"].assert_not_called()
        self.assertEqual(self.statuses(), ["failure"])

    def test_apply_that_fails_after_starting_is_not_repeated(self):
        self.deploy.side_effect = REAL_DEPLOY
        summary = {"add": 1, "change": 0, "destroy": 0, "machines_losing_data": 0, "new_hosts": set()}
        saved = []

        def tofu_apply(*_):
            saved.append(gitops.load_state().get("applying"))
            raise OSError("lost connection")

        with (
            mock.patch.object(gitops, "tofu_plan", return_value=(Path("plan"), summary)),
            mock.patch.object(gitops, "tofu_apply", side_effect=tofu_apply),
        ):
            self.run_once()
            self.run_once()

        self.assertEqual(saved, [self.base])

    def test_interrupted_apply_is_reported_and_not_repeated(self):
        gitops.save_state({"accepted": self.base, "applying": self.base})

        self.run_once()
        self.run_once()

        self.deploy.assert_not_called()
        self.assertEqual(self.statuses(), ["error"])

    def test_marks_a_head_as_checked_only_once_its_result_is_final(self):
        state = gitops.load_state()
        results = [gitops.NotStarted("tofu plan failed"), "ok"]

        with mock.patch.object(gitops, "check_head", side_effect=results):
            gitops.check_pull_request(self.repo, self.base, "head", "token", state)
            self.assertEqual(state["checked"], {})

            gitops.check_pull_request(self.repo, self.base, "head", "token", state)
            self.assertEqual(state["checked"], {"head": self.base})

    def test_rejection_of_main_wins_over_its_stored_result(self):
        main = self.commit("sneaked")
        result = {"commit": main, "status": "success", "description": "applied"}
        gitops.save_state({"accepted": self.base, "result": result})

        self.run_once()

        self.assertEqual(self.statuses(), ["failure"])

    def test_accept_refuses_a_short_or_unknown_hash(self):
        cases = {self.base[:12]: "full commit hash", "0" * 64: "is not a commit"}
        for commit, message in cases.items():
            with (
                self.subTest(message),
                mock.patch.dict(os.environ, {"GITOPS_REPOSITORY": "me/repo"}),
                mock.patch.object(gitops, "fetch"),
                mock.patch.object(gitops, "git", self.local_git),
                self.assertRaisesRegex(SystemExit, message),
            ):
                gitops.accept(commit)

        self.assertEqual(gitops.load_state()["accepted"], self.base)

    def local_git(self, _repo, *args, check=True, real=gitops.git):
        return real(self.repo, *args, check=check)

    def test_failed_commit_runs_again_only_after_retry_or_a_new_commit(self):
        self.run_once()
        self.run_once()
        self.assertEqual(self.deploy.call_count, 1)

        gitops.retry()
        self.run_once()
        self.assertEqual(self.deploy.call_count, 2)

        self.commit("fix", OWNER)
        self.run_once()
        self.assertEqual(self.deploy.call_count, 3)


class LatePushTest(RepositoryTest):
    """Real fetch from a local upstream; GitHub, OpenTofu and Ansible are fakes."""

    def setUp(self):
        super().setUp()
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        patcher = mock.patch.dict(
            os.environ,
            {
                "GITOPS_HOME": home.name,
                "GITOPS_REPOSITORY": "me/repo",
                "GITOPS_FINGERPRINT": OWNER,
                # Environment config outranks the disabled user config: github.com is the upstream.
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": f"url.{self.repo}.insteadOf",
                "GIT_CONFIG_VALUE_0": "https://github.com/me/repo.git",
            },
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        result = {"commit": self.base, "status": "success", "description": "applied"}
        gitops.save_state({"accepted": self.base, "result": result})

    def test_fetches_pull_request_heads_whose_branch_was_deleted(self):
        head = self.pull_request("one", OWNER)
        self.git("branch", "--quiet", "-D", "one")
        mirror = Path(os.environ["GITOPS_HOME"]) / "repo.git"

        gitops.fetch(mirror)

        fetched = gitops.git(mirror, "rev-parse", "--verify", "--quiet", "refs/pull/one/head", check=False)
        self.assertEqual(fetched.stdout.strip(), head)

    def test_checks_a_head_pushed_after_the_first_fetch(self):
        statuses = []

        def github(_token, path, body=None):
            if body:
                statuses.append((path, body["state"]))
                return {}
            self.head = self.branch_commit("late", OWNER)
            shas = [self.head, "0" * 64]
            return [{"head": {"sha": sha, "repo": {"full_name": "me/repo"}}} for sha in shas]

        with (
            mock.patch.object(gitops, "github", github),
            mock.patch.object(gitops, "github_token", return_value="token"),
            mock.patch.object(gitops, "tofu_init"),
            mock.patch.object(gitops, "dry_run", return_value="ok"),
        ):
            gitops.run_once()

        path = f"statuses/{self.head}"
        self.assertEqual([s for s in statuses if s[0] == path], [(path, "pending"), (path, "success")])
        self.assertFalse([s for s in statuses if "0" * 64 in s[0]])


class GuardTest(unittest.TestCase):
    def summary(self, resource_type, actions):
        change = {"actions": actions, "after": {"initialization": [{"hostname": "new"}]}}
        resource = {"mode": "managed", "type": resource_type, "change": change}
        return gitops.plan_summary({"resource_changes": [resource]})

    def test_blocks_deleting_or_replacing_a_machine(self):
        for resource_type in ("proxmox_virtual_environment_container", "proxmox_virtual_environment_vm"):
            for actions in (["delete"], ["delete", "create"], ["create", "delete"]):
                with self.subTest(resource_type=resource_type, actions=actions):
                    with self.assertRaises(gitops.DeployError):
                        gitops.guard(self.summary(resource_type, actions))

    def test_allows_machine_updates_and_deleting_other_resources(self):
        gitops.guard(self.summary("proxmox_virtual_environment_container", ["update"]))
        gitops.guard(self.summary("proxmox_download_file", ["delete"]))

    def test_blocks_an_update_that_removes_or_shrinks_a_disk(self):
        def update(resource_type, before, after):
            change = {"actions": ["update"], "before": {"disk": before}, "after": {"disk": after}}
            resource = {"mode": "managed", "type": resource_type, "change": change}
            return gitops.plan_summary({"resource_changes": [resource]})

        def vm_disks(*sizes):
            return [{"interface": f"scsi{index}", "size": size} for index, size in enumerate(sizes)]

        vm, container = "proxmox_virtual_environment_vm", "proxmox_virtual_environment_container"
        blocked = (
            (vm, vm_disks(32, 32), vm_disks(32)),
            (vm, vm_disks(32, 32), vm_disks(32, 16)),
            (container, [{"size": 4}], [{"size": 2}]),
        )
        for resource_type, before, after in blocked:
            with self.subTest(after=after), self.assertRaisesRegex(gitops.DeployError, "disks"):
                gitops.guard(update(resource_type, before, after))
        gitops.guard(update(vm, vm_disks(32, 32), vm_disks(32, 64)))
        gitops.guard(update(container, [{"size": 4}], [{"size": 8}]))

    def test_deploy_and_dry_run_refuse_a_destructive_plan_before_running_anything(self):
        summary = self.summary("proxmox_virtual_environment_container", ["delete"])
        starting = mock.Mock()
        runs = {
            "deploy": lambda: gitops.deploy(Path("source"), None, starting),
            "dry_run": lambda: gitops.dry_run(Path("source"), None),
        }
        for name, run in runs.items():
            with (
                self.subTest(name),
                mock.patch.object(gitops, "tofu_plan", return_value=(Path("plan"), summary)),
                mock.patch.object(gitops, "tofu_apply") as tofu_apply,
                mock.patch.object(gitops, "playbook", return_value=(0, "")) as playbook,
            ):
                starting.reset_mock()
                with self.assertRaisesRegex(gitops.DeployError, "blocked"):
                    run()
                starting.assert_not_called()
                tofu_apply.assert_not_called()
                playbook.assert_not_called()

    def test_dry_run_excuses_only_unreachable_machines_the_plan_creates(self):
        new_hosts = self.summary("proxmox_virtual_environment_container", ["create"])["new_hosts"]
        recap = "new : ok=0 changed=0 unreachable=1 failed=0\nold : ok=3 changed=0 unreachable=0 failed={}\n"

        self.assertTrue(gitops.check_passed(4, recap.format(0), new_hosts))
        self.assertFalse(gitops.check_passed(4, recap.format(1), new_hosts))
        with self.assertRaisesRegex(gitops.NotStarted, "could not reach"):
            gitops.check_passed(4, recap.format(0), set())

        mixed_recap = "new : ok=0 changed=0 unreachable=1 failed=0\nold : ok=0 changed=0 unreachable=1 failed=0\n"
        with self.assertRaisesRegex(gitops.NotStarted, "could not reach"):
            gitops.check_passed(4, mixed_recap, new_hosts)


class RedactTest(unittest.TestCase):
    def test_run_masks_secrets_in_what_it_prints_and_returns(self):
        secrets = gitops.Secrets({}, ["secret-value"], {})
        command = [sys.executable, "-c", "print('key: secret-value')"]

        with contextlib.redirect_stdout(io.StringIO()) as output:
            result = gitops.run(command, secrets)

        self.assertEqual(result, (0, "key: ***\n"))
        self.assertEqual(output.getvalue(), "key: ***\n")

    def test_masks_each_line_of_a_multiline_secret(self):
        secret = "-----BEGIN KEY-----\nc2VjcmV0LWJvZHk\n-----END KEY-----"

        # The journal is filtered one output line at a time.
        self.assertEqual(gitops.redact("key: c2VjcmV0LWJvZHk\n", [secret]), "key: ***\n")


class SecretSourceTest(unittest.TestCase):
    """Infisical is a fake: nothing reaches the network."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.credential = Path(directory.name) / "infisical.json"
        patcher = mock.patch.dict(
            os.environ,
            {
                "GITOPS_HOME": directory.name,
                "GITOPS_INFISICAL_URL": "https://infisical.invalid",
                "GITOPS_INFISICAL_PROJECT_ID": "project",
                "GITOPS_INFISICAL_ENVIRONMENT": "prod",
            },
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.folders = {
            "/": {"test": "test"},
            "/tofu": {"AWS_ACCESS_KEY_ID": "key-id-value"},
            "/ansible": {
                "ansible_ssh_private_key": "private-key-value",
                "tailscale_join_oauth_client_secret": "join-secret-value",
                "caddy_cloudflare_api_token": "caddy-token-value",
                "apps_github_token": "apps-token-value",
            },
            "/github": {"github_token": "github-token-value"},
            "/databases": {"mongodb_admin_password": "mongodb-password-value"},
        }
        self.hidden = False

    def request(self, path, token=None, form=None):
        if form:
            if form["clientSecret"] != "client-secret-value":
                raise urllib.error.HTTPError(path, 401, "client-secret-value", None, io.BytesIO())
            return {"accessToken": "access-token-value"}
        folder = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)["secretPath"][0]
        if folder not in self.folders:
            raise urllib.error.HTTPError(path, 404, "not found", None, io.BytesIO())
        return {
            "secrets": [
                {"secretKey": key, "secretValue": value, "secretValueHidden": self.hidden}
                for key, value in self.folders[folder].items()
            ]
        }

    def tofu_init(self):
        with (
            mock.patch.object(infisical, "infisical_request", self.request),
            mock.patch.object(gitops, "run", return_value=(0, "")),
        ):
            return gitops.tofu_init(Path("source"), "github-token")

    def save_credential(self, secret="client-secret-value"):
        self.credential.write_text(json.dumps({"clientId": "id", "clientSecret": secret}))

    def login(self, secret, terminal=True):
        with (
            mock.patch.object(infisical, "infisical_request", self.request),
            mock.patch.object(sys, "stdin", mock.Mock(isatty=mock.Mock(return_value=terminal))),
            mock.patch("builtins.input", return_value="id"),
            mock.patch("getpass.getpass", return_value=secret),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            gitops.login()
        return output.getvalue()

    def test_reads_the_groups_from_infisical_and_masks_every_value(self):
        self.save_credential()
        self.folders["/ansible"]["PATH"] = "path-value"
        self.folders["/databases"] |= {"LD_PRELOAD": "preload-value", "apps_github_token": "override-value"}

        secrets = self.tofu_init()

        self.assertEqual(secrets.env, self.folders["/tofu"])
        self.assertEqual(
            secrets.ansible_env,
            {key: self.folders["/ansible"][key] for key in infisical.REQUIRED_KEYS["ansible"]}
            | {"mongodb_admin_password": "mongodb-password-value"},
        )
        self.assertLessEqual(
            {
                "key-id-value",
                "join-secret-value",
                "client-secret-value",
                "access-token-value",
                "path-value",
                "mongodb-password-value",
                "preload-value",
                "override-value",
            },
            set(secrets.masked),
        )

    def test_infisical_failure_is_retried_without_secrets(self):
        self.save_credential("wrong-secret-value")

        with self.assertRaises(gitops.NotStarted) as raised:
            self.tofu_init()

        self.assertEqual(str(raised.exception), "Infisical answered HTTP 401")

    def test_refuses_hidden_missing_or_empty_secrets(self):
        self.save_credential()
        cases = {
            "hidden": lambda: setattr(self, "hidden", True),
            "lacks": lambda: self.folders["/ansible"].pop("tailscale_join_oauth_client_secret"),
            "empty": lambda: self.folders["/tofu"].clear(),
            "404": lambda: self.folders.pop("/tofu"),
        }
        complete = {path: dict(values) for path, values in self.folders.items()}
        for name, damage in cases.items():
            self.folders = {path: dict(values) for path, values in complete.items()}
            self.hidden = False
            damage()
            message = "cannot read the values" if name == "hidden" else name
            with self.subTest(name), self.assertRaisesRegex(gitops.NotStarted, message):
                self.tofu_init()

    def test_without_a_credential_file_asks_for_a_login(self):
        with self.assertRaisesRegex(gitops.NotStarted, "gitops login"):
            self.tofu_init()

    def test_login_refuses_to_prompt_without_a_terminal(self):
        with self.assertRaisesRegex(SystemExit, "interactive terminal"):
            self.login("client-secret-value", terminal=False)

        self.assertEqual(list(self.credential.parent.iterdir()), [])

    def test_login_saves_nothing_for_bad_credentials(self):
        with self.assertRaisesRegex(SystemExit, "nothing saved: Infisical answered HTTP 401"):
            self.login("wrong-secret-value")

        self.assertEqual(list(self.credential.parent.iterdir()), [])

    def test_login_saves_a_private_file_and_prints_no_value(self):
        self.folders["/"] = {"test": "root-secret-value"}

        output = self.login("client-secret-value")

        self.assertEqual(self.credential.stat().st_mode & 0o777, 0o600)
        self.assertIn("/: test", output)
        self.assertIn("/github: github_token", output)
        self.assertNotIn("-value", output)

    def test_login_saves_nothing_while_a_run_would_lack_secrets(self):
        del self.folders["/tofu"]
        self.folders["/databases"].clear()
        del self.folders["/ansible"]["ansible_ssh_private_key"]
        self.folders["/github"]["github_token"] = "bad\ntoken-value"

        with contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(SystemExit) as raised:
                self.login("client-secret-value")

        message = str(raised.exception)
        for expected in ("nothing saved", "/tofu", "/databases", "ansible_ssh_private_key", "github_token"):
            self.assertIn(expected, message)
        self.assertNotIn("token-value", message + output.getvalue())
        self.assertEqual(list(self.credential.parent.iterdir()), [])

    def github_token(self, stored):
        self.save_credential()
        self.folders["/github"]["github_token"] = stored
        with mock.patch.object(infisical, "infisical_request", self.request):
            return gitops.github_token()

    def test_strips_whitespace_around_the_github_token(self):
        self.assertEqual(self.github_token(" token-value\r\n"), "token-value")

    def test_refuses_a_github_token_unfit_for_a_header_without_printing_it(self):
        for stored in ("token\nvalue", "token value", "token\x00value", "token-válue", " \n"):
            with self.subTest(stored=stored):
                with self.assertRaises(gitops.NotStarted) as raised:
                    self.github_token(stored)
                self.assertNotIn("token-", str(raised.exception))
                self.assertNotIn("válue", str(raised.exception))


class RedirectTest(unittest.TestCase):
    def test_never_follows_a_redirect_with_the_authorization_header(self):
        paths = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                paths.append(self.path)
                self.send_response(302)
                self.send_header("Location", "/elsewhere")
                self.end_headers()

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}/first"
        request = urllib.request.Request(url, headers={"Authorization": "Bearer token"})

        with mock.patch.dict(os.environ, {"no_proxy": "127.0.0.1"}):
            with self.assertRaisesRegex(urllib.error.HTTPError, "302") as raised:
                infisical.open_without_redirects(request)

        raised.exception.close()
        self.assertEqual(paths, ["/first"])


class PullRequestTest(unittest.TestCase):
    def test_ignores_forks_and_heads_already_checked_against_main(self):
        def pull(sha, repository):
            return {"head": {"sha": sha, "repo": repository and {"full_name": repository}}}

        pulls = [
            pull("own", "Me/repo"),
            pull("fork", "stranger/repo"),
            pull("deleted-fork", None),
            pull("done", "Me/repo"),
        ]
        with mock.patch.dict(os.environ, {"GITOPS_REPOSITORY": "Me/repo"}):
            heads = gitops.unchecked_heads(pulls, {"done": "main-sha"}, "main-sha")

        self.assertEqual(heads, ["own"])


if __name__ == "__main__":
    unittest.main()
