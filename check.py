#!/usr/bin/python3
"""Check watch.yaml without an LLM: fetch every source in parallel, take the newest version with `pattern`, compare it with `have`.

  check.py                 table of all items (a mark on the ones that are newer than `have`)
  check.py --new           only the newer ones, with their `notes` (what an LLM or a person reads next)
  check.py --json          the same as JSON (for a script)
  check.py NAME ...        only these items
  check.py --file PATH     another watch file (repeatable; default: watch.yaml and watch-local.yaml next to this script.
                           watch-local.yaml is for what the cloud routine cannot read: github.com)
  check.py --daily         what the timer runs: check, remember, and notify (desktop) about versions seen for the first time
  check.py --history [N]   the updates found so far (newest last), from the state directory; N = how many (default 30)
  check.py --last          the result of the last --daily run, with the notes of the newer ones

State (--daily): ${XDG_STATE_HOME:-~/.local/state}/upstream-watch/{state.json,history.jsonl}. An update is notified once per version;
the history keeps it after `have` was raised, so it is the list of what was found and already dealt with. A failing source is
notified only on its second failure in a row.

Exit status: 0 nothing newer, 10 something newer, 2 an item could not be fetched or read (it wins over 10).
The rules are the ones of README.md: the pattern is matched line by line; group 1 is the version, group 2 the date (if any);
lines that contain `skip` are ignored; with several matches the newest version is taken.
"""
import argparse, datetime, json, os, re, shutil, subprocess, sys, urllib.request, concurrent.futures as cf
import yaml

UA = "upstream-watch-check/1 (+https://github.com/marie-222/upstream-watch)"


def vkey(v):
    # compare like dpkg for the cases that matter here: numbers by value, letters after numbers, '~' before everything
    out = []
    for tok in re.findall(r"\d+|[A-Za-z]+|~|[^A-Za-z\d~]", v):
        if tok.isdigit():
            out.append((1, int(tok), ""))
        elif tok == "~":
            out.append((-1, 0, ""))
        elif tok.isalpha():
            out.append((2, 0, tok))
        else:
            out.append((0, 0, ""))
    return out


