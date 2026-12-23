"""
A stand-in for `claude -p` in screen-control tests. It starts the real MCP relay from --mcp-config,
does the MCP handshake, then calls tools from a plan, like a scripted model would.

Plan (JSON file in $FAKE_CLAUDE_PLAN):
  {"runs": [ {"calls": [...], "final": "text"}, ... ],   one entry per process run (start, then resumes)
   "log": "/path/calls.jsonl", "projects": "/path/projects", "ignore_pause": false}
A call: {"tool": "click", "args": {...}} | {"tool": "click", "label": "Week"} (element looked up in the
last listing) | {"sleep": 3}. After a PAUSED reply it stops and answers "PAUSED" unless ignore_pause.
"""
import json
import os
import re
import subprocess
import sys
import time


def main() -> int:
    argv = sys.argv[1:]
    opt = lambda name: argv[argv.index(name) + 1] if name in argv else None   # noqa: E731
    plan = json.load(open(os.environ["FAKE_CLAUDE_PLAN"]))
    log_path = plan["log"]
    runs_done = sum(1 for line in open(log_path) if '"run_start"' in line) if os.path.exists(log_path) else 0
    log = open(log_path, "a")
    prompt = sys.stdin.read()
    log.write(json.dumps({"run_start": runs_done, "argv": argv, "prompt": prompt}) + "\n")
    log.flush()

    sid = opt("--session-id") or opt("--resume")
    proj = os.path.join(plan["projects"], "-private-tmp-fake")
    os.makedirs(proj, exist_ok=True)
    session_file = os.path.join(proj, f"{sid}.jsonl")
    if opt("--resume") and not os.path.exists(session_file):
        print(json.dumps({"type": "result", "is_error": True, "result": "No conversation found to resume"}))
        return 1
    open(session_file, "a").write(json.dumps({"run": runs_done}) + "\n")

    cfg = json.load(open(opt("--mcp-config")))["mcpServers"]["blink"]
    srv = subprocess.Popen([cfg["command"], *cfg["args"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                           env={**os.environ, **cfg.get("env", {})}, text=True)
    n = [0]

    def rpc(method, params=None, notify=False):
        msg = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notify:
            n[0] += 1
            msg["id"] = n[0]
        srv.stdin.write(json.dumps(msg) + "\n")
        srv.stdin.flush()
        return None if notify else json.loads(srv.stdout.readline())

    init = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "fake"}})
    rpc("notifications/initialized", notify=True)
    tools = [t["name"] for t in rpc("tools/list")["result"]["tools"]]
    log.write(json.dumps({"init": init["result"]["serverInfo"], "tools": tools}) + "\n")

    run = plan["runs"][min(runs_done, len(plan["runs"]) - 1)]
    listing, final = "", run.get("final", "Done.")
    for call in run.get("calls", []):
        if "sleep" in call:
            time.sleep(call["sleep"])
            continue
        args = dict(call.get("args", {}))
        if "label" in call:
            m = re.search(r"\[(\d+)\] \w+ \"" + re.escape(call["label"]) + "\"", listing)
            args["element"] = int(m.group(1)) if m else 999
        res = rpc("tools/call", {"name": call["tool"], "arguments": args})["result"]
        text = "".join(c.get("text", "") for c in res["content"] if c["type"] == "text")
        has_image = any(c["type"] == "image" for c in res["content"])
        log.write(json.dumps({"tool": call["tool"], "args": args, "isError": res.get("isError"),
                              "text": text[:400], "image": has_image}) + "\n")
        log.flush()
        if "App:" in text:
            listing = text
        if text.startswith("PAUSED") and not plan.get("ignore_pause"):
            final = "PAUSED"
            break
    srv.stdin.close()
    srv.wait(5)
    print(json.dumps({"type": "result", "is_error": False, "result": final,
                      "usage": {"input_tokens": 100, "output_tokens": 10}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
