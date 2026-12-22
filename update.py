#!/usr/bin/env python3
"""抓證交所、櫃買中心、期交所的盤後公開資料，寫成 docs/data/YYYY-MM-DD.json。
用法：python3 update.py            最近一個有資料的交易日
      python3 update.py 2026-12-21 指定日期
只用 Python 標準函式庫。"""
import collections, datetime as dt, json, pathlib, re, sys, time, urllib.parse, urllib.request

OUT = pathlib.Path(__file__).parent / "docs" / "data"
TWSE = "https://www.twse.com.tw/rwd/zh/"
TPEX = "https://www.tpex.org.tw/www/zh-tw/"
TOP = 20
STOCK = re.compile(r"[1-9]\d{3}")          # 四碼個股；排除 ETF、權證、特別股


def get(url, **params):
    if params:
        url += "?" + urllib.parse.urlencode(params, safe="/")
    err = None
    for wait in (3, 15, 45):
        time.sleep(wait)                    # 放慢速度，避免被來源網站擋下
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=150) as r:
                return json.loads(r.read().decode("utf-8-sig"))
        except Exception as e:
            err = e
            print(f"重試 {url}：{e}", file=sys.stderr)
    raise RuntimeError(f"抓不到 {url}：{err}")


def num(s):
    s = re.sub(r"<[^>]*>|[,\s]", "", str(s))
    try:
        return float(s)
    except ValueError:
        return None


def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def table(tables, word):
    for t in tables:
        if word in (t.get("title") or "") and t.get("data"):
            return t
    raise RuntimeError(f"資料格式變了，找不到「{word}」")


def index_row(day):
    """大盤當日資料；休市或尚未公布時回傳 None"""
    j = get(TWSE + "afterTrading/FMTQIK", date=f"{day:%Y%m%d}", response="json")
    key = f"{day.year - 1911}/{day:%m/%d}"
    for r in j.get("data") or []:
        if r[0].strip() == key:
            f = dict(zip(j["fields"], r))
            close, chg = num(f["發行量加權股價指數"]), num(f["漲跌點數"])
            return {"index": close, "change": chg, "change_pct": round(chg / (close - chg) * 100, 2),
                    "turnover": round(num(f["成交金額"]) / 1e8)}
    return None


def pct(close, chg):
    return None if not close or chg is None or close == chg else round(chg / (close - chg) * 100, 2)


def twse(day):
    d = f"{day:%Y%m%d}"
    quotes, net = {}, {}
    j = get(TWSE + "afterTrading/MI_INDEX", date=d, type="ALLBUT0999", response="json")
    need(j.get("stat") == "OK" and j.get("date") == d, "證交所收盤行情尚未公布")
    t = table(j["tables"], "每日收盤行情")
    ix = {n: i for i, n in enumerate(t["fields"])}
    for r in t["data"]:
        code = r[ix["證券代號"]].strip()
        if not STOCK.fullmatch(code):
            continue
        sign = re.sub(r"<[^>]*>", "", r[ix["漲跌(+/-)"]]).strip()
        close, diff = num(r[ix["收盤價"]]), num(r[ix["漲跌價差"]])
        chg = None if sign == "X" or diff is None else -diff if sign == "-" else diff
        quotes[code] = {"name": r[ix["證券名稱"]].strip(), "market": "市", "close": close, "pct": pct(close, chg)}
    j2 = get(TWSE + "afterTrading/MI_INDEX", date=d, type="MS", response="json")
    b = {}
    for r in table(j2["tables"], "漲跌證券數")["data"]:
        m = re.match(r"([\d,]+)(?:\((\d+)\))?", r[2])
        b[r[0][:2]] = (int(m[1].replace(",", "")), int(m[2]) if m[2] else None)
    breadth = {"market": "上市", "up": b["上漲"][0], "down": b["下跌"][0], "flat": b["持平"][0],
               "limit_up": b["上漲"][1], "limit_down": b["下跌"][1]}
    for who, api in (("外資", "TWT38U"), ("投信", "TWT44U")):
        j = get(TWSE + "fund/" + api, date=d, response="json")
        need(j.get("stat") == "OK" and j.get("date") == d and j.get("data"), f"證交所{who}買賣超尚未公布")
        need(j["fields"][-1] == "買賣超股數", f"證交所{who}買賣超欄位變了")
        net[who] = {r[1].strip(): num(r[-1]) for r in j["data"]}
    j = get(TWSE + "fund/BFI82U", type="day", dayDate=d, response="json")
    need(j.get("stat") == "OK" and j.get("date") == d, "證交所法人總額尚未公布")
    v = {r[0].strip(): num(r[3]) for r in j["data"]}
    total = {"foreign": v["外資及陸資(不含外資自營商)"], "trust": v["投信"],
             "dealer": v["自營商(自行買賣)"] + v["自營商(避險)"]}
    return quotes, breadth, net, total