def http_get(url, headers=None, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def load_env():
    """KEY=value lines of .env next to this script (not in git) into os.environ; what is already set wins."""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    try:
        for line in open(p, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip("\"'"))
    except FileNotFoundError:
        pass


def github_api(path):
    # 1. GITHUB_TOKEN (.env or the environment): a token without permissions, public data only; 5000 requests an hour, no login needed.
    # 2. `gh api` (logged in, but with a token that can read private repositories: the less preferred one for this).
    # 3. plain HTTP (60 requests an hour).
    h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if os.environ.get("GITHUB_TOKEN"):
        try:
            return json.loads(http_get("https://api.github.com/" + path, {**h, "Authorization": "Bearer " + os.environ["GITHUB_TOKEN"]}))
        except Exception as e:
            print(f"note: GITHUB_TOKEN request failed for {path} ({type(e).__name__}); trying gh", file=sys.stderr)
    if shutil.which("gh"):
        try:
            r = subprocess.run(["gh", "api", "-H", "X-GitHub-Api-Version: 2022-11-28", path], capture_output=True, text=True,
                               timeout=30, check=True, env={**os.environ, "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1"})
            return json.loads(r.stdout)
        except Exception as e:
            print(f"note: gh api failed for {path} ({type(e).__name__}); using plain HTTP", file=sys.stderr)
    return json.loads(http_get("https://api.github.com/" + path, h))


def fetch(url, timeout=30):
    """The sources of watch.yaml are shared with the cloud routine, which can only read ungh.cc, raw.githubusercontent.com and a few
    others. Here GitHub's own API is used instead of ungh.cc and tags.atom, and its answer is made to look like theirs, so the
    patterns stay the same; if the API does not answer (rate limit, ...), the original URL is read."""
    try:
        m = re.fullmatch(r"https://ungh\.cc/repos/([^/]+/[^/]+)/releases/latest", url)
        if m:
            r = github_api(f"repos/{m.group(1)}/releases/latest")
            return json.dumps({"release": {"id": r["id"], "tag": r["tag_name"], "name": r.get("name") or r["tag_name"],
                                           "draft": r["draft"], "prerelease": r["prerelease"], "createdAt": r["created_at"],
                                           "publishedAt": r["published_at"]}}, separators=(",", ":"))
        m = re.fullmatch(r"https://github\.com/([^/]+/[^/]+)/tags\.atom", url)
        if m:
            tags = github_api(f"repos/{m.group(1)}/tags?per_page=100")
            return "\n".join(f"<title>{t['name']}</title>" for t in tags)
    except Exception as e:
        print(f"note: GitHub API failed for {url} ({type(e).__name__}: {e}); reading the URL itself", file=sys.stderr)
    return http_get(url, timeout=timeout)


def latest(item, text):
    pat = re.compile(item["pattern"])
    skip = item.get("skip")
    best = None
    for line in text.splitlines():
        if skip and skip in line:
            continue
        m = pat.search(line)
        if not m:
            continue
        ver = m.group(1)
        date = m.group(2) if m.lastindex and m.lastindex >= 2 else None
        if best is None or vkey(ver) > vkey(best[0]):
            best = (ver, date)
    if best is None:  # a source that is one long line (JSON): search the whole text too
        m = re.search(item["pattern"], text, re.S)
        if m:
            best = (m.group(1), m.group(2) if m.lastindex and m.lastindex >= 2 else None)
    return best


def check(item):
    name = item["name"]
    have = str(item["have"])
    try:
        found = latest(item, fetch(item["source"]))
    except Exception as e:  # network, HTTP, bad regex: reported per item, never fatal for the others
        return dict(name=name, have=have, error=f"{type(e).__name__}: {e}")
    if not found:
        return dict(name=name, have=have, error="pattern matched nothing")
    ver, date = found
    return dict(name=name, have=have, latest=ver, date=date, newer=vkey(ver) > vkey(have))


STATE_DIR = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "upstream-watch")


def load_state():
    try:
        return json.load(open(os.path.join(STATE_DIR, "state.json"), encoding="utf-8"))
    except FileNotFoundError:
        return {"notified": {}, "errors": {}, "last": None}


