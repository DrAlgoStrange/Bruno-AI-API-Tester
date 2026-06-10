import os
import re
import json
import time
import requests
import boto3
from flask import Flask, render_template, request, jsonify, session
from langchain_aws import ChatBedrock
from langchain.schema import HumanMessage, SystemMessage
from urllib.parse import urlparse

app = Flask(__name__)
app.secret_key = os.urandom(24)

# ──────────────────────────────────────────────
# Bedrock Claude client
# ──────────────────────────────────────────────
def get_claude_client():
    bedrock_runtime = boto3.client(
        service_name="bedrock-runtime",
        region_name=os.environ.get("AWS_REGION", "us-east-1"),
    )
    return ChatBedrock(
        client=bedrock_runtime,
        model_id="anthropic.claude-sonnet-4-20250514-v1:0",
        model_kwargs={"max_tokens": 800, "temperature": 0.7},
    )


# ──────────────────────────────────────────────
# Bitbucket helpers
# ──────────────────────────────────────────────
def parse_bitbucket_url(url: str):
    """Extract workspace and repo_slug from a Bitbucket URL."""
    url = url.rstrip("/")
    # Support https://bitbucket.org/workspace/repo  or  .../src/branch
    match = re.search(r"bitbucket\.org/([^/]+)/([^/]+)", url)
    if not match:
        raise ValueError("Could not parse workspace / repo from URL")
    return match.group(1), match.group(2)


def bb_api(path: str, username: str, password: str):
    """Call Bitbucket Cloud REST API v2."""
    base = "https://api.bitbucket.org/2.0"
    resp = requests.get(f"{base}{path}", auth=(username, password), timeout=15)
    resp.raise_for_status()
    return resp.json()


def list_folders_with_bru(workspace, repo, branch, username, password):
    """
    Return a dict: { folder_name: [list of .bru filenames] }
    Walks the top-level directories only (matching your SharePoint structure).
    """
    try:
        data = bb_api(
            f"/repositories/{workspace}/{repo}/src/{branch}/",
            username, password
        )
    except requests.HTTPError as e:
        raise ValueError(f"Bitbucket error: {e.response.status_code} – check credentials / branch name")

    folders = {}
    for entry in data.get("values", []):
        if entry["type"] == "commit_directory":
            folder = entry["path"]
            try:
                inner = bb_api(
                    f"/repositories/{workspace}/{repo}/src/{branch}/{folder}/",
                    username, password
                )
                bru_files = [
                    v["path"].split("/")[-1]
                    for v in inner.get("values", [])
                    if v["type"] == "commit_file" and v["path"].endswith(".bru")
                ]
                if bru_files:
                    folders[folder] = bru_files
            except Exception:
                pass  # skip unreadable directories
    return folders


def fetch_file_content(workspace, repo, branch, file_path, username, password):
    """Download raw content of a file from Bitbucket."""
    url = f"https://api.bitbucket.org/2.0/repositories/{workspace}/{repo}/src/{branch}/{file_path}"
    resp = requests.get(url, auth=(username, password), timeout=15)
    resp.raise_for_status()
    return resp.text


# ──────────────────────────────────────────────
# .bru file parser
# ──────────────────────────────────────────────
def parse_bru(content: str) -> dict:
    """
    Parse a Bruno .bru file into a structured dict with:
      method, url, auth, headers, body
    """
    result = {
        "method": "GET",
        "url": None,
        "auth": None,
        "headers": {},
        "body": None,
        "raw": content,
    }

    # Method + URL  (get/post/put/delete block)
    for m in ["post", "get", "put", "delete", "patch"]:
        match = re.search(rf"^{m}\s*\{{[^}}]*url:\s*(.+)", content, re.MULTILINE | re.IGNORECASE)
        if match:
            result["method"] = m.upper()
            result["url"] = match.group(1).strip()
            break

    # Fallback: plain `url:` line
    if not result["url"]:
        m = re.search(r"^url:\s*(.+)", content, re.MULTILINE)
        if m:
            result["url"] = m.group(1).strip()

    # Basic auth
    usr = re.search(r"username:\s*(.+)", content)
    pwd = re.search(r"password:\s*(.+)", content)
    if usr and pwd:
        result["auth"] = (usr.group(1).strip(), pwd.group(1).strip())

    # Headers block
    hdr_block = re.search(r"headers\s*\{([^}]+)\}", content, re.DOTALL)
    if hdr_block:
        for line in hdr_block.group(1).splitlines():
            line = line.strip()
            if ":" in line and not line.startswith("//"):
                k, _, v = line.partition(":")
                result["headers"][k.strip()] = v.strip()

    # JSON body
    body_match = re.search(r"body:json\s*(\{[\s\S]+?\n\})", content)
    if body_match:
        try:
            result["body"] = json.loads(body_match.group(1))
        except json.JSONDecodeError:
            result["body"] = body_match.group(1)

    return result


