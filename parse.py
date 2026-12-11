import csv, json, re, sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from bs4 import BeautifulSoup

INPUT, OUTPUT = Path("/input"), Path("/output")
RULES = Path("/rules/rules.json")
CATS = Path("/rules/categories.json")
MAX_BYTES = 5_000_000
MAX_LISTINGS = 2000
FIELDS = ["market", "vendor", "item_name", "description", "category", "subcategory",
          "source_category", "price", "currency", "site", "year", "records",
          "format", "matched_terms", "cat_flag", "source_file"]
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")

def clean(v):
    v = re.sub(r"\s+", " ", "" if v is None else str(v)).strip()[:500]
    # stop Excel from treating text as a formula
    return "'" + v if v.startswith(FORMULA_START) else v

def printable(v):
    return re.sub(r"[^\x20-\x7e]", "?", v)

def load_html(path):
    raw = path.read_bytes()[:MAX_BYTES]
    soup = BeautifulSoup(raw.decode("utf-8", errors="replace"), "html.parser")
    for t in soup(["script", "style", "iframe", "object", "embed"]):
        t.decompose()
    return soup

def get_value(node, spec):
    if spec.startswith("const:"):
        return spec[6:]
    if spec == "self":
        return node.get_text(" ", strip=True)
    css, _, attr = spec.partition("|")
    el = node.select_one(css.strip())
    if el is None:
        return ""
    if attr:
        v = el.get(attr.strip(), "")
        return " ".join(v) if isinstance(v, list) else v
    return el.get_text(" ", strip=True)

def parse_price(text):
    m = re.search(r"(\d[\d,]*\.?\d*)", text or "")
    c = re.search(r"(BTC|XMR|ETH|LTC|USD|EUR|GBP|[$€£₿])", text or "", re.I)
    return (m.group(1).replace(",", "") if m else ""), (c.group(1).upper() if c else "")

def pick_rule(rules, name, title):
    for r in rules["markets"]:
        key = r["match"].lower()
        if key in name.lower() or key in title.lower():
            return r
    return None

# ---------- categories ----------
def kw_regex(kw):
    kw = kw.strip().lower()
    if not kw:
        return None
    if kw.endswith("*"):
        return re.compile(r"\b" + re.escape(kw[:-1]) + r"\w*", re.I)
    return re.compile(r"\b" + re.escape(kw) + r"\b", re.I)

def compile_cats(cfg):
    def comp(entries):
        out = []
        for e in entries:
            pats = []
            for k in e.get("keywords", []):
                p = kw_regex(k)
                if p:
                    pats.append((k, p))
            out.append({"name": e["name"], "pats": pats,
                        "subs": comp(e.get("subcategories", [])),
                        "default_sub": e.get("default_sub", "")})
        return out
    return {"default": cfg.get("default", "Other"), "cats": comp(cfg["categories"])}

def score(entry, name, desc):
    s, hits = 0, []
    for kw, p in entry["pats"]:
        n, d = len(p.findall(name)), len(p.findall(desc))
        if n or d:
            s += 3 * min(n, 2) + min(d, 2)
            hits.append(kw)
    return s, hits

def best(entries, name, desc):
    scored = []
    for e in entries:
        s, h = score(e, name, desc)
        if s > 0:
            scored.append((s, h, e))
    if not scored:
        return None, [], "none"
    scored.sort(key=lambda x: -x[0])  # stable sort: file order breaks ties
    flag = "tie" if len(scored) > 1 and scored[0][0] == scored[1][0] else "ok"
    return scored[0][2], scored[0][1], flag

def classify(cats, name, desc, fallback=None):
    e, hits, flag = best(cats["cats"], name, desc)
    if e is None:
        return (fallback or cats["default"]), "", "", "none"
    sub = e["default_sub"]
    if e["subs"]:
        se, shits, _ = best(e["subs"], name, desc)
        if se:
            sub, hits = se["name"], hits + shits
    return e["name"], sub, "; ".join(hits), flag

# ---------- extraction ----------
def extract(soup, rule, filename, cats):
    page = {k: get_value(soup, s) for k, s in rule.get("page_fields", {}).items()}
    rows = []
    for node in soup.select(rule["listing"])[:MAX_LISTINGS]:
        row = dict(page)
        for k, s in rule["fields"].items():
            row[k] = get_value(node, s)
        if rule.get("split_vendor"):
            parts = re.split(r"\s+[–—|-]\s+", row.get("item_name", ""))
            if len(parts) > 1:
                row["vendor"] = parts[-1].strip()
                row["item_name"] = " - ".join(parts[:-1]).strip()
        amount, cur = parse_price(row.get("price", ""))
        row["price"], row["currency"] = amount, row.get("currency") or cur
        name = row.get("item_name", "")[:300]
        desc = row.get("description", "")[:2000]
        if rule.get("force_category"):
            cat, sub, hits, flag = rule["force_category"], "", "", "rule"
        else:
            cat, sub, hits, flag = classify(cats, name, desc, rule.get("default_category"))
        row.update(category=cat, subcategory=sub, matched_terms=hits, cat_flag=flag)
        row["market"], row["source_file"] = rule["name"], filename
        rows.append(row)
    return rows

def inspect(path):
    soup = load_html(path)
    print("Title:", printable(soup.title.get_text(strip=True)) if soup.title else "(none)")
    counts, sample = Counter(), {}
    for t in soup.find_all(True):
        key = (t.name, ".".join(t.get("class", [])))
        counts[key] += 1
        sample.setdefault(key, printable(t.get_text(" ", strip=True))[:60])
    for (name, cls), n in counts.most_common(60):
        if n >= 3:
            print(f"{n:5}  {name}{'.' + cls if cls else ''}   e.g. {sample[(name, cls)]!r}")

