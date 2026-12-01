#!/usr/bin/env python3
"""NEXORA command line: accounts, personal tokens and GitHub linking.

Python standard library only. Credentials live in ~/.config/nexora/config.json (mode 0600), one *profile* per
identity, so the owner's access and a developer's own access can sit side by side on one laptop:

    nexora register dev-anna                 # new account + workspace you administer; prints your token once
    nexora login                             # paste an existing token (hidden), e.g. the owner on another laptop
    nexora --profile owner login             # keep the owner's token in its own profile
    nexora whoami
    nexora token create --name ci --days 30  # printed once; only its hash is stored on the server
    nexora token list | revoke ID | rotate ID
    nexora github connect                    # device flow: enter the shown code at github.com/login/device
    nexora github connect --token-stdin      # or link a GitHub personal access token
    nexora github status | disconnect
    nexora workspace list | use ID
    nexora logout                            # revokes this token on the server and removes it from this device

Environment: NEXORA_URL and NEXORA_TOKEN override the profile (useful in CI).
"""
import argparse
import getpass
import json
import os
import stat
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_URL = "https://8-231-85-15.sslip.io"
CONFIG = Path(os.environ.get("NEXORA_CONFIG", Path.home() / ".config" / "nexora" / "config.json"))


class Failure(Exception):
    pass


def load():
    try:
        return json.loads(CONFIG.read_text())
    except FileNotFoundError:
        return {"profiles": {}}
    except json.JSONDecodeError as exc:
        raise Failure(f"{CONFIG} is not valid JSON; fix or delete it") from exc


def save(config):
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(CONFIG.parent, stat.S_IRWXU)
    temporary = CONFIG.with_suffix(".tmp")
    descriptor = os.open(temporary, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        json.dump(config, handle, indent=2)
    os.replace(temporary, CONFIG)


def profile(args, config):
    return config.setdefault("profiles", {}).setdefault(args.profile, {})


def target(args, config):
    current = profile(args, config)
    url = (os.environ.get("NEXORA_URL") or args.url or current.get("url") or DEFAULT_URL).rstrip("/")
    token = os.environ.get("NEXORA_TOKEN") or current.get("token", "")
    return url, token, current.get("workspace")


def call(url, method, path, token="", body=None, workspace=None):
    request = urllib.request.Request(url + path, method=method, data=None if body is None else json.dumps(body).encode())
    request.add_header("Accept", "application/json")
    if body is not None:
        request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", "Bearer " + token)
    if workspace:
        request.add_header("X-NEXORA-Workspace", str(workspace))
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read()).get("detail")
        except Exception:
            detail = exc.reason
        raise Failure(f"{method} {path}: HTTP {exc.code}: {detail}") from None
    except urllib.error.URLError as exc:
        raise Failure(f"Cannot reach {url}: {exc.reason}") from None
    except json.JSONDecodeError:
        raise Failure(f"{url}{path} did not return JSON; is NEXORA_URL the NEXORA API?") from None


def need_token(token):
    if not token:
        raise Failure("Not signed in for this profile. Run `nexora login` or `nexora register <username>`.")
    return token


def show(data):
    print(json.dumps(data, indent=2, default=str))


def cmd_register(args, config):
    url, _, _ = target(args, config)
    result = call(url, "POST", "/api/auth/register", body={"username": args.username})
    current = profile(args, config)
    current.update(url=url, token=result["token"], workspace=result["workspace"]["id"])
    save(config)
    print(f"Account {result['username']} created; you are admin of workspace {result['workspace']['slug']} "
          f"(id {result['workspace']['id']}).")
    print("Your token (shown once, saved to this profile):")
    print(result["token"])
    print(f"Expires {result['expires_at']}. Profile: {args.profile}, file: {CONFIG}")


def cmd_login(args, config):
    url, _, _ = target(args, config)
    token = sys.stdin.readline().strip() if args.token_stdin else getpass.getpass("NEXORA token: ").strip()
    me = call(url, "GET", "/api/auth/whoami", token)
    current = profile(args, config)
    current.update(url=url, token=token, workspace=me["workspace_id"])
    save(config)
    print(f"Signed in as {me['actor']} (workspace {me['workspace_id']}, {me['workspace_role']}"
          + (", platform owner" if me["platform_owner"] else "") + f") in profile {args.profile}.")


def cmd_logout(args, config):
    url, token, workspace = target(args, config)
    if token:
        try:
            result = call(url, "POST", "/api/auth/logout", token, {}, workspace)
            print("Token revoked on the server." if result.get("revoked") else result.get("detail", ""))
        except Failure as exc:
            print(f"Server-side revoke failed ({exc}); removing the local copy anyway.", file=sys.stderr)
    profile(args, config).pop("token", None)
    save(config)
    print(f"Removed the token from profile {args.profile}.")


def cmd_whoami(args, config):
    url, token, workspace = target(args, config)
    show(call(url, "GET", "/api/auth/whoami", need_token(token), workspace=workspace))


