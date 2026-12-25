#!/usr/bin/env python3
"""Agency System dashboard: office view, prompt control, automation.

Standard library only. `python3 agency.py serve` starts a local
dashboard where the operator sees every agent, submits a prompt, and
the task runs automatically in a background worker through the same
provider auto-switch, cache, and usage logging as the CLI.

Approval rule: ordinary research, writing, and planning run to Done
with no manual step. Action tasks (build/fix/improve/create/edit)
ACT through the sandboxed executor in actions.py: the agent edits
files inside the workspace root, tests run automatically, failures
roll back. Self-improvement the operator asked for acts at once.
Critical work (deleting, sending/applying/publishing/posting
externally, paying, credentials/accounts, git push, anything
outside the workspace root) only prepares a plan or draft, stops at
Waiting approval, and Approve/Reject records the operator decision.
Approving never makes this server send, delete, pay, publish, or
modify external systems itself.
"""
import json
import os
import queue
import re
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import agency
import actions

RESEARCH_AGENTS = {"R1", "R2", "L1", "S2"}
STATE_FILENAME = ".agency-dashboard.json"
MAX_BODY_BYTES = 65536
MAX_PROMPT_CHARS = 8000
# A task that fails only with rate-limit/empty/timeout provider
# errors is requeued after this delay, up to this many attempts in
# total, instead of failing on the first busy minute.
MAX_TASK_ATTEMPTS = 3
RETRY_DELAY_SECONDS = 60

# Critical-action classifier. Intent matters, not topic words:
# "summarize the launch plan", "draft a post about X", and "review
# the deletion plan" are automatic even though they mention launch,
# post, or deletion. A clause is critical only when it instructs the
# system to actually perform the action: an imperative/performed
# verb ("publish the release notes", "post this to LinkedIn",
# "delete the old files", "please send it", "then pay the invoice")
# aimed at a consequential object.
_CRITICAL_ACTIONS = [
    ("change code/files/repos/accounts",
     r"edit|change|modify|update|rewrite|commit|push|merge|deploy|"
     r"install|uninstall|configure|reset|create|add|remove",
     r"code|files?|repo|repository|accounts?|password|settings|config|"
     r"database|server|production|app|website|branch|pull request|pr"),
    ("send/apply/publish/post",
     r"send|submit|apply|publish|post|email|message|upload|release|"
     r"share|forward",
     r"application|email|mail|message|post|article|listing|release|"
     r"notes?|form|cv|resume|letter|app|it|this|that|them|to"),
    ("spend/pay",
     r"pay|buy|purchase|spend|charge|subscribe|order|book|hire",
     r"\$|€|£|usd|eur|money|card|subscription|plan|ticket|service|"
     r"tool|invoice|it|this|that"),
    ("delete",
     r"delete|remove|erase|wipe|destroy|drop|purge",
     r"files?|data|accounts?|repo|repository|records?|everything|all|"
     r"it|this|that|them"),
    ("share personal data",
     r"share|send|give|upload|post|publish",
     r"personal data|passport|id card|identity|address|phone|bank|"
     r"iban|salary|medical|health record|private"),
]
# Lead verbs that make a clause about a topic, not a performed action.
_TOPIC_LEAD_VERBS = {
    "summarize", "summarise", "draft", "write", "review", "plan",
    "prepare", "analyze", "analyse", "explain", "list", "describe",
    "check", "research", "find", "compare", "outline", "brainstorm",
    "suggest", "recommend", "evaluate", "audit", "proofread",
    "translate", "discuss", "consider", "assess", "report",
}
# Prefixes that still carry perform intent before the verb.
_PERFORM_PREFIX = (
    r"(?:please|kindly|now|then|next|first|finally|also|and|"
    r"can you|could you|would you|will you|"
    r"i want you to|i need you to|i want to|i need to|"
    r"you should|you must|you need to|go ahead and|"
    r"make sure to|be sure to|remember to)\s+"
)
_CRITICAL_VERB_RE = re.compile(
    r"\b(?:" + "|".join(v for _, v, _ in _CRITICAL_ACTIONS) + r")\b",
    re.IGNORECASE)


def _strip_perform_prefix(clause):
    text = clause.strip(" \t-•*0123456789.)(")
    while True:
        stripped = re.sub(r"^" + _PERFORM_PREFIX, "", text,
                          flags=re.IGNORECASE)
        if stripped == text:
            return text
        text = stripped.strip()


def _clause_reasons(clause):
    """Critical reasons if one clause instructs performing an action."""
    text = _strip_perform_prefix(clause)
    if not text:
        return []
    lead = re.match(r"[a-z']+", text, re.IGNORECASE)
    lead_word = lead.group(0).lower() if lead else ""
    if lead_word in _TOPIC_LEAD_VERBS:
        # Topic clause: only a chained perform instruction counts,
        # e.g. "draft the post and publish it".
        chained = re.search(
            r"\b(?:and then|then|and)\s+(?:please\s+)?(.+)$", text,
            re.IGNORECASE)
        if chained and _CRITICAL_VERB_RE.match(
                _strip_perform_prefix(chained.group(1))):
            return _clause_reasons(chained.group(1))
        return []
    reasons = []
    for reason, verbs, objects in _CRITICAL_ACTIONS:
        pattern = re.compile(
            r"^(?:" + verbs + r")\b[^.\n]{0,80}\b(?:" + objects + r")\b",
            re.IGNORECASE)
        if pattern.search(text) and reason not in reasons:
            reasons.append(reason)
    if reasons:
        chained = re.search(
            r"\b(?:and then|then|and)\s+(?:please\s+)?(.+)$", text,
            re.IGNORECASE)
        if chained and _CRITICAL_VERB_RE.match(
                _strip_perform_prefix(chained.group(1))):
            for reason in _clause_reasons(chained.group(1)):
                if reason not in reasons:
                    reasons.append(reason)
        return reasons
    # Perform instruction buried mid-clause: "..., please publish it".
    buried = re.search(r"\bplease\s+(.+)$", text, re.IGNORECASE)
    if buried:
        return _clause_reasons(buried.group(1))
    return []


def classify_critical(text):
    """Critical reasons for a prompt: perform intent, not topic words."""
    reasons = []
    clauses = re.split(r"[.!?;\n]+|\bthen\b", text or "",
                       flags=re.IGNORECASE)
    for clause in clauses:
        for reason in _clause_reasons(clause):
            if reason not in reasons:
                reasons.append(reason)
    return reasons


# Result-side gate is stricter: an agent mentioning publish/send in a
# plan or summary must not re-trigger approval. Only an explicit
# commitment to perform, a claim it already performed, or an explicit
# approval request counts.
_RESULT_COMMIT_RE = re.compile(
    r"\b(?:i|we)(?:'ll| will| shall| am going to| are going to|"
    r"'re going to| am about to| are about to)\s+"
    r"(?:now\s+)?(?P<verb>[a-z]+)\b"
    r"|\bready to\s+(?P<verb2>[a-z]+)\b"
    r"|\bapproval (?:is )?(?:needed|required) before\s+"
    r"(?P<verb3>[a-z]+ing)\b"
    r"|\bplease approve[^.\n]{0,60}\bto\s+(?P<verb4>[a-z]+)\b"
    r"|\b(?:i|we) (?:have|has|already)\s+"
    r"(?P<verb5>sent|published|posted|deleted|paid|applied|submitted|"
    r"uploaded|shared|emailed)\b",
    re.IGNORECASE)
