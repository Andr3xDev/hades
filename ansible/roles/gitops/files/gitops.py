#!/usr/bin/env python3
"""Pull-based deployer: plans owner-signed PRs and applies accepted commits of main.

state.json:
  accepted  last trusted commit of main
  applying  commit whose apply has started changing machines and has not finished
  result    {commit, status, description} of the last finished apply; its commit is not applied again
  checked   PR head -> main it was checked against
  attempts  "commit context [main]" -> tries that failed before changing anything
  posted    "commit context" -> last status sent, so only changes are posted

Secrets come from Infisical once `gitops login` wrote infisical.json, and from SOPS until then.
"""

import contextlib
import fcntl
import getpass
import json
import os
import re
import subprocess
import sys
import tempfile
import traceback
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import NamedTuple

PLAN_CONTEXT = "hades/plan"
APPLY_CONTEXT = "hades/apply"
GITHUB_COMMITTER = "noreply@github.com"
GITHUB_DESCRIPTION_LIMIT = 140
HTTP_TIMEOUT_SECONDS = 30
MAX_ATTEMPTS = 5
SHORTEST_REDACTED = 8
EXPIRED_KEY = re.compile(r"^(pub|sub):e:", re.M)
MACHINE_TYPE = re.compile(r"proxmox_(virtual_environment_)?(cloned_)?(vm2?|container)")
RECAP = re.compile(r"^(\S+)\s+: ok=\d+\s+changed=\d+\s+unreachable=(\d+)\s+failed=(\d+)", re.M)
SECRET_GROUPS = ("tofu", "ansible", "github")
# Keys of the ansible group and the variables that hand them to Ansible.
ANSIBLE_ENV = {
    "ansible_ssh_private_key": "HADES_ANSIBLE_SSH_PRIVATE_KEY",
    "tailscale_join_oauth_client_secret": "HADES_TAILSCALE_JOIN_SECRET",
}
# Without these Ansible or the statuses would fall back to SOPS or crash.
REQUIRED_KEYS = {"ansible": tuple(ANSIBLE_ENV), "github": ("github_token",)}


class DeployError(Exception):
    """The commit failed. The message is published, so it must never carry output."""


class NotStarted(Exception):
    """Failed before changing anything, so it is worth another try. The message is published."""


class Secrets(NamedTuple):
    env: dict[str, str]  # for tofu
    masked: list[str]  # every value that must not reach the journal
    ansible_env: dict[str, str]  # for ansible-playbook


def home() -> Path:
    return Path(os.environ.get("GITOPS_HOME", "/var/lib/gitops"))


def load_state() -> dict:
    path = home() / "state.json"
    stored = json.loads(path.read_text()) if path.exists() else {}
    return {"checked": {}, "attempts": {}, "posted": {}} | stored


def save_state(state: dict) -> None:
    temporary = home() / "state.json.new"
    temporary.write_text(json.dumps(state, indent=2))
    temporary.replace(home() / "state.json")


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    # A user or system git config could change merge results or signature checks.
    env = os.environ | {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "gitops",
        "GIT_AUTHOR_EMAIL": "gitops@localhost",
        "GIT_COMMITTER_NAME": "gitops",
        "GIT_COMMITTER_EMAIL": "gitops@localhost",
    }
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        stdout=subprocess.PIPE,
        # A fatal error must reach the journal; a probe (check=False) reads stderr itself.
        stderr=None if check else subprocess.PIPE,
        text=True,
        env=env,
        check=check,
    )


def fetch(repo: Path) -> None:
    url = f"https://github.com/{os.environ['GITOPS_REPOSITORY']}.git"
    if not repo.exists():
        # Clone, not init: it adopts the object format (SHA-256) of the remote.
        subprocess.run(["git", "clone", "--quiet", "--bare", url, str(repo)], check=True)
    git(repo, "worktree", "prune")
    # PR heads outlive their branches: they prove what a squash merge was made of.
    refspecs = ("+refs/heads/*:refs/heads/*", "+refs/pull/*/head:refs/pull/*/head")
    git(repo, "fetch", "--quiet", "--prune", url, *refspecs)


def has_commit(repo: Path, commit: str) -> bool:
    return git(repo, "cat-file", "-e", f"{commit}^{{commit}}", check=False).returncode == 0