def cmd_token(args, config):
    url, token, workspace = target(args, config)
    need_token(token)
    if args.action == "create":
        result = call(url, "POST", "/api/auth/tokens", token, {"name": args.name, "days": args.days, "scope": args.scope}, workspace)
        print(f"Token {result['id']} ({result['name']}, {result['scope']}, expires {result['expires_at']}), shown once:")
        print(result["token"])
    elif args.action == "list":
        show(call(url, "GET", "/api/auth/tokens", token, workspace=workspace))
    elif args.action == "revoke":
        show(call(url, "DELETE", f"/api/auth/tokens/{args.id}", token, workspace=workspace))
    elif args.action == "rotate":
        result = call(url, "POST", f"/api/auth/tokens/{args.id}/rotate", token, {}, workspace)
        print(f"Token {args.id} revoked; replacement {result['id']} (shown once):")
        print(result["token"])
        if args.id == profile(args, config).get("token_id"):
            profile(args, config)["token"] = result["token"]
            save(config)


def cmd_github(args, config):
    url, token, workspace = target(args, config)
    need_token(token)
    if args.action == "status":
        show(call(url, "GET", "/api/github/account", token, workspace=workspace))
    elif args.action == "disconnect":
        show(call(url, "DELETE", "/api/github/account", token, workspace=workspace))
    elif args.token_stdin:
        github = sys.stdin.readline().strip()
        show(call(url, "POST", "/api/github/account", token, {"token": github}, workspace))
    else:
        flow = call(url, "POST", "/api/github/account/device", token, {}, workspace)
        print(f"Open {flow['verification_uri']} and enter the code  {flow['user_code']}")
        print("Sign in there with YOUR GitHub account and approve NEXORA STUDIO. Waiting...")
        interval, deadline = flow["interval"], time.monotonic() + flow["expires_in"]
        while time.monotonic() < deadline:
            time.sleep(interval)
            result = call(url, "POST", "/api/github/account/device/poll", token, {"flow": flow["flow"]}, workspace)
            if result["status"] == "pending":
                interval = result.get("interval", interval)
                continue
            if result["status"] == "linked":
                print(f"Linked GitHub account {result.get('login')} to your NEXORA account.")
                return
            raise Failure(f"GitHub sign-in {result['status']}: {result.get('detail', '')}")
        raise Failure("GitHub sign-in expired; run `nexora github connect` again")


def cmd_workspace(args, config):
    url, token, workspace = target(args, config)
    me = call(url, "GET", "/api/auth/whoami", need_token(token), workspace=workspace)
    if args.action == "list":
        for item in me["workspaces"]:
            mark = "*" if item["id"] == me["workspace_id"] else " "
            print(f"{mark} {item['id']:>4}  {item['slug']:<30} {item['role']}")
        return
    if args.id not in {w["id"] for w in me["workspaces"]}:
        raise Failure(f"You are not a member of workspace {args.id}")
    profile(args, config)["workspace"] = args.id
    save(config)
    print(f"Profile {args.profile} now acts in workspace {args.id}.")


def parser():
    root = argparse.ArgumentParser(prog="nexora", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    root.add_argument("--profile", default=os.environ.get("NEXORA_PROFILE", "default"), help="credential profile (default: default)")
    root.add_argument("--url", help=f"NEXORA URL (default {DEFAULT_URL}, or NEXORA_URL)")
    sub = root.add_subparsers(dest="command", required=True)
    p = sub.add_parser("register", help="create your own account and workspace")
    p.add_argument("username")
    p.set_defaults(run=cmd_register)
    p = sub.add_parser("login", help="sign in with an existing NEXORA token")
    p.add_argument("--token-stdin", action="store_true", help="read the token from stdin instead of a hidden prompt")
    p.set_defaults(run=cmd_login)
    sub.add_parser("logout", help="revoke this token and remove it from this device").set_defaults(run=cmd_logout)
    sub.add_parser("whoami", help="show the signed-in account").set_defaults(run=cmd_whoami)
    p = sub.add_parser("token", help="manage your personal access tokens")
    actions = p.add_subparsers(dest="action", required=True)
    create = actions.add_parser("create")
    create.add_argument("--name", default="token")
    create.add_argument("--days", type=int, default=None)
    create.add_argument("--scope", choices=["full", "read"], default="full")
    actions.add_parser("list")
    for name in ("revoke", "rotate"):
        actions.add_parser(name).add_argument("id", type=int)
    p.set_defaults(run=cmd_token)
    p = sub.add_parser("github", help="link your own GitHub account")
    actions = p.add_subparsers(dest="action", required=True)
    connect = actions.add_parser("connect")
    connect.add_argument("--token-stdin", action="store_true", help="link a GitHub personal access token read from stdin")
    actions.add_parser("status")
    actions.add_parser("disconnect")
    p.set_defaults(run=cmd_github, token_stdin=False)
    p = sub.add_parser("workspace", help="list or switch workspaces")
    actions = p.add_subparsers(dest="action", required=True)
    actions.add_parser("list")
    actions.add_parser("use").add_argument("id", type=int)
    p.set_defaults(run=cmd_workspace)
    return root


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        args.run(args, load())
    except Failure as exc:
        print(f"nexora: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