def save_state(st):
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = os.path.join(STATE_DIR, "state.json.tmp")
    json.dump(st, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.replace(tmp, os.path.join(STATE_DIR, "state.json"))


def notify(title, body, urgent=False):
    try:
        subprocess.run(["notify-send", "-a", "upstream-watch", "-i", "software-update-available",
                        "-u", "critical" if urgent else "normal", title, body], check=True, timeout=10)
    except Exception as e:
        print(f"notify-send failed: {e}", file=sys.stderr)


def daily(results, notes):
    st = load_state()
    now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    fresh, failing = [], []
    os.makedirs(STATE_DIR, exist_ok=True)
    for r in results:
        n = r["name"]
        if "error" in r:
            st["errors"][n] = st["errors"].get(n, 0) + 1
            if st["errors"][n] == 2:  # the second failure in a row: one failure is usually the network
                failing.append(r)
            continue
        st["errors"].pop(n, None)
        if r["newer"] and st["notified"].get(n) != r["latest"]:
            st["notified"][n] = r["latest"]
            fresh.append(r)
            with open(os.path.join(STATE_DIR, "history.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(dict(found=now, name=n, have=r["have"], latest=r["latest"], date=r["date"]), ensure_ascii=False) + "\n")
    st["last"] = dict(time=now, results=results)
    save_state(st)
    if fresh:
        notify(f"upstream-watch: 新しい版 {len(fresh)} 件",
               "\n".join(f"{r['name']}: {r['have']} → {r['latest']}" for r in fresh))
    if failing:
        notify(f"upstream-watch: 取得に 2 回続けて失敗 {len(failing)} 件",
               "\n".join(f"{r['name']}: {r['error'][:80]}" for r in failing), urgent=True)
    for r in fresh:
        print(f"NEW   {r['name']}: {r['have']} -> {r['latest']}")
    for r in failing:
        print(f"FAIL  {r['name']}: {r['error']}")
    n_new = sum(1 for r in results if r.get("newer"))
    print(f"{now}: {len(results)} checked, {n_new} newer than have ({len(fresh)} notified now), {len(failing)} failing twice")


def show_history(n):
    try:
        lines = open(os.path.join(STATE_DIR, "history.jsonl"), encoding="utf-8").read().splitlines()
    except FileNotFoundError:
        print("no history yet (it is written by --daily)")
        return
    for l in lines[-n:]:
        e = json.loads(l)
        print(f"{e['found'][:16].replace('T', ' ')}  {e['name']:<28} {e['have']} -> {e['latest']}  {e['date'] or ''}")


def show_last(notes):
    st = load_state()
    last = st.get("last")
    if not last:
        print("no run yet (--daily writes it)")
        return
    print(f"last run: {last['time']}")
    for r in last["results"]:
        if "error" in r:
            print(f"ERROR  {r['name']}: {r['error']}")
        elif r["newer"]:
            print(f"NEW    {r['name']}: {r['have']} -> {r['latest']} {r['date'] or ''}")
            if notes.get(r["name"]):
                print(f"         notes: {notes[r['name']]}")
    print(f"{sum(1 for r in last['results'] if r.get('newer'))} newer, {len(last['results'])} checked")


def main():
    load_env()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("names", nargs="*")
    ap.add_argument("--new", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--daily", action="store_true")
    ap.add_argument("--history", nargs="?", const=30, type=int, metavar="N")
    ap.add_argument("--last", action="store_true")
    ap.add_argument("--file", action="append", help="a watch file (repeat for several; default: watch.yaml and watch-local.yaml next to this script)")
    a = ap.parse_args()
    here = os.path.dirname(os.path.abspath(__file__))
    files = a.file or [p for p in (os.path.join(here, "watch.yaml"), os.path.join(here, "watch-local.yaml")) if os.path.exists(p)]
    items = [i for f in files for i in (yaml.safe_load(open(f, encoding="utf-8")) or {}).get("watch") or []]
    notes = {i["name"]: " ".join(str(i.get("notes", "")).split()) for i in items}
    if a.history is not None:
        return show_history(a.history)
    if a.last:
        return show_last(notes)
    if a.names:
        unknown = set(a.names) - {i["name"] for i in items}
        if unknown:
            sys.exit(f"unknown item: {', '.join(sorted(unknown))}")
        items = [i for i in items if i["name"] in a.names]
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(check, items))
    if a.daily:
        for r in results:
            if r.get("newer"):
                r["notes"] = notes[r["name"]]
        daily(results, notes)
        return
    for r in results:
        if r.get("newer"):
            r["notes"] = notes[r["name"]]
    shown = [r for r in results if r.get("newer") or r.get("error")] if a.new else results
    if a.json:
        print(json.dumps(shown, ensure_ascii=False, indent=1))
    else:
        w = max((len(r["name"]) for r in shown), default=4)
        for r in shown:
            if "error" in r:
                print(f"{'ERROR':<6} {r['name']:<{w}}  have {r['have']:<12} {r['error']}")
            else:
                mark = "NEW" if r["newer"] else "ok"
                print(f"{mark:<6} {r['name']:<{w}}  have {r['have']:<12} latest {r['latest']:<12} {r['date'] or ''}")
                if a.new and r.get("notes"):
                    print(f"         notes: {r['notes']}")
        n_new = sum(1 for r in results if r.get("newer"))
        n_err = sum(1 for r in results if "error" in r)
        print(f"-- {len(results)} checked, {n_new} newer, {n_err} errors", file=sys.stderr)
    err = any("error" in r for r in results)
    sys.exit(2 if err else 10 if any(r.get("newer") for r in results) else 0)


if __name__ == "__main__":
    main()