def refresh_expired_owner_key(fingerprint: str) -> None:
    """An extended key cannot arrive through a commit: that commit would be rejected."""
    listing = subprocess.run(
        ["gpg", "--batch", "--with-colons", "--list-keys", fingerprint],
        stdout=subprocess.PIPE,
        text=True,
    ).stdout
    if not EXPIRED_KEY.search(listing):
        return
    # Safe to import as is: signatures are only accepted from the pinned primary key.
    print("the owner key has expired: downloading it again", flush=True)
    try:
        url = os.environ["GITOPS_KEY_URL"]
        with urllib.request.urlopen(url, timeout=HTTP_TIMEOUT_SECONDS) as response:
            subprocess.run(["gpg", "--batch", "--quiet", "--import"], input=response.read(), check=True)
    except Exception:
        traceback.print_exc()


def signed_by(repo: Path, commit: str, fingerprint: str) -> bool:
    result = git(repo, "verify-commit", "--raw", commit, check=False)
    lines = result.stderr.splitlines()
    # Newer git versions also succeed for an expired key, which gpg does not report as GOODSIG.
    good = any(line.startswith("[GNUPG:] GOODSIG ") for line in lines)
    # The last VALIDSIG field is the primary key fingerprint, also for subkey signatures.
    return result.returncode == 0 and good and any(
        line.split()[-1] == fingerprint
        for line in lines
        if line.startswith("[GNUPG:] VALIDSIG ")
    )


def is_ancestor(repo: Path, ancestor: str, commit: str) -> bool:
    return git(repo, "merge-base", "--is-ancestor", ancestor, commit, check=False).returncode == 0


def merge_tree(repo: Path, first: str, second: str) -> str | None:
    """Tree of merging both commits, or None when they conflict."""
    result = git(repo, "merge-tree", "--write-tree", first, second, check=False)
    return result.stdout.split()[0] if result.returncode == 0 else None


def squashes_signed_head(repo: Path, parent: str, tree: str, fingerprint: str) -> bool:
    """Whether `tree` is the clean merge into `parent` of a PR head that the owner signed."""
    listing = git(repo, "for-each-ref", "--format=%(objectname)", "refs/pull/*/head")
    # Anyone can open a PR, so a matching head proves nothing without the owner signature.
    return any(
        merge_tree(repo, parent, head) == tree and signed_by(repo, head, fingerprint)
        for head in listing.stdout.split()
    )


def rejection(repo: Path, commit: str, last_accepted: str, fingerprint: str) -> str | None:
    """Why main at `commit` is not trusted, or None when it is."""
    while commit != last_accepted:
        if signed_by(repo, commit, fingerprint):
            # Without this, a forced push could roll main back to an older signed commit.
            if is_ancestor(repo, last_accepted, commit):
                return None
            return "rejected: does not descend from the last accepted commit"
        parents, tree, committer = git(
            repo, "show", "-s", "--format=%P%n%T%n%ce", commit
        ).stdout.split("\n")[:3]
        parents = parents.split()
        if (
            len(parents) == 1
            and committer == GITHUB_COMMITTER
            and squashes_signed_head(repo, parents[0], tree, fingerprint)
        ):
            commit = parents[0]
            continue
        if len(parents) != 2:
            return "rejected: unsigned, and neither a GitHub merge nor a squash equal to a PR head signed by the owner"
        if committer != GITHUB_COMMITTER:
            return "rejected: unsigned merge commit that GitHub did not make"
        first, second = parents
        if not signed_by(repo, second, fingerprint):
            return "rejected: merged head is not signed by the owner"
        if merge_tree(repo, first, second) != tree:
            return "rejected: merge content differs from a clean merge of its parents"
        commit = first
    return None


def plan_summary(plan: dict) -> dict:
    summary = {"add": 0, "change": 0, "destroy": 0, "destroyed_machines": 0, "new_hosts": set()}
    for resource in plan.get("resource_changes", []):
        if resource.get("mode") != "managed":
            continue
        actions = resource["change"]["actions"]
        summary["add"] += "create" in actions
        summary["change"] += "update" in actions
        summary["destroy"] += "delete" in actions
        if not MACHINE_TYPE.fullmatch(resource["type"]):
            continue
        summary["destroyed_machines"] += "delete" in actions
        if "create" in actions:
            after = resource["change"]["after"]
            initialization = after.get("initialization") or [{}]
            summary["new_hosts"].add(after.get("name") or initialization[0].get("hostname"))
    return summary


