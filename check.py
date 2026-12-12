#!/usr/bin/python3
"""Check watch.yaml without an LLM: fetch every source in parallel, take the newest version with `pattern`, compare it with `have`.

  check.py                 table of all items (a mark on the ones that are newer than `have`)
  check.py --new           only the newer ones, with their `notes` (what an LLM or a person reads next)
  check.py --json          the same as JSON (for a script)
  check.py NAME ...        only these items
  check.py --file PATH     another watch.yaml (default: the one next to this script)

Exit status: 0 nothing newer, 10 something newer, 2 an item could not be fetched or read (it wins over 10).
The rules are the ones of README.md: the pattern is matched line by line; group 1 is the version, group 2 the date (if any);
lines that contain `skip` are ignored; with several matches the newest version is taken.
"""
import argparse, json, os, re, sys, urllib.request, concurrent.futures as cf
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


def fetch(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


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


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("names", nargs="*")
    ap.add_argument("--new", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--file", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "watch.yaml"))
    a = ap.parse_args()
    items = yaml.safe_load(open(a.file, encoding="utf-8"))["watch"]
    if a.names:
        unknown = set(a.names) - {i["name"] for i in items}
        if unknown:
            sys.exit(f"unknown item: {', '.join(sorted(unknown))}")
        items = [i for i in items if i["name"] in a.names]
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(check, items))
    notes = {i["name"]: " ".join(str(i.get("notes", "")).split()) for i in items}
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
