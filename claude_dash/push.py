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


def _send(cfg: dict, subscription: dict, body: dict) -> bool:
    """Send one alert. Returns False if the device has unsubscribed."""
    try:
        webpush(subscription, json.dumps(body), vapid_private_key=cfg["push_private_key"],
                vapid_claims={"sub": cfg["push_contact"]}, ttl=3600, timeout=10,
                headers={"urgency": "high"})
    except WebPushException as error:
        status = error.response.status_code if error.response is not None else None
        log.warning("alert not delivered (%s): %s", status, error)
        return status not in (404, 410)
    except Exception as error:
        log.warning("alert not delivered: %s", error)
    return True


async def send_all(cfg: dict, subscriptions: list[dict], body: dict) -> list[dict]:
    """Alert every device. Returns the subscriptions that are still valid."""
    kept = await asyncio.gather(
        *(asyncio.to_thread(_send, cfg, s, body) for s in subscriptions))
    return [s for s, ok in zip(subscriptions, kept) if ok]
