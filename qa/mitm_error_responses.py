"""
mitmproxy addon: inject common error responses to exercise cxoneflow's
recovery code paths.

Purpose
-------
CxOneFlow talks to SCMs and other services that fail in predictable ways
(rate limiting, transient server errors, etc.).  This addon sits between
cxoneflow and those services and fabricates the response conditions needed
to drive cxoneflow's retry / back-off / recovery logic on demand, so those
paths can be tested without having to provoke a real service into failing.

Inventory
---------
Addon classes (registered in ``addons`` at the bottom of the file):
  - AzureRateLimiter
      Simulates Azure DevOps rate limiting.  Only requests whose URL starts
      with https://dev.azure.com are affected (URL_PREFIX); every 3rd
      matching request (EVERY_N) receives an empty-body HTTP 429.
      Methods:
        - build_headers(flow): builds the 429 headers -- the x-ratelimit-*
          family (limit, remaining, used, reset, resource, delay, cost);
          x-ratelimit-reset is always present (epoch seconds, 30s ahead);
          retry-after is omitted 50% of the time, otherwise randomly either
          delay-seconds ("30") or an IMF-fixdate-style date in US Central
          time (CST/CDT), 30 seconds ahead.
        - request(flow): counts matching requests and short-circuits every
          Nth with the 429 response.

  - IncompletePolicyEvaluation
      Simulates a policy evaluation that has not finished.  Requests whose
      URL contains POLICY_EVAL_PATH (/api/policy_management_service_uri/evaluation)
      are counted; every 5th matching request (POLICY_EVAL_EVERY_N)
      receives a fake HTTP 200 JSON response:
          {"status": "NONE"|"EVALUATING", "breakBuild": false, "policies": null}
      The status is chosen at random per response.  Other matching requests
      pass through to the real service.
      Methods:
        - build_body(): builds the JSON body with a random status.
        - request(flow): counts matching requests and short-circuits
          every Nth one with the fake response.

Module constants / helpers:
  - US_CENTRAL: ZoneInfo for America/Chicago (HTTP-date variant of retry-after)
  - DAYS, MONTHS: locale-independent names for HTTP-date formatting
  - RETRY_AFTER_SECONDS (30): delay advertised in the 429 headers
  - URL_PREFIX: URL prefix selecting which requests are affected
  - EVERY_N (3): inject an error on every Nth matching request
  - POLICY_EVAL_PATH: URL path fragment selecting policy evaluation calls
  - POLICY_EVAL_EVERY_N (5): fake every Nth matching policy evaluation call
  - POLICY_EVAL_STATUSES: the incomplete statuses chosen from at random

Run with:
    mitmproxy -s mitm_error_responses.py
    mitmdump  -s mitm_error_responses.py
"""

import json
import random
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from mitmproxy import http, ctx

US_CENTRAL = ZoneInfo("America/Chicago")
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)
RETRY_AFTER_SECONDS = 30
URL_PREFIX = "https://dev.azure.com"
EVERY_N = 3
POLICY_EVAL_PATH = "/api/policy_management_service_uri/evaluation"
POLICY_EVAL_EVERY_N = 3
POLICY_EVAL_STATUSES = ("NONE", "EVALUATING")


class AzureRateLimiter:
    def __init__(self):
        self.count = 0  # matching requests seen so far

    def build_headers(self, flow: http.HTTPFlow) -> dict:
        """Return the headers for the 429 response.

        x-ratelimit-reset is always present: the unix epoch timestamp
        (seconds) 30 seconds in the future.

        retry-after is randomly omitted (50%). When present it is randomly
        either:
          - the integer 30 (delay-seconds form), or
          - an IMF-fixdate-style date in US Central time for 30 seconds
            from now.
        """
        headers = {
            "x-ratelimit-limit": "100",
            "x-ratelimit-remaining": "0",
            "x-ratelimit-used": "100",
            "x-ratelimit-reset": str(int(time.time()) + RETRY_AFTER_SECONDS),
            "x-ratelimit-resource": "foo",
            "x-ratelimit-delay": "30",
            "x-ratelimit-cost": "1",
        }

        if random.choice((True, False)):  # include retry-after?
            if random.choice((True, False)):
                headers["retry-after"] = str(RETRY_AFTER_SECONDS)
            else:
                # IMF-fixdate layout, but expressed in US Central time
                # (zone abbreviation is CST or CDT depending on DST).
                # Day/month names are hardcoded to stay locale-independent.
                future = datetime.now(US_CENTRAL) + timedelta(
                    seconds=RETRY_AFTER_SECONDS
                )
                headers["retry-after"] = (
                    f"{DAYS[future.weekday()]}, {future:%d} {MONTHS[future.month - 1]} "
                    f"{future:%Y %H:%M:%S} {future.tzname()}"
                )

        return headers

    def request(self, flow: http.HTTPFlow) -> None:
        if not flow.request.pretty_url.startswith(URL_PREFIX):
            return

        self.count += 1
        if self.count % EVERY_N != 0:
            return

        ctx.log.info(
            f"[mitm_error_responses] Returning 429 for request #{self.count}: {flow.request.pretty_url}"
        )
        flow.response = http.Response.make(
            429,
            b"",
            self.build_headers(flow),
        )


class IncompletePolicyEvaluation:
    def __init__(self):
        self.count = 0  # matching requests seen so far

    def build_body(self) -> bytes:
        """Return a policy evaluation body that is not yet complete."""
        return json.dumps(
            {
                "status": random.choice(POLICY_EVAL_STATUSES),
                "breakBuild": False,
                "policies": None,
            }
        ).encode()

    def request(self, flow: http.HTTPFlow) -> None:
        if POLICY_EVAL_PATH not in flow.request.pretty_url:
            return

        self.count += 1
        if self.count % POLICY_EVAL_EVERY_N != 0:
            return

        ctx.log.info(
            f"[mitm_error_responses] Returning incomplete policy evaluation for request #{self.count}: {flow.request.pretty_url}"
        )
        flow.response = http.Response.make(
            200,
            self.build_body(),
            {"content-type": "application/json"},
        )


addons = [AzureRateLimiter(), IncompletePolicyEvaluation()]