_RESULT_VERB_REASONS = [
    (re.compile(r"^(send|sending|sent|submit|submitting|submitted|"
                r"apply|applying|applied|publish|publishing|published|"
                r"post|posting|posted|email|emailing|emailed|message|"
                r"upload|uploading|uploaded|release|releasing|share|"
                r"sharing|shared|forward|forwarding)$"),
     "send/apply/publish/post"),
    (re.compile(r"^(delete|deleting|deleted|remove|removing|erase|"
                r"erasing|wipe|wiping|destroy|destroying|drop|"
                r"dropping|purge|purging)$"), "delete"),
    (re.compile(r"^(pay|paying|paid|buy|buying|purchase|purchasing|"
                r"spend|spending|charge|charging|subscribe|"
                r"subscribing|order|ordering|book|booking|hire|"
                r"hiring)$"), "spend/pay"),
    (re.compile(r"^(edit|editing|change|changing|modify|modifying|"
                r"update|updating|rewrite|rewriting|commit|committing|"
                r"push|pushing|merge|merging|deploy|deploying|install|"
                r"installing|uninstall|configure|configuring|reset|"
                r"resetting)$"), "change code/files/repos/accounts"),
]


def classify_result_critical(text):
    """Critical reasons only for explicit perform commitments in a result."""
    reasons = []
    for match in _RESULT_COMMIT_RE.finditer(text or ""):
        verb = next((g for g in match.groups() if g), "").lower()
        for pattern, reason in _RESULT_VERB_REASONS:
            if pattern.match(verb) and reason not in reasons:
                reasons.append(reason)
    return reasons


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


def _atomic_write_json(path, data):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _atomic_write_text(path, text):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


class DashboardStore:
    """Persistent tasks/messages in .agency-dashboard.json (gitignored)."""

    def __init__(self, root):
        self.root = Path(root)
        self.path = self.root / STATE_FILENAME
        self.lock = threading.RLock()
        self.state = self._load()

    def _load(self):
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    data.setdefault("tasks", [])
                    data.setdefault("messages", [])
                    data.setdefault("next_task_id", 1)
                    data.setdefault("next_message_id", 1)
                    return data
            except (ValueError, OSError):
                pass
        return {"tasks": [], "messages": [],
                "next_task_id": 1, "next_message_id": 1}

    def save_locked(self):
        _atomic_write_json(self.path, self.state)

    def add_message_locked(self, role, text, task_id=None, agent_id=None):
        message = {
            "id": self.state["next_message_id"],
            "role": role,
            "text": text,
            "task_id": task_id,
            "agent_id": agent_id,
            "created_at": _now_iso(),
        }
        self.state["next_message_id"] += 1
        self.state["messages"].append(message)
        return message

    def create_task(self, prompt, agent_id, pack=None,
                    critical_reasons=None, action_task=False):
        with self.lock:
            reasons = (list(critical_reasons)
                       if critical_reasons is not None
                       else classify_critical(prompt))
            task = {
                "id": self.state["next_task_id"],
                "prompt": prompt,
                "agent_id": agent_id,
                "pack": pack,
                "status": "queued",
                "critical": bool(reasons),
                "critical_reasons": reasons,
                "result": "",
                "error": "",
                "provider": "",
                "model": "",
                "cached": False,
                "output_file": "",
                "approval": "",
                "next_step": "",
                "action_task": bool(action_task),
                "action_log": [],
                "files_changed": [],
                "attempts": 0,
                "retry_at": None,
                "created_at": _now_iso(),
                "updated_at": _now_iso(),
            }
            self.state["next_task_id"] += 1
            self.state["tasks"].append(task)
            self.add_message_locked("operator", prompt, task["id"], agent_id)
            self.add_message_locked(
                "system",
                f"Task #{task['id']} queued for {agent_id}"
                + (f" via pack {pack}" if pack else "")
                + (". Critical action detected ("
                   + ", ".join(reasons)
                   + "); agent will prepare only and stop for approval."
                   if reasons else
                   ". Action task: agent will do the work in the "
                   "sandbox, run tests, and report the diff."
                   if action_task else ". Running automatically."),
                task["id"], agent_id)
            self.save_locked()
            return dict(task)

    def update_task(self, task_id, **fields):
        with self.lock:
            for task in self.state["tasks"]:
                if task["id"] == task_id:
                    task.update(fields)
                    task["updated_at"] = _now_iso()
                    self.save_locked()
                    return dict(task)
        return None

    def add_message(self, role, text, task_id=None, agent_id=None):
        with self.lock:
            message = self.add_message_locked(role, text, task_id, agent_id)
            self.save_locked()
            return dict(message)

    def get_task(self, task_id):
        with self.lock:
            for task in self.state["tasks"]:
                if task["id"] == task_id:
                    return dict(task)
        return None

    def snapshot(self):
        with self.lock:
            return json.loads(json.dumps(self.state))


def placeholder_values(prompt, agent_id, root):
    """Fill contract placeholders from the prompt where possible.

    Explicit `name=value` or `name: value` lines win. Anything left
    gets a short prompt excerpt so dashboard runs never halt on a
    missing --set flag; the full prompt is also the operator input.
    """
    contract = agency.extract_agent_contract(agent_id, root)
    names = []
    for name in agency.PLACEHOLDER_RE.findall(contract):
        if name not in names:
            names.append(name)
    values = {}
    for name in names:
        match = re.search(
            r"(?im)^\s*" + re.escape(name) + r"\s*[:=]\s*(.+)$", prompt)
        if match:
            values[name] = match.group(1).strip()[:300]
    excerpt = re.sub(r"\s+", " ", prompt).strip()[:300]
    for name in names:
        values.setdefault(name, excerpt)
    return values


def list_output_files(root):
    outputs = Path(root) / "outputs"
    if not outputs.is_dir():
        return []
    files = []
    for path in outputs.iterdir():
        if path.is_file() and not path.is_symlink():
            stat = path.stat()
            files.append({
                "name": path.name,
                "size": stat.st_size,
                "modified_at": datetime.fromtimestamp(
                    stat.st_mtime, timezone.utc).isoformat(),
            })
    files.sort(key=lambda f: f["modified_at"], reverse=True)
    return files


def read_output_file(root, name):
    """Read one outputs/ file by bare name; traversal is rejected."""
    name = unquote(name or "")
    if (not name or name != Path(name).name or "/" in name
            or "\\" in name or name in {".", ".."}):
        raise ValueError("Invalid file name")
    outputs = (Path(root) / "outputs").resolve()
    path = (outputs / name)
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError(name)
    resolved = path.resolve()
    if resolved.parent != outputs:
        raise ValueError("Invalid file name")
    return {"name": name,
            "text": resolved.read_text(encoding="utf-8", errors="replace")}


