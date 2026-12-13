"""Create and delete one test account for one check on Skynet staging or a PR preview.

Usage (AWS profile ``skynet`` must be signed in):

    python3 account.py create --target staging --label SKY-123   # or --target pr-1004
    eval "$(python3 account.py env <id>)"                        # then source login.sh
    python3 account.py delete <id>
    python3 account.py list                                      # leftover accounts
    python3 account.py forget <id>                               # secret only

``create`` writes the Secrets Manager secret
``skynet/staging/check-account/<id>`` with status ``pending`` first. Then it
signs in through the normal email-code sign-in, with the code from the Resend
receiving inbox. The first sign-in creates the account. Then it sets the
status to ``ready``. So a failed or killed ``create`` still leaves a secret
that ``list`` shows. ``delete`` signs in the same way, calls
``POST /account/delete`` and then removes the secret. ``forget`` removes only
the secret, for an account that does not exist: the sign-in in ``create``
never succeeded, or an earlier ``delete`` printed ``account delete: HTTP 200``.
No account has a password. Only ``token`` prints a token, and only ``login.sh``
runs it, inside command substitution. No command prints an email code.
"""

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

AWS = ["aws", "--profile", "skynet", "--region", "us-east-2"]
DOH = ["--doh-url", "https://cloudflare-dns.com/dns-query"]
INBOX = "eegeupelae.resend.app"
PREFIX = "skynet/staging/check-account/"


def run(args, stdin=None):
    """Run a command and return its stdout.

    Args:
        args: Command and arguments. Never put a secret here: argv is visible
            in the process list.
        stdin: Text for the command's stdin.

    Returns:
        The command's stdout.
    """
    return subprocess.run(args, input=stdin, capture_output=True, text=True, check=True).stdout


def curl(url, *, body=None, form=False, header_file=None, jar=None, stdin_header=None):
    """Call a URL with curl and return the status code and the body.

    Secrets travel only on stdin or in a private temporary file.

    Args:
        url: Target URL.
        body: Request body (dict). Sent as JSON, or as a form when ``form``.
        form: Send ``body`` as ``application/x-www-form-urlencoded``.
        header_file: Path of a private file with one extra header.
        jar: Cookie jar path.
        stdin_header: One header line sent on stdin (GET only).

    Returns:
        ``(status, text)``.
    """
    args = ["curl", "-s", *DOH, url, "-w", "\n%{http_code}"]
    if jar:
        args += ["-c", jar, "-b", jar]
    if header_file:
        args += ["-H", f"@{header_file}"]
    stdin = None
    if body is not None:
        if form:
            stdin = urllib.parse.urlencode(body)
            args += ["-H", "Content-Type: application/x-www-form-urlencoded", "-H", "X-Auth-Return-Redirect: 1"]
        else:
            stdin = json.dumps(body)
            args += ["-H", "Content-Type: application/json"]
        args += ["--data-binary", "@-"]
    elif stdin_header:
        stdin = stdin_header + "\n"
        args += ["-H", "@-"]
    text, status = run(args, stdin).rsplit("\n", 1)
    return int(status), text


def targets(target):
    """Return the app and API URLs of a target.

    Args:
        target: ``staging`` or ``pr-<n>``.

    Returns:
        ``(app, api)``.
    """
    if target == "staging":
        return "https://staging.skynetml.com", "https://api-staging.skynetml.com"
    if re.fullmatch(r"pr-\d+", target):
        return f"https://{target}.staging.skynetml.com", f"https://api-{target}.staging.skynetml.com"
    sys.exit("account: --target must be staging or pr-<n>")


def read_secret(name):
    """Return the parsed JSON value of a Secrets Manager secret.

    Args:
        name: Secret name.

    Returns:
        The secret value as a dict.
    """
    return json.loads(
        run(
            [
                *AWS,
                "secretsmanager",
                "get-secret-value",
                "--secret-id",
                name,
                "--query",
                "SecretString",
                "--output",
                "text",
            ]
        )
    )


def secret_gone(err):
    """Return whether a failed AWS call means that the secret no longer exists.

    Args:
        err: The failed ``aws`` call.

    Returns:
        True for a missing secret, or one that a delete removed a moment ago.
    """
    # For a short time after a force delete, AWS answers "marked for deletion" instead of not found.
    return "ResourceNotFoundException" in err.stderr or "marked for deletion" in err.stderr


def inbox_auth():
    """Return the Resend authorization header line."""
    return "Authorization: Bearer " + read_secret("skynet/staging/app")["SMTP_PASSWORD"]


def mail_ids(email, auth):
    """Return the ids of the received emails sent to ``email``.

    Args:
        email: Recipient address.
        auth: Resend authorization header line.

    Returns:
        A list of email ids, newest first.
    """
    _, text = curl("https://api.resend.com/emails/receiving?limit=100", stdin_header=auth)
    return [m["id"] for m in json.loads(text).get("data", []) if email in json.dumps(m.get("to", ""))]


