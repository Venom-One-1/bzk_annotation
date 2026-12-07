"""Manage physician accounts and personal HTTPS links."""

import argparse
from calendar import monthrange
from datetime import datetime
import fcntl
import hashlib
import json
import os
import re
import secrets
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo


def link_expiry(issued_at):
    """Expire at the same local time two calendar months after issue, clamping month-end."""
    issued = datetime.fromtimestamp(issued_at, ZoneInfo("Asia/Shanghai"))
    extra_years, month_index = divmod(issued.month - 1 + 2, 12)
    year = issued.year + extra_years
    month = month_index + 1
    day = min(issued.day, monthrange(year, month)[1])
    return int(issued.replace(year=year, month=month, day=day).timestamp())


def write_private(path, content):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def write_records(path, records):
    write_private(path, json.dumps(records, indent=2) + "\n")


def read_records(path):
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("账号配置格式有误")
    return data


def link_origin():
    authority = os.environ.get("BZK_CAMPUS_AUTHORITY", "10.77.110.126:10089")
    if not re.fullmatch(r"(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\])(?::[0-9]+)?", authority):
        raise ValueError("BZK_CAMPUS_AUTHORITY 应为主机名和可选端口")
    origin = "https://" + authority
    # Validate bracketed IPv6 and the optional port's numeric range.
    if urlsplit(origin).port == 0:
        raise ValueError("端口必须大于 0")
    return origin


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("issue", "rotate", "revoke", "link", "unlink"))
    parser.add_argument("username", help="1–40 个英文字母、数字、下划线或短横线")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", args.username):
        parser.error("账号格式有误")

    origin = link_origin() if args.action == "link" else None
    os.umask(0o077)
    config = Path(os.environ.get("BZK_CAMPUS_ACCOUNTS", Path.home() / ".config/bzk-reader/accounts.json"))
    directory = config.parent
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.stat().st_mode & 0o077 or directory.stat().st_uid != os.getuid():
        parser.error("账号目录须归当前用户所有且权限为 0700")
    links_path = directory / "links.json"
    if config == links_path:
        parser.error("账号与个人链接需要独立的文件")
    with (directory / ".account.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        accounts = read_records(config)
        exists = args.username in accounts
        if exists == (args.action == "issue"):
            parser.error("账号已存在" if exists else "找不到该账号")
        handoff = directory / "handoff"
        handoff.mkdir(mode=0o700, exist_ok=True)
        credential = handoff / (args.username + ".txt")
        link_file = handoff / (args.username + ".link.txt")
        links = read_records(links_path)

        # Invalidate the old link before changing any handoff file. If a later
        # write fails, repeating this operation can safely issue a replacement.
        if args.username in links:
            del links[args.username]
            write_records(links_path, links)
        link_file.unlink(missing_ok=True)
        if args.action == "unlink":
            print("个人链接已停用")
            return
        if args.action == "link":
            token = secrets.token_urlsafe(32)
            issued_at = int(time.time())
            links[args.username] = {
                "digest": hashlib.sha256(token.encode()).hexdigest(),
                "issued_at": issued_at,
                "expires": link_expiry(issued_at),
                "account": accounts[args.username],
            }
            write_private(link_file, f"{origin}/access#{token}\n")
            write_records(links_path, links)
            print(link_file)
            return
        if args.action == "revoke":
            del accounts[args.username]
        else:
            password = secrets.token_urlsafe(24)
            accounts[args.username] = hashlib.sha256(password.encode()).hexdigest()
            write_private(credential, args.username + "\n" + password + "\n")
        write_records(config, accounts)
        if args.action == "revoke":
            credential.unlink(missing_ok=True)
            print("账号已停用")
        else:
            print("账号与随机口令保存在", credential)


if __name__ == "__main__":
    main()