def guard(summary: dict) -> None:
    if summary["destroyed_machines"]:
        raise DeployError(
            f"blocked: plan destroys or replaces {summary['destroyed_machines']} machine(s)"
        )


def counts(summary: dict) -> str:
    return f"{summary['add']} add, {summary['change']} change, {summary['destroy']} destroy"


def check_passed(returncode: int, output: str, new_hosts: set[str]) -> bool:
    """A dry run may only be excused for not reaching machines that the plan creates."""
    if returncode == 0:
        return True
    recap = RECAP.findall(output)
    unreachable = {host for host, count, _ in recap if int(count)}
    failed = any(int(count) for _, _, count in recap)
    return bool(unreachable) and not failed and unreachable <= new_hosts


def redact(text: str, values: Iterable[str]) -> str:
    for value in values:
        for line in str(value).splitlines():
            if len(line) >= SHORTEST_REDACTED:
                text = text.replace(line, "***")
    return text


def run(
    command: list[str], secrets: Secrets, cwd: Path | None = None, env: dict[str, str] | None = None
) -> tuple[int, str]:
    """Stream a command to the journal with secret values masked."""
    lines = []
    with subprocess.Popen(
        command,
        cwd=cwd,
        env=os.environ | (env or {}),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    ) as process:
        for line in process.stdout:
            line = redact(line, secrets.masked)
            print(line, end="", flush=True)
            lines.append(line)
    return process.returncode, "".join(lines)


