#!/usr/bin/env python3
"""Fetch Singapore indicators from primary sources and write data/series.json.

Sources
  * SingStat Table Builder API (Singapore Department of Statistics), which publishes
    official tables from DOS, MTI, MOM, MAS and URA.
  * BIS SDMX API (Bank for International Settlements) for the daily USD/SGD rate
    (reported to the BIS by the Monetary Authority of Singapore) and the S$ effective
    exchange rates.

Every run appends a line to data/refresh_log.csv. A series that fails keeps its
previous data and is flagged "stale" rather than wiping the chart.

Usage:  python scripts/fetch_data.py            # normal refresh
"""
import csv, io, json, re, sys, time, datetime as dt, urllib.request, urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT = DATA / "series.json"
LOG = DATA / "refresh_log.csv"
START_YEAR = 2015  # sample: ten years, covers the 2020 shock and the post-2022 tightening
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
      "Accept": "application/json, text/csv, */*"}
SINGSTAT = "https://tablebuilder.singstat.gov.sg/api/table"
BIS = "https://stats.bis.org/api/v1/data"


def get(url, tries=2, timeout=25):
    last = None
    for i in range(tries):
        t0 = time.time()
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read().decode("utf-8-sig")
            print(f"  GET {url[:110]} -> {r.status} {len(body)}B {time.time()-t0:.1f}s", flush=True)
            return body
        except Exception as e:  # network hiccups are common on shared runners
            last = e
            print(f"  GET {url[:110]} -> {type(e).__name__}: {e} ({time.time()-t0:.1f}s)", flush=True)
            time.sleep(3)
    raise RuntimeError(f"GET failed after {tries} tries: {url}: {last}")


# ---------------------------------------------------------------- SingStat
SS_SPECS = {
    # id = SingStat Table Builder resource ID; dgs = the same table on data.gov.sg (fallback mirror)
    "gdp": dict(
        id="M015911", dgs="d_1506368f0e7928ac18e42f84d1c450a3",
        row=r"^GDP In Chained", transform=None,
        title="Real GDP growth", units="% change, year on year",
        frequency="Quarterly", source="Singapore Department of Statistics (DOS) / MTI",
        note="None: year-on-year growth of GDP in chained (2015) dollars, as published by DOS.",
    ),
    "cpi": dict(
        id="M213781", dgs="d_422478b78b3ec1850bf2c4817cee835c",
        row=r"^All Items$", transform=None,
        title="Headline CPI inflation", units="% change, year on year",
        frequency="Monthly", source="Singapore Department of Statistics (DOS)",
        note="None: year-on-year % change in the CPI All Items index (2024 = 100), as published by DOS.",
    ),
    "unemp": dict(
        id="M182342", dgs="d_b816a930bca0eb19fdf20fcbfcdd4c39",
        row=r"^Total Unemployment Rate", transform=None,
        title="Unemployment rate (total, seasonally adjusted)", units="% of labour force",
        frequency="Quarterly (end of period)", source="Ministry of Manpower (MOM), via SingStat",
        note="None: total (residents and non-residents) rate, seasonally adjusted, as published.",
    ),
    "sora": dict(
        id="M700071", dgs="d_5fe5a4bb4a1ecc4d8a56a095832e2b24",
        row=r"Compounded Singapore Overnight Rate Average \(SORA\) - 3 Month", transform=None,
        title="3-month compounded SORA", units="% per annum",
        frequency="Monthly (end of period)", source="Monetary Authority of Singapore (MAS), via SingStat",
        note="None. SORA (Singapore Overnight Rate Average) is the SGD benchmark rate; the 3-month compounded rate is the backward-looking average used to price SGD loans.",
    ),
    "office": dict(
        id="M210211", dgs="d_0c8aa26a461084bdf712976aae1d810a",
        row=r"^Whole Of Central Region", transform="rebase:2019-12-31",
        title="Office rental index (URA, whole of Central Region)", units="Index, 2019 Q4 = 100",
        frequency="Quarterly", source="Urban Redevelopment Authority (URA), via SingStat",
        note="Rebased: URA publishes 1998 Q4 = 100; divided by the 2019 Q4 value and multiplied by 100 so the chart reads as change since just before COVID.",
    ),
}

MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def ss_period(key):
    """'2025 3Q' -> 2025-09-30 ; '2025 Oct' -> 2025-10-31 ; '2025' -> 2025-12-31. Returns ISO date of period end."""
    k = key.strip()
    m = re.match(r"^(\d{4})\s*([1-4])Q$", k, re.I)
    if m:
        y, q = int(m.group(1)), int(m.group(2))
        return month_end(y, 3 * q)
    m = re.match(r"^(\d{4})\s*([A-Za-z]{3})", k)
    if m and m.group(2).lower() in MONTHS:
        return month_end(int(m.group(1)), MONTHS[m.group(2).lower()])
    m = re.match(r"^(\d{4})$", k)
    if m:
        return f"{m.group(1)}-12-31"
    return None


def month_end(y, mth):
    nxt = dt.date(y + (mth == 12), 1 if mth == 12 else mth + 1, 1)
    return (nxt - dt.timedelta(days=1)).isoformat()


def ss_table(rid):
    js = json.loads(get(f"{SINGSTAT}/tabledata/{rid}?limit=3000"))
    if js.get("StatusCode") not in (200, None) or not js.get("Data"):
        raise RuntimeError(f"SingStat {rid}: {js.get('Message')}")
    return js["Data"]


def ss_pick_row(table, pattern):
    rows = table.get("row") or []
    for r in rows:
        if re.search(pattern, r.get("rowText", ""), re.I):
            return r
    raise RuntimeError(f"no row matching /{pattern}/ in {table.get('id')}: " + "; ".join(r.get('rowText', '') for r in rows[:15]))


def ss_points(cols):
    pts = []
    for k, v in cols:
        d = ss_period(k)
        if d and v not in (None, "", "na", "-"):
            try:
                pts.append((d, float(str(v).replace(",", ""))))
            except ValueError:
                pass
    return sorted(pts)


def ss_fetch(key, spec, log):
    rid = spec["id"]
    try:
        tab = ss_table(rid)
        row = ss_pick_row(tab, spec["row"])
        pts = ss_points((c.get("key", ""), c.get("value")) for c in row.get("columns", []))
        if len(pts) < 8:
            raise RuntimeError(f"only {len(pts)} points")
        return pts, dict(table_id=rid, table_title=tab.get("title"), row=row.get("rowText"), via="SingStat Table Builder API",
                         source_url=f"https://tablebuilder.singstat.gov.sg/table/TS/{rid}",
                         source_last_updated=tab.get("dataLastUpdated"))
    except Exception as e:
        log.append(f"{key}: SingStat {rid} failed ({e}); trying data.gov.sg mirror")
    js = json.loads(get(f"https://data.gov.sg/api/action/datastore_search?resource_id={spec['dgs']}&limit=200"))
    for rec in js["result"]["records"]:
        if re.search(spec["row"], rec.get("DataSeries", ""), re.I):
            pts = ss_points((k, v) for k, v in rec.items() if k not in ("DataSeries", "_id"))
            return pts, dict(table_id=rid, row=rec["DataSeries"], via="data.gov.sg mirror of SingStat table",
                             source_url=f"https://tablebuilder.singstat.gov.sg/table/TS/{rid}")
    raise RuntimeError(f"{key}: row not found on data.gov.sg either")


def rebase(pts, base_date):
    b = dict(pts).get(base_date)
    if not b:
        raise RuntimeError(f"rebase: no observation at {base_date}")
    return [(d, round(v / b * 100, 2)) for d, v in pts]


def yoy(pts, lag):
    d = dict(pts)
    keys = [k for k, _ in pts]
    out = []
    for i in range(lag, len(keys)):
        a, b = d[keys[i]], d[keys[i - lag]]
        # guard against gaps: lag must correspond to exactly one year
        if keys[i][:4] == str(int(keys[i - lag][:4]) + 1) and keys[i][5:7] == keys[i - lag][5:7] and b:
            out.append((keys[i], round((a / b - 1) * 100, 2)))
    return out