def email_code(email, seen=()):
    """Wait for the sign-in code sent to ``email`` in the Resend inbox.

    Args:
        email: Address that the sign-in sent the code to.
        seen: Email ids to skip, so that an old code is not used again.

    Returns:
        The six-digit code, or ``None`` after about two minutes.
    """
    auth = inbox_auth()
    for _ in range(30):
        time.sleep(4)
        for mail_id in mail_ids(email, auth):
            if mail_id not in seen:
                _, text = curl(f"https://api.resend.com/emails/receiving/{mail_id}", stdin_header=auth)
                msg = json.loads(text)
                found = re.search(
                    r"\b(\d{6})\b",
                    " ".join(
                        [msg.get("subject") or "", msg.get("text") or "", re.sub("<[^>]+>", " ", msg.get("html") or "")]
                    ),
                )
                if found:
                    return found.group(1)
    return None


def write_secret(ident, value, *, new=False):
    """Store ``value`` in the account's secret and tag it with its target and status.

    The value goes through a private temporary file, never through argv.

    Args:
        ident: Account id.
        value: Secret value (dict with ``target`` and ``status``).
        new: Create the secret instead of putting a new version.
    """
    with tempfile.NamedTemporaryFile("w", suffix=".json") as tmp:
        Path(tmp.name).chmod(0o600)
        json.dump(value, tmp)
        tmp.flush()
        tags = [f"Key=target,Value={value['target']}", f"Key=status,Value={value['status']}"]
        if new:
            desc = f"Check account for {value['label']} on {value['target']}; delete after the check"
            run(
                [
                    *AWS,
                    "secretsmanager",
                    "create-secret",
                    "--name",
                    PREFIX + ident,
                    "--description",
                    desc,
                    "--secret-string",
                    f"file://{tmp.name}",
                    "--tags",
                    *tags,
                ]
            )
            return
        run(
            [
                *AWS,
                "secretsmanager",
                "put-secret-value",
                "--secret-id",
                PREFIX + ident,
                "--secret-string",
                f"file://{tmp.name}",
            ]
        )
        run([*AWS, "secretsmanager", "tag-resource", "--secret-id", PREFIX + ident, "--tags", *tags])


def create(target, label):
    """Store a pending account secret, sign in with an emailed code, then mark it ready and print its id.

    The first sign-in with an email creates the account.

    Args:
        target: ``staging`` or ``pr-<n>``.
        label: Issue or PR label, for example ``SKY-123``.
    """
    app, api = targets(target)
    ident = f"{target}-{re.sub(r'[^a-z0-9]+', '-', label.lower()).strip('-')}-{secrets.token_hex(3)}"
    email = f"{ident}@{INBOX}"
    value = {"email": email, "target": target, "app": app, "api": api, "label": label}
    # The secret exists before the account does, so no failure or kill can leave an account that list cannot see.
    write_secret(ident, {**value, "status": "pending"}, new=True)
    print(f"id={ident} status=pending")
    with tempfile.TemporaryDirectory() as tmp:
        token = sign_in(value, tmp)
    if not token:
        sys.exit(f"account: create stopped; the secret stays pending. Run: python3 account.py delete {ident}")
    write_secret(ident, {**value, "status": "ready"})
    print(f"id={ident} status=ready")


def env(ident):
    """Print shell exports for ``login.sh``. Use only inside ``eval``.

    Args:
        ident: Account id that ``create`` printed.
    """
    value = read_secret(PREFIX + ident)
    exports = {
        "SKYNET_TEST_EMAIL": value["email"],
        "PREFIX": "SKYNET_TEST",
        "APP": value["app"],
        "API": value["api"],
    }
    print("export " + " ".join(f"{k}={json.dumps(v)}" for k, v in exports.items()))


def sign_in(value, tmp):
    """Sign in through the app with a code emailed to the account, and return the backend access token.

    Args:
        value: Secret value of the account (``email`` and ``app``).
        tmp: Private temporary directory for the cookie jar.

    Returns:
        The token, or an empty string when the sign-in fails.
    """
    app, email = value["app"], value["email"]
    seen = set(mail_ids(email, inbox_auth()))
    status, _ = curl(f"{app}/api/email-signin/start", body={"email": email})
    print("sign-in code request: HTTP", status, file=sys.stderr)
    if status >= 300:
        return ""
    code = email_code(email, seen)
    if not code:
        print("account: no sign-in code arrived", file=sys.stderr)
        return ""
    jar = str(Path(tmp) / "jar")
    Path(jar).unlink(missing_ok=True)
    _, text = curl(f"{app}/api/auth/csrf", jar=jar)
    csrf = json.loads(text)["csrfToken"]
    curl(
        f"{app}/api/auth/callback/email-code",
        jar=jar,
        form=True,
        body={"email": email, "code": code, "csrfToken": csrf, "callbackUrl": app},
    )
    _, text = curl(f"{app}/api/auth/session", jar=jar)
    return (json.loads(text) or {}).get("backendAccessToken", "")


