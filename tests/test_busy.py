"""3.6.0: a service too busy to answer. A 5xx (the public Gemini API's "This model is currently experiencing high
demand") used to cost the user their request after one unseen retry half a second later. Now Eustace asks again
a few times with growing waits that show on the status line and that ESC ends. In dev mode, and nowhere else, a
model that stays busy or over its quota is left for another flash model for the rest of the session."""
import os
import time
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from _harness import ScriptedClient, sandbox, text, output
from eustace import agent, core, service, ui

TURN = lambda: [{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}]
HIGH_DEMAND = "This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later."
CHOSEN = "gemini-3.1-flash-lite"


class Refusal(Exception):
    def __init__(self, status, error=None, headers=None, body=None):
        super().__init__(f"Error code: {status}")
        self.status_code = status
        self.body = body if body is not None else {"error": error} if error is not None else None
        self.response = NS(headers=headers or {}, text="", url="https://x")


def busy(status=503, **kw):
    # the public API's own shape: a list holding the error
    return Refusal(status, body=[{"error": {"code": status, "message": HIGH_DEMAND, "status": "UNAVAILABLE"}}], **kw)


class ListingClient(ScriptedClient):
    """A scripted client that also has a model list, as the real one does."""
    def __init__(self, *rounds, listed=()):
        super().__init__(*rounds)
        self.listed, self.lists = listed, 0
        self.models = NS(list=self._list)

    def with_options(self, **kw):
        return self

    def _list(self):
        self.lists += 1
        if isinstance(self.listed, BaseException):
            raise self.listed
        return NS(data=[NS(id=m, model_extra={}) for m in self.listed])


class Base(unittest.TestCase):
    dev = False

    def setUp(self):
        saved = (core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME, core.models.MODEL, core.env.DEV_MODE, dict(os.environ))
        self.addCleanup(lambda: (setattr(core.backend, "BACKEND_BASE_URL", saved[0]), setattr(core.backend, "BACKEND_NAME", saved[1]),
                                 setattr(core.models, "MODEL", saved[2]), setattr(core.env, "DEV_MODE", saved[3]),
                                 os.environ.clear(), os.environ.update(saved[4])))
        os.environ.pop(service.limits.DEV_FALLBACK_ENV, None)
        core.env.DEV_MODE = self.dev
        if self.dev:
            core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME = "https://generativelanguage.googleapis.com/v1beta/openai/", "Gemini API (DEV)"
            core.models.MODEL = CHOSEN
        else:
            core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME = "https://api.genai.mil/v1", "GenAI.mil"
            core.models.MODEL = "gemini-4-carbon-withtools"

    def run_turn(self, client, waits=(0.01, 0.01), messages=None):
        """One request against the scripted service inside a sandbox, with these waits. Returns (the conversation,
        what was shown, the models asked in order, the model in use afterwards, what config.json keeps)."""
        with sandbox(client=client):
            service.limits.BUSY_WAITS_SECONDS = service.limits.DEV_BUSY_WAITS_SECONDS = waits
            core.config._update_config(model=core.models.MODEL)
            messages = messages or TURN()
            agent.loop.run_agent_turn(messages)
            return (messages, " ".join(output().split()), [r["model"] for r in client.requests], core.models.MODEL,
                    core.config._read_config().get("model"))


