#!/usr/bin/env python3
"""Refresh job: read CounterPickGG + OWPerks once, validate, and write one JSON file for the plugin.

  python3 tools/scrape.py --out data/overwatch-counters.json --contact you@example.com
  python3 tools/scrape.py --out out.json --counterpick-file saved1.html --perks-file saved2.html   # offline test

The output is only replaced when the data is valid AND has changed, so a site layout change
makes the job fail loudly while the last good file keeps being served.
Needs: pip install beautifulsoup4 requests
"""
import argparse, datetime, json, re, sys, unicodedata, urllib.robotparser
from bs4 import BeautifulSoup

COUNTERPICK_URL = "https://counterpickgg.com/"
PERKS_URL = "https://owperks.com/en"
ROLE = {"DPS": "damage", "Tank": "tank", "Support": "support"}
norm = lambda s: re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFD", s).encode("ascii", "ignore").decode().lower())


def parse_counterpick(html):
    soup = BeautifulSoup(html, "html.parser")
    rows = soup.select("tr.table-row-hover")
    slug = lambda a: a["href"].rstrip("/").split("/")[-1]
    heroes, counteredBy, counters = [], {}, {}
    for r in rows:
        tds = r.find_all("td")
        a = tds[0].find("a")
        pct = lambda td: int(re.search(r"\d+", td.get_text()).group())
        h = {"id": slug(a), "name": a.find("img")["alt"], "role": ROLE[tds[0].find("title").get_text(strip=True)],
             "win": pct(tds[1]), "pick": pct(tds[2]), "maps": [im["alt"] for im in tds[7].find_all("img")]}
        heroes.append(h)
        counteredBy[h["id"]] = [slug(x) for x in tds[3].find_all("a")]
        counters[h["id"]] = [slug(x) for x in tds[4].find_all("a")]
    ids = {h["id"] for h in heroes}
    for d in (counteredBy, counters):
        for k in d:
            d[k] = [x for x in d[k] if x in ids]
    return heroes, counteredBy, counters


def parse_perks(html, heroes):
    ids = {norm(h["name"]): h["id"] for h in heroes}
    soup = BeautifulSoup(html, "html.parser")
    perks = {}
    for b in soup.select('button[data-vote="true"]'):
        hid = ids.get(norm(b["data-hero-name"]))
        if not hid:
            continue
        li = b.find_parent("li")
        texts = [t.strip() for t in li.find_all(string=True) if t.strip()]
        pct = next((int(re.match(r"(\d+)%$", t).group(1)) for t in texts if re.match(r"\d+%$", t)), None)
        name = li.find("h2").get_text(strip=True)
        desc = next((t for t in texts if t not in (name, "Community Choice", "Updated") and not re.match(r"\d+%$", t)), "")
        perks.setdefault(hid, {"minor": [], "major": []})[b["data-perk-type"]].append({"name": name, "pct": pct, "desc": desc})
    for v in perks.values():
        for t in v:
            v[t].sort(key=lambda p: -(p["pct"] or 0))
    return perks


def validate(heroes, counteredBy, counters, perks):
    """Raise if the scrape looks broken (layout change, blocked page, partial load)."""
    errs = []
    if len(heroes) < 40: errs.append(f"only {len(heroes)} heroes (expected 40+)")
    if sum(1 for h in heroes if not (0 < h["win"] <= 100 and 0 <= h["pick"] <= 100)) > 0: errs.append("win/pick out of range")
    if sum(1 for v in counteredBy.values() if v) < len(heroes) * 0.9: errs.append("too many heroes without countered-by data")
    if sum(1 for h in heroes if h["maps"]) < len(heroes) * 0.9: errs.append("too many heroes without maps")
    good = [h for h, v in perks.items() if len(v["minor"]) == 2 and len(v["major"]) == 2 and all(p["pct"] is not None for t in v.values() for p in t)]
    if len(good) < len(heroes) * 0.9: errs.append(f"perks complete for only {len(good)} of {len(heroes)} heroes")
    if errs:
        raise SystemExit("VALIDATION FAILED - keeping the previous file:\n  " + "\n  ".join(errs))


def fetch(url, ua):
    import requests
    base = re.match(r"https?://[^/]+", url).group(0)
    rp = urllib.robotparser.RobotFileParser(base + "/robots.txt")
    try:
        rp.read()
        if not rp.can_fetch(ua, url):
            raise SystemExit(f"robots.txt at {base} disallows fetching {url} - not fetching.")
    except OSError:
        pass
    r = requests.get(url, headers={"User-Agent": ua, "Accept": "text/html"}, timeout=30)
    r.raise_for_status()
    return r.text


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--contact", default="", help="email/URL so site owners can reach you")
    ap.add_argument("--counterpick-file"); ap.add_argument("--perks-file")
    a = ap.parse_args()
    ua = f"OverwatchCountersDataJob/1.0 (+{a.contact or 'no-contact-given'})"

    cp_html = open(a.counterpick_file, encoding="utf8", errors="replace").read() if a.counterpick_file else fetch(COUNTERPICK_URL, ua)
    pk_html = open(a.perks_file, encoding="utf8", errors="replace").read() if a.perks_file else fetch(PERKS_URL, ua)
    heroes, counteredBy, counters = parse_counterpick(cp_html)
    perks = parse_perks(pk_html, heroes)
    validate(heroes, counteredBy, counters, perks)

    order = {"tank": 0, "damage": 1, "support": 2}
    heroes.sort(key=lambda h: (order[h["role"]], h["name"].lower()))
    body = {"schema": 1,
            "sources": {"counterpick": {"name": "CounterPickGG", "url": "https://counterpickgg.com"},
                        "perks": {"name": "OWPerks", "url": "https://owperks.com"}},
            "heroes": heroes, "counteredBy": counteredBy, "counters": counters, "perks": perks}
    try:
        old = json.load(open(a.out, encoding="utf8"))
        if {k: v for k, v in old.items() if k != "generatedAt"} == body:
            print("No changes - leaving file as is."); return
    except (OSError, ValueError):
        pass
    body["generatedAt"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    json.dump(body, open(a.out, "w", encoding="utf8"), ensure_ascii=False, separators=(",", ":"))
    print(f"Wrote {a.out}: {len(heroes)} heroes, {len(perks)} with perks, generatedAt {body['generatedAt']}")


if __name__ == "__main__":
    main()