# ---------------------------------------------------------------- BIS
BIS_SPECS = {
    "usdsgd": dict(
        flow="WS_XRU", key="D.SG.SGD.A", start="2020-01-01",
        title="Exchange rate: Singapore dollars per US dollar", units="SGD per 1 USD",
        frequency="Daily (business days)", source="Monetary Authority of Singapore, via BIS",
        convention="Quoted as SGD per USD (price of one US dollar). A rise means the Singapore dollar weakened. "
                   "For a USD-based company, a rise makes Singapore costs cheaper in dollars and Singapore revenue worth less.",
        note="No transformation.",
        source_url="https://data.bis.org/topics/XRU/BIS,WS_XRU,1.0/D.SG.SGD.A",
    ),
    "neer": dict(
        flow="WS_EER", key="M.N.B.SG", start=f"{START_YEAR}-01",
        title="S$ nominal effective exchange rate (broad)", units="Index, 2020 = 100",
        frequency="Monthly", source="BIS effective exchange rate indices",
        convention="Trade-weighted value of the SGD against a broad basket. A rise means the Singapore dollar strengthened. "
                   "MAS conducts monetary policy through the S$NEER rather than an interest rate.",
        note="Index as published by the BIS (2020 = 100); MAS's own S$NEER policy band is not public.",
        source_url="https://data.bis.org/topics/EER/BIS,WS_EER,1.0/M.N.B.SG",
    ),
    "reer": dict(
        flow="WS_EER", key="M.R.B.SG", start=f"{START_YEAR}-01",
        title="S$ real effective exchange rate (broad)", units="Index, 2020 = 100",
        frequency="Monthly", source="BIS effective exchange rate indices",
        convention="Nominal effective rate adjusted for relative consumer prices. A rise means Singapore became more expensive relative to trading partners.",
        note="Index as published by the BIS (2020 = 100).",
        source_url="https://data.bis.org/topics/EER/BIS,WS_EER,1.0/M.R.B.SG",
    ),
}


def bis_fetch(key, spec, log):
    url = f"{BIS}/{spec['flow']}/{spec['key']}/all?" + urllib.parse.urlencode({"startPeriod": spec["start"], "format": "csv"})
    txt = get(url)
    rdr = csv.DictReader(io.StringIO(txt))
    pts = []
    for r in rdr:
        tp, v = r.get("TIME_PERIOD"), r.get("OBS_VALUE")
        if not tp or v in (None, "", "NaN"):
            continue
        if len(tp) == 7:  # YYYY-MM -> month end
            tp = month_end(int(tp[:4]), int(tp[5:7]))
        pts.append((tp, float(v)))
    pts.sort()
    if len(pts) < 8:
        raise RuntimeError(f"{key}: BIS returned {len(pts)} points; header={txt[:200]!r}")
    return pts, dict(api_url=url)


# ---------------------------------------------------------------- main
def main():
    DATA.mkdir(exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    old = json.loads(OUT.read_text()) if OUT.exists() else {"series": {}}
    log, series, ok = [], {}, 0

    jobs = [(k, s, ss_fetch) for k, s in SS_SPECS.items()] + [(k, s, bis_fetch) for k, s in BIS_SPECS.items()]
    for key, spec, fn in jobs:
        meta = {k: v for k, v in spec.items() if k in ("title", "units", "frequency", "source", "convention", "note", "source_url")}
        try:
            pts, extra = fn(key, spec, log)
            tr = spec.get("transform") or ""
            if tr.startswith("rebase:"):
                pts = rebase(pts, tr.split(":", 1)[1])
            cutoff = f"{START_YEAR}-01-01" if key != "usdsgd" else spec.get("start", "2020-01-01")
            pts = [p for p in pts if p[0] >= cutoff]
            meta.update(extra)
            meta.update(status="ok", fetched_at_utc=now.isoformat(), latest_date=pts[-1][0],
                        latest_value=pts[-1][1], data=pts)
            ok += 1
            log.append(f"{key}: ok, {len(pts)} obs, latest {pts[-1][0]} = {pts[-1][1]}")
        except Exception as e:
            prev = old["series"].get(key)
            log.append(f"{key}: FAILED ({e})")
            if prev:
                prev["status"] = "stale"
                meta = prev
            else:
                meta.update(status="missing", data=[])
        series[key] = meta

    total = len(jobs)
    last_success = old.get("last_successful_refresh_utc")
    if ok == total:
        last_success = now.isoformat()
    out = {"country": "Singapore",
           "question": "Is now a good time for a US-based company to expand into Singapore?",
           "last_refresh_attempt_utc": now.isoformat(),
           "last_successful_refresh_utc": last_success,
           "series_ok": ok, "series_total": total, "series": series}
    OUT.write_text(json.dumps(out, indent=1))

    new = not LOG.exists()
    with LOG.open("a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["run_utc", "status", "series_ok", "series_total", "latest_observations"])
        w.writerow([now.isoformat(), "success" if ok == total else ("partial" if ok else "failed"), ok, total,
                    "; ".join(f"{k}={v.get('latest_date')}" for k, v in series.items())])
    print("\n".join(log))
    print(f"\n{ok}/{total} series refreshed at {now.isoformat()}")
    if ok == 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
