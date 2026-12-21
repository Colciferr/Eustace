"""2.11.0: what the service says about itself. GenAI.mil's gateway (STARK) reports the day's credits, its
per-minute limits and the key's expiry in the headers of every answer, each model's capabilities and credit
weights in its model list, and which limit was met in a 429. Eustace reads all of it; a service that says none
of it changes nothing."""
import http.server
import json
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest import mock

from _harness import ScriptedClient, RecordingApproval, sandbox, text, call, typed, output, owner
import os
from eustace import agent, core, security, service, ui
from test_screen import bare_screen

GENAI = "https://api.genai.mil/v1"
TURN = lambda: [{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}]


class Refusal(Exception):
    """An API failure as the SDK raises it: a status, the parsed body, and the answer with its headers."""
    def __init__(self, status, error=None, headers=None):
        super().__init__(f"Error code: {status}")
        self.status_code = status
        self.body = {"error": error} if error is not None else None
        self.response = NS(headers=headers or {}, text="", url="https://x")


def credits(left, limit=100000, reset=3600, **more):
    return {"x-ratelimit-limit-credits-day": str(limit), "x-ratelimit-remaining-credits-day": str(left),
            "x-ratelimit-reset-credits-day": str(reset), **more}


class Base(unittest.TestCase):
    def setUp(self):
        saved = (core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME, core.models.MODEL, service.limits.LIMIT_WAIT_PAD_SECONDS)
        self.addCleanup(lambda: [setattr(owner(n), n, v) for n, v in
                                 zip(("BACKEND_BASE_URL", "BACKEND_NAME", "MODEL", "LIMIT_WAIT_PAD_SECONDS"), saved)])
        core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME = GENAI, "GenAI.mil"
        service.limits.LIMIT_WAIT_PAD_SECONDS = 0.0