class WaitTests(Base):
    def test_a_busy_service_is_asked_again_and_the_user_keeps_their_request(self):
        for status in (500, 502, 503, 504, 529):
            client = ScriptedClient(busy(status), busy(status), [text("Sorted.")])
            messages, shown, models, _, _ = self.run_turn(client)
            self.assertEqual(messages[-1]["content"], "Sorted.")
            self.assertEqual(len(models), 3)
            self.assertNotIn(agent.loop.FAILED_HEADING, shown)
            self.assertIn("GenAI.mil is busy. Asking again in 1 second (try 2 of 3)", shown)
            self.assertIn("(try 3 of 3)", shown)
            self.assertIn("press ESC or Ctrl+C to stop", shown)

    def test_the_waits_grow_and_are_really_waited(self):
        client = ScriptedClient(busy(), busy(), [text("Here.")])
        began = time.monotonic()
        self.run_turn(client, waits=(0.15, 0.3))
        self.assertGreaterEqual(time.monotonic() - began, 0.45)
        self.assertEqual(service.limits.BUSY_WAITS_SECONDS, tuple(sorted(service.limits.BUSY_WAITS_SECONDS)))
        self.assertLessEqual(sum(service.limits.BUSY_WAITS_SECONDS), 45)       # the whole of it is under a minute
        self.assertLess(sum(service.limits.DEV_BUSY_WAITS_SECONDS), sum(service.limits.BUSY_WAITS_SECONDS))

    def test_it_gives_up_after_the_last_wait_and_says_how_often_it_asked(self):
        client = ScriptedClient(busy(), busy(), busy(), [text("never")])
        messages, shown, models, model, _ = self.run_turn(client)
        self.assertEqual(len(models), 3)
        self.assertIn(agent.loop.FAILED_HEADING, shown)
        self.assertIn("GenAI.mil is having trouble of its own right now. Eustace asked 3 times and none got through. "
                      "Wait a few minutes, then send your request again.", shown)
        self.assertIn("API error 503 | This model is currently experiencing high demand", messages[-1]["content"])
        self.assertEqual(set(models), {"gemini-4-carbon-withtools"})
        self.assertEqual(model, "gemini-4-carbon-withtools")

    def test_with_no_waits_set_a_failure_is_told_as_before(self):
        messages, shown, models, _, _ = self.run_turn(ScriptedClient(busy(), [text("never")]), waits=())
        self.assertEqual(len(models), 1)
        self.assertIn("having trouble of its own right now. Wait a minute, then send your request again.", shown)

    def test_a_refusal_of_the_request_itself_is_not_asked_again(self):
        for refusal in (Refusal(400, {"message": "bad request"}), Refusal(401), Refusal(403), Refusal(404), Refusal(422),
                        Refusal(429), RuntimeError("a fault of Eustace's own"), service.client.APIConnectionError("offline"),
                        service.client.APITimeoutError("slow"), Refusal(400, {"message": "the model is overloaded, try again later"})):
            client = ScriptedClient(refusal, [text("never")], [text("never")])
            with mock.patch.object(agent.cost, "_usage_option", return_value=True):   # no second ask about token counts
                _, shown, models, _, _ = self.run_turn(client)
            self.assertEqual(len(models), 1, refusal)
            self.assertNotIn("is busy", shown)

    def test_a_reply_that_broke_off_partway_is_not_sent_again(self):
        def partway():
            yield text("Half an ans")
            raise busy()

        _, shown, models, _, _ = self.run_turn(ScriptedClient(partway, [text("never")]))
        self.assertEqual(len(models), 1)
        self.assertIn("Half an ans", shown)

    def test_busy_said_inside_a_reply_that_had_not_begun_counts(self):
        inside = lambda: service.client.APIStatusError("overloaded", body={"error": {"code": 503, "message": HIGH_DEMAND, "status": "UNAVAILABLE"}})
        messages, _, models, _, _ = self.run_turn(ScriptedClient(inside(), inside(), [text("Here.")]))
        self.assertEqual((messages[-1]["content"], len(models)), ("Here.", 3))
        self.assertTrue(service.limits._busy(service.client.APIStatusError("x", body={"error": {"message": "The model is overloaded."}})))
        self.assertFalse(service.limits._busy(service.client.APIStatusError("x", body={"error": {"message": "Blocked by safety settings"}})))
        self.assertFalse(service.limits._busy(service.client.APIStatusError("x", body={"error": {"code": "nan", "message": None}})))
        self.assertFalse(service.limits._busy(ValueError("unavailable, try again later")))

    def test_esc_ends_the_wait_and_the_request(self):
        client = ScriptedClient(busy(), [text("never")])
        with sandbox(client=client):
            service.limits.BUSY_WAITS_SECONDS = (60.0,)
            ui.esc.check_user_abort = mock.Mock(side_effect=[None, None, None, KeyboardInterrupt()])
            began = time.monotonic()
            messages = TURN()
            agent.loop.run_agent_turn(messages)
            self.assertLess(time.monotonic() - began, 5)
            self.assertIn("Stopped by user", output())
            self.assertEqual(len(client.requests), 1)
            self.assertIn("interrupted by the user", messages[-1]["content"])

    def test_a_wait_the_service_names_is_kept_and_a_long_one_is_not_waited(self):
        wait = lambda headers, waited=0: service.limits._busy_wait(busy(headers=headers), waited)
        with mock.patch.object(service.limits, "BUSY_WAITS_SECONDS", (2.0, 4.0)):
            self.assertEqual(wait({}), 2.0)
            self.assertEqual(wait({}, 1), 4.0)
            self.assertIsNone(wait({}, 2))
            self.assertEqual(wait({"retry-after": "30"}), 30.0)
            self.assertEqual(wait({"Retry-After": "1"}), 2.0)                  # never sooner than Eustace's own wait
            self.assertIsNone(wait({"retry-after": "600"}))                    # told to stay away: the user decides
            for junk in ("soon", "-5", "nan", "inf", "1e99", "Wed, 21 Oct 2026 07:28:00 GMT", ""):
                self.assertEqual(wait({"retry-after": junk}), 2.0, junk)
            self.assertIsNone(service.limits._busy_wait(Refusal(404), 0))
        _, _, models, _, _ = self.run_turn(ScriptedClient(busy(headers={"retry-after": "600"}), [text("never")]))
        self.assertEqual(len(models), 1)

    def test_each_wait_leaves_the_services_own_words_with_the_details(self):
        with mock.patch.object(ui.view, "_detail") as detail:
            self.run_turn(ScriptedClient(busy(), [text("Here.")]))
        self.assertTrue(any("API error 503 | This model is currently experiencing high demand" in c.args[0] for c in detail.call_args_list))

    def test_a_busy_answer_does_not_settle_whether_the_model_sends_token_counts(self):
        client = ScriptedClient(busy(), [text("Here.")])
        with sandbox(client=client):
            service.limits.BUSY_WAITS_SECONDS = (0.01,)
            agent.loop.run_agent_turn(TURN())
            # the second request is the same ask again, not the one sent without the ask for counts (which, had
            # it got through, would have been taken as proof that the model refuses the ask)
            self.assertEqual([("stream_options" in r) for r in client.requests], [True, True])
        client = ScriptedClient(busy(), [text("never")])      # and with no waits: no second request slips out
        with sandbox(client=client):
            agent.loop.run_agent_turn(TURN())
            self.assertEqual(len(client.requests), 1)

    def test_a_per_minute_limit_then_a_busy_service_are_both_waited_out(self):
        slow = Refusal(429, headers={"retry-after": "0.01"})
        messages, _, models, _, _ = self.run_turn(ScriptedClient(slow, busy(), busy(), [text("Here.")]))
        self.assertEqual((messages[-1]["content"], len(models)), ("Here.", 4))
        _, shown, models, _, _ = self.run_turn(ScriptedClient(slow, busy(), slow, [text("never")]))
        self.assertEqual(len(models), 3)                                       # one limit wait a request, as before
        self.assertIn("A per-minute limit was reached", shown)

    def test_the_public_apis_own_wait_is_read(self):
        delay = lambda d: service.limits._retry_delay({"details": d})
        info = lambda v: [{"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": []},
                          {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": v}]
        self.assertEqual(delay(info("23s")), 23)
        self.assertEqual(delay(info("0.5s")), 0.5)
        for junk in (info("soon"), info("-3s"), info("nans"), info("infs"), info(23), info(None), info("s"), "23s", None, [None, 4], {"retryDelay": "2s"}):
            self.assertIsNone(delay(junk), junk)
        quota = Refusal(429, body=[{"error": {"code": 429, "message": "Quota exceeded", "status": "RESOURCE_EXHAUSTED", "details": info("31s")}}])
        self.assertEqual(service.limits._limit_hit(quota), ("minute", 31))
        self.assertEqual(service.limits._limit_hit(Refusal(429, error={"details": info("900s")})), ("long", 900))


class NeverElsewhereTests(Base):
    """On any service but dev mode's, Eustace answers with the model the user chose or not at all."""

    def test_no_other_model_is_asked_whatever_fails_and_whatever_the_setting_says(self):
        os.environ[service.limits.DEV_FALLBACK_ENV] = "gemini-3.8-flash,gemini-4-argon-withtools"
        for failure in (busy(), busy(529), Refusal(429), Refusal(429, headers={"retry-after": "0.01"})):
            client = ListingClient(failure, failure, failure, failure, [text("never")], listed=["gemini-3.8-flash", "gemini-4-hydrogen-withtools"])
            _, shown, models, model, kept = self.run_turn(client)
            self.assertEqual(set(models), {"gemini-4-carbon-withtools"}, failure)
            self.assertEqual((model, kept), ("gemini-4-carbon-withtools", "gemini-4-carbon-withtools"))
            self.assertEqual(client.lists, 0)                                  # the model list is not even read
            self.assertNotIn("switched", shown)
            self.assertNotIn("is using", shown)
        self.assertEqual(service.limits.dev_fallback_models("gemini-4-carbon-withtools", ["gemini-3.8-flash"]), [])

    def test_the_only_way_to_another_model_is_through_the_dev_mode_check(self):
        with mock.patch.object(service.limits, "dev_fallback_models", side_effect=AssertionError("asked for another model")):
            self.run_turn(ScriptedClient(busy(), busy(), busy()))


class DevTests(Base):
    dev = True
    LISTED = ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-2.5-flash-lite",
              "gemini-4-argon", "gemini-3-flash-preview", "gemini-3.1-pro-preview", "gemini-flash-latest", "gemini-2.5-flash-001"]

    def test_a_model_that_stays_busy_is_left_for_another_for_the_rest_of_the_session(self):
        client = ListingClient(busy(), busy(), busy(), [text("Sorted.")], [text("Again.")], listed=self.LISTED)
        with sandbox(client=client):
            service.limits.DEV_BUSY_WAITS_SECONDS = (0.01, 0.01)
            core.config._update_config(model=CHOSEN)
            messages = TURN()
            self.assertTrue(agent.loop.run_agent_turn(messages))
            self.assertEqual(messages[-1]["content"], "Sorted.")
            self.assertEqual([r["model"] for r in client.requests], [CHOSEN] * 3 + ["gemini-3.5-flash-lite"])
            shown = " ".join(output().split())
            self.assertIn("gemini-3.1-flash-lite is too busy to answer, so Eustace is using gemini-3.5-flash-lite for the rest of "
                          "this session. /model switches back.", shown)
            self.assertNotIn(agent.loop.FAILED_HEADING, shown)
            self.assertEqual(core.models.MODEL, "gemini-3.5-flash-lite")
            self.assertEqual(core.config._read_config()["model"], CHOSEN)      # the next start is back on the user's choice
            messages += [{"role": "user", "content": "proceed"}]
            agent.loop.run_agent_turn(messages)                                # the next request does not wait on the busy one
            self.assertEqual(client.requests[-1]["model"], "gemini-3.5-flash-lite")
            self.assertEqual(len(client.requests), 5)

    def test_dev_mode_waits_less_before_it_turns_away(self):
        self.assertEqual(service.limits.busy_waits(), service.limits.DEV_BUSY_WAITS_SECONDS)
        core.env.DEV_MODE = False
        self.assertEqual(service.limits.busy_waits(), service.limits.BUSY_WAITS_SECONDS)

    def test_the_models_turned_to_are_released_flash_models_the_kind_in_use_first_and_the_newest_first(self):
        pick = service.limits.dev_fallback_models
        self.assertEqual(pick(CHOSEN, self.LISTED), ["gemini-3.5-flash-lite", "gemini-2.5-flash-lite", "gemini-3.8-flash"])
        self.assertEqual(pick("gemini-3.8-flash", self.LISTED), ["gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"])
        self.assertEqual(pick("gemini-4-argon", self.LISTED), ["gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite"])
        self.assertEqual(pick(CHOSEN, ["gemini-3.10-flash-lite", "gemini-3.9-flash-lite", "gemini-10-flash-lite"]),
                         ["gemini-10-flash-lite", "gemini-3.10-flash-lite", "gemini-3.9-flash-lite"])       # by number, not by spelling
        self.assertEqual(pick(CHOSEN, []), [m for m in ("gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-3.6-flash")])
        self.assertEqual(pick(CHOSEN, [CHOSEN]), [])                           # nothing else is listed: nothing to turn to
        hostile = ["gemini-3.5-flash-lite\n[red]", "../gemini-3.5-flash", "gemini-3.5-flash-lite ", "GEMINI-3.5-FLASH", "gemini--flash",
                   "gemini-3.5-flash-image", "gemini-3.5-flash-tts", "gemini-embedding-001", "", "gemini-3.5-flash-lite-preview-09-2026"]
        self.assertEqual(pick(CHOSEN, hostile), [])
        core.models.MODEL_INFO["gemini-3.8-flash"] = {"tools": False}
        self.addCleanup(core.models.MODEL_INFO.clear)
        self.assertNotIn("gemini-3.8-flash", pick("gemini-3.6-flash", self.LISTED))

    def test_the_setting_names_the_models_or_turns_it_off(self):
        pick = service.limits.dev_fallback_models
        os.environ[service.limits.DEV_FALLBACK_ENV] = " gemini-4-argon , gemini-3.8-flash,gemini-4-argon,, bad id!,gemini-3.1-flash-lite,a,b,c"
        self.assertEqual(pick(CHOSEN, self.LISTED), ["gemini-4-argon", "gemini-3.8-flash", "a"])
        client = ListingClient(busy(), [text("From argon.")], listed=self.LISTED)
        messages, _, models, model, _ = self.run_turn(client, waits=())
        self.assertEqual((models, model, client.lists), ([CHOSEN, "gemini-4-argon"], "gemini-4-argon", 0))
        for off in ("none", "OFF", "0", " None "):
            os.environ[service.limits.DEV_FALLBACK_ENV] = off
            self.assertEqual(pick(CHOSEN, self.LISTED), [])
            core.models.MODEL = CHOSEN
            _, shown, models, model, _ = self.run_turn(ListingClient(busy(), [text("never")], listed=self.LISTED), waits=())
            self.assertEqual((models, model), ([CHOSEN], CHOSEN))
            self.assertIn(agent.loop.FAILED_HEADING, shown)

    def test_when_no_model_answers_the_first_failure_is_told_and_the_users_model_stays(self):
        other = Refusal(404, {"message": "models/gemini-2.5-flash-lite is not found"})
        client = ListingClient(busy(), busy(), other, busy(), busy(), [text("never")], listed=self.LISTED)
        with mock.patch.object(agent.cost, "_usage_option", return_value=True):   # no second ask about token counts
            messages, shown, models, model, kept = self.run_turn(client, waits=(0.01,))
        self.assertEqual(models, [CHOSEN, CHOSEN, "gemini-3.5-flash-lite", "gemini-2.5-flash-lite", "gemini-3.8-flash"])
        self.assertEqual((model, kept), (CHOSEN, CHOSEN))
        self.assertIn("Gemini API (DEV) is having trouble of its own right now. Eustace asked 2 times and none got through. It tried "
                      "gemini-3.5-flash-lite and gemini-2.5-flash-lite and gemini-3.8-flash as well. Wait a few minutes", shown)
        self.assertIn("API error 503", messages[-1]["content"])               # the chosen model's failure, not the last one's
        self.assertNotIn("is using", shown)

    def test_a_model_list_that_does_not_answer_leaves_the_built_in_names(self):
        client = ListingClient(busy(), [text("Here.")], listed=service.client.APIConnectionError("down"))
        _, _, models, _, _ = self.run_turn(client, waits=())
        self.assertEqual(models, [CHOSEN, "gemini-3.5-flash-lite"])
        self.assertTrue(all(service.limits._FLASH_MODEL.fullmatch(m) for m in service.limits.DEV_FALLBACK_MODELS))
        self.assertEqual(core.backend.DEFAULT_MODEL if core.backend.DEFAULT_MODEL in service.limits.DEV_FALLBACK_MODELS else CHOSEN, CHOSEN)

    def test_a_model_over_its_quota_is_left_too_after_the_wait_the_service_names(self):
        quota = lambda: Refusal(429, body=[{"error": {"code": 429, "message": "You exceeded your current quota", "status": "RESOURCE_EXHAUSTED"}}])
        _, shown, models, model, _ = self.run_turn(ListingClient(quota(), [text("Here.")], listed=self.LISTED))
        self.assertEqual((models, model), ([CHOSEN, "gemini-3.5-flash-lite"], "gemini-3.5-flash-lite"))
        self.assertIn("gemini-3.1-flash-lite is over its limit, so Eustace is using gemini-3.5-flash-lite", shown)
        core.models.MODEL = CHOSEN
        minute = Refusal(429, headers={"retry-after": "0.01"})
        _, _, models, _, _ = self.run_turn(ListingClient(minute, minute, [text("Here.")], listed=self.LISTED))
        self.assertEqual(models, [CHOSEN, CHOSEN, "gemini-3.5-flash-lite"])

    def test_other_failures_do_not_change_the_model(self):
        for failure in (Refusal(400, {"message": "bad"}), Refusal(401), Refusal(403), Refusal(404), service.client.APIConnectionError("offline"),
                        service.client.APITimeoutError("slow"), RuntimeError("bug")):
            core.models.MODEL = CHOSEN
            client = ListingClient(failure, [text("never")], [text("never")], listed=self.LISTED)
            with mock.patch.object(agent.cost, "_usage_option", return_value=True):
                _, _, models, model, _ = self.run_turn(client)
            self.assertEqual((models, model, client.lists), ([CHOSEN], CHOSEN, 0), failure)

    def test_a_reply_that_broke_off_partway_does_not_change_the_model(self):
        def partway():
            yield text("Half")
            raise busy()

        _, _, models, model, _ = self.run_turn(ListingClient(partway, [text("never")], listed=self.LISTED))
        self.assertEqual((models, model), ([CHOSEN], CHOSEN))

        def other_partway():
            yield text("Half from the other")
            raise busy()

        core.models.MODEL = CHOSEN                                             # the model turned to breaks off: it had answered, so it stays
        _, shown, models, model, _ = self.run_turn(ListingClient(busy(), other_partway, [text("never")], listed=self.LISTED), waits=())
        self.assertEqual((models, model), ([CHOSEN, "gemini-3.5-flash-lite"], "gemini-3.5-flash-lite"))
        self.assertIn(agent.loop.FAILED_HEADING, shown)

    def test_esc_while_turning_to_another_model_keeps_the_users_model(self):
        client = ListingClient(busy(), [text("never")], listed=self.LISTED)
        with sandbox(client=client):
            checks = []

            def abort_once_looking():
                checks.append(1)
                if client.lists:
                    raise KeyboardInterrupt()

            ui.esc.check_user_abort = abort_once_looking
            agent.loop.run_agent_turn(TURN())
            self.assertIn("Stopped by user", output())
            self.assertEqual(([r["model"] for r in client.requests], core.models.MODEL), ([CHOSEN], CHOSEN))

    def test_a_tool_round_carries_on_with_the_model_turned_to(self):
        from _harness import call
        client = ListingClient([call("list_directory", "{}", "c1")], busy(), [text("Two files.")], listed=self.LISTED)
        messages, _, models, model, _ = self.run_turn(client, waits=())
        self.assertEqual(models, [CHOSEN, CHOSEN, "gemini-3.5-flash-lite"])
        self.assertEqual(messages[-1]["content"], "Two files.")
        self.assertEqual([m["role"] for m in messages[2:]], ["assistant", "tool", "assistant"])

    def test_the_switch_is_written_to_the_log(self):
        with mock.patch.object(agent.cost.security.paths, "log_event") as log:
            self.run_turn(ListingClient(busy(), [text("Here.")], listed=self.LISTED), waits=())
        self.assertIn(mock.call("model_fallback", was=CHOSEN, now="gemini-3.5-flash-lite"), log.call_args_list)


if __name__ == "__main__":
    unittest.main()