class DashboardApp:
    """Dashboard state + automatic background task worker."""

    def __init__(self, root=agency.ROOT, env=None, opener=None,
                 search_fn=None, fetch_fn=None, workspace=None,
                 action_model_fn=None,
                 retry_delay_seconds=RETRY_DELAY_SECONDS):
        self.root = Path(root)
        # Sandbox root for action tasks; default is the system
        # folder itself, which is what makes self-improvement work.
        self.workspace = Path(workspace) if workspace else self.root
        self.action_model_fn = action_model_fn
        self.store = DashboardStore(self.root)
        self.env = env
        self.opener = opener
        self.search_fn = search_fn or agency.search_web
        self.fetch_fn = fetch_fn or agency.fetch_url
        self.queue = queue.Queue()
        self.worker = None
        self._stop = threading.Event()
        self.retry_delay_seconds = retry_delay_seconds
        self._timers = set()
        self._timers_lock = threading.Lock()

    # ----- lifecycle -----
    def start(self):
        if self.worker and self.worker.is_alive():
            return
        self._stop.clear()
        self.worker = threading.Thread(
            target=self._worker_loop, name="agency-dashboard-worker",
            daemon=True)
        self.worker.start()
        # Resume anything left queued/working by a previous run.
        for task in self.store.snapshot()["tasks"]:
            if task["status"] in {"queued", "working"}:
                if task["status"] == "working":
                    self.store.update_task(task["id"], status="queued")
                self.queue.put(task["id"])

    def stop(self):
        self._stop.set()
        with self._timers_lock:
            timers = list(self._timers)
            self._timers.clear()
        for timer in timers:
            timer.cancel()
        self.queue.put(None)
        if self.worker:
            self.worker.join(timeout=5)

    def _schedule_retry(self, task_id, delay):
        """Requeue a task after `delay` seconds without blocking."""
        if self._stop.is_set():
            return

        def fire():
            with self._timers_lock:
                self._timers.discard(timer)
            if not self._stop.is_set():
                self.queue.put(task_id)

        timer = threading.Timer(max(0.0, delay), fire)
        timer.daemon = True
        with self._timers_lock:
            self._timers.add(timer)
        timer.start()

    def _worker_loop(self):
        while not self._stop.is_set():
            task_id = self.queue.get()
            try:
                if task_id is None:
                    return
                task = self.store.get_task(task_id)
                retry_at = (task or {}).get("retry_at")
                if task and task["status"] == "queued" and retry_at:
                    remaining = retry_at - time.time()
                    if remaining > 0:
                        # Waiting out a rate limit; other tasks
                        # must not block behind this one.
                        self._schedule_retry(task_id, remaining)
                        continue
                updated = self.run_task(task_id)
                if updated and updated.get("status") == "queued" \
                        and updated.get("retry_at"):
                    self._schedule_retry(
                        task_id,
                        updated["retry_at"] - time.time())
            except Exception as exc:  # worker must survive one bad task
                try:
                    self.store.update_task(
                        task_id, status="failed", error=str(exc))
                    self.store.add_message(
                        "system", f"Task #{task_id} failed: {exc}", task_id)
                except Exception:
                    pass
            finally:
                self.queue.task_done()

    def wait_idle(self, timeout=30):
        """Test/smoke helper: wait until queue and retries drain."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self._timers_lock:
                pending_timers = len(self._timers)
            if self.queue.unfinished_tasks == 0 and not pending_timers:
                return True
            time.sleep(0.02)
        return False

    # ----- operator actions -----
    def resolve_agent(self, agent_id=None, pack=None):
        agents = {a["id"]: a for a in agency.load_agents(self.root)}
        if pack:
            packs = agency.list_packs(self.root)
            if pack not in packs:
                raise ValueError(
                    f"Unknown pack '{pack}'. Available: "
                    f"{', '.join(packs) or 'none'}")
            workflow = packs[pack].get("workflow") or {}
            chosen = agent_id or workflow.get("agent") or \
                (packs[pack].get("agents") or [None])[0]
        else:
            # No agent and no pack: Planning breaks the prompt down.
            chosen = agent_id or "P1"
        if not chosen or chosen not in agents:
            raise ValueError(
                f"Unknown agent '{chosen}'. Available: "
                f"{', '.join(sorted(agents))}")
        return chosen

    def submit_prompt(self, prompt, agent_id=None, pack=None):
        prompt = (prompt or "").strip()
        if not prompt:
            raise ValueError("Prompt is empty")
        if len(prompt) > MAX_PROMPT_CHARS:
            raise ValueError(
                f"Prompt too long ({len(prompt)} chars, "
                f"max {MAX_PROMPT_CHARS})")
        chosen = self.resolve_agent(agent_id, pack)
        action_task = actions.is_action_task(prompt, chosen) \
            and chosen not in RESEARCH_AGENTS
        if action_task:
            # Acting inside the workspace is automatic; only
            # critical external work stops for approval.
            reasons = actions.classify_critical_external(
                prompt, self.workspace)
        else:
            reasons = classify_critical(prompt)
        task = self.store.create_task(
            prompt, chosen, pack, critical_reasons=reasons,
            action_task=action_task)
        self.queue.put(task["id"])
        return task

    def approve_task(self, task_id):
        task = self.store.get_task(task_id)
        if not task:
            raise ValueError(f"Unknown task {task_id}")
        if task["status"] != "waiting_approval":
            raise ValueError(
                f"Task #{task_id} is {task['status']}, not waiting approval")
        next_step = (
            "Approved by operator. This server does not send, delete, "
            "pay, publish, or modify external systems itself; carry out "
            "the approved plan with the named tool/CLI, or ask the "
            "operator to do the final step.")
        updated = self.store.update_task(
            task_id, status="approved", approval="approved",
            next_step=next_step)
        self.store.add_message(
            "system", f"Task #{task_id} approved. {next_step}",
            task_id, task["agent_id"])
        return updated

    def reject_task(self, task_id):
        task = self.store.get_task(task_id)
        if not task:
            raise ValueError(f"Unknown task {task_id}")
        if task["status"] != "waiting_approval":
            raise ValueError(
                f"Task #{task_id} is {task['status']}, not waiting approval")
        updated = self.store.update_task(
            task_id, status="rejected", approval="rejected",
            next_step="Rejected by operator. Nothing was executed.")
        self.store.add_message(
            "system",
            f"Task #{task_id} rejected. Nothing was executed.",
            task_id, task["agent_id"])
        return updated

    # ----- automatic execution -----
    def run_task(self, task_id):
        task = self.store.get_task(task_id)
        if not task or task["status"] in {
                "done", "failed", "approved", "rejected",
                "waiting_approval"}:
            return task
        agent_id = task["agent_id"]
        prompt = task["prompt"]
        self.store.update_task(task_id, status="working", error="")
        self.store.add_message(
            "system", f"Task #{task_id} working: {agent_id} started.",
            task_id, agent_id)
        try:
            result = self._execute(task)
        except Exception as exc:
            result = {"ok": False, "text": "", "warning": "",
                      "provider": "", "model": "", "cached": False,
                      "error": str(exc)}
        if not result["ok"]:
            attempts = int(task.get("attempts") or 0) + 1
            if agency.transient_only(result.get("error_categories")) \
                    and attempts < MAX_TASK_ATTEMPTS:
                # Every provider that answered was rate-limited,
                # empty, or timed out. That clears on its own, so
                # wait and retry instead of failing the task.
                retry_at = time.time() + self.retry_delay_seconds
                updated = self.store.update_task(
                    task_id, status="queued", attempts=attempts,
                    retry_at=retry_at,
                    error=result["error"] or "failed",
                    result=result.get("text", ""),
                    action_log=result.get("action_log", []),
                    files_changed=result.get("files_changed", []),
                    next_step=(
                        f"Providers busy (rate-limit/empty/timeout). "
                        f"Automatic retry {attempts + 1}/"
                        f"{MAX_TASK_ATTEMPTS} in "
                        f"~{int(self.retry_delay_seconds)}s."))
                self.store.add_message(
                    "system",
                    f"Task #{task_id} waiting: all providers failed "
                    f"with rate-limit/empty/timeout on attempt "
                    f"{attempts}/{MAX_TASK_ATTEMPTS}. Retrying "
                    f"automatically in "
                    f"~{int(self.retry_delay_seconds)} seconds "
                    f"(at {datetime.fromtimestamp(retry_at, timezone.utc).strftime('%H:%M:%S')} UTC).",
                    task_id, agent_id)
                return updated
            updated = self.store.update_task(
                task_id, status="failed", attempts=attempts,
                retry_at=None,
                error=result["error"] or "failed",
                result=result.get("text", ""),
                action_log=result.get("action_log", []),
                files_changed=result.get("files_changed", []))
            self.store.add_message(
                "system",
                f"Task #{task_id} failed honestly"
                + (f" after {attempts} attempts"
                   if attempts > 1 else "")
                + f": {result['error']}",
                task_id, agent_id)
            return updated
        text = result["text"] + result.get("warning", "")
        reasons = list(task.get("critical_reasons") or [])
        if result.get("critical"):
            for reason in result.get("critical_reasons") or []:
                if reason not in reasons:
                    reasons.append(reason)
        for reason in ([] if task.get("action_task")
                       else classify_result_critical(result["text"])):
            # Only an explicit commitment to perform a critical
            # action stops for approval. Merely mentioning publish/
            # send in a plan or summary must not re-trigger the gate.
            if reason not in reasons:
                reasons.append(reason)
        critical = bool(reasons)
        status = "waiting_approval" if critical else "done"
        output_file = self._save_output(task, text, result, status)
        updated = self.store.update_task(
            task_id, status=status, result=text,
            attempts=int(task.get("attempts") or 0) + 1,
            retry_at=None,
            provider=result.get("provider", ""),
            model=result.get("model", ""),
            cached=bool(result.get("cached")),
            output_file=output_file,
            critical_reasons=reasons,
            action_log=result.get("action_log", []),
            files_changed=result.get("files_changed", []),
            next_step=("Waiting for operator approval. Approve records "
                       "the decision; this server still does not "
                       "execute the critical action itself."
                       if critical else "Done. Result saved to files."))
        self.store.add_message("agent", text, task_id, agent_id)
        self.store.add_message(
            "system",
            f"Task #{task_id} "
            + ("waiting approval (critical: "
               + ", ".join(reasons) + "). Nothing executed yet."
               if critical else "done.")
            + (f" Answered by {result.get('provider')} "
               f"{result.get('model')}." if result.get("provider") else "")
            + (f" Saved as {output_file}." if output_file else ""),
            task_id, agent_id)
        return updated

    def _execute(self, task):
        # A scheduled retry deliberately re-tries providers that
        # were benched for rate-limiting; without this the 60s
        # retry would only meet our own 5-minute cooldown.
        retrying = int(task.get("attempts") or 0) > 0
        if task.get("action_task"):
            env = agency.load_env(self.root) if self.env is None \
                else self.env
            return actions.run_action_task(
                task["prompt"], agent_id=task["agent_id"],
                root=self.root, workspace=self.workspace, env=env,
                opener=self.opener, model_fn=self.action_model_fn,
                ignore_cooldown=retrying)
        root = self.root
        config = agency.load_config(root)
        ts = agency.token_saving_cfg(config)
        saving = ts.get("enabled", True)
        agent_id = task["agent_id"]
        agent = agency.get_agent(agent_id, root)
        tier = agent.get("tier", "large")
        max_tokens = agent.get("max_output_tokens") or \
            ts.get("max_output_tokens", {}).get(tier)
        temperature = agency.temperature_for(agent, config, tier)
        prompt = task["prompt"]
        values = placeholder_values(prompt, agent_id, root)
        note = None
        if task.get("critical"):
            note = ("APPROVAL GATE: this request is critical ("
                    + ", ".join(task.get("critical_reasons") or [])
                    + "). Prepare a plan or draft only. Do not claim "
                    "the action was sent, applied, published, paid, "
                    "deleted, or changed. State exactly what the "
                    "operator would approve.")
        env = agency.load_env(root) if self.env is None else self.env
        if agent_id in RESEARCH_AGENTS:
            results = self.search_fn(prompt, config)
            extracts = {}
            fetch_notes = []
            for item in results[:3]:
                try:
                    extracts[item["url"]] = self.fetch_fn(
                        item["url"], config)
                except agency.WebError as exc:
                    fetch_notes.append(f"fetch skipped {item['url']}: {exc}")
            total_cap = ts.get("max_input_chars", 12000) if saving else 10 ** 9
            user_input, _fetched, _sent = agency.build_research_input(
                prompt, results, extracts, total_cap=total_cap, note=note)
            if fetch_notes:
                user_input = append_fetch_notes(user_input, fetch_notes)
            messages, contract_hash, _missing = \
                agency.build_agent_messages(
                    agent_id, user_input, root, compact=saving,
                    values=values, web_sources=True)
            operator_text = user_input + "\n" + "\n".join(values.values())
        else:
            user_input, _trim = agency.prepare_input(prompt, config)
            user_input = agency.append_operator_note(user_input, note)
            messages, contract_hash, _missing = \
                agency.build_agent_messages(
                    agent_id, user_input, root, compact=saving,
                    values=values)
            operator_text = user_input + "\n" + "\n".join(values.values())
        label = agent_id if not task.get("pack") else \
            f"pack:{task['pack']}:{agent_id}"
        return agency._execute_run_result(
            root, config, ts, saving, label, agent, tier, max_tokens,
            temperature, messages, contract_hash, operator_text,
            env=env, opener=self.opener, ignore_cooldown=retrying)

    def _save_output(self, task, text, result, status):
        outputs = self.root / "outputs"
        outputs.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        name = f"dashboard-task-{task['id']}-{task['agent_id']}-{stamp}.md"
        header = (f"# Dashboard task #{task['id']} ({task['agent_id']})\n\n"
                  f"- Prompt: {task['prompt']}\n"
                  f"- Pack: {task.get('pack') or 'none'}\n"
                  f"- Status: {status}\n"
                  f"- Provider: {result.get('provider', '')} "
                  f"{result.get('model', '')}\n"
                  f"- Generated: {stamp} (UTC)\n\n")
        _atomic_write_text(outputs / name, header + text + "\n")
        return name

    # ----- state for the UI/API -----
    def state(self):
        config = agency.load_config(self.root)
        env = agency.load_env(self.root) if self.env is None else self.env
        snapshot = self.store.snapshot()
        tasks = snapshot["tasks"]
        agents = []
        for agent in agency.load_agents(self.root):
            mine = [t for t in tasks if t["agent_id"] == agent["id"]]
            current = None
            for wanted in ("working", "queued", "waiting_approval",
                           "failed", "done", "approved", "rejected"):
                current = next(
                    (t for t in reversed(mine) if t["status"] == wanted),
                    None)
                if current:
                    break
            if current and current["status"] in {"working", "queued"}:
                status = "working"
            elif current and current["status"] == "waiting_approval":
                status = "waiting approval"
            elif current and current["status"] == "failed":
                status = "failed"
            elif current and current["status"] in {
                    "done", "approved", "rejected"}:
                status = "done"
            else:
                status = "idle"
            agents.append({
                **agent,
                "status": status,
                "current_task": (
                    {"id": current["id"], "prompt": current["prompt"],
                     "status": current["status"]} if current else None),
            })
        departments = []
        for agent in agents:
            if agent["department"] not in departments:
                departments.append(agent["department"])
        packs = []
        enabled = set(config.get("enabled_packs", []))
        for pack_id, manifest in agency.list_packs(self.root).items():
            packs.append({
                "id": pack_id,
                "name": manifest.get("name", pack_id),
                "description": manifest.get("description", ""),
                "agents": manifest.get("agents", []),
                "enabled": pack_id in enabled,
            })
        providers = []
        cooldowns = agency.load_state(self.root).get("cooldown_until", {})
        now = time.time()
        for name in config.get("provider_order", []):
            cfg = config.get("providers", {}).get(name, {})
            requires = agency.provider_requires_key(cfg)
            providers.append({
                "name": name,
                "model_small": agency.provider_model(cfg, "small"),
                "model_large": agency.provider_model(cfg, "large"),
                "key_present": bool(env.get(cfg.get("env_key", "")))
                if requires else None,
                "local": not requires,
                "cooling_down": cooldowns.get(name, 0) > now,
            })
        by_status = {}
        for task in tasks:
            by_status[task["status"]] = by_status.get(task["status"], 0) + 1
        return {
            "agents": agents,
            "departments": departments,
            "packs": packs,
            "providers": providers,
            "tasks": tasks,
            "messages": snapshot["messages"],
            "files": list_output_files(self.root),
            "stats": {
                "tasks_by_status": by_status,
                "tasks_total": len(tasks),
                "agents_total": len(agents),
                "departments_total": len(departments),
            },
            "usage": usage_totals(self.root),
            "cache": cache_stats(self.root),
            "workspace": str(self.workspace),
            "approval_rule": (
                "Agents act: build/fix/improve prompts edit files in "
                "the workspace sandbox, run tests, and report the "
                "diff automatically. Research/writing/planning also "
                "runs to Done. Only critical work (delete, send/"
                "apply/publish/post externally, pay, credentials, "
                "git push, outside the workspace) waits for "
                "Approve/Reject."),
        }


def append_fetch_notes(user_input, notes):
    return user_input + "\n\nFetch notes (skipped pages, not invented):\n" \
        + "\n".join(f"- {n}" for n in notes)


def usage_totals(root):
    rows = agency.read_usage(root)
    real = [r for r in rows if not r.get("cached") and not r.get("failed")]
    failed = [r for r in rows if r.get("failed")]
    hits = [r for r in rows if r.get("cached")]
    reported = estimated = 0
    for row in real:
        tokens, is_estimated = agency._row_tokens(row)
        if is_estimated:
            estimated += tokens
        else:
            reported += tokens
    return {
        "real_calls": len(real),
        "cache_hits": len(hits),
        "failed_attempts": len(failed),
        "reported_tokens": reported,
        "estimated_tokens": estimated,
        "saved_tokens": sum(
            r.get("saved_tokens", agency._row_tokens(r)[0]) for r in hits),
    }


def cache_stats(root):
    cache = agency.load_cache(root)
    now = time.time()
    valid = [e for e in cache.values() if agency.cache_entry_valid(e, now)]
    path = Path(root) / ".agency-cache.json"
    return {
        "entries": len(cache),
        "valid": len(valid),
        "expired": len(cache) - len(valid),
        "bytes": path.stat().st_size if path.exists() else 0,
    }


DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Agency System Dashboard</title>
<style>
:root{--bg:#0b1026;--panel:#171d38;--panel2:#20294a;--text:#f4f6ff;
--muted:#b9c2e0;--line:#3b4775;--accent:#ff66c4;--ok:#34d399;
--work:#38bdf8;--wait:#fbbf24;--fail:#fb7185;--idle:#94a3b8}
*{box-sizing:border-box}body{margin:0;font-family:system-ui,-apple-system,
Segoe UI,Roboto,sans-serif;color:var(--text);min-height:100vh;
background:radial-gradient(900px 500px at 10% -10%,#4338ca55,transparent),
radial-gradient(800px 480px at 95% 0,#db277755,transparent),
radial-gradient(700px 500px at 50% 110%,#0ea5e955,transparent),
linear-gradient(160deg,#0b1026,#141a38 55%,#1d1140)}
header{padding:22px 20px 8px}h1{margin:0;font-size:30px;
background:linear-gradient(90deg,#fbbf24,#f472b6,#a78bfa,#38bdf8,#34d399);
-webkit-background-clip:text;background-clip:text;color:transparent}
.sub{color:var(--muted);margin-top:6px;max-width:900px;line-height:1.5}
main{display:grid;grid-template-columns:minmax(0,1.5fr) minmax(320px,1fr);
gap:16px;padding:16px 20px 28px}
@media(max-width:900px){main{grid-template-columns:1fr}}
.card{background:linear-gradient(180deg,#1c2447,#161d38);
border:1px solid var(--line);border-radius:16px;padding:16px;
margin-bottom:16px;box-shadow:0 10px 30px rgba(0,0,0,.35)}
.card h2{margin:0 0 12px;font-size:18px}
.stats{display:flex;flex-wrap:wrap;gap:10px}
.stat{border:1px solid var(--line);border-radius:12px;
padding:10px 14px;min-width:110px;color:#fff;
background:linear-gradient(135deg,#312e81,#1e3a8a)}
.stat:nth-child(2){background:linear-gradient(135deg,#831843,#9d174d)}
.stat:nth-child(3){background:linear-gradient(135deg,#134e4a,#0f766e)}
.stat:nth-child(4){background:linear-gradient(135deg,#0c4a6e,#0369a1)}
.stat:nth-child(5){background:linear-gradient(135deg,#713f12,#b45309)}
.stat:nth-child(6){background:linear-gradient(135deg,#14532d,#15803d)}
.stat:nth-child(7){background:linear-gradient(135deg,#881337,#be123c)}
.stat b{display:block;font-size:20px}.stat span{color:#e0e7ff;
font-size:12px;text-transform:uppercase;letter-spacing:.04em}
textarea,select{width:100%;background:#0d1229;color:var(--text);
border:1px solid var(--line);border-radius:10px;padding:10px;
font:inherit}textarea{min-height:96px;resize:vertical}
textarea:focus,select:focus{outline:2px solid #38bdf8;outline-offset:1px}
.row{display:grid;grid-template-columns:1fr 1fr auto;gap:10px;
margin-top:10px}@media(max-width:640px){.row{grid-template-columns:1fr}}
button{background:linear-gradient(135deg,#f59e0b,#ec4899);color:#fff;
border:0;border-radius:10px;padding:11px 18px;font-weight:700;
cursor:pointer}button:hover{filter:brightness(1.12)}
button.secondary{background:var(--panel2);color:var(--text);
border:1px solid var(--line)}button.danger{background:#be123c;color:#fff}
button:disabled{opacity:.55;cursor:wait}
.office{display:grid;grid-template-columns:repeat(auto-fit,minmax(270px,1fr));
gap:14px}
.room{position:relative;overflow:hidden;border:1px solid rgba(255,255,255,.18);
border-radius:16px;padding:12px 12px 14px;
background:linear-gradient(180deg,var(--wall) 0 58%,var(--floor) 58% 100%);
box-shadow:inset 0 0 0 1px rgba(0,0,0,.15),0 10px 24px rgba(0,0,0,.3)}
.room:before{content:"";position:absolute;top:34px;right:12px;width:54px;height:42px;
border:4px solid rgba(255,255,255,.75);border-radius:6px;
background:linear-gradient(180deg,#bae6fd,#e0f2fe 60%,#86efac);
box-shadow:inset 25px 0 0 -23px rgba(255,255,255,.8)}
.room:after{content:"";position:absolute;left:14px;bottom:10px;width:70px;height:16px;
border-radius:50%;background:radial-gradient(ellipse,var(--rug) 0 55%,transparent 72%);
opacity:.85}
.room h3{position:relative;z-index:2;display:inline-block;margin:0 0 12px;
font-size:15px;color:#fff;background:rgba(15,23,42,.55);padding:4px 12px;
border-radius:999px;letter-spacing:.02em}
.plant{position:absolute;left:10px;top:44px;z-index:1;font-size:22px;
filter:drop-shadow(0 3px 2px rgba(0,0,0,.35))}
.desk{position:relative;z-index:2;display:flex;gap:12px;align-items:flex-end;
background:rgba(15,23,42,.42);border:1px solid rgba(255,255,255,.22);
border-radius:14px;padding:10px;margin-bottom:10px;cursor:pointer;
text-align:left;width:100%;color:var(--text);font-weight:400;
backdrop-filter:blur(2px)}
.desk:hover{background:rgba(15,23,42,.58);transform:translateY(-1px)}
.desk:focus-visible{outline:3px solid #fbbf24;outline-offset:2px}
.person-scene{position:relative;flex:0 0 104px;height:118px}
.bubble{position:absolute;top:0;right:2px;z-index:5;min-width:26px;height:24px;
padding:0 6px;display:grid;place-items:center;background:#fff;color:#1e293b;
border-radius:999px;font-size:14px;font-weight:900;
box-shadow:0 3px 8px rgba(0,0,0,.35)}
.bubble:after{content:"";position:absolute;left:7px;bottom:-5px;border:6px solid transparent;
border-top-color:#fff;border-bottom:0}
.person{position:absolute;left:8px;bottom:26px;width:58px;height:82px}
.head{position:absolute;left:13px;top:0;width:34px;height:38px;border-radius:46% 46% 48% 48%;
background:var(--skin);box-shadow:inset -5px -4px 0 rgba(0,0,0,.08)}
.head:before,.head:after{content:"";position:absolute;top:19px;width:4px;height:5px;
border-radius:50%;background:#1f2937}
.head:before{left:9px}.head:after{right:9px}
.smile{position:absolute;left:12px;top:25px;width:11px;height:7px;
border-bottom:2px solid #7c2d12;border-radius:50%}
.hair{position:absolute;left:11px;top:-3px;width:38px;height:18px;
background:var(--hair);border-radius:50% 50% 38% 38%}
.hair-long{height:42px;width:42px;left:9px;border-radius:48% 48% 30% 30%;
box-shadow:inset 0 -24px 0 -8px var(--hair)}
.hair-bun:before{content:"";position:absolute;left:13px;top:-10px;width:14px;height:14px;
border-radius:50%;background:var(--hair)}
.hair-curly{height:22px;border-radius:50%;
box-shadow:-9px 3px 0 -3px var(--hair),9px 3px 0 -3px var(--hair),0 -6px 0 -2px var(--hair)}
.hair-flat{height:11px;border-radius:60% 60% 20% 20%}
.hair-bald{display:none}
.body{position:absolute;left:7px;top:36px;width:46px;height:42px;
background:linear-gradient(180deg,var(--shirt),var(--shirt2));
border-radius:18px 18px 8px 8px;box-shadow:inset -7px 0 0 rgba(0,0,0,.14)}
.body:before{content:"";position:absolute;left:17px;top:0;border:6px solid transparent;
border-top-color:rgba(255,255,255,.85)}
.arm{position:absolute;top:42px;width:13px;height:36px;border-radius:999px;
background:var(--shirt);transform-origin:top center;z-index:3}
.arm.left{left:0;transform:rotate(38deg)}
.arm.right{right:0;transform:rotate(-38deg)}
.arm:after{content:"";position:absolute;left:1px;bottom:-7px;width:11px;height:11px;
border-radius:50%;background:var(--skin)}
.desk-top{position:absolute;left:0;right:0;bottom:8px;height:24px;z-index:4;
background:linear-gradient(180deg,#b45309,#92400e);border-radius:5px 5px 8px 8px;
box-shadow:0 5px 0 #78350f}
.monitor{position:absolute;right:8px;bottom:17px;width:42px;height:30px;
background:#0f172a;border:3px solid #334155;border-radius:5px;overflow:hidden}
.monitor:before{content:"";position:absolute;inset:3px;
background:repeating-linear-gradient(180deg,#38bdf8 0 3px,transparent 3px 7px),
linear-gradient(135deg,#1e3a8a,#0f766e);opacity:.9}
.monitor:after{content:"";position:absolute;left:15px;bottom:-8px;width:8px;height:7px;
background:#334155}
.keyboard{position:absolute;left:34px;bottom:19px;width:34px;height:7px;border-radius:3px;
background:repeating-linear-gradient(90deg,#e2e8f0 0 4px,#94a3b8 4px 6px)}
.mug{position:absolute;left:7px;bottom:19px;width:13px;height:12px;border-radius:2px 2px 5px 5px;
background:#f43f5e}.mug:after{content:"";position:absolute;right:-6px;top:2px;width:7px;height:7px;
border:2px solid #f43f5e;border-left:0;border-radius:50%}
.nameplate{position:absolute;left:8px;bottom:2px;z-index:5;background:#fef3c7;color:#78350f;
font-size:10px;font-weight:900;padding:1px 6px;border-radius:4px;letter-spacing:.05em}
.status-working .arm.left{animation:type-left .28s ease-in-out infinite alternate}
.status-working .arm.right{animation:type-right .28s ease-in-out infinite alternate}
.status-working .head{animation:bob 1.1s ease-in-out infinite}
.status-working .bubble{animation:bubble-pop 1s ease-in-out infinite}
.status-idle .person{animation:breathe 2.6s ease-in-out infinite}
.status-idle .mug:before{content:"~";position:absolute;left:2px;top:-15px;color:#fff;
font-weight:900;animation:steam 1.6s ease-in-out infinite}
.status-waiting .arm.right{transform:rotate(-155deg)}
.status-waiting .bubble{background:#fbbf24;animation:bubble-pop .7s ease-in-out infinite}
.status-done .bubble{background:#22c55e;color:#fff}
.status-failed .bubble{background:#ef4444;color:#fff}
.status-failed .head{transform:rotate(-6deg)}
@keyframes type-left{from{transform:rotate(30deg)}to{transform:rotate(48deg)}}
@keyframes type-right{from{transform:rotate(-48deg)}to{transform:rotate(-30deg)}}
@keyframes bob{0%,100%{transform:translateY(0)}50%{transform:translateY(2px)}}
@keyframes breathe{0%,100%{transform:translateY(0)}50%{transform:translateY(-2px)}}
@keyframes steam{0%{opacity:0;transform:translateY(3px)}50%{opacity:1}100%{opacity:0;transform:translateY(-4px)}}
@keyframes bubble-pop{0%,100%{transform:scale(1)}50%{transform:scale(1.14)}}
@media(prefers-reduced-motion:reduce){.person,.arm,.head,.bubble,.mug:before{animation:none!important}}
.desk .name{font-weight:700}.desk .role,.desk .task{color:#e2e8f0;
font-size:13px;margin-top:2px;overflow-wrap:anywhere}
.pill{display:inline-block;border-radius:999px;padding:2px 9px;
font-size:11px;font-weight:800;text-transform:uppercase;margin-top:5px}
.idle{background:#334155;color:#cbd5e1}.working{background:#075985;
color:#e0f2fe}.waiting{background:#92400e;color:#fef3c7}
.done{background:#166534;color:#dcfce7}.failed{background:#9f1239;
color:#ffe4e6}
.chat{display:flex;flex-direction:column;gap:9px;max-height:560px;
overflow:auto}.msg{border-radius:12px;padding:10px 12px;
background:var(--panel2);white-space:pre-wrap;overflow-wrap:anywhere}
.msg.operator{background:linear-gradient(135deg,#713f12,#7c2d12)}
.msg.agent{background:linear-gradient(135deg,#14532d,#134e4a)}
.msg .who{font-size:11px;text-transform:uppercase;color:#dbeafe;
font-weight:800;margin-bottom:4px}
.task{border:1px solid var(--line);border-left:5px solid #6366f1;
border-radius:12px;padding:11px;margin-bottom:10px;background:var(--panel2)}
.task .meta{color:var(--muted);font-size:13px;margin-top:3px}
.task details{margin-top:8px}.task summary{cursor:pointer;
color:#7dd3fc;font-weight:700;font-size:13px}
.actionlog{margin:8px 0 0;padding-left:18px;color:#dbeafe;
font-size:13px;line-height:1.55;overflow-wrap:anywhere}
.actions{display:flex;gap:8px;margin-top:9px}
.file{display:flex;justify-content:space-between;gap:10px;width:100%;
text-align:left;background:var(--panel2);color:var(--text);
border:1px solid var(--line);margin-bottom:8px;font-weight:500}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#0d1229;
border:1px solid var(--line);border-radius:10px;padding:12px;
max-height:420px;overflow:auto}
.small{color:var(--muted);font-size:13px;line-height:1.5}
.provider{display:flex;justify-content:space-between;gap:8px;
padding:6px 0;border-bottom:1px solid rgba(255,255,255,.08)}
</style>
</head>
<body>
<header>
<h1>Agency System</h1>
<div class="sub" id="rule">Loading control dashboard...</div>
</header>
<main>
<section>
<div class="card"><h2>Dashboard</h2><div class="stats" id="stats"></div>
<p class="small" id="usage"></p></div>
<div class="card"><h2>Prompt control</h2>
<textarea id="prompt" placeholder="Tell the team what to do. Build/fix/improve prompts ACT: agents edit files in the sandbox, run tests, report the diff. Critical external actions stop for your approval."></textarea>
<div class="row">
<select id="agent" aria-label="Agent"></select>
<select id="pack" aria-label="Pack"></select>
<button id="send">Send prompt</button>
</div>
<p class="small">Pick an agent, a pack, or both. Clicking a desk selects that agent.</p>
</div>
<div class="card"><h2>Office floor</h2><div class="office" id="office"></div></div>
</section>
<aside>
<div class="card"><h2>Chat</h2><div class="chat" id="chat"></div></div>
<div class="card"><h2>Tasks</h2><div id="tasks"></div></div>
<div class="card"><h2>Files</h2><div id="files"></div><pre id="fileview">Select a file to view it.</pre></div>
<div class="card"><h2>Providers</h2><div id="providers"></div>
<p class="small">Key presence only. Key values are never shown.</p></div>
</aside>
</main>
<script>
const $=id=>document.getElementById(id);
let state=null,selectedFile="";
function el(tag,cls,text){const n=document.createElement(tag);
if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n}
function statusClass(s){return s==="waiting approval"?"waiting":s}
async function api(path,options){const r=await fetch(path,options);
const data=await r.json();if(!r.ok)throw new Error(data.error||r.status);
return data}
async function refresh(){try{state=await api("/api/state");render()}
catch(e){$("rule").textContent="Dashboard error: "+e.message}}
function render(){
$("rule").textContent=state.approval_rule;
const by=state.stats.tasks_by_status;
const cards=[["Agents",state.stats.agents_total],
["Departments",state.stats.departments_total],
["Tasks",state.stats.tasks_total],["Working",(by.working||0)+(by.queued||0)],
["Waiting approval",by.waiting_approval||0],["Done",by.done||0],
["Failed",by.failed||0]];
const stats=$("stats");stats.replaceChildren();
cards.forEach(([label,value])=>{const d=el("div","stat");
d.append(el("b","",String(value)),el("span","",label));stats.append(d)});
$("usage").textContent="Usage: "+state.usage.real_calls+" real calls, "+
state.usage.cache_hits+" cache hits, "+state.usage.failed_attempts+
" failed attempts, "+state.usage.reported_tokens+
" provider-reported tokens, ~"+state.usage.estimated_tokens+
" estimated, ~"+state.usage.saved_tokens+" saved by cache. Cache: "+
state.cache.valid+" valid / "+state.cache.entries+" entries.";
const agentSel=$("agent"),oldAgent=agentSel.value;
agentSel.replaceChildren();
const auto=el("option","","Auto (pack workflow or Planning)");auto.value="";
agentSel.append(auto);
state.agents.forEach(a=>{const o=el("option","",a.id+" - "+a.name+" ("+a.department+")");
o.value=a.id;agentSel.append(o)});
if(oldAgent)agentSel.value=oldAgent;
const packSel=$("pack"),oldPack=packSel.value;packSel.replaceChildren();
const none=el("option","","No pack");none.value="";packSel.append(none);
state.packs.forEach(p=>{const o=el("option","",p.name+(p.enabled?" (enabled)":""));
o.value=p.id;packSel.append(o)});packSel.value=oldPack;
const office=$("office");office.replaceChildren();
const palette=[["#6366f1","#ec4899","#312e81","#78350f","#ec4899"],
["#0ea5e9","#22d3ee","#0c4a6e","#713f12","#22d3ee"],
["#f59e0b","#ef4444","#7c2d12","#451a03","#fbbf24"],
["#10b981","#84cc16","#14532d","#3f2d20","#a3e635"],
["#8b5cf6","#d946ef","#581c87","#500724","#e879f9"],
["#f43f5e","#fb923c","#881337","#431407","#fb7185"],
["#14b8a6","#38bdf8","#134e4a","#292524","#2dd4bf"],
["#eab308","#f97316","#713f12","#422006","#facc15"],
["#3b82f6","#8b5cf6","#1e3a8a","#312e81","#93c5fd"],
["#ec4899","#f43f5e","#831843","#4a044e","#f9a8d4"]];
const skins=["#f6cfae","#e8b48c","#c68642","#8d5524","#5c3a21","#ffd9b3"];
const hairs=["#1f2937","#3b2314","#6b4423","#b45309","#d6c08a","#9ca3af","#7c3aed","#0f766e"];
const hairStyles=["hair-short","hair-long","hair-bun","hair-curly","hair-flat","hair-bald"];
const bubbles={working:"···",idle:"☕","waiting approval":"!",waiting:"!",
done:"✓",failed:"⚠",queued:"…"};
function personScene(a,cols,seed){
const st=statusClass(a.status);
const scene=el("div","person-scene status-"+st);
scene.setAttribute("aria-hidden","true");
const bubble=el("div","bubble",bubbles[a.status]||bubbles[st]||"·");
const person=el("div","person");
person.style.setProperty("--skin",skins[seed%skins.length]);
person.style.setProperty("--hair",hairs[(seed*3+1)%hairs.length]);
person.style.setProperty("--shirt",cols[0]);
person.style.setProperty("--shirt2",cols[1]);
const head=el("div","head");
head.append(el("div","hair "+hairStyles[seed%hairStyles.length]),
el("div","smile"));
person.append(head,el("div","body"),el("div","arm left"),el("div","arm right"));
const deskTop=el("div","desk-top");
deskTop.append(el("div","monitor"),el("div","keyboard"),el("div","mug"));
scene.append(bubble,person,deskTop,el("div","nameplate",a.id));
return scene}
state.departments.forEach((dept,di)=>{const room=el("div","room");
const cols=palette[di%palette.length];
room.style.setProperty("--wall",cols[2]);
room.style.setProperty("--floor",cols[3]);
room.style.setProperty("--rug",cols[4]);
const heading=el("h3","",dept);
const plant=el("div","plant","🪴");plant.setAttribute("aria-hidden","true");
room.append(heading,plant);
state.agents.filter(a=>a.department===dept).forEach((a,ai)=>{
const desk=el("button","desk");desk.type="button";
desk.title="Select "+a.id;
desk.setAttribute("aria-label","Select "+a.id+" "+a.name+", "+a.status);
desk.onclick=()=>{agentSel.value=a.id;$("prompt").focus()};
const body=el("div");body.append(el("div","name",a.id+" · "+a.name),
el("div","role",a.role||a.name));
if(a.current_task)body.append(el("div","task","Now: #"+a.current_task.id+
" "+a.current_task.prompt));
body.append(el("span","pill "+statusClass(a.status),a.status));
desk.append(personScene(a,cols,di*2+ai+ (a.id.charCodeAt(0)%5)),body);
room.append(desk)});
office.append(room)});
const chat=$("chat");chat.replaceChildren();
if(!state.messages.length)chat.append(el("div","small","No messages yet. Send a prompt to start the team."));
state.messages.slice(-80).forEach(m=>{const d=el("div","msg "+m.role);
d.append(el("div","who",m.role+(m.agent_id?" · "+m.agent_id:"")+
(m.task_id?" · task #"+m.task_id:"")),el("div","",m.text));chat.append(d)});
chat.scrollTop=chat.scrollHeight;
const tasks=$("tasks");tasks.replaceChildren();
if(!state.tasks.length)tasks.append(el("div","small","No tasks yet."));
[...state.tasks].reverse().slice(0,30).forEach(t=>{
const d=el("div","task");
d.append(el("div","name","#"+t.id+" · "+t.agent_id+" · "+t.status),
el("div","",t.prompt),
el("div","meta",(t.pack?"Pack "+t.pack+" · ":"")+
(t.critical?"Critical: "+t.critical_reasons.join(", "):"Automatic")+
(t.provider?" · "+t.provider+" "+t.model:"")+
(t.output_file?" · "+t.output_file:"")));
if(t.action_task)d.append(el("div","meta","Action task"+
(t.files_changed&&t.files_changed.length?" · changed: "+
t.files_changed.join(", "):"")));
if(t.action_log&&t.action_log.length){const det=el("details");
det.append(el("summary","","Action log ("+t.action_log.length+")"));
const ul=el("ul","actionlog");
t.action_log.forEach(entry=>ul.append(el("li","",entry)));
det.append(ul);d.append(det)}
if(t.error)d.append(el("div","meta","Error: "+t.error));
if(t.next_step)d.append(el("div","meta",t.next_step));
if(t.status==="waiting_approval"){const actions=el("div","actions");
const approve=el("button","","Approve");approve.onclick=()=>decide("approve",t.id);
const reject=el("button","danger","Reject");reject.onclick=()=>decide("reject",t.id);
actions.append(approve,reject);d.append(actions)}
tasks.append(d)});
const files=$("files");files.replaceChildren();
if(!state.files.length)files.append(el("div","small","No output files yet. Results are saved here automatically."));
state.files.forEach(f=>{const b=el("button","file");
b.append(el("span","",f.name),el("span","small",f.size+" bytes"));
b.onclick=()=>viewFile(f.name);files.append(b)});
const providers=$("providers");providers.replaceChildren();
state.providers.forEach(p=>{const d=el("div","provider");
d.append(el("span","",p.name),el("span","small",
p.local?"local, no key needed":(p.key_present?"key present":"no key")+
(p.cooling_down?", cooling down":"")));providers.append(d)});
}
async function viewFile(name){selectedFile=name;
try{const data=await api("/api/file?name="+encodeURIComponent(name));
$("fileview").textContent=data.text}
catch(e){$("fileview").textContent="Could not open file: "+e.message}}
async function decide(action,id){
await api("/api/"+action,{method:"POST",headers:{"Content-Type":"application/json"},
body:JSON.stringify({task_id:id})});refresh()}
$("send").onclick=async()=>{const prompt=$("prompt").value.trim();
if(!prompt)return;$("send").disabled=true;
try{await api("/api/prompt",{method:"POST",
headers:{"Content-Type":"application/json"},body:JSON.stringify({
prompt:prompt,agent_id:$("agent").value||null,pack:$("pack").value||null})});
$("prompt").value="";await refresh()}
catch(e){alert(e.message)}finally{$("send").disabled=false}};
refresh();setInterval(refresh,2000);
</script>
</body>
</html>
"""


