"""Thin GitHub client (Projects v2 GraphQL + issues REST) with just what the pipeline needs. No MCP code here.

Tickets are issues of ONE repository that are on ONE user project; their key is GH-<issue number>.
The repository is public, so anyone can open issues and comment. Only text written by trusted authors is ever
returned (it ends up in agent prompts), and everything posted is scrubbed of local paths and tokens.
"""
from __future__ import annotations

import os
import re

import httpx

KEY_RE = re.compile(r"^GH-([1-9]\d*)$")
_SECRET_RE = re.compile(r"\b(?:gh[pousr]_\w{16,}|github_pat_\w{16,}|sk-ant-[\w-]{16,})")
_PATH_RE = re.compile(r"""(?:/home/|/mnt/[a-z]/|/tmp/|\b[A-Za-z]:[\\/])[^\s'"`)\]:,]*""")

ITEMS_QUERY = """
query($owner: String!, $number: Int!, $after: String) {
  user(login: $owner) { projectV2(number: $number) { items(first: 100, after: $after) {
    pageInfo { hasNextPage endCursor }
    nodes {
      fieldValueByName(name: "Status") { ... on ProjectV2ItemFieldSingleSelectValue { name } }
      content { ... on Issue { number title state createdAt author { login } repository { nameWithOwner } } }
    } } } } }"""

ISSUE_QUERY = """
query($owner: String!, $repo: String!, $issue: Int!) {
  repository(owner: $owner, name: $repo) { issue(number: $issue) {
    title body state author { login }
    labels(first: 20) { nodes { name } }
    assignees(first: 10) { nodes { login } }
    comments(last: 50) { nodes { author { login } createdAt body } }
    projectItems(first: 20) { nodes { id project { number owner { ... on User { login } } }
      fieldValueByName(name: "Status") { ... on ProjectV2ItemFieldSingleSelectValue { name } } } }
  } } }"""

FIELD_QUERY = """
query($owner: String!, $number: Int!) {
  user(login: $owner) { projectV2(number: $number) { id
    field(name: "Status") { ... on ProjectV2SingleSelectField { id options { id name } } } } } }"""

SET_STATUS = """
mutation($project: ID!, $item: ID!, $field: ID!, $option: String!) {
  updateProjectV2ItemFieldValue(input: {projectId: $project, itemId: $item, fieldId: $field,
    value: {singleSelectOptionId: $option}}) { projectV2Item { id } } }"""


class GitHubError(Exception):
    pass


def scrub(text: str) -> str:
    """Remove tokens and local file paths from text that is about to become public."""
    return _PATH_RE.sub("<local path>", _SECRET_RE.sub("<secret>", text))