# ---------- search-summary (_save.json) files ----------
MAX_JSON_BYTES = 20_000_000
SUMMARY_MAX = 32000  # Excel's cell limit is 32,767 characters
SEARCH_FIELDS = ["query", "refined_query", "results_count", "scraped_count",
                 "pivots", "number of dead onion links", "search engine status", "source_file"]
ENGINE_FIELDS = ["Engine", "Status", "source_file"]

def find_key(obj, key):
    """Breadth-first search, so the shallowest match wins wherever the key is nested."""
    queue, i = [obj], 0
    while i < len(queue):
        cur = queue[i]
        i += 1
        if isinstance(cur, dict):
            if key in cur:
                return cur[key]
            queue.extend(cur.values())
        elif isinstance(cur, list):
            queue.extend(cur)
    return None

def to_int(v):
    try:
        return int(float(str(v).replace(",", "").strip()))
    except (ValueError, TypeError):
        return None

def clean_long(v, limit=SUMMARY_MAX):
    v = re.sub(r"\s+", " ", "" if v is None else str(v)).strip()[:limit]
    return "'" + v if v.startswith(FORMULA_START) else v

def cell(v, long=False):
    if isinstance(v, int):
        return str(v)
    return clean_long(v) if long else clean(v)

def write_csv(dest, fields, rows, long_fields=()):
    with open(dest, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow({k: cell(r.get(k), k in long_fields) for k in fields})

def load_json_file(path):
    if path.stat().st_size > MAX_JSON_BYTES:
        print(f"SKIPPED (file too large): {path.name}")
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except ValueError:
        print(f"SKIPPED (not valid JSON): {path.name}")
        return None

def parse_save(path):
    data = load_json_file(path)
    if data is None:
        return None, []
    pivots = find_key(data, "pivots")
    pivots = "; ".join(str(x) for x in pivots) if isinstance(pivots, list) else ""
    dedup = to_int(find_key(data, "results_after_dedup"))
    kept = to_int(find_key(data, "results_kept"))
    dead = dedup - kept if dedup is not None and kept is not None else ""
    pairs = []
    engines = find_key(data, "engines")
    if isinstance(engines, list):
        for e in engines:
            if isinstance(e, dict):
                pairs.append((str(e.get("engine", "")), str(e.get("status", ""))))
    row = {
        "query": find_key(data, "query"),
        "refined_query": find_key(data, "refined_query"),
        "results_count": to_int(find_key(data, "results_count")),
        "scraped_count": to_int(find_key(data, "scraped_count")),
        "pivots": pivots,
        "number of dead onion links": dead,
        "search engine status": ", ".join(f"{e}-{s}" for e, s in pairs),
        "source_file": path.name,
    }
    return row, pairs

def show_keys(path):
    """Prints only key names and value types, never the content."""
    data = load_json_file(path)
    def walk(o, indent=0):
        if isinstance(o, dict):
            for k, v in o.items():
                print("  " * indent + f"{printable(str(k))[:80]} ({type(v).__name__})")
                walk(v, indent + 1)
        elif isinstance(o, list) and o:
            print("  " * indent + f"[list of {len(o)}; first item:]")
            walk(o[0], indent + 1)
    if data is not None:
        walk(data)

def main():
    if len(sys.argv) == 3 and sys.argv[1] == "inspect":
        return inspect(INPUT / sys.argv[2])
    if len(sys.argv) == 3 and sys.argv[1] == "keys":
        return show_keys(INPUT / sys.argv[2])
    cats = compile_cats(json.loads(CATS.read_text(encoding="utf-8")))
    if len(sys.argv) >= 3 and sys.argv[1] == "classify":
        print(classify(cats, " ".join(sys.argv[2:]), ""))
        return
    rules = json.loads(RULES.read_text(encoding="utf-8"))
    ts = f"{datetime.now():%Y%m%d-%H%M%S}"
    out, seen, total = [], set(), 0
    searches, engine_rows = [], []
    for p in sorted(INPUT.iterdir()):
        if p.name.lower().endswith("_save.json"):
            row, pairs = parse_save(p)
            if row:
                searches.append(row)
                engine_rows += [{"Engine": e, "Status": s, "source_file": p.name} for e, s in pairs]
                print(f"{p.name}: search summary read ({len(pairs)} engines)")
            continue
        if p.suffix.lower() not in (".html", ".htm", ".txt"):
            continue
        soup = load_html(p)
        title = soup.title.get_text(strip=True) if soup.title else ""
        rule = pick_rule(rules, p.name, title)
        if not rule:
            print(f"SKIPPED (no matching rule): {p.name}")
            continue
        rows = extract(soup, rule, p.name, cats)
        print(f"{p.name}: {len(rows)} listings ({rule['name']})")
        for r in rows:
            key = tuple(r.get(f, "") for f in FIELDS[:-1])
            if key not in seen:
                seen.add(key)
                out.append(r)
        total += len(rows)
    if out:
        write_csv(OUTPUT / f"items_{ts}.csv", FIELDS, out)
        print(f"Wrote {len(out)} unique item rows ({total} found) to items_{ts}.csv")
    else:
        print("No item rows extracted.")
    if searches:
        write_csv(OUTPUT / f"searches_{ts}.csv", SEARCH_FIELDS, searches)
        write_csv(OUTPUT / f"engines_{ts}.csv", ENGINE_FIELDS, engine_rows)
        print(f"Wrote {len(searches)} search rows to searches_{ts}.csv and {len(engine_rows)} engine rows to engines_{ts}.csv")

main()