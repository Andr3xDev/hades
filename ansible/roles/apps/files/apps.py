#!/usr/bin/env python3
"""Deploys the trusted main of each app with Docker Compose on the Docker host of DOCKER_HOST.

<home>/<app>/state.json:
  accepted  last trusted commit of main
  result    {commit, port, status, description} of the last finished deploy, gone while one runs
  images    image tags of the last deploys, failed ones included, oldest first
  attempts, posted  as in the infrastructure deployer

The trust rule, the statuses and the retries are those of gitops.py, installed next to this file.
It reads the repository and the state directory from GITOPS_REPOSITORY and GITOPS_HOME, which are
set here for one app at a time.
"""

import base64
import contextlib
import fcntl
import json
import os
import sys
import traceback
from collections.abc import Callable, Iterator
from pathlib import Path

import gitops
from infisical import header_token

CONTEXT = "hades/deploy"
KEPT_DEPLOYS = 3
# A hung build or connection must not keep the other apps waiting forever.
COMMAND_TIMEOUT = "30m"


def home() -> Path:
    return Path(os.environ.get("APPS_HOME", "/var/lib/apps"))


@contextlib.contextmanager
def environment(values: dict[str, str]) -> Iterator[None]:
    previous = {key: os.environ.get(key) for key in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                del os.environ[key]
            else:
                os.environ[key] = value


def git_credential(token: str) -> str:
    return base64.b64encode(f"x-access-token:{token}".encode()).decode()


def git_auth(token: str) -> dict[str, str]:
    """Git settings from the environment: the token stays out of argv and of the clone's config."""
    index = int(os.environ.get("GIT_CONFIG_COUNT", "0"))
    return {
        "GIT_CONFIG_COUNT": str(index + 1),
        f"GIT_CONFIG_KEY_{index}": "http.https://github.com/.extraHeader",
        f"GIT_CONFIG_VALUE_{index}": f"Authorization: Basic {git_credential(token)}",
        "GIT_TERMINAL_PROMPT": "0",
    }


def first_rejection(repo: Path, commit: str, fingerprint: str) -> str | None:
    """The trust rule for an app without an accepted commit: `commit` must pass it on its own."""
    parent = gitops.git(repo, "rev-parse", "--verify", "--quiet", f"{commit}^1", check=False).stdout.strip()
    if parent:
        return gitops.rejection(repo, commit, parent, fingerprint)
    if gitops.signed_by(repo, commit, fingerprint):
        return None
    return "rejected: unsigned first commit"


def docker(args: list[str], secrets: gitops.Secrets, cwd: Path | None = None, env: dict | None = None):
    return gitops.run(["timeout", "--kill-after=1m", COMMAND_TIMEOUT, "docker", *args], secrets, cwd, env)


def compose_up(
    repo: Path, name: str, commit: str, port: int, secrets: gitops.Secrets, record: Callable[[list[str]], None]
) -> list[str]:
    """Build and start the app at `commit`, and return the images tagged with it.

    `record` gets those images before anything is built.
    """
    variables = {"PORT": str(port), "TAG": commit}
    compose = ["compose", "--project-name", name, "--file", "compose.yaml"]
    with gitops.checkout(repo, commit) as source:
        code, output = docker([*compose, "config", "--images"], secrets, source, variables)
        if code:
            raise gitops.NotStarted("docker compose config failed")
        images = [line for line in output.splitlines() if line.endswith(f":{commit}")]
        record(images)
        # Everything is built before any container is replaced.
        up = ["--progress", "plain", "up", "--detach", "--build", "--wait", "--remove-orphans"]
        if docker([*compose, *up], secrets, source, variables)[0]:
            # Containers may already be replaced, but up is safe to repeat: retried, not final.
            raise gitops.NotStarted("docker compose up failed")
    return images


def rotate_images(history: list[dict], commit: str, images: list[str]) -> tuple[list[dict], list[str]]:
    """The history with this deploy as the newest, and the image tags that fell out of it."""
    history = [entry for entry in history if entry["commit"] != commit]
    history.append({"commit": commit, "images": images})
    stale = [image for entry in history[:-KEPT_DEPLOYS] for image in entry["images"]]
    return history[-KEPT_DEPLOYS:], stale


def update_app(name: str, app: dict, token: str) -> None:
    state = gitops.load_state()
    repo = gitops.home() / "repo.git"
    with environment(git_auth(token)):
        gitops.fetch(repo)
    fingerprint = os.environ["GITOPS_FINGERPRINT"]
    main = gitops.git(repo, "rev-parse", "refs/heads/main").stdout.strip()
    if accepted := state.get("accepted"):
        reason = gitops.rejection(repo, main, accepted, fingerprint)
    else:
        reason = first_rejection(repo, main, fingerprint)
    result = state.get("result")
    gitops.forget_closed(state, {main, result and result["commit"]})
    # Sends a status that was lost. A rejection of the same commit wins, or the two would alternate.
    if result and not (reason and result["commit"] == main):
        gitops.try_post_status(
            token, state, result["commit"], CONTEXT, result["status"], result["description"]
        )
    if reason:
        print(f"{name} {main}: {reason}", flush=True)
        gitops.try_post_status(token, state, main, CONTEXT, "failure", reason)
        return
    state["accepted"] = main
    port = app["port"]
    if result and (result["commit"], result["port"]) == (main, port):
        gitops.save_state(state)
        return
    # Until this one finishes, pantheon may run neither the old result nor the new one.
    state.pop("result", None)
    gitops.save_state(state)
    secrets = gitops.Secrets({}, [token, git_credential(token)], {})

    def work() -> str:
        gitops.try_post_status(token, state, main, CONTEXT, "pending", "deploying")
        history = state.get("images", [])

        def record(images: list[str]) -> None:
            # Untrimmed: old tags are only removed once a newer deploy is known to run.
            others = [entry for entry in history if entry["commit"] != main]
            state["images"] = [*others, {"commit": main, "images": images}]
            gitops.save_state(state)

        images = compose_up(repo, name, main, port, secrets, record)
        state["images"], stale = rotate_images(history, main, images)
        gitops.save_state(state)
        # What cannot be removed is left behind: the deploy itself succeeded.
        if stale:
            docker(["image", "rm", *stale], secrets)
        docker(["image", "prune", "--force"], secrets)
        docker(["builder", "prune", "--force", "--filter", "until=168h"], secrets)
        return f"deployed on port {port}"

    status, description, final = gitops.attempt(state, f"{main} {CONTEXT} {port}", work)
    if final:
        state["result"] = {"commit": main, "port": port, "status": status, "description": description}
        state["attempts"] = {}
    gitops.save_state(state)
    gitops.try_post_status(token, state, main, CONTEXT, status, description)


def app_environment(name: str, repository: str) -> dict[str, str]:
    directory = home() / name
    directory.mkdir(exist_ok=True)
    return {"GITOPS_HOME": str(directory), "GITOPS_REPOSITORY": repository}


def read_apps() -> dict[str, dict]:
    return json.loads(Path(os.environ.get("APPS_CONFIG", "/etc/apps.json")).read_text())


def read_token() -> str:
    return header_token((home() / "github_token").read_text())


def run_once() -> None:
    token = read_token()
    gitops.refresh_expired_owner_key(os.environ["GITOPS_FINGERPRINT"])
    for name, app in read_apps().items():
        try:
            with environment(app_environment(name, app["repo"])):
                update_app(name, app, token)
        except Exception:
            print(f"{name}: not updated", flush=True)
            traceback.print_exc()


def accept(name: str, commit: str) -> None:
    """Trust `commit`: after a history rewrite, or a new repository for the app."""
    apps = read_apps()
    if name not in apps:
        sys.exit(f"unknown app: {name}")
    with environment(app_environment(name, apps[name]["repo"]) | git_auth(read_token())):
        images = gitops.load_state().get("images", [])
        gitops.accept(commit)
        # gitops.accept starts the state over, and the old images must still rotate out.
        gitops.save_state({"accepted": commit, "images": images})


def retry() -> None:
    """Deploy every app again on the next run: after a failure, or a rebuilt Docker host."""
    for directory in (path for path in home().iterdir() if (path / "state.json").exists()):
        with environment({"GITOPS_HOME": str(directory)}):
            state = gitops.load_state()
            state.pop("result", None)
            state["attempts"] = {}
            gitops.save_state(state)


def main(args: list[str]) -> None:
    commands = {"run": (run_once, 0), "retry": (retry, 0), "accept": (accept, 2)}
    if not args or args[0] not in commands or len(args) - 1 != commands[args[0]][1]:
        sys.exit("usage: apps run | retry | accept <app> <commit>")
    with open(home() / "lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("waiting for the running deploy to finish", flush=True)
            fcntl.flock(lock, fcntl.LOCK_EX)
        commands[args[0]][0](*args[1:])


if __name__ == "__main__":
    main(sys.argv[1:])