class GitHub:
    def __init__(self, token: str, owner: str = "israserg", repo: str = "mynews", project: int = 1,
                 trusted_authors: tuple[str, ...] = ("israserg", "israserg-bot"),
                 transport: httpx.BaseTransport | None = None):
        self.owner, self.repo, self.project = owner, repo, project
        self.trusted = {a.lower() for a in trusted_authors}
        self.http = httpx.Client(
            base_url="https://api.github.com",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
            timeout=30,
            transport=transport,
        )

    @classmethod
    def from_env(cls) -> "GitHub":
        token = os.environ.get("GITHUB_TOKEN", "")
        if not token:
            raise GitHubError("GITHUB_TOKEN is not set (put it in factory/.env)")
        trusted = os.environ.get("GITHUB_TRUSTED_AUTHORS", "israserg,israserg-bot")
        return cls(token, os.environ.get("GITHUB_OWNER", "israserg"), os.environ.get("GITHUB_REPO", "mynews"),
                   int(os.environ.get("GITHUB_PROJECT", "1")),
                   tuple(a.strip() for a in trusted.split(",") if a.strip()))

    # ---------- plumbing ----------
    def _req(self, method: str, path: str, **kw):
        try:
            r = self.http.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise GitHubError(f"GitHub unreachable on {method} {path}: {e}")
        if r.status_code >= 400:
            try:
                msg = r.json().get("message", "")
            except ValueError:
                msg = r.text[:200]
            raise GitHubError(f"GitHub {r.status_code} on {method} {path}: {msg or 'no details'}")
        return r.json() if r.content else {}

    def _gql(self, query: str, **variables) -> dict:
        data = self._req("POST", "/graphql", json={"query": query, "variables": variables})
        if data.get("errors"):
            raise GitHubError("GraphQL: " + "; ".join(e.get("message", "?") for e in data["errors"]))
        return data["data"]

    @staticmethod
    def _number(key: str) -> int:
        m = KEY_RE.match(key.strip().upper())
        if not m:
            raise GitHubError(f"invalid ticket key: {key!r} (expected like GH-4)")
        return int(m.group(1))

    def _trusted(self, node: dict) -> bool:
        return ((node.get("author") or {}).get("login", "")).lower() in self.trusted

    def _issue(self, key: str) -> tuple[int, dict, dict]:
        """(number, issue, its card on our project). Refuses untrusted authors and issues not on the board."""
        number = self._number(key)
        issue = self._gql(ISSUE_QUERY, owner=self.owner, repo=self.repo, issue=number)["repository"]["issue"]
        if not self._trusted(issue):
            raise GitHubError(f"GH-{number} was not opened by a trusted author")
        for item in issue["projectItems"]["nodes"]:
            p = item["project"]
            if p["number"] == self.project and (p["owner"].get("login") or "").lower() == self.owner.lower():
                return number, issue, item
        raise GitHubError(f"GH-{number} is not on project {self.project}")

    def _status_field(self) -> tuple[str, str, list[dict]]:
        p = self._gql(FIELD_QUERY, owner=self.owner, number=self.project)["user"]["projectV2"]
        return p["id"], p["field"]["id"], p["field"]["options"]

    # ---------- operations ----------
    def project_statuses(self) -> set[str]:
        return {o["name"] for o in self._status_field()[2]}

    def can_assign(self, login: str) -> bool:
        try:
            self._req("GET", f"/repos/{self.owner}/{self.repo}/assignees/{login}")
        except GitHubError as e:
            if "GitHub 404" in str(e):
                return False
            raise
        return True

    def list_issues(self, status: str = "Backlog", limit: int = 20) -> list[dict]:
        """Open, trusted issues of our repo that are in `status`, oldest first."""
        found, after = [], None
        while True:
            page = self._gql(ITEMS_QUERY, owner=self.owner, number=self.project,
                             after=after)["user"]["projectV2"]["items"]
            for node in page["nodes"]:
                c = node.get("content") or {}          # drafts and pull requests come back empty
                current = (node.get("fieldValueByName") or {}).get("name", "")
                if (c.get("repository", {}).get("nameWithOwner", "").lower() == f"{self.owner}/{self.repo}".lower()
                        and c.get("state") == "OPEN" and current.lower() == status.strip().lower()
                        and self._trusted(c)):
                    found.append({"key": f"GH-{c['number']}", "summary": c["title"], "status": current,
                                  "created": c["createdAt"]})
            if not page["pageInfo"]["hasNextPage"]:
                break
            after = page["pageInfo"]["endCursor"]
        return sorted(found, key=lambda i: i["created"])[:max(1, min(limit, 100))]

    def get_issue(self, key: str) -> dict:
        number, issue, item = self._issue(key)
        return {
            "key": f"GH-{number}",
            "summary": issue["title"],
            "status": (item.get("fieldValueByName") or {}).get("name", ""),
            "state": issue["state"],
            "labels": [n["name"] for n in issue["labels"]["nodes"]],
            "assignees": [n["login"] for n in issue["assignees"]["nodes"]],
            "description": (issue.get("body") or "").strip(),
            "comments": [{"author": c["author"]["login"], "created": c["createdAt"], "text": c["body"].strip()}
                         for c in issue["comments"]["nodes"] if self._trusted(c)],
            "available_transitions": [o["name"] for o in self._status_field()[2]],
        }

    def transition(self, key: str, to_status: str) -> dict:
        number, _, item = self._issue(key)
        project_id, field_id, options = self._status_field()
        match = next((o for o in options if o["name"].lower() == to_status.strip().lower()), None)
        if match is None:
            raise GitHubError(f"no status '{to_status}'. Available: {[o['name'] for o in options]}")
        before = (item.get("fieldValueByName") or {}).get("name", "")
        self._gql(SET_STATUS, project=project_id, item=item["id"], field=field_id, option=match["id"])
        return {"key": f"GH-{number}", "from": before, "to": match["name"]}

    def assign(self, key: str, login: str) -> None:
        number, _, _ = self._issue(key)
        # PATCH replaces the whole list (POST .../assignees would add next to the current ones).
        d = self._req("PATCH", f"/repos/{self.owner}/{self.repo}/issues/{number}",
                      json={"assignees": [login]})
        # GitHub answers 200 and silently ignores a user who cannot be assigned, so check the result.
        if login.lower() not in {a["login"].lower() for a in d.get("assignees", [])}:
            raise GitHubError(f"{login} could not be assigned to GH-{number} (not a collaborator?)")

    def open_pull_request(self, head: str, title: str, body: str, base: str = "main") -> str:
        """Open a pull request for an already pushed branch and return its URL. Reuses an open one for the branch.
        Deliberately not an MCP tool: only the orchestrator's code opens pull requests."""
        path = f"/repos/{self.owner}/{self.repo}/pulls"
        existing = self._req("GET", path, params={"head": f"{self.owner}:{head}", "base": base, "state": "open"})
        if existing:
            return existing[0]["html_url"]
        d = self._req("POST", path, json={"head": head, "base": base, "title": scrub(title), "body": scrub(body)})
        return d["html_url"]

    def add_comment(self, key: str, text: str) -> dict:
        number, _, _ = self._issue(key)
        if not text.strip():
            raise GitHubError("comment text is empty")
        d = self._req("POST", f"/repos/{self.owner}/{self.repo}/issues/{number}/comments",
                      json={"body": scrub(text)})
        return {"key": f"GH-{number}", "comment_id": d["id"]}