def tpex(day):
    d, compact = f"{day:%Y/%m/%d}", f"{day:%Y%m%d}"
    quotes, net = {}, {}

    def one(api, **p):
        j = get(TPEX + api, date=d, response="json", **p)
        need(j.get("date") == compact and j["tables"][0].get("data"), f"櫃買中心資料尚未公布：{api}")
        return j["tables"][0]

    t = one("afterTrading/dailyQuotes", type="EW")
    ix = {n: i for i, n in enumerate(t["fields"])}
    for r in t["data"]:
        code = r[ix["代號"]].strip()
        if STOCK.fullmatch(code):
            close = num(r[ix["收盤"]])
            quotes[code] = {"name": r[ix["名稱"]].strip(), "market": "櫃", "close": close, "pct": pct(close, num(r[ix["漲跌"]]))}
    t = one("afterTrading/highlight")
    h = dict(zip(t["fields"], t["data"][0]))
    g = lambda k: int(num(h[k]))
    breadth = {"market": "上櫃", "up": g("上漲家數"), "down": g("下跌家數"), "flat": g("平盤家數"),
               "limit_up": g("漲停家數"), "limit_down": g("跌停家數")}
    for who, api in (("外資", "qfiiStat"), ("投信", "sitcStat")):
        net[who] = {}
        for side in ("buy", "sell"):
            t = one("insti/" + api, type="Daily", searchType=side)
            need("買賣超(張數)" == t["fields"][-1], f"櫃買中心{who}欄位變了")
            net[who].update({r[1].strip(): num(r[-1]) * 1000 for r in t["data"]})
    v = {r[0].strip(): num(r[3]) for r in one("insti/summary", type="Daily")["data"]}
    return quotes, breadth, net, {"foreign": v["外資及陸資合計"], "trust": v["投信"], "dealer": v["自營商合計"]}


def futures():
    """有股票期貨的代號。失敗時不影響日報，只是少了「期」標記"""
    try:
        rows = get("https://openapi.taifex.com.tw/v1/SSFLists")
        cols = collections.defaultdict(set)
        for r in rows:
            for k, x in r.items():
                if STOCK.fullmatch(str(x).strip()):
                    cols[k].add(str(x).strip())
        best = max(cols.values(), key=len, default=set())
        return best if len(best) >= 50 else set()
    except Exception as e:
        print("股票期貨清單略過：", e, file=sys.stderr)
        return set()


def rank(quotes, net, fut):
    out = []
    for who in ("外資", "投信"):
        rows = []
        for code, shares in net[who].items():
            q = quotes.get(code)
            if q and q["close"] and shares:
                rows.append((shares * q["close"] / 1e8, code, shares, q))
        rows.sort(key=lambda r: r[0])
        for side, part in (("買超", rows[::-1][:TOP]), ("賣超", rows[:TOP])):
            for amt, code, shares, q in part:
                if (amt > 0) == (side == "買超"):
                    out.append({"who": who, "side": side, "code": code, "name": q["name"], "market": q["market"],
                                "futures": int(code in fut), "change_pct": q["pct"],
                                "lots": round(shares / 1000), "amount": round(amt, 1)})
    return out


def build(day, market):
    qa, ba, na, ta = twse(day)
    qb, bb, nb, tb = tpex(day)
    need(len(qa) > 800 and len(qb) > 600, f"個股檔數異常：上市 {len(qa)}、上櫃 {len(qb)}")
    quotes = {**qa, **qb}
    net = {w: {**na[w], **nb[w]} for w in na}
    tot = {k: round((ta[k] + tb[k]) / 1e8, 1) for k in ta}
    ranks = rank(quotes, net, futures())
    need(len(ranks) >= TOP * 2, "排行筆數太少")
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    return {"updated": now.strftime("%Y-%m-%d %H:%M"),
            "market": [{"date": f"{day:%Y-%m-%d}", **market, **tot, "total": round(sum(ta.values()) / 1e8 + sum(tb.values()) / 1e8, 1)}],
            "breadth": [ba, bb], "ranks": ranks}


def main():
    arg = sys.argv[1].strip() if len(sys.argv) > 1 else ""
    if arg:
        days = [dt.date.fromisoformat(arg)]
    else:
        now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
        start = now.date() - dt.timedelta(days=0 if now.hour >= 15 else 1)
        days = [start - dt.timedelta(days=i) for i in range(12)]
    for day in days:
        if day.weekday() < 5:
            m = index_row(day)
            if m:
                break
    else:
        sys.exit("這段期間沒有交易日資料")
    data = build(day, m)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{day}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    dates = sorted((p.stem for p in OUT.glob("20*.json")), reverse=True)
    (OUT / "dates.json").write_text(json.dumps(dates), encoding="utf-8")
    print(f"完成 {day}：{len(data['ranks'])} 筆排行")


if __name__ == "__main__":
    main()