def make_handler(app):
    class DashboardHandler(BaseHTTPRequestHandler):
        server_version = "AgencySystem/1.0"

        def log_message(self, fmt, *args):
            # Keep logs free of prompts, keys, and request bodies.
            sys.stderr.write("dashboard %s %s\n" % (self.command, self.path))

        def _send_json(self, data, status=200):
            body = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self):
            body = DASHBOARD_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY_BYTES:
                raise ValueError("Request body too large")
            raw = self.rfile.read(length) if length else b"{}"
            data = json.loads(raw.decode("utf-8") or "{}")
            if not isinstance(data, dict):
                raise ValueError("JSON object expected")
            return data

        def do_GET(self):
            parsed = urlparse(self.path)
            try:
                if parsed.path in {"/", "/index.html"}:
                    self._send_html()
                elif parsed.path == "/api/state":
                    self._send_json(app.state())
                elif parsed.path == "/api/files":
                    self._send_json({"files": list_output_files(app.root)})
                elif parsed.path == "/api/file":
                    name = parse_qs(parsed.query).get("name", [""])[0]
                    self._send_json(read_output_file(app.root, name))
                else:
                    self._send_json({"error": "Not found"}, 404)
            except FileNotFoundError:
                self._send_json({"error": "File not found"}, 404)
            except ValueError as exc:
                self._send_json({"error": str(exc)}, 400)
            except Exception as exc:
                self._send_json({"error": str(exc)}, 500)

        def do_POST(self):
            parsed = urlparse(self.path)
            try:
                data = self._read_json()
                if parsed.path == "/api/prompt":
                    # Accept agent/agentId as aliases of agent_id and
                    # pack_id/packId as aliases of pack, so API
                    # clients are not silently auto-assigned P1.
                    task = app.submit_prompt(
                        data.get("prompt", ""),
                        agent_id=(data.get("agent_id")
                                  or data.get("agent")
                                  or data.get("agentId") or None),
                        pack=(data.get("pack")
                              or data.get("pack_id")
                              or data.get("packId") or None))
                    self._send_json({"task": task}, 201)
                elif parsed.path == "/api/approve":
                    task = app.approve_task(int(data.get("task_id")))
                    self._send_json({"task": task})
                elif parsed.path == "/api/reject":
                    task = app.reject_task(int(data.get("task_id")))
                    self._send_json({"task": task})
                else:
                    self._send_json({"error": "Not found"}, 404)
            except (ValueError, TypeError) as exc:
                self._send_json({"error": str(exc)}, 400)
            except Exception as exc:
                self._send_json({"error": str(exc)}, 500)

    return DashboardHandler


def create_server(app, host="127.0.0.1", port=8765):
    server = ThreadingHTTPServer((host, port), make_handler(app))
    server.daemon_threads = True
    return server


def cmd_serve(args, root):
    host = args.host
    if host not in {"127.0.0.1", "localhost", "::1"}:
        print(f"Warning: binding dashboard to {host}, not localhost. "
              "Anyone who can reach this address can submit prompts "
              "that spend your provider quota. There is no login.",
              file=sys.stderr)
    app = DashboardApp(root, workspace=getattr(args, 'workspace', None))
    server = create_server(app, host=host, port=args.port)
    app.start()
    print(f"Agency System dashboard: http://{host}:{args.port}/")
    print(f"Action sandbox workspace: {app.workspace}")
    print("Agents act automatically in the sandbox and run tests. "
          "Critical actions stop for Approve/Reject. "
          "Ctrl+C stops the server.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping dashboard.")
    finally:
        app.stop()
        server.server_close()
    return 0