class HeaderTests(Base):
    def test_credits_are_kept_and_said_in_full_and_in_short(self):
        with sandbox():
            self.assertEqual(service.limits.credits_label(), "")                       # nothing said, nothing shown
            service.limits.note_headers(credits(41200))
            self.assertEqual(service.limits.credits_left(), (41200.0, 100000.0, 41))
            self.assertEqual(service.limits.credits_label(short=True), "41% credits left")
            self.assertRegex(service.limits.credits_label(), r"^41\.2k of 100\.0k credits left today \(41%\), starting again at about "
                                                  r"\d{1,2}:\d\d [AP]M")

    def test_what_was_spent_is_the_fall_in_what_is_left(self):
        with sandbox():
            for left in (50000, 48000, 47500, 100000, 99000):   # the fourth answer comes after the day started again
                service.limits.note_headers(credits(left))
            self.assertEqual(service.limits.SERVICE["spent"], 3500)

    def test_a_count_past_its_own_reset_time_is_not_shown(self):
        with sandbox():
            service.limits.note_headers(credits(10, reset=0))
            self.assertIsNone(service.limits.credits_left())
            self.assertEqual(service.limits.credits_label(short=True), "")

    def test_without_the_allowance_the_count_alone_is_shown(self):
        with sandbox():
            service.limits.note_headers({"x-ratelimit-remaining-credits-day": "1500"})
            self.assertEqual(service.limits.credits_label(short=True), "1.5k credits left")
            self.assertEqual(service.limits.credits_label(), "1.5k credits left today")
            self.assertEqual(service.limits.service_notices(), [])                     # no share of the day to warn about

    def test_headers_that_are_not_numbers_are_ignored(self):
        with sandbox():
            for bad in ("", "abc", "-5", "nan", "inf", "1e999", "1e300", "\x1b[2J", "12 34"):
                service.limits.note_headers(credits(bad, limit=bad, reset=bad, **{"x-ratelimit-credits-used": bad}))
            self.assertEqual({k: v for k, v in service.limits.SERVICE.items() if v}, {})
            service.limits.note_headers(credits(5, limit=0))                           # an allowance of nothing: no percentage
            self.assertEqual(service.limits.credits_label(short=True), "5 credits left")

    def test_the_keys_last_week_is_said_and_forgotten_when_the_service_stops_saying_it(self):
        soon = lambda **delta: (datetime.now(timezone.utc) + timedelta(**delta)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with sandbox():
            service.keystatus.API_STATUS.update(state="ok")
            self.assertEqual(service.limits.api_label(), "API key OK")
            service.limits.note_headers({"x-stark-key-expires-at": soon(days=3, hours=1), "x-stark-key-expiring-soon": "true"})
            self.assertEqual(service.limits.api_label(), "API key expires in 3 days")
            service.limits.note_headers({"x-stark-key-expires-at": soon(days=1, hours=1)})
            self.assertEqual(service.limits.api_label(), "API key expires in 1 day")
            service.limits.note_headers({"x-stark-key-expires-at": soon(hours=2)})
            self.assertRegex(service.limits.api_label(), r"^API key expires at \d{1,2}:\d\d [AP]M( tomorrow)?$")
            service.limits.note_headers({"x-stark-key-expires-at": soon(hours=-2)})
            self.assertEqual(service.limits.api_label(), "API key has expired")
            service.limits.note_headers({"x-stark-key-expiring-soon": "TRUE", "x-stark-key-expires-at": "not a date\x1b[2J"})
            self.assertEqual(service.limits.api_label(), "API key has expired")       # a date once given is kept
        with sandbox():
            service.keystatus.API_STATUS.update(state="ok")
            service.limits.note_headers({"x-stark-key-expiring-soon": "TRUE", "x-stark-key-expires-at": "not a date\x1b[2J"})
            self.assertEqual(service.limits.api_label(), "API key expires within a week")
            service.keystatus.API_STATUS.update(state="locked")                           # a locked key is the news then
            self.assertEqual(service.limits.api_label(), "API key locked")
            service.keystatus.API_STATUS.update(state="ok")
            service.limits.note_headers({})                                            # an answer that says nothing about expiry
            self.assertEqual(service.limits.api_label(), "API key expires within a week")

    def test_numbers_no_day_or_calendar_holds_break_nothing(self):
        with sandbox():
            service.keystatus.API_STATUS.update(state="ok")
            service.limits.note_headers(credits(1e15, limit=1e15, reset=1e15, **{"x-stark-key-expires-at": "9999-12-31T23:59:59Z"}))
            self.assertEqual(service.limits.credits_label(), "1000000000000.0k of 1000000000000.0k credits left today (100%)")
            self.assertRegex(service.limits.api_label(), r"^API key expires in \d+ days$")
            service.limits.note_headers({"x-stark-key-expires-at": "0001-01-01T00:00:00Z"})
            self.assertEqual(service.limits.api_label(), "API key has expired")
            self.assertEqual(service.limits.service_notices(), ["Your API key has expired. Renew it on the GenAI.mil site."])
        for seconds in ("1e15", "999999999999", "31536000000"):
            line = service.client._format_api_error(Refusal(429, headers=credits(0, reset=seconds, **{"retry-after": seconds})))
            self.assertRegex(line, r"They start again in \d+ days[.,]")
            self.assertRegex(service.client._format_api_error(Refusal(429, headers={"retry-after": seconds})), r"try again in \d+ days[.,]")
        self.assertEqual(service.limits._span(0), "0 seconds")
        self.assertEqual(service.limits._span(1), "1 second")
        self.assertEqual(service.limits._span(89.2), "90 seconds")
        self.assertEqual(service.limits._span(120), "2 min")
        self.assertEqual(service.limits._span(3599), "1 h")
        self.assertEqual(service.limits._span(3 * 86400), "3 days")

    def test_the_hook_reads_any_answer_and_never_raises(self):
        with sandbox():
            service.limits.note_response(NS(headers=credits(7), status_code=200))
            self.assertEqual(service.limits.credits_left()[0], 7)
            service.limits.note_response(NS(headers={"X-RateLimit-Remaining-Credits-Day": "6"}, status_code=429))   # any case
            self.assertEqual(service.limits.credits_left()[0], 6)
            service.limits.note_response(object())
            service.limits.note_response(NS(headers=None, status_code="x"))


class NoticeTests(Base):
    def test_low_credits_are_said_once_at_each_level_and_again_on_a_new_day(self):
        with sandbox():
            said = []
            for left in (60000, 26000, 25000, 24000, 12000, 10000, 9000, 500, 90000, 20000):
                service.limits.note_headers(credits(left))
                said.append(len(service.limits.service_notices()))
            self.assertEqual(said, [0, 0, 1, 0, 0, 1, 0, 0, 0, 1])
            service.limits.note_headers(credits(9000))
            notice = service.limits.service_notices()[0]
            self.assertIn("9.0k of 100.0k credits left today (9%)", notice)
            self.assertIn("/compact", notice)

    def test_a_first_reading_already_under_both_levels_is_said_once(self):
        with sandbox():
            service.limits.note_headers(credits(3000))
            self.assertEqual(len(service.limits.service_notices()), 1)
            self.assertEqual(service.limits.service_notices(), [])

    def test_the_end_of_a_request_says_what_is_new(self):
        soon = (datetime.now(timezone.utc) + timedelta(days=2, hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with sandbox(client=ScriptedClient([text("Hi.")], [text("Hi.")])):
            service.limits.note_headers(credits(20000, **{"x-stark-key-expires-at": soon}))
            agent.loop.run_agent_turn(TURN())
            first = " ".join(output().split())
            self.assertIn("20.0k of 100.0k credits left today (20%)", first)
            self.assertIn("Your API key expires in 2 days. Renew it on the GenAI.mil site.", first)
            agent.loop.run_agent_turn(TURN())
            self.assertEqual(" ".join(output().split()).count("credits left today"), 1)   # not said again
            self.assertEqual(output().count("Your API key expires"), 1)


class BudgetTests(Base):
    """2.19.0: when the day's credits run low the model is told with the request, so it can plan around the limit
    the user is about to hit. The note is part of the message, so the conversation stays the same bytes."""
    USED = {"x-ratelimit-credits-used": "400"}

    def test_nothing_is_said_while_the_limit_is_far_off_or_unknown(self):
        with sandbox():
            self.assertEqual(service.limits.budget_note(), "")                          # the service has not said
            service.limits.note_headers(credits(60000, **self.USED))
            self.assertEqual(service.limits.budget_note(), "")                          # 60% left: nothing to plan around
            service.limits.note_headers(credits(26000))
            self.assertEqual(service.limits.budget_note(), "")
            service.limits.note_headers(credits(0))
            self.assertEqual(service.limits.budget_note(), "")                          # none left: the refusal says so
            service.limits.note_headers(credits(10, reset=0))
            self.assertEqual(service.limits.budget_note(), "")                          # past its reset: no longer known

    def test_low_credits_are_said_with_the_steps_they_buy_and_when_they_return(self):
        with sandbox():
            service.limits.note_headers(credits(20000, **self.USED))
            said = service.limits.budget_note()
            self.assertTrue(said.startswith("the user has 20% of today's credits left, enough for about 50 more steps "
                                            "the size of the last one, and no more until about "), said)
            self.assertIn("as few steps as you can", said)
            self.assertIn("say what is left", said)
            self.assertNotIn("]", said)                                      # it goes inside a [Note from Eustace: ...]
            service.limits.SERVICE.pop("credits_used")
            self.assertTrue(service.limits.budget_note().startswith("the user has 20% of today's credits left, and no more"))
            service.limits.note_headers({"x-ratelimit-remaining-credits-day": "1500"})  # no allowance said: no percentage
            service.limits.SERVICE.pop("credits_limit", None)
            self.assertEqual(service.limits.budget_note(), "")

    def test_the_request_carries_it_once_and_the_start_of_the_conversation_does_not_change(self):
        client = ScriptedClient([call("list_directory", "{}", id="c1")], [text("Two files.")], [text("Glad to help.")],
                                [text("Done.")])
        with sandbox(client=client), typed():
            security.paths.APPROVAL_HANDLER = RecordingApproval(default=True)
            state = {"messages": [{"role": "system", "content": agent.trim.build_system_prompt()}]}
            system = state["messages"][0]["content"]
            service.limits.note_headers(credits(20000, **self.USED))
            ui.startscreen._submit(state, "what is in this folder?")
            asked = state["messages"][1]
            self.assertTrue(asked["content"].startswith("[Note from Eustace: the user has 20% of today's credits left"))
            self.assertTrue(asked["content"].endswith("]\n\nwhat is in this folder?"))
            self.assertEqual(agent.sessions._typed_request(asked), "what is in this folder?")   # titles, /undo and tool groups see what was typed
            first, second = client.requests[0]["messages"], client.requests[1]["messages"]
            self.assertEqual(first, second[:len(first)])                      # one turn: the same bytes each step
            self.assertEqual(first[0]["content"], system)                     # and never in the instructions
            self.assertNotIn("credits left", system)

            ui.startscreen._submit(state, "thanks")                                      # sent with no tools: nothing to plan
            self.assertEqual(state["messages"][-2]["content"], "thanks")
            self.assertEqual(client.requests[2]["tool_choice"], "none")

            service.limits.note_headers(credits(90000))                                  # a new day
            ui.startscreen._submit(state, "and the folder above?")
            self.assertEqual(state["messages"][-2]["content"], "and the folder above?")
            self.assertEqual(state["messages"][1], asked)                     # what was said stays as it was said


class LimitTests(Base):
    def test_which_limit_a_429_is_about(self):
        hit = lambda **kw: service.limits._limit_hit(Refusal(429, **kw))
        self.assertEqual(hit(), (None, None))
        self.assertEqual(hit(headers={"retry-after": "23"}), ("minute", 23))
        self.assertEqual(hit(error={"retry_after_seconds": 40}), ("minute", 40))
        self.assertEqual(hit(headers={"retry-after": "5"}, error={"retry_after_seconds": 40}), ("minute", 5))
        self.assertEqual(hit(headers={"retry-after": "7200"}), ("long", 7200))
        self.assertEqual(hit(headers={"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"}), (None, None))
        self.assertEqual(hit(headers={"x-ratelimit-remaining-tokens-minute": "0", "x-ratelimit-reset-tokens-minute": "31",
                                      "x-ratelimit-remaining-requests-minute": "9", "x-ratelimit-reset-requests-minute": "55"}),
                         ("minute", 31))
        self.assertEqual(hit(headers=credits(0, reset=57600, **{"retry-after": "57600"})), ("day", 57600))
        self.assertEqual(hit(error={"code": "credit_quota_exhausted", "retry_after_seconds": 600}), ("day", 600))
        self.assertEqual(hit(error={"code": "credit_quota_exhausted"}, headers=credits(120, reset=900)), ("day", 900))
        self.assertEqual(hit(error={"code": None, "type": None}, headers=credits(120, **{"retry-after": "2"})), ("minute", 2))
        self.assertEqual(service.limits._limit_hit(RuntimeError("no answer")), (None, None))

    def test_the_advice_fits_the_limit(self):
        line = lambda **kw: service.client._format_api_error(Refusal(429, **kw))
        day = line(error={"code": "credit_quota_exhausted", "message": "Daily credit quota exhausted"},
                   headers=credits(0, reset=57840))
        self.assertIn("Daily credit quota exhausted", day)
        self.assertRegex(day, r"Today's credits are used up\. They start again in 16 h 4 min, at about \d{1,2}:\d\d [AP]M")
        self.assertIn("unlikely to help", day)
        self.assertNotIn("Switch models with /model", day)
        self.assertIn("Today's credits are used up. They start again within a day.", line(error={"code": "credit_quota_exhausted"}))
        self.assertIn("A per-minute limit was reached. Try again in 23 seconds.", line(headers={"retry-after": "23"}))
        self.assertRegex(line(headers={"retry-after": "7200"}), r"asks you to try again in 2 h, at about \d{1,2}:\d\d [AP]M")
        self.assertIn("Switch models with /model", line())               # a service that says nothing: as before

    def test_a_per_minute_limit_is_waited_out_and_the_request_sent_again(self):
        slow = Refusal(429, headers={"retry-after": "0.2"})
        with sandbox(client=ScriptedClient(slow, [text("Here.")])):
            began = time.monotonic()
            messages = TURN()
            agent.loop.run_agent_turn(messages)
            self.assertGreaterEqual(time.monotonic() - began, 0.2)
            self.assertEqual(messages[-1]["content"], "Here.")
            self.assertNotIn(agent.loop.FAILED_HEADING, output())
            self.assertEqual(len(core.key.client.requests), 2)

    def test_it_is_not_waited_out_for_ever(self):
        slow = Refusal(429, headers={"retry-after": "0.05"})
        with sandbox(client=ScriptedClient(slow, slow, [text("never")])):
            messages = TURN()
            agent.loop.run_agent_turn(messages)
            self.assertEqual(len(core.key.client.requests), 2)
            self.assertIn("A per-minute limit was reached", output())
            self.assertIn("Response failed", messages[-1]["content"])

    def test_used_up_credits_a_long_wait_and_a_bare_429_are_not_retried(self):
        for refusal in (Refusal(429, headers=credits(0, **{"retry-after": "1"})), Refusal(429, headers={"retry-after": "600"}),
                        Refusal(429)):
            with sandbox(client=ScriptedClient(refusal, [text("never")])):
                agent.loop.run_agent_turn(TURN())
                self.assertEqual(len(core.key.client.requests), 1)
                self.assertIn(agent.loop.FAILED_HEADING, output())

    def test_a_reply_that_broke_off_partway_is_not_sent_again(self):
        def partway():
            yield text("Half an ans")
            raise Refusal(429, headers={"retry-after": "0.01"})

        with sandbox(client=ScriptedClient(partway, [text("never")])):
            agent.loop.run_agent_turn(TURN())
            self.assertEqual(len(core.key.client.requests), 1)

    def test_esc_ends_the_wait(self):
        with sandbox(client=ScriptedClient(Refusal(429, headers={"retry-after": "60"}), [text("never")])):
            ui.esc.check_user_abort = mock.Mock(side_effect=[None, None, None, KeyboardInterrupt()])
            began = time.monotonic()
            agent.loop.run_agent_turn(TURN())
            self.assertLess(time.monotonic() - began, 5)
            self.assertIn("Stopped by user", output())
            self.assertEqual(len(core.key.client.requests), 1)


class RefusalTests(Base):
    def test_a_403_about_the_model_is_not_a_locked_key(self):
        scope = Refusal(403, error={"type": "forbidden", "message": "Insufficient scope for requested model"})
        self.assertEqual(service.keystatus._api_state_for(scope), ("ok", ""))
        for other in (Refusal(403), Refusal(403, error={"message": "User agreement required"}),
                      Refusal(401, error={"message": "insufficient scope for requested model"}),
                      Refusal(403, error={"message": "API key locked"})):
            self.assertEqual(service.keystatus._api_state_for(other)[0], "locked")
        with sandbox(client=ScriptedClient(scope)):
            agent.loop.run_agent_turn(TURN())
            self.assertEqual(service.keystatus.API_STATUS["state"], "ok")
            shown = " ".join(output().split())
            self.assertIn("not allowed to use this model", shown)
            self.assertNotIn("lock themselves", shown)

    def test_the_services_unlock_address_is_shown_only_when_it_is_the_services_own(self):
        url = lambda u: service.keystatus._unlock_url(Refusal(403, error={"unlock_url": u}))
        self.assertEqual(url("https://genai.mil/stark/unlock?key=abc"), "https://genai.mil/stark/unlock?key=abc")
        self.assertEqual(url("https://portal.genai.mil/unlock"), "https://portal.genai.mil/unlock")
        for bad in ("http://genai.mil/unlock", "https://genai.mil.example.com/unlock", "https://evilgenai.mil/unlock",
                    "https://example.com/?next=genai.mil", "https://genai.mil/a b", "https://genai.mil/\x1b[2J",
                    "https://user@example.com/genai.mil", "https://user:pw@genai.mil/unlock", "https://genai.mil@example.com/", "javascript:alert(1)", "", None, 7, "https://" + "a" * 400):
            self.assertEqual(url(bad), "", bad)
        core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME = "https://llm.example.org/v1", "llm.example.org"
        self.assertEqual(url("https://genai.mil/unlock"), "")
        self.assertEqual(url("https://llm.example.org/unlock"), "https://llm.example.org/unlock")

    def test_a_locked_key_names_the_address_and_a_later_refusal_without_one_does_not(self):
        locked = Refusal(403, error={"code": "key_locked", "message": "locked", "unlock_url": "https://genai.mil/unlock/1"})
        with sandbox(client=ScriptedClient(locked, Refusal(401))):
            agent.loop.run_agent_turn(TURN())
            self.assertIn("https://genai.mil/unlock/1", "".join(output().split()))
            agent.loop.run_agent_turn(TURN())
            self.assertEqual("".join(output().split()).count("https://genai.mil/unlock/1"), 1)


def model(mid, weights=None, **caps):
    """A model as the SDK hands it over: fields it does not declare arrive in model_extra."""
    extra = {}
    if caps:
        extra["capabilities"] = caps
    if weights:
        extra["credit_weights"] = {"input": weights[0], "output": weights[1]}
    return NS(id=mid, model_extra=extra)


class Listing:
    def __init__(self, *models):
        self.models = NS(list=lambda: NS(data=list(models)))

    def with_options(self, **kwargs):
        return self


class ModelTests(Base):
    def test_capabilities_and_weights_are_kept_from_the_list_the_key_check_already_asks_for(self):
        listing = Listing(model("gemini-4-carbon-withtools", (1, 2), chat=True, tools=True, vision=False),
                          model("gemini-4-argon-withtools", (5, 15), chat=True, tools=True), model("plain"))
        with sandbox(client=listing):
            self.assertEqual(service.keystatus.check_api_key(), ("ok", ""))
            self.assertEqual(service.keystatus.weights_label("gemini-4-carbon-withtools"), "1x in, 2x out")
            self.assertEqual(service.keystatus.weights_label("gemini-4-argon-withtools"), "5x in, 15x out")
            self.assertEqual(service.keystatus.weights_label("plain"), "")
            self.assertIs(core.models.MODEL_INFO["gemini-4-carbon-withtools"]["vision"], False)
            self.assertNotIn("plain", core.models.MODEL_INFO)

    def test_odd_capabilities_and_weights_are_left_out(self):
        odd = [NS(id="a", capabilities="yes", credit_weights=[1, 2]), NS(id="b", capabilities={"tools": "true", "chat": 1}),
               NS(id="c", credit_weights={"input": -1, "output": 2}), NS(id="d", credit_weights={"input": "x"}),
               NS(id="e", credit_weights={"input": 0.5, "output": "3"}), NS(id="f", model_extra=None)]
        with sandbox(client=Listing(*odd)):
            service.keystatus.check_api_key()
            self.assertEqual(core.models.MODEL_INFO, {"e": {"weights": (0.5, 3.0)}})
            self.assertEqual(service.keystatus.weights_label("e"), "0.5x in, 3x out")

    def test_the_model_list_shows_what_each_model_costs(self):
        listing = Listing(model("gemini-4-carbon-withtools", (1, 2), chat=True, tools=True),
                          model("gemini-4-argon-withtools", (5, 15), chat=True, tools=True))
        with sandbox(client=listing):
            with typed(""):
                agent.sessions.select_model_interactive("")
            shown = output()
            self.assertIn("Credits per token", shown)
            self.assertIn("5x in, 15x out", shown)
        with sandbox(client=Listing(model("gemini-4-carbon-withtools"))):   # a service that gives no weights
            with typed(""):
                agent.sessions.select_model_interactive("")
            self.assertNotIn("Credits per token", output())

    def test_what_the_service_says_a_model_is_for_decides_where_the_name_is_silent(self):
        listing = Listing(model("gemini-4-neon", chat=True, tools=True), model("gemini-4-neon-withtools", chat=True, tools=True),
                          model("vector-9", chat=False, embeddings=True), model("picture-maker", chat=False),
                          model("imagen-chat", chat=True, tools=True), model("solo", chat=True, tools=True),
                          model("solo-plain", chat=True, tools=False), model("text-embedding-9"), model("unsaid"))
        with sandbox(client=listing):
            live = [m[0] for m in service.keystatus._live_models()]
            self.assertEqual(live, ["gemini-4-neon-withtools", "imagen-chat", "solo", "solo-plain", "unsaid"])
            self.assertTrue(core.models.is_chat_only("gemini-4-neon"))        # the plain name of a pair, whatever is said of it
            self.assertFalse(core.models.is_chat_only("gemini-4-neon-withtools"))
            self.assertFalse(core.models.is_chat_only("solo"))                # no pair, and the service says it has tools
            self.assertTrue(core.models.is_chat_only("solo-plain"))
            self.assertTrue(core.models.is_chat_only("unsaid"))               # GenAI.mil, and nothing said: as before
            self.assertIn("pick one ending in -withtools", core.models.chat_only_warning("unsaid"))
            core.backend.BACKEND_BASE_URL = "https://llm.example.org/v1"       # another service: only its own word counts
            self.assertFalse(core.models.is_chat_only("unsaid"))
            self.assertFalse(core.models.is_chat_only("gemini-4-neon"))
            self.assertTrue(core.models.is_chat_only("solo-plain"))
            self.assertIn("without tools", core.models.chat_only_warning("solo-plain"))
            self.assertNotIn("-withtools", core.models.chat_only_warning("solo-plain"))


class ShownTests(Base):
    def test_cost_status_and_key_say_what_the_service_said(self):
        with sandbox(client=Listing(model(core.models.MODEL, (1, 2), chat=True, tools=True))):
            state = {"messages": TURN()}
            ui.commands._cmd_cost(state, "")
            self.assertNotIn("credits", output())                       # a service that says nothing: as before
            ui.commands._cmd_status(state, "")
            self.assertNotIn("Credits:", output())
        with sandbox(client=Listing(model(core.models.MODEL, (1, 2), chat=True, tools=True))):
            for left in (41200, 40000):
                service.limits.note_headers(credits(left, **{"x-ratelimit-credits-used": "310", "x-ratelimit-limit-tokens-minute": "200000",
                                                  "x-ratelimit-limit-requests-minute": "60"}))
            ui.commands._cmd_key({}, "")
            ui.commands._cmd_cost(state, "")
            ui.commands._cmd_status(state, "")
            shown = " ".join(output().split())
            self.assertEqual(shown.count("40.0k of 100.0k credits left today (40%)"), 3)
            self.assertIn("used about 1.2k credits since Eustace started", shown)
            self.assertIn("priced its last answer at 310 credits", shown)
            self.assertIn("1x in, 2x out", shown)
            self.assertIn("Per-minute limits: 200.0k tokens and 60 requests.", shown)

    def test_the_top_row_shows_the_credits_and_the_keys_last_week(self):
        with sandbox(), bare_screen() as screen:
            service.keystatus.API_STATUS.update(state="ok")
            screen._size = lambda: NS(columns=160, rows=40)
            bar = lambda: screen._bar_text()
            self.assertNotIn("credits", "".join(t for _, t in bar()))
            for left, style in ((41200, "class:bar"), (20000, "class:warn"), (9000, "class:bad")):
                service.limits.note_headers(credits(left))
                part = [(s, t) for s, t in bar() if "credits left" in t]
                self.assertEqual(part, [(style, f"{left // 1000}% credits left")])
            service.limits.note_headers({"x-stark-key-expiring-soon": "true"})
            self.assertIn(("class:warn", "● API key expires within a week"), bar())
            screen._size = lambda: NS(columns=52, rows=40)             # narrow: the key's state outlasts the credits
            narrow = "".join(t for _, t in bar())
            self.assertIn("API key expires", narrow)
            self.assertNotIn("credits", narrow)


class Stark(http.server.BaseHTTPRequestHandler):
    """A stand-in for the gateway on this machine, so the real client is what is tested."""
    protocol_version = "HTTP/1.1"
    script: list = []
    seen: list = []

    def log_message(self, *args):
        pass

    def _send(self, status, headers, body, kind="application/json"):
        self.send_response(status)
        for k, v in {"Content-Type": kind, "Content-Length": str(len(body)), **headers}.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        type(self).seen.append(self.path)
        data = [{"id": "gemini-4-carbon-withtools", "object": "model", "created": 1, "owned_by": "stark-proxy", "lane": "standard",
                 "pool": "default", "credit_weights": {"input": 1, "output": 2},
                 "capabilities": {"chat": True, "embeddings": False, "streaming": True, "structured_output": False,
                                  "tools": True, "vision": False}}]
        self._send(200, {"X-Stark-Key-Expiring-Soon": "true", "X-Stark-Key-Expires-At": "2099-01-01T00:00:00Z"},
                   json.dumps({"object": "list", "data": data}).encode())

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        type(self).seen.append(self.path)
        status, headers, body = type(self).script.pop(0)
        if status == 200:
            chunk = {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": "m",
                     "choices": [{"index": 0, "delta": {"role": "assistant", "content": body}, "finish_reason": None}]}
            self._send(200, headers, f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode(), "text/event-stream")
        else:
            self._send(status, headers, json.dumps(body).encode())


class RealClientTests(Base):
    """The whole path with nothing stood in for but the service: Eustace's own client, the hook on it, a streamed
    reply, and its error types."""

    def setUp(self):
        super().setUp()
        Stark.script, Stark.seen = [], []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Stark)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        saved = (core.key.client, dict(os.environ))
        self.addCleanup(lambda: (setattr(core.key, "client", saved[0]), os.environ.clear(), os.environ.update(saved[1])))
        os.environ[core.backend.API_KEY_ENV] = "TEST_" + "k" * 64
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            os.environ.pop(name, None)
        os.environ["NO_PROXY"] = "127.0.0.1"

    def connect(self):
        core.backend.BACKEND_BASE_URL = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        service.client._init_client()
        self.addCleanup(core.key.client.close)
        core.backend.BACKEND_NAME = "GenAI.mil"

    def test_headers_models_and_limits_through_the_real_client(self):
        with sandbox():
            self.connect()
            self.assertEqual(service.keystatus.check_api_key(), ("ok", ""))
            self.assertEqual(service.keystatus.weights_label("gemini-4-carbon-withtools"), "1x in, 2x out")
            self.assertIs(core.models.MODEL_INFO["gemini-4-carbon-withtools"]["tools"], True)
            service.keystatus.API_STATUS.update(state="ok")
            self.assertRegex(service.limits.api_label(), r"^API key expires in \d+ days$")

            Stark.script = [(200, credits(41200), "Hello.")]
            messages = TURN()
            agent.loop.run_agent_turn(messages)
            self.assertEqual(messages[-1]["content"], "Hello.")
            self.assertEqual(service.limits.credits_label(short=True), "41% credits left")
            self.assertRegex(service.limits.api_label(), r"^API key expires in \d+ days$")   # still said after an answer without it

            # a per-minute limit the client does not wait out by itself (the wait is in the body): Eustace does
            minute = (429, {}, {"error": {"type": "rate_limited", "message": "Slow down", "retry_after_seconds": 0}})
            Stark.script = [minute, minute, (200, credits(41000), "After the wait.")]   # the client asks twice by itself
            messages = TURN()
            agent.loop.run_agent_turn(messages)
            self.assertEqual(messages[-1]["content"], "After the wait.")
            self.assertEqual(service.limits.SERVICE["spent"], 200)

            used_up = (429, credits(0, reset=57840, **{"Retry-After": "57840"}),
                       {"error": {"type": "rate_limited", "code": "credit_quota_exhausted", "message": "Daily credits exhausted",
                                  "retry_after_seconds": 57840}})
            Stark.script = [used_up]
            before = len(Stark.seen)
            agent.loop.run_agent_turn(TURN())
            self.assertEqual(len(Stark.seen) - before, 1)              # asked once: neither the client nor Eustace again
            shown = " ".join(output().split())
            self.assertIn("Today's credits are used up", shown)
            self.assertIn("They start again in 16 h 4 min, at about", shown)
            self.assertEqual(service.limits.credits_label(short=True), "0% credits left")
            self.assertNotIn("/compact", shown)                        # the refusal said it; no second notice

            locked = (403, {}, {"email": None, "error": {"type": "forbidden", "code": "key_locked", "message": "Key locked",
                                                         "unlock_url": "https://127.0.0.1/unlock/9"}})
            Stark.script = [locked]
            agent.loop.run_agent_turn(TURN())
            self.assertEqual(service.keystatus.API_STATUS["state"], "locked")
            self.assertIn("https://127.0.0.1/unlock/9", "".join(output().split()))

    def test_a_busy_service_is_waited_out_through_the_real_client(self):
        """3.6.0. The public Gemini API's own 503, body and all (a list holding the error). The client asks twice
        by itself half a second apart; Eustace then waits where the user can see it and asks again."""
        high_demand = (503, {}, [{"error": {"code": 503, "status": "UNAVAILABLE", "message":
                       "This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later."}}])
        with sandbox():
            self.connect()
            service.limits.BUSY_WAITS_SECONDS = (0.05, 0.05)
            Stark.script = [high_demand] * 3 + [(200, {}, "After the rush.")]
            messages = TURN()
            agent.loop.run_agent_turn(messages)
            self.assertEqual(messages[-1]["content"], "After the rush.")
            self.assertEqual(len([p for p in Stark.seen if p.endswith("/chat/completions")]), 4)
            self.assertIn("GenAI.mil is busy. Asking again in 1 second (try 2 of 3)", " ".join(output().split()))
            self.assertEqual(service.keystatus.API_STATUS["state"], "ok")

            Stark.script, before = [high_demand] * 6, len(Stark.seen)
            messages = TURN()
            agent.loop.run_agent_turn(messages)
            self.assertEqual(len(Stark.seen) - before, 6)                      # three tries, two requests each, and no more
            shown = " ".join(output().split())
            self.assertIn("Eustace asked 3 times and none got through", shown)
            self.assertIn("API error 503 | This model is currently experiencing high demand", messages[-1]["content"])


if __name__ == "__main__":
    unittest.main()