def token():
    """Sign in the account in ``<PREFIX>_EMAIL`` on ``APP`` and print its token, for ``login.sh`` only.

    ``login.sh`` reads the output with command substitution, so the token never
    reaches the terminal. Never run this command bare.
    """
    prefix = os.environ.get("PREFIX", "")
    value = {"email": os.environ.get(f"{prefix}_EMAIL", ""), "app": os.environ.get("APP", "")}
    if not prefix or not value["email"] or not value["app"]:
        sys.exit("account: set PREFIX, <PREFIX>_EMAIL and APP first")
    with tempfile.TemporaryDirectory() as tmp:
        print(sign_in(value, tmp))


def delete(ident):
    """Delete the account through the app, then remove its secret.

    Args:
        ident: Account id that ``create`` printed.
    """
    try:
        value = read_secret(PREFIX + ident)
    except subprocess.CalledProcessError as err:
        if not secret_gone(err):
            raise
        print("account: no secret for this id; the account is already deleted or forgotten. Nothing to do.")
        return
    api = value["api"]
    with tempfile.TemporaryDirectory() as tmp:
        # A pending secret can belong to an account that does not exist yet; this sign-in then creates it, and the delete removes it.
        token_value = sign_in(value, tmp)
        if not token_value:
            sys.exit(
                "account: sign-in failed; the secret stays. If an earlier delete printed"
                " 'account delete: HTTP 200', the account is gone:"
                f" run python3 account.py forget {ident}. Otherwise report the id."
            )
        header = Path(tmp) / "auth"
        header.touch(mode=0o600)
        header.write_text(f"authorization: Bearer {token_value}\n")
        status, _ = curl(f"{api}/account/delete", header_file=header, body={})
    print("account delete: HTTP", status)
    if status != 200:
        sys.exit("account: delete failed; the secret stays, report the id " + ident)
    run([*AWS, "secretsmanager", "delete-secret", "--secret-id", PREFIX + ident, "--force-delete-without-recovery"])
    print("secret removed")


def forget(ident):
    """Remove only the secret of an account that no longer exists in the app.

    Args:
        ident: Account id.
    """
    try:
        run([*AWS, "secretsmanager", "delete-secret", "--secret-id", PREFIX + ident, "--force-delete-without-recovery"])
    except subprocess.CalledProcessError as err:
        if not secret_gone(err):
            raise
        print("account: no secret for this id. Nothing to do.")
        return
    print("secret removed; no account delete ran")


def list_left():
    """Print the id, target, status and creation date of every check account secret."""
    out = json.loads(
        run(
            [
                *AWS,
                "secretsmanager",
                "list-secrets",
                "--filters",
                f"Key=name,Values={PREFIX}",
                "--query",
                "SecretList[].[Name,CreatedDate,Tags]",
                "--output",
                "json",
            ]
        )
    )
    for name, created, tags in out:
        tag = {t["Key"]: t["Value"] for t in tags or []}
        print(name.removeprefix(PREFIX), tag.get("target", "?"), tag.get("status", "?"), created)
    print(f"{len(out)} check accounts")


def main():
    """Parse the command line and run one command."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    make = sub.add_parser("create", help="sign up a fresh account; prints its id")
    make.add_argument("--target", required=True, help="staging or pr-<n>")
    make.add_argument("--label", required=True, help="your issue or PR, for example SKY-123")
    helps = {
        "env": "print the login.sh exports; run it only inside eval",
        "delete": "delete the account in the app, then its secret; cancel its runs first; run it after every check",
        "forget": (
            "remove only the secret; use it only when the sign-in in create never succeeded,"
            " or an earlier delete printed 'account delete: HTTP 200'"
        ),
    }
    for name, text in helps.items():
        sub.add_parser(name, help=text, description=text).add_argument("id")
    sub.add_parser("list", help="print every check account that still has a secret")
    sub.add_parser("token", help="sign in and print the token; only login.sh runs it, inside $(...)")
    args = parser.parse_args()
    if args.cmd == "create":
        create(args.target, args.label)
    elif args.cmd == "env":
        env(args.id)
    elif args.cmd == "delete":
        delete(args.id)
    elif args.cmd == "forget":
        forget(args.id)
    elif args.cmd == "token":
        token()
    else:
        list_left()


if __name__ == "__main__":
    main()