# ──────────────────────────────────────────────
# HTTP executor
# ──────────────────────────────────────────────
def execute_request(parsed: dict) -> dict:
    if not parsed.get("url"):
        return {
            "passed": False, "status": None,
            "latency_ms": None, "response": None,
            "error": "No URL found in .bru file",
        }

    kwargs = {
        "timeout": 30,
        "headers": parsed.get("headers", {}),
    }
    if parsed.get("auth"):
        kwargs["auth"] = parsed["auth"]
    if parsed.get("body"):
        kwargs["json"] = parsed["body"]
        kwargs["headers"].setdefault("Content-Type", "application/json")

    start = time.time()
    try:
        method = parsed.get("method", "GET").upper()
        resp = requests.request(method, parsed["url"], **kwargs)
        latency = round((time.time() - start) * 1000)
        try:
            resp_body = resp.json()
        except Exception:
            resp_body = resp.text[:1000]

        return {
            "passed": resp.status_code < 400,
            "status": resp.status_code,
            "latency_ms": latency,
            "response": resp_body,
            "error": None,
        }
    except requests.exceptions.ConnectionError:
        return {"passed": False, "status": None, "latency_ms": None,
                "response": None, "error": "Connection refused / host unreachable"}
    except requests.exceptions.Timeout:
        return {"passed": False, "status": None, "latency_ms": None,
                "response": None, "error": "Request timed out (30 s)"}
    except Exception as e:
        return {"passed": False, "status": None, "latency_ms": None,
                "response": None, "error": str(e)}


# ──────────────────────────────────────────────
# Claude summary generator
# ──────────────────────────────────────────────
def generate_summary(results: list) -> str:
    """Send all test results to Claude and ask for a human-readable report."""
    llm = get_claude_client()

    system_msg = SystemMessage(content=(
        "You are an API quality analyst. You receive a list of HTTP endpoint "
        "test results and produce a concise, structured markdown summary report. "
        "Include: overall health (pass rate), a table of results per endpoint, "
        "key observations about failures, and actionable recommendations."
    ))

    payload = json.dumps(results, indent=2, default=str)
    human_msg = HumanMessage(content=(
        f"Here are the API test results from {len(results)} endpoint(s).\n\n"
        f"```json\n{payload}\n```\n\n"
        "Please produce a clear markdown report with:\n"
        "1. Executive summary (pass rate, total endpoints, avg latency)\n"
        "2. Results table (endpoint, method, status, latency, pass/fail)\n"
        "3. Failure analysis (if any failures)\n"
        "4. Recommendations\n"
    ))

    response = llm.invoke([system_msg, human_msg])
    return response.content


# ──────────────────────────────────────────────
# Flask routes
# ──────────────────────────────────────────────
@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/connect", methods=["POST"])
def connect():
    """Validate credentials and return folder/file tree."""
    data = request.json
    repo_url  = data.get("repo_url", "").strip()
    branch    = data.get("branch", "main").strip()
    username  = data.get("username", "").strip()
    password  = data.get("password", "").strip()

    if not all([repo_url, branch, username, password]):
        return jsonify({"error": "All fields are required"}), 400

    try:
        workspace, repo = parse_bitbucket_url(repo_url)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    try:
        folders = list_folders_with_bru(workspace, repo, branch, username, password)
    except ValueError as e:
        return jsonify({"error": str(e)}), 401
    except Exception as e:
        return jsonify({"error": f"Unexpected error: {e}"}), 500

    if not folders:
        return jsonify({"error": "No folders containing .bru files found in this branch"}), 404

    # Persist connection details in session
    session["conn"] = {
        "workspace": workspace, "repo": repo,
        "branch": branch, "username": username, "password": password,
    }

    return jsonify({"folders": folders})


@app.route("/api/run", methods=["POST"])
def run_tests():
    """Fetch selected .bru files, execute requests, generate Claude report."""
    conn = session.get("conn")
    if not conn:
        return jsonify({"error": "Session expired – reconnect first"}), 401

    data = request.json
    selected = data.get("selected", {})  # { "folder/file.bru": True, ... }

    if not selected:
        return jsonify({"error": "No files selected"}), 400

    results = []
    errors  = []

    for file_path in selected:
        try:
            raw = fetch_file_content(
                conn["workspace"], conn["repo"], conn["branch"],
                file_path, conn["username"], conn["password"]
            )
        except Exception as e:
            errors.append({"file": file_path, "error": f"Fetch failed: {e}"})
            continue

        parsed  = parse_bru(raw)
        outcome = execute_request(parsed)

        results.append({
            "file":       file_path,
            "method":     parsed.get("method"),
            "url":        parsed.get("url"),
            "status":     outcome["status"],
            "passed":     outcome["passed"],
            "latency_ms": outcome["latency_ms"],
            "response":   outcome["response"],
            "error":      outcome["error"],
        })

    if not results and errors:
        return jsonify({"error": "All files failed to fetch", "details": errors}), 500

    try:
        summary = generate_summary(results)
    except Exception as e:
        summary = f"⚠️ Claude summary unavailable: {e}\n\nRaw results:\n```json\n{json.dumps(results, indent=2)}\n```"

    return jsonify({
        "results": results,
        "errors":  errors,
        "summary": summary,
        "stats": {
            "total":   len(results),
            "passed":  sum(1 for r in results if r["passed"]),
            "failed":  sum(1 for r in results if not r["passed"]),
        },
    })


if __name__ == "__main__":
    app.run(debug=True, port=5000)
