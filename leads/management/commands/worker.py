"""The second program beside the web server: chat messages, reminders, retries, Meta checks and the daily summary."""
import logging
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from connections import inbound, meta
from connections.catalog import BY_KEY, missing
from connections.models import Connection
from leads import alerts

log = logging.getLogger("leads.worker")


def meta_is_on():
    connection = Connection.get("meta")
    return connection if connection.enabled and not missing(connection, BY_KEY["meta"]) else None


def check_meta_leads():
    connection = meta_is_on()
    if connection:
        try:
            inbound.catch_up_meta()
            connection.ok()
        except meta.GraphError as error:
            connection.failed(error)


def check_meta_ads():
    connection = meta_is_on()
    if connection and connection.config.get("ad_account_id"):
        try:
            meta.sync_ads(days=14)
        except meta.GraphError as error:
            connection.failed(error)


# (seconds between runs, job)
JOBS = [
    (5, alerts.send_chat_messages),
    (20, inbound.retry_waiting),
    (60, alerts.send_reminders),
    (60, alerts.send_daily_summary),
    (5 * 60, check_meta_leads),
    (30 * 60, check_meta_ads),
    (6 * 3600, inbound.forget_old),
]


class Command(BaseCommand):
    help = "Runs the background jobs until it is stopped."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Run every job one time and stop")

    def handle(self, once=False, **options):
        next_run = {job: 0.0 for _, job in JOBS}
        self.stdout.write("Worker started. Press Ctrl+C to stop.")
        while True:
            close_old_connections()
            for seconds, job in JOBS:
                if time.monotonic() >= next_run[job]:
                    try:
                        job()
                    except Exception:  # one broken job must not stop the others
                        log.exception("%s failed", job.__name__)
                    next_run[job] = time.monotonic() + seconds
            if once:
                return
            try:
                time.sleep(2)
            except KeyboardInterrupt:
                self.stdout.write("Worker stopped.")
                return
