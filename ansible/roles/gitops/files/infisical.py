"""Source of the deployer secrets: the machine identity and what it reads from Infisical."""

import contextlib
import getpass
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from pathlib import Path

HTTP_TIMEOUT_SECONDS = 30
SECRET_GROUPS = ("tofu", "ansible", "github", "databases")
# Without these a run would fail halfway or the statuses would crash.
REQUIRED_KEYS = {
    "ansible": (
        "ansible_ssh_private_key",
        "tailscale_join_oauth_client_secret",
        "caddy_cloudflare_api_token",
        "apps_github_token",
    ),
    "github": ("github_token",),
}


class NotStarted(Exception):
    """Failed before changing anything, so it is worth another try. The message is published."""


class NoRedirects(urllib.request.HTTPRedirectHandler):
    """urllib would repeat the Authorization header to wherever a redirect points."""

    def redirect_request(self, *args, **kwargs) -> None:
        return None


def open_without_redirects(request: urllib.request.Request):
    """A redirect answer raises HTTPError."""
    return urllib.request.build_opener(NoRedirects).open(request, timeout=HTTP_TIMEOUT_SECONDS)


def home() -> Path:
    return Path(os.environ.get("GITOPS_HOME", "/var/lib/gitops"))


def credential_path() -> Path:
    """Machine identity of this deployer."""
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
    with open_without_redirects(request) as response:
        return json.load(response)


def infisical_login(credential: dict) -> str:
    return infisical_request("/api/v1/auth/universal-auth/login", form=credential)["accessToken"]


def infisical_folder(token: str, path: str) -> dict[str, str]:
    query = urllib.parse.urlencode(
        {
            "projectId": infisical_project(),
            "environment": os.environ["GITOPS_INFISICAL_ENVIRONMENT"],
            "secretPath": path,
            # Values are used as stored.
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
    if not credential_path().exists():
        raise NotStarted("no Infisical credential: run `gitops login`")
    with infisical_errors():
        credential = json.loads(credential_path().read_text())
        token = infisical_login(credential)
        groups = {name: infisical_folder(token, f"/{name}") for name in names}
        masked = [credential["clientSecret"], token]
    for name, values in groups.items():
        check_group(name, values)
    return groups, masked


def github_token() -> str:
    return header_token(infisical_groups("github")[0]["github"]["github_token"])


def login() -> None:
    """Save the machine identity only once it can read all that a run needs."""
    # Without a terminal the client secret would be echoed.
    if not sys.stdin.isatty():
        sys.exit("nothing saved: gitops login needs an interactive terminal")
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
    print(f"saved {credential_path()}")
