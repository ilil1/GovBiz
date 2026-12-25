"""Publish an explicitly verified GovBiz work branch and open or reuse its PR."""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from repository import repository_from_url, validate_branch

ROOT = Path(__file__).resolve().parents[2]
REPOSITORY = "ilil1/GovBiz"
PR_FIELDS = "url,headRefName,headRefOid,baseRefName,state,isCrossRepository"


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def gh(*args):
    return subprocess.check_output(
        ["gh", *args, "--repo", "github.com/" + REPOSITORY], cwd=ROOT, text=True
    ).strip()


def check_origin():
    for flags in ((), ("--push",)):
        urls = git("remote", "get-url", *flags, "--all", "origin").splitlines()
        if len(urls) != 1 or repository_from_url(urls[0]) != REPOSITORY:
            raise ValueError("origin의 조회·푸시 대상이 GovBiz와 일치해야 합니다.")


def preflight():
    branch = git("branch", "--show-current")
    if not branch or branch.lower() == "main" or branch.lower().startswith("deploy/"):
        raise ValueError("main, 배포 브랜치, 분리된 HEAD에서는 게시할 수 없습니다.")
    validate_branch(branch)
    sha = git("rev-parse", "HEAD")
    if git("status", "--porcelain", "--untracked-files=no"):
        raise ValueError("커밋 이후 추적 파일이 바뀌었습니다. 변경 범위와 검증 결과를 확인하세요.")
    if git("merge-base", "origin/main", sha) != git("rev-parse", "origin/main"):
        raise ValueError("최신 origin/main을 작업 브랜치에 반영하고 변경 범위를 다시 검증하세요.")
    if not git("diff", "--name-only", "origin/main", sha):
        raise ValueError("main과 비교할 변경 사항이 없습니다.")
    git("diff", "--check", "origin/main", sha)
    return branch, sha


def check_pr(pr, branch):
    if (pr["state"] != "OPEN" or pr["isCrossRepository"] is not False
            or pr["headRefName"] != branch or pr["baseRefName"] != "main"
            or not re.fullmatch(r"https://github\.com/ilil1/GovBiz/pull/[1-9][0-9]*", pr["url"])):
        raise ValueError("작업 브랜치와 기존 PR의 대상이 일치하지 않습니다.")


def publish(sha, title, body):
    check_origin()
    git("fetch", "--no-tags", "origin", "refs/heads/main:refs/remotes/origin/main")
    branch, head = preflight()
    if sha != head:
        raise ValueError("검증한 커밋과 현재 HEAD가 다릅니다.")
    prs = json.loads(gh("pr", "list", "--head", branch, "--state", "open", "--json", PR_FIELDS))
    if not isinstance(prs, list) or len(prs) > 1:
        raise ValueError("기존 PR을 하나로 확정할 수 없습니다.")
    if prs:
        check_pr(prs[0], branch)
    elif not title.strip() or not body.read_text(encoding="utf-8").strip():
        raise ValueError("새 PR의 제목과 본문이 필요합니다.")

    # Pin the exact reviewed commit. Do not push local tags or touch main.
    git("push", "--no-follow-tags", "--recurse-submodules=no", "origin",
        f"{sha}:refs/heads/{branch}")
    url = prs[0]["url"] if prs else gh(
        "pr", "create", "--base", "main", "--head", branch, "--title", title,
        "--body-file", str(body.resolve()),
    )
    pr = json.loads(gh("pr", "view", url, "--json", PR_FIELDS))
    check_pr(pr, branch)
    if pr["headRefOid"] != sha or pr["url"] != url:
        raise ValueError("PR의 현재 커밋을 확인할 수 없습니다. 원격 브랜치와 PR을 다시 확인하세요.")
    return url


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="로컬 브랜치와 커밋 확인")
    send = commands.add_parser("publish", help="검증한 커밋을 푸시하고 main 대상 PR 생성 또는 재사용")
    send.add_argument("--sha", required=True)
    send.add_argument("--title", required=True)
    send.add_argument("--body-file", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "check":
            print(*preflight())
        else:
            print(publish(args.sha, args.title, args.body_file))
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
