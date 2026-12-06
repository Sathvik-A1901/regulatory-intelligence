"""Corpus freshness (ingest/freshness.py): compare the corpus manifest with the eCFR version index, say how current
the corpus is, warn only the answers that may be out of date, and never fail a request when the eCFR is down."""

import json
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

from api.app import corpus_freshness
from ingest.freshness import Freshness, Monitor, assess, check, expected_dates, missing_versions, notice_for

SINCE = date(2017, 1, 3)
CONFIG = {"since": "2017-01-03", "parts": [{"title": 12, "part": "1026"}, {"title": 12, "part": "1002"}]}
ROWS_1026 = [
    {"identifier": "1026.19", "date": "2016-01-01"},  # before the window: dated at the window start, as ingest does
    {"identifier": "1026.19", "date": "2021-03-01"},
    {"identifier": "Supplement I to Part 1026", "date": "2017-01-03"},
    {"identifier": "Supplement I to Part 1026", "date": "2026-11-30"},  # new since the corpus was built
]
ROWS_1002 = [{"identifier": "1002.105", "date": "2023-08-29"}]
UNITS = {"12cfr1026.19": {"dates": ["2017-01-03", "2021-03-01"]},
         "12cfrSupplement I to Part 1026": {"dates": ["2017-01-03"]},
         "12cfr1002.105": {"dates": ["2023-08-29"]}}


def test_expected_dates_follow_ingest_dating():
    exp = expected_dates(ROWS_1026, 12, SINCE)
    assert exp["12cfr1026.19"] == {"2017-01-03", "2021-03-01"}


def test_a_version_the_ecfr_lists_and_the_corpus_lacks_is_missing():
    exp = expected_dates(ROWS_1026, 12, SINCE) | expected_dates(ROWS_1002, 12, SINCE)
    assert missing_versions(UNITS, exp) == [{"unit": "Supplement I to Part 1026", "date": "2026-11-30"}]


def test_current_through_is_the_day_before_the_first_missing_version():
    exp = expected_dates(ROWS_1026, 12, SINCE)
    f = assess(UNITS, exp, "2026-12-03")
    assert f.stale and f.current_through == "2026-11-29"
    fresh = assess(UNITS | {"12cfrSupplement I to Part 1026": {"dates": ["2017-01-03", "2026-11-30"]}}, exp,
                   "2026-12-03")
    assert not fresh.stale and fresh.current_through == "2026-12-03"  # nothing missing: the eCFR's own date


def _ecfr(handler_calls):
    def handler(request: httpx.Request) -> httpx.Response:
        handler_calls.append(str(request.url))
        if request.url.path.endswith("/titles.json"):
            return httpx.Response(200, json={"titles": [{"number": 12, "up_to_date_as_of": "2026-12-03"}]})
        part = request.url.params["part"]
        return httpx.Response(200, json={"content_versions": ROWS_1026 if part == "1026" else ROWS_1002})
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_check_asks_the_title_list_and_each_part():
    calls = []
    f = check({"units": UNITS}, CONFIG, http=_ecfr(calls))
    assert len(calls) == 3
    assert f.current_through == "2026-11-29" and f.ecfr_up_to_date_as_of == "2026-12-03"


STALE = Freshness("2026-12-06T00:00:00+00:00", "2026-12-03", "2026-11-29",
                  [{"unit": "Supplement I to Part 1026", "date": "2026-11-30"}])


def test_notice_only_when_the_date_and_the_regulation_are_affected():
    assert "current through 2026-11-29" in notice_for(STALE, date(2026, 12, 5), {"1026"})
    assert notice_for(STALE, date(2026, 11, 29), {"1026"}) == ""  # before the missing version took effect
    assert notice_for(STALE, date(2026, 12, 5), {"1002"}) == ""  # Regulation B is not behind
    assert notice_for(None, date(2026, 12, 5), {"1026"}) == ""


def test_monitor_rechecks_once_a_day_and_keeps_the_last_result_when_the_ecfr_is_down():
    now = [datetime(2026, 12, 6, 12, tzinfo=UTC)]
    results = [STALE]

    def checker(manifest, config):
        r = results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    m = Monitor({"units": UNITS}, CONFIG, start=None, checker=checker, clock=lambda: now[0])
    assert m.get() is STALE  # no saved result: checks now
    now[0] += timedelta(hours=2)
    assert m.get() is STALE and results == []  # fresh enough: no second call
    now[0] += timedelta(days=2)
    results.append(httpx.ConnectError("down"))
    assert m.get() is STALE and "ConnectError" in m.error  # outage: last result kept, error recorded
    results.append(STALE)
    now[0] += timedelta(minutes=10)
    m.get()
    assert results == [STALE]  # retried only after an hour
    now[0] += timedelta(hours=1)
    m.get()
    assert results == [] and m.error == ""


def test_monitor_from_files_starts_from_the_saved_result(tmp_path):
    (tmp_path / "manifest.json").write_text(json.dumps({"units": UNITS}), encoding="utf-8")
    (tmp_path / "freshness.json").write_text(json.dumps(STALE.to_dict()), encoding="utf-8")
    cfg = tmp_path / "corpus.yaml"
    cfg.write_text("since: '2017-01-03'\nparts: []\n", encoding="utf-8")
    m = Monitor.from_files(tmp_path, cfg, clock=lambda: datetime(2026, 12, 6, 6, tzinfo=UTC),
                           checker=lambda *a: pytest.fail("saved result is fresh; no eCFR call expected"))
    assert m.get().current_through == "2026-11-29"
    assert Monitor.from_files(tmp_path / "none", cfg) is None  # no manifest: nothing to compare


class _Svc:
    def __init__(self, mon):
        self.freshness = mon


def test_health_reports_freshness_or_says_unknown():
    mon = Monitor({}, CONFIG, start=STALE, clock=lambda: datetime(2026, 12, 6, 6, tzinfo=UTC))
    got = corpus_freshness(_Svc(mon))
    assert got["current_through"] == "2026-11-29" and got["stale"] is True and got["missing"]
    assert corpus_freshness(_Svc(None)) == {"current_through": None, "stale": None, "note": "not checked"}


def test_an_answer_on_a_later_date_carries_the_notice():
    from tests.test_rule_completion import _Comments, _service  # a Regulation Z fixture, the part that is behind

    svc = _service(_Comments(["Comment 19(f)(2)(i)-1"], phrase="timeshare"))
    svc.freshness = lambda: STALE
    late = svc.ask("when must the consumer receive the Closing Disclosure", date(2026, 12, 5))
    early = svc.ask("when must the consumer receive the Closing Disclosure", date(2024, 6, 1))
    assert "current through 2026-11-29" in late.notice
    assert "current through" not in early.notice