def decrypt(path: Path | str) -> dict:
    result = subprocess.run(
        ["sops", "decrypt", "--output-type", "json", str(path)],
        stdout=subprocess.PIPE,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def credential_path() -> Path:
    """Machine identity of this deployer. Deleting the file returns it to SOPS."""
    return home() / "infisical.json"


def infisical_project() -> str:
    if not (project := os.environ.get("GITOPS_INFISICAL_PROJECT_ID")):
        raise NotStarted("the Infisical project ID is empty: set gitops_infisical_project_id")
    return project


@contextlib.contextmanager
def infisical_errors() -> Iterator[None]:
    """Replace any failure by one whose message carries no response body or secret."""
    try:
        yield
    except NotStarted:
        raise
    except urllib.error.HTTPError as error:
        raise NotStarted(f"Infisical answered HTTP {error.code}") from None
    except Exception as error:
        raise NotStarted(f"cannot read from Infisical ({type(error).__name__})") from None


def infisical_request(path: str, token: str | None = None, form: dict | None = None) -> dict:
    headers = {"User-Agent": "gitops"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        f"{os.environ['GITOPS_INFISICAL_URL']}{path}",
        data=urllib.parse.urlencode(form).encode() if form else None,
        headers=headers,
    )
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        return json.load(response)


def infisical_login(credential: dict) -> str:
    return infisical_request("/api/v1/auth/universal-auth/login", form=credential)["accessToken"]


def infisical_folder(token: str, path: str) -> dict[str, str]:
    query = urllib.parse.urlencode(
        {
            "projectId": infisical_project(),
            "environment": os.environ["GITOPS_INFISICAL_ENVIRONMENT"],
            "secretPath": path,
            # Values are used as stored, as with SOPS.
            "expandSecretReferences": "false",
        }
    )
    secrets = infisical_request(f"/api/v4/secrets?{query}", token)["secrets"]
    if any(secret["secretValueHidden"] for secret in secrets):
        raise NotStarted(f"the Infisical identity cannot read the values of {path}")
    return {secret["secretKey"]: secret["secretValue"] for secret in secrets}


def header_token(token: str) -> str:
    """The GitHub token as it can go into a header."""
    token = token.strip()
    # http.client quotes a refused header value in its error, which would put the token in the journal.
    if not re.fullmatch(r"[!-~]+", token):
        raise NotStarted("github_token is blank or has whitespace, control or non-ASCII characters")
    return token


def check_group(name: str, values: dict[str, str]) -> None:
    """Refuse an Infisical folder that lacks what a run needs."""
    if not values:
        raise NotStarted(f"Infisical folder /{name} is empty")
    if missing := [key for key in REQUIRED_KEYS.get(name, ()) if not values.get(key)]:
        raise NotStarted(f"Infisical folder /{name} lacks {', '.join(missing)}")
    if name == "github":
        header_token(values["github_token"])


def infisical_groups(*names: str) -> tuple[dict[str, dict[str, str]], list[str]]:
    """Secret groups by name, and the credentials to mask along with them."""
    with infisical_errors():
        credential = json.loads(credential_path().read_text())
        token = infisical_login(credential)
        groups = {name: infisical_folder(token, f"/{name}") for name in names}
        masked = [credential["clientSecret"], token]
    for name, values in groups.items():
        check_group(name, values)
    return groups, masked


def sops_groups(source: Path, *names: str) -> tuple[dict[str, dict], list[str]]:
    groups = {}
    for name in names:
        try:
            groups[name] = decrypt(source / "secrets" / f"{name}.sops.yaml")
        except subprocess.CalledProcessError:
            raise NotStarted(f"cannot decrypt secrets/{name}.sops.yaml") from None
    return groups, []


def ansible_environment(values: dict[str, str]) -> dict[str, str]:
    env = {variable: values[key] for key, variable in ANSIBLE_ENV.items() if key in values}
    if key := env.get("HADES_ANSIBLE_SSH_PRIVATE_KEY"):
        # OpenSSH needs the final newline, which a web form may drop.
        env["HADES_ANSIBLE_SSH_PRIVATE_KEY"] = key.rstrip() + "\n"
    return env


def github_token(repo: Path, commit: str) -> str:
    """From Infisical, or else read from a trusted commit only."""
    if credential_path().exists():
        return header_token(infisical_groups("github")[0]["github"]["github_token"])
    with tempfile.NamedTemporaryFile("w", suffix=".sops.yaml") as file:
        file.write(git(repo, "show", f"{commit}:secrets/github.sops.yaml").stdout)
        file.flush()
        return header_token(decrypt(file.name)["github_token"])


def github(token: str, path: str, body: dict | None = None) -> object:
    request = urllib.request.Request(
        f"https://api.github.com/repos/{os.environ['GITOPS_REPOSITORY']}/{path}",
        data=json.dumps(body).encode() if body else None,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "gitops",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        return json.load(response)


def post_status(token: str, state: dict, commit: str, context: str, status: str, description: str) -> None:
    """Post only changes: GitHub limits the statuses of one commit and context."""
    key = f"{commit} {context}"
    entry = [status, description[:GITHUB_DESCRIPTION_LIMIT]]
    if state["posted"].get(key) == entry:
        return
    body = {"state": entry[0], "context": context, "description": entry[1]}
    github(token, f"statuses/{commit}", body)
    state["posted"][key] = entry
    save_state(state)


def try_post_status(token: str, state: dict, commit: str, context: str, status: str, description: str) -> None:
    """For results that must be recorded even when GitHub cannot take them."""
    try:
        post_status(token, state, commit, context, status, description)
    except Exception as error:
        print(f"could not post status {context}={status}: {error}", flush=True)


@contextlib.contextmanager
def checkout(repo: Path, commit: str) -> Iterator[Path]:
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "source"
        git(repo, "worktree", "add", "--quiet", "--detach", str(source), commit)
        yield source


def tofu_command(source: Path, *args: str) -> list[str]:
    return ["tofu", f"-chdir={source / 'tofu'}", *args]


def tofu_init(source: Path, token: str) -> Secrets:
    names = ("tofu", "ansible")
    if credential_path().exists():
        values, credentials = infisical_groups(*names)
    else:
        values, credentials = sops_groups(source, *names)
    masked = [*values["tofu"].values(), *values["ansible"].values(), token, *credentials]
    secrets = Secrets(values["tofu"], masked, ansible_environment(values["ansible"]))
    command = tofu_command(source, "init", "-input=false", "-no-color", "-lockfile=readonly")
    if run(command, secrets, env=secrets.env)[0]:
        raise NotStarted("tofu init failed")
    return secrets


def tofu_plan(source: Path, secrets: Secrets) -> tuple[Path, dict]:
    plan_file = source.parent / "plan.tfplan"
    command = tofu_command(
        source, "plan", "-input=false", "-no-color", "-lock-timeout=5m", f"-out={plan_file}"
    )
    if run(command, secrets, env=secrets.env)[0]:
        raise NotStarted("tofu plan failed")
    # Holds secrets in clear text: parsed, never printed.
    shown = subprocess.run(
        tofu_command(source, "show", "-json", str(plan_file)),
        env=os.environ | secrets.env,
        stdout=subprocess.PIPE,
        text=True,
        check=True,
    )
    return plan_file, plan_summary(json.loads(shown.stdout))


def tofu_apply(source: Path, secrets: Secrets, plan_file: Path) -> None:
    command = tofu_command(source, "apply", "-input=false", "-no-color", str(plan_file))
    if run(command, secrets, env=secrets.env)[0]:
        raise DeployError("tofu apply failed")


def playbook(source: Path, secrets: Secrets, *flags: str) -> tuple[int, str]:
    directory = source / "ansible"
    return run(
        ["ansible-playbook", "site.yml", *flags],
        secrets,
        cwd=directory,
        env={"ANSIBLE_CONFIG": str(directory / "ansible.cfg"), **secrets.ansible_env},
    )


def deploy(source: Path, secrets: Secrets, starting: Callable[[], None]) -> str:
    plan_file, summary = tofu_plan(source, secrets)
    guard(summary)
    starting()
    tofu_apply(source, secrets, plan_file)
    if playbook(source, secrets)[0]:
        raise DeployError("ansible-playbook failed")
    return f"applied: {counts(summary)}; ansible ok"


def dry_run(source: Path, secrets: Secrets) -> str:
    _, summary = tofu_plan(source, secrets)
    guard(summary)
    if not check_passed(*playbook(source, secrets, "--check"), summary["new_hosts"]):
        raise DeployError(f"ansible check failed (plan: {counts(summary)})")
    return f"plan: {counts(summary)}; ansible check ok"


def check_head(repo: Path, main: str, head: str, token: str) -> str:
    if not signed_by(repo, head, os.environ["GITOPS_FINGERPRINT"]):
        raise DeployError("head commit is not signed by the owner")
    tree = merge_tree(repo, main, head)
    if tree is None:
        raise DeployError("conflicts with main")
    merged = git(repo, "commit-tree", tree, "-p", main, "-p", head, "-m", "check").stdout.strip()
    with checkout(repo, merged) as source:
        return dry_run(source, tofu_init(source, token))


def attempt(state: dict, key: str, work: Callable[[], str]) -> tuple[str, str, bool]:
    """Status, public text and whether it is final, for one try of a check or an apply.

    A refusal or a failure after changes began is final at once; anything else after MAX_ATTEMPTS.
    """
    try:
        return "success", work(), True
    except DeployError as error:
        print(error, flush=True)
        return "failure", str(error), True
    except Exception as error:
        traceback.print_exc()
        reason = str(error) if isinstance(error, NotStarted) else "internal error, see the journal"
        if "applying" in state:
            return "failure", reason, True
        tries = state["attempts"][key] = state["attempts"].get(key, 0) + 1
        save_state(state)
        if tries < MAX_ATTEMPTS:
            return "error", f"{reason}, will retry", False
        return "failure", f"{reason} ({tries} attempts)", True


def apply_main(repo: Path, main: str, token: str, state: dict) -> None:
    def starting() -> None:
        # Recorded right before the first change, so an interrupted apply is not repeated on its own.
        state["applying"] = main
        save_state(state)
        try_post_status(token, state, main, APPLY_CONTEXT, "pending", "applying")

    def work() -> str:
        with checkout(repo, main) as source:
            return deploy(source, tofu_init(source, token), starting)

    status, description, final = attempt(state, f"{main} {APPLY_CONTEXT}", work)
    state.pop("applying", None)
    if final:
        state["result"] = {"commit": main, "status": status, "description": description}
    save_state(state)
    try_post_status(token, state, main, APPLY_CONTEXT, status, description)


def unchecked_heads(pulls: list[dict], checked: dict[str, str], main: str) -> list[str]:
    """Heads of same-repository PRs not yet checked against this main. Forks never run."""
    repository = os.environ["GITOPS_REPOSITORY"].lower()
    return [
        pull["head"]["sha"]
        for pull in pulls
        if (pull["head"]["repo"] or {}).get("full_name", "").lower() == repository
        and checked.get(pull["head"]["sha"]) != main
    ]


def check_pull_request(repo: Path, main: str, head: str, token: str, state: dict) -> None:
    # Also proves the token works before spending a plan.
    post_status(token, state, head, PLAN_CONTEXT, "pending", "checking")
    status, description, final = attempt(
        state, f"{head} {PLAN_CONTEXT} {main}", lambda: check_head(repo, main, head, token)
    )
    post_status(token, state, head, PLAN_CONTEXT, status, description)
    if final:
        state["checked"][head] = main
        save_state(state)


def forget_closed(state: dict, live: set[str]) -> None:
    for name in ("checked", "attempts", "posted"):
        state[name] = {key: value for key, value in state[name].items() if key.split()[0] in live}


def check_pull_requests(repo: Path, main: str, token: str, state: dict) -> None:
    # shortcut: first 100 open PRs only, paginate if the repository ever has more.
    pulls = github(token, "pulls?state=open&base=main&per_page=100")
    # After listing, so that a head pushed since the first fetch is present.
    fetch(repo)
    open_heads = {pull["head"]["sha"] for pull in pulls}
    forget_closed(state, open_heads | {main, state.get("result", {}).get("commit")})
    save_state(state)
    for head in unchecked_heads(pulls, state["checked"], main):
        if not has_commit(repo, head):
            continue
        try:
            check_pull_request(repo, main, head, token, state)
        except Exception:
            traceback.print_exc()


def run_once() -> None:
    state = load_state()
    if "accepted" not in state:
        sys.exit("not bootstrapped: run `gitops accept <commit>`")
    # The lock is ours, so an apply still marked as running was interrupted.
    if interrupted := state.pop("applying", None):
        state["result"] = {
            "commit": interrupted,
            "status": "error",
            "description": "apply interrupted: check the machines, then run gitops retry",
        }
        save_state(state)
    repo = home() / "repo.git"
    fetch(repo)
    fingerprint = os.environ["GITOPS_FINGERPRINT"]
    refresh_expired_owner_key(fingerprint)
    main = git(repo, "rev-parse", "refs/heads/main").stdout.strip()
    reason = rejection(repo, main, state["accepted"], fingerprint)
    if reason is None:
        state["accepted"] = main
        save_state(state)
    token = github_token(repo, state["accepted"])
    result = state.get("result")
    # Sends a status that was lost. A rejection of the same commit wins, or the two would alternate.
    if result and not (reason and result["commit"] == main):
        try_post_status(
            token, state, result["commit"], APPLY_CONTEXT, result["status"], result["description"]
        )
    if reason:
        # PRs would be merged into an untrusted main, so none of them run either.
        print(f"{main}: {reason}", flush=True)
        try_post_status(token, state, main, APPLY_CONTEXT, "failure", reason)
        return
    if not result or result["commit"] != main:
        apply_main(repo, main, token, state)
    check_pull_requests(repo, main, token, state)


def accept(commit: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit):
        sys.exit("accept needs a full commit hash")
    repo = home() / "repo.git"
    fetch(repo)
    if not has_commit(repo, commit):
        sys.exit(f"{commit} is not a commit of {os.environ['GITOPS_REPOSITORY']}")
    save_state({"accepted": commit})


def retry() -> None:
    state = load_state()
    if "accepted" not in state:
        sys.exit("not bootstrapped: nothing to retry")
    state.pop("applying", None)
    state.pop("result", None)
    state["attempts"] = {}
    state["checked"] = {}
    save_state(state)


def login() -> None:
    """Save the machine identity only once it can read all that a run needs."""
    try:
        infisical_project()
        credential = {
            "clientId": input("Client ID: ").strip(),
            "clientSecret": getpass.getpass("Client secret: ").strip(),
        }
        with infisical_errors():
            token = infisical_login(credential)
            # The root always exists, so this proves access to the project.
            print(f"/: {', '.join(infisical_folder(token, '/')) or 'no secrets'}")
            problems = []
            for name in SECRET_GROUPS:
                try:
                    keys = infisical_folder(token, f"/{name}")
                except urllib.error.HTTPError as error:
                    if error.code != 404:
                        raise
                    keys = {}
                print(f"/{name}: {', '.join(keys) or 'MISSING or empty'}")
                try:
                    check_group(name, keys)
                except NotStarted as error:
                    problems.append(str(error))
            if problems:
                raise NotStarted("; ".join(problems))
    except NotStarted as error:
        sys.exit(f"nothing saved: {error}")
    temporary = home() / "infisical.json.new"
    with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as file:
        os.fchmod(file.fileno(), 0o600)
        json.dump(credential, file)
    temporary.replace(credential_path())
    print(f"saved {credential_path()}: secrets now come from Infisical only")


def main(args: list[str]) -> None:
    commands = {"run": run_once, "accept": accept, "retry": retry, "login": login}
    if not args or args[0] not in commands:
        sys.exit("usage: gitops run | retry | login | accept <commit>")
    with open(home() / "lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        commands[args[0]](*args[1:])


if __name__ == "__main__":
    main(sys.argv[1:])
