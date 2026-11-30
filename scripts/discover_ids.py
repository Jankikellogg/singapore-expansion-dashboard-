"""One-off helper: list data.gov.sg datasets whose names match our indicators,
with the SingStat Table Builder ID each one is adapted from, then show that table's rows."""
import json, re, sys, time, urllib.request
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36", "Accept": "application/json"}
def get(u):
    with urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=30) as r:
        return json.loads(r.read())
PAT = {
 "gdp": r"gross domestic product in chained.*year on year.*quarterly",
 "cpi": r"over corresponding period.*2024 as base year, monthly",
 "unemp": r"unemployment rate.*(quarterly|monthly)",
 "sora": r"sora|interest rate|singapore overnight",
 "office": r"rental index, office in central region",
}
hits = {k: [] for k in PAT}
page = 1
while page < 900:
    d = get(f"https://api-production.data.gov.sg/v2/public/api/datasets?page={page}")["data"]
    for ds in d["datasets"]:
        n = ds["name"].lower()
        for k, p in PAT.items():
            if re.search(p, n):
                m = re.search(r"tablebuilder\.singstat\.gov\.sg/table/(?:TS|CT)/(\w+)", ds.get("description", "") or "")
                hits[k].append((ds["name"], ds["datasetId"], m.group(1) if m else None, ds.get("managedByAgencyName") or ds.get("managedBy")))
    if not d["datasets"] or page >= d.get("pages", page):
        break
    page += 1
print("pages scanned", page)
for k, v in hits.items():
    print(f"\n=== {k}")
    for name, dsid, ts, ag in v[:25]:
        print(f"  {ts} | {dsid} | {name} | {ag}")
        if ts:
            try:
                t = get(f"https://tablebuilder.singstat.gov.sg/api/table/tabledata/{ts}?limit=5000")["Data"]
                for r in (t.get("row") or [])[:8]:
                    c = r.get("columns") or []
                    print(f"      row {r.get('rowText')!r} [{r.get('uoM')}] {c[0]['key'] if c else ''}..{c[-1]['key'] if c else ''} last={c[-1]['value'] if c else ''}")
            except Exception as e:
                print("      tabledata error", e)
