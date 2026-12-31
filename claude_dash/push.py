"""Phone and desktop alerts, using the browser's standard Web Push."""
import asyncio
import json
import logging
import time

from pywebpush import WebPushException, webpush

log = logging.getLogger("claude-dash")

# Only the project name and status ever leave this machine, never code or prompts.
MESSAGES = {
    "permission": "Needs your permission",
    "question": "Has a question for you",
    "decision": "Waiting for your decision",
    "finished": "Finished in {took}",
    "failed": "Stopped with an error",
    "quiet": "No activity for a while, may be stuck",
    "test": "Alerts are working",
}


def message(run: dict, kind: str) -> dict:
    seconds = int((run.get("turn_ended") or time.time()) - run["turn_started"])
    took = f"{seconds} sec" if seconds < 60 else f"{seconds // 60} min"
    return {"title": run["project"], "body": MESSAGES[kind].format(took=took),
            "run": run["id"]}


def took(seconds: float) -> str:
    seconds = int(seconds)
    return (f"{seconds} sec" if seconds < 60 else f"{seconds // 60} min" if seconds < 3600
            else f"{seconds // 3600} h {seconds % 3600 // 60} min")


def work_message(kind: str, name: str, failed: bool, seconds: float, run: str = "", job: str = "") -> dict:
    """Background work has ended: a Kubernetes job or a command an agent left running. The title says
    which, and "work" lets the device show it apart from an agent's own alerts."""
    return {"title": f"{kind} · {name}", "body": f"{'Failed' if failed else 'Finished'} after {took(seconds)}",
            "run": run, "work": job or name}


GONE = "This device is no longer signed up for alerts"


def send(cfg: dict, subscription: dict, body: dict) -> str:
    """Send one alert. Returns "" if it was accepted, or else what went wrong."""
    try:
        webpush(subscription, json.dumps(body), vapid_private_key=cfg["push_private_key"],
                vapid_claims={"sub": cfg["push_contact"]}, ttl=3600, timeout=10,
                headers={"urgency": "high"})
    except WebPushException as error:
        status = error.response.status_code if error.response is not None else None
        log.warning("alert not delivered (%s): %s", status, error)
        return GONE if status in (404, 410) else f"The alert service refused it ({status or 'no answer'})"
    except Exception as error:
        log.warning("alert not delivered: %s", error)
        return "This machine could not reach the alert service"
    return ""


async def send_all(cfg: dict, subscriptions: list[dict], body: dict) -> list[dict]:
    """Alert every device. Returns the subscriptions that are still valid."""
    problems = await asyncio.gather(
        *(asyncio.to_thread(send, cfg, s, body) for s in subscriptions))
    return [s for s, problem in zip(subscriptions, problems) if problem != GONE]
