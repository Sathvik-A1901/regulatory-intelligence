"""How current is the corpus? Compare it with the eCFR's own version index.

    python -m ingest.freshness [--write] [--fail-if-stale]

The corpus holds every version of every unit that the eCFR listed when it was ingested (manifest.json, per unit
the dates its versions took effect). The eCFR version index lists every version it has now. A version the eCFR
lists and the corpus lacks is a change the corpus does not know about.

    current_through = the eCFR's "up to date as of" date, if nothing is missing
                    = the day before the earliest missing version, otherwise

Up to that date the corpus is the law as the eCFR has it; after it, an answer may be out of date. Three small
requests (one version index per part, plus the title list); no text is fetched. --write records the result in
data/processed/freshness.json, which the deployed service starts from and then re-checks once a day.
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import yaml

ROOT = Path(__file__).resolve().parent.parent
BASE = "https://www.ecfr.gov/api/versioner/v1"
USER_AGENT = "regintel/0.1 (corpus freshness check)"  # no contact details: this runs from the public site too


@dataclass
class Freshness:
    checked_at: str  # when the eCFR was asked (UTC, ISO)
    ecfr_up_to_date_as_of: str  # the eCFR's own currency date for the title
    current_through: str  # the last date the corpus is known to match the eCFR
    missing: list[dict] = field(default_factory=list)  # [{"unit": "Supplement I to Part 1026", "date": "..."}]

    @property
    def stale(self) -> bool:
        return bool(self.missing)

    def to_dict(self) -> dict:
        return asdict(self) | {"stale": self.stale}

    @classmethod
    def from_dict(cls, d: dict) -> Freshness:
        return cls(d["checked_at"], d["ecfr_up_to_date_as_of"], d["current_through"], list(d.get("missing", [])))


def expected_dates(rows: list[dict], title: int, since: date) -> dict[str, set[str]]:
    """Manifest key ('12cfr1026.19') -> version dates, the way ingest dates them (before `since` -> `since`)."""
    out: dict[str, set[str]] = {}
    for r in rows:
        d = r.get("date") or r.get("amendment_date")
        if d:
            out.setdefault(f"{title}cfr{r['identifier']}", set()).add(max(date.fromisoformat(d), since).isoformat())
    return out


def missing_versions(units: dict[str, dict], expected: dict[str, set[str]]) -> list[dict]:
    """Versions the eCFR lists that the corpus manifest does not have, oldest first."""
    found = []
    for key, dates in expected.items():
        have = set(units.get(key, {}).get("dates", []))
        found += [{"unit": key.split("cfr", 1)[1], "date": d} for d in dates - have]
    return sorted(found, key=lambda m: (m["date"], m["unit"]))


def assess(units: dict[str, dict], expected: dict[str, set[str]], up_to_date_as_of: str,
           now: datetime | None = None) -> Freshness:
    missing = missing_versions(units, expected)
    through = up_to_date_as_of
    if missing:
        through = (date.fromisoformat(missing[0]["date"]) - timedelta(days=1)).isoformat()
    when = (now or datetime.now(UTC)).isoformat(timespec="seconds")
    return Freshness(when, up_to_date_as_of, through, missing)


def check(manifest: dict, config: dict, http: httpx.Client | None = None, timeout: float = 20.0) -> Freshness:
    """Ask the eCFR and compare. Raises httpx.HTTPError if it cannot be reached."""
    own = http is None
    http = http or httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=timeout, follow_redirects=True)
    try:
        since = date.fromisoformat(str(config["since"]))
        titles = {int(p["title"]) for p in config["parts"]}
        listed = {t["number"]: t for t in http.get(f"{BASE}/titles.json").raise_for_status().json()["titles"]}
        # Several titles: the corpus is as current as the least current of them.
        up_to = min(listed[t]["up_to_date_as_of"] for t in titles)
        expected: dict[str, set[str]] = {}
        for p in config["parts"]:
            body = http.get(f"{BASE}/versions/title-{p['title']}.json", params={"part": str(p["part"])})
            expected |= expected_dates(body.raise_for_status().json()["content_versions"], int(p["title"]), since)
        return assess(manifest.get("units", {}), expected, up_to)
    finally:
        if own:
            http.close()


def load(path: Path) -> Freshness | None:
    try:
        return Freshness.from_dict(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError):
        return None


def summary(f: Freshness) -> str:
    if not f.stale:
        return f"current through {f.current_through} (eCFR up to date as of {f.ecfr_up_to_date_as_of})"
    units = sorted({m["unit"] for m in f.missing})
    return (f"STALE: current through {f.current_through}; {len(f.missing)} newer version(s) not in the corpus: "
            + ", ".join(f"{m['unit']} ({m['date']})" for m in f.missing[:5])
            + (f" and {len(units) - 5} more units" if len(units) > 5 else ""))


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", type=Path, default=ROOT / "data" / "processed")
    ap.add_argument("--config", type=Path, default=ROOT / "config" / "corpus.yaml")
    ap.add_argument("--write", action="store_true", help="Record the result in freshness.json")
    ap.add_argument("--fail-if-stale", action="store_true", help="Exit 1 if the eCFR has versions the corpus lacks")
    args = ap.parse_args(argv)
    manifest = json.loads((args.data / "manifest.json").read_text(encoding="utf-8"))
    f = check(manifest, yaml.safe_load(args.config.read_text(encoding="utf-8")))
    print(summary(f))
    if args.write:
        (args.data / "freshness.json").write_text(json.dumps(f.to_dict(), indent=1) + "\n", encoding="utf-8")
        print(f"wrote {args.data / 'freshness.json'}")
    return 1 if args.fail_if_stale and f.stale else 0


if __name__ == "__main__":
    sys.exit(main())


class Monitor:
    """The deployed service's view of freshness: starts from freshness.json (written at deploy) and asks the eCFR
    again when that is older than `max_age`. A failed check keeps the last result and is retried after `retry`,
    so an eCFR outage never fails a request and never hides a staleness already found."""

    def __init__(self, manifest: dict, config: dict, start: Freshness | None = None,
                 max_age: timedelta = timedelta(hours=24), retry: timedelta = timedelta(hours=1),
                 checker=check, clock=lambda: datetime.now(UTC)):
        self.manifest, self.config, self.state = manifest, config, start
        self.max_age, self.retry, self.checker, self.clock = max_age, retry, checker, clock
        self.last_attempt: datetime | None = None
        self.error = ""

    @classmethod
    def from_files(cls, data: Path = ROOT / "data" / "processed", config: Path = ROOT / "config" / "corpus.yaml",
                   **kw) -> Monitor | None:
        """None when the corpus has no manifest (a test or fixture corpus): nothing to compare."""
        try:
            manifest = json.loads((data / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return cls(manifest, yaml.safe_load(config.read_text(encoding="utf-8")), load(data / "freshness.json"), **kw)

    def _age_ok(self) -> bool:
        return self.state is not None and self.clock() - datetime.fromisoformat(self.state.checked_at) < self.max_age

    def get(self) -> Freshness | None:
        now = self.clock()
        if not self._age_ok() and (self.last_attempt is None or now - self.last_attempt >= self.retry):
            self.last_attempt = now
            try:
                self.state, self.error = self.checker(self.manifest, self.config), ""
            except Exception as exc:  # network, eCFR outage, schema change: keep what we know
                self.error = f"{type(exc).__name__}: {exc}"[:200]
        return self.state

    def __call__(self) -> Freshness | None:
        return self.get()


def _part_of(unit: str) -> str:
    """'1026.19' -> '1026'; 'Supplement I to Part 1026' / 'Appendix H to Part 1026' -> '1026'."""
    return unit.rsplit(" ", 1)[-1] if " Part " in unit else unit.split(".", 1)[0]


def notice_for(f: Freshness | None, as_of: date, parts: set[str]) -> str:
    """A warning when the answer may be out of date: the asked-for date is on or after a version the corpus lacks,
    in a regulation the answer draws on. Empty otherwise."""
    if f is None:
        return ""
    late = [m for m in f.missing if _part_of(m["unit"]) in parts and date.fromisoformat(m["date"]) <= as_of]
    if not late:
        return ""
    units = sorted({m["unit"] for m in late})
    return (f"This corpus is current through {f.current_through}. The eCFR lists newer versions it does not have yet ("
            + ", ".join(f"{u}" for u in units[:3]) + (f" and {len(units) - 3} more" if len(units) > 3 else "")
            + f", from {late[0]['date']}), so this answer may not reflect a change in force on {as_of.isoformat()}.")
