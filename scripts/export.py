#!/usr/bin/env python3
# 2026-12-15 手動觸發匯出（排程未跑，push 觸發 workflow）
"""台股 ETF 追蹤公開唯讀版：Firestore 公開唯讀 REST -> 靜態 JSON。

產出 data/board.json（全市場篩選欄位）與 data/details-{0..3}.json（詳情分片）。
純標準函式庫。缺資料欄位省略（前端顯示未取得），不估算填補。
"""
import json
import re
import sys
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path

BASE = ("https://firestore.googleapis.com/v1/projects/yongi-firebase-1"
        "/databases/(default)/documents")
ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"


def _get(url, payload=None):
    import subprocess
    import time
    last = None
    for attempt in range(6):
        try:
            req = urllib.request.Request(
                url, data=json.dumps(payload).encode() if payload else None,
                headers={"Content-Type": "application/json",
                         "User-Agent": "tw-etf-public-export/1.0"})
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            last = exc
            code = getattr(exc, "code", None)
            print(f"fetch retry {attempt + 1}/6 code={code} {url[:90]}",
                  file=sys.stderr, flush=True)
            # Firestore 配額 429：長退避等配額恢復
            time.sleep(45 * (attempt + 1) if code in (429, 503)
                       else 2 * (attempt + 1))
    # curl 備援（部分網路環境會截斷 urllib 讀取）
    cmd = ["curl", "-s", "--fail", "--max-time", "180",
           "-H", "Content-Type: application/json"]
    if payload:
        cmd += ["-X", "POST", "-d", json.dumps(payload)]
    cmd.append(url)
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=200,
                             check=True)
        return json.loads(out.stdout.decode("utf-8"))
    except Exception:
        raise last


def decode(v):
    if not isinstance(v, dict):
        return v
    if "stringValue" in v:
        return v["stringValue"]
    if "integerValue" in v:
        return int(v["integerValue"])
    if "doubleValue" in v:
        return float(v["doubleValue"])
    if "booleanValue" in v:
        return v["booleanValue"]
    if "nullValue" in v:
        return None
    if "timestampValue" in v:
        return v["timestampValue"]
    if "arrayValue" in v:
        return [decode(x) for x in v["arrayValue"].get("values", [])]
    if "mapValue" in v:
        return {k: decode(x) for k, x in
                v["mapValue"].get("fields", {}).items()}
    return None


def doc_fields(doc):
    return {k: decode(v) for k, v in doc.get("fields", {}).items()}


def list_collection(name):
    out, token = {}, None
    while True:
        url = f"{BASE}/{name}?pageSize=400"
        if token:
            url += "&pageToken=" + urllib.parse.quote(token)
        resp = _get(url)
        for doc in resp.get("documents", []):
            out[doc["name"].rsplit("/", 1)[-1]] = doc_fields(doc)
        token = resp.get("nextPageToken")
        if not token:
            return out


def quotes_for(trade_date):
    resp = _get(BASE + ":runQuery", {"structuredQuery": {
        "from": [{"collectionId": "quotes"}],
        "where": {"fieldFilter": {
            "field": {"fieldPath": "trade_date"}, "op": "EQUAL",
            "value": {"stringValue": trade_date}}},
        "limit": 1000}})
    out = {}
    for row in resp:
        if "document" in row:
            f = doc_fields(row["document"])
            if f.get("code"):
                out[f["code"]] = f
    return out


TAG_RULES = [
    ("AI", r"AI|人工智慧|人工智能"),
    ("半導體", r"半導體"),
    ("科技", r"科技|資訊|電子|數位|網路|5G|物聯網|雲端|軟體"),
    ("電力基建", r"電力|基建|基礎建設|公用事業"),
    ("金融", r"金融|銀行|保險|證券"),
    ("高股息", r"高股息|高息|優息|股利"),
    ("ESG永續", r"ESG|永續|公司治理|社會責任"),
    ("電動車", r"電動車|電車|電池|車用"),
    ("醫療生技", r"醫療|生技|健康|製藥"),
]


def is_bond(etf, fund):
    text = (etf.get("type_zh") or "") + (etf.get("theme") or "") \
        + (etf.get("name") or "")
    return "債" in text


def direction_tags(etf, fund):
    if is_bond(etf, fund):
        return []
    text = " ".join(str(x or "") for x in [
        etf.get("name"), fund.get("underlying_index"), etf.get("theme"),
        fund.get("invest_target")])
    return [tag for tag, pat in TAG_RULES if re.search(pat, text)]


def bond_tenor(etf, fund):
    text = (etf.get("name") or "") + (fund.get("underlying_index") or "")
    if re.search(r"短期|短天期|1-3年|1至3年", text):
        return "短期"
    if re.search(r"7-10年|7至10年|10年以上|20年|長期|長天期", text):
        return "長期"
    if re.search(r"3-7年|3至7年|5年|中期|中天期", text):
        return "中期"
    return "未標示年期"


def bond_credit(etf, fund):
    text = (etf.get("name") or "") + (fund.get("underlying_index") or "")
    if re.search(r"非投資|高收益", text):
        return "非投資等級"
    if re.search(r"公債|國債|政府債", text):
        return "政府公債"
    if re.search(r"投資級|投資等級", text):
        return "投資等級"
    return "未標示信用等級"


def r2(x):
    return round(x, 2) if isinstance(x, (int, float)) else x


def put(d, k, v):
    if v is not None:
        d[k] = v


def main():
    meta = _get(BASE + "/meta/latest")
    meta = doc_fields(meta)
    trade_date = meta["trade_date"]
    td = date.fromisoformat(trade_date)
    print(f"trade_date={trade_date} count={meta.get('count')}")

    etfs = list_collection("etfs")
    quotes = quotes_for(trade_date)
    navs = list_collection("nav")
    perfs = list_collection("perf")
    divs = list_collection("dividends")
    upcoming = list_collection("upcoming")
    holdings = list_collection("holdings")
    fundinfo = list_collection("fundinfo")
    tdcc = list_collection("tdcc")
    snaps = list_collection("holdings_snap")
    history = list_collection("history")
    print(f"etfs={len(etfs)} quotes={len(quotes)} nav={len(navs)} "
          f"perf={len(perfs)} div={len(divs)} holdings={len(holdings)} "
          f"fundinfo={len(fundinfo)} tdcc={len(tdcc)} snap={len(snaps)} "
          f"history={len(history)}")

    board = []
    DATA.mkdir(parents=True, exist_ok=True)
    details_chunks = [{}, {}, {}, {}]
    for code in sorted(etfs):
        etf, q = etfs[code], quotes.get(code, {})
        fund = fundinfo.get(code, {})
        nav = navs.get(code, {})
        perf = perfs.get(code, {})
        hold = holdings.get(code, {})
        events = sorted((divs.get(code, {}).get("events") or []),
                        key=lambda e: e.get("ex_date") or "")
        close = q.get("close_price")
        ttm = [e for e in events if e.get("ex_date") and
               td - timedelta(days=365) < date.fromisoformat(e["ex_date"])
               <= td]
        ttm_sum = round(sum(e.get("cash") or 0 for e in ttm), 4)
        ytd_sum = round(sum(e.get("cash") or 0 for e in events
                            if (e.get("ex_date") or "")[:4]
                            == trade_date[:4]), 4)
        yld = round(ttm_sum / close * 100, 2) if close and ttm else None

        top10 = sorted(hold.get("holdings") or [],
                       key=lambda h: -(h.get("weight") or 0))[:10]
        tsmc = next((h["weight"] for h in top10
                     if h.get("name") == "台積電"), None)
        conc = round(sum(h.get("weight") or 0 for h in top10), 2) \
            if top10 else None
        bond = is_bond(etf, fund)
        active = "主動" in (etf.get("type_zh") or "")

        row = {"c": code, "n": etf.get("name")}
        put(row, "iss", etf.get("issuer"))
        put(row, "mk", etf.get("market"))
        put(row, "tz", etf.get("type_zh"))
        put(row, "ld", etf.get("listed_date"))
        put(row, "cl", close)
        put(row, "chg", q.get("price_change"))
        put(row, "pct", q.get("change_pct"))
        if q.get("volume") is not None:
            row["vol"] = round(q["volume"] / 1000)  # 張
        put(row, "yld", yld)
        row["divn"] = len(ttm)
        put(row, "prem", nav.get("latest_premium"))
        put(row, "scale", fund.get("scale_mdj_mn"))
        put(row, "freq", fund.get("dividend_freq"))
        put(row, "fee", fund.get("expense_ratio_pct"))
        put(row, "inc", fund.get("inception_date"))
        put(row, "r1m", perf.get("ret_1m"))
        put(row, "r3m", perf.get("ret_3m"))
        put(row, "r1y", perf.get("ret_1y"))
        put(row, "vola", fund.get("ann_vol_pct"))
        put(row, "tsmc", tsmc)
        put(row, "conc", conc)
        tags = direction_tags(etf, fund)
        if tags:
            row["tags"] = tags
        if bond:
            row["bond"] = 1
            row["tenor"] = bond_tenor(etf, fund)
            row["credit"] = bond_credit(etf, fund)
        if active:
            row["act"] = 1
            put(row, "mgr", fund.get("manager"))
        board.append(row)

        # ---- detail ----
        bars = sorted(history.get(code, {}).get("bars") or [],
                      key=lambda b: b.get("d") or "")
        closes = [(b["d"], b.get("c")) for b in bars if b.get("d")]
        ev_out = []
        for i, e in enumerate(events):
            ann = None
            ex = e.get("ex_date")
            if ex and i > 0 and events[i - 1].get("ex_date"):
                gap = (date.fromisoformat(ex) - date.fromisoformat(
                    events[i - 1]["ex_date"])).days
                prev_close = None
                for d, c in closes:
                    if d < ex:
                        prev_close = c
                    else:
                        break
                if gap > 0 and prev_close:
                    ann = round((e.get("cash") or 0) / prev_close
                                * 365 / gap * 100, 2)
            ev_out.append([ex, e.get("cash"), e.get("pay_date"), ann])
        ev_out.reverse()

        up = upcoming.get(code, {})
        t = tdcc.get(code, {})
        snap_list = (snaps.get(code, {}).get("snaps") or [])[-2:]
        detail = {
            "code": code, "name": etf.get("name"),
            "issuer": etf.get("issuer"), "market": etf.get("market"),
            "type_zh": etf.get("type_zh"), "theme": etf.get("theme"),
            "listed_date": etf.get("listed_date"),
            "trade_date": trade_date, "close": close,
            "chg": q.get("price_change"), "pct": q.get("change_pct"),
            "vol_lots": round(q["volume"] / 1000)
            if q.get("volume") is not None else None,
            "tags": tags,
            "basic": {
                "index": fund.get("underlying_index"),
                "target": fund.get("invest_target"),
                "region": fund.get("invest_region"),
                "inception": fund.get("inception_date"),
                "constituents": fund.get("constituents_n"),
                "scale_mn": fund.get("scale_mdj_mn"),
                "scale_asof": fund.get("scale_mdj_as_of"),
                "freq": fund.get("dividend_freq"),
                "mgmt_fee": fund.get("mgmt_fee_pct"),
                "expense": fund.get("expense_ratio_pct"),
                "expense_note": fund.get("expense_note"),
                "manager": fund.get("manager"),
                "beneficiaries": fund.get("beneficiaries"),
                "beneficiaries_asof": fund.get("beneficiaries_as_of"),
                "ann_vol": fund.get("ann_vol_pct"),
            },
            "nav": {
                "asof": nav.get("as_of"),
                "latest_nav": nav.get("latest_nav"),
                "latest_close": nav.get("latest_close"),
                "premium": nav.get("latest_premium"),
                "rows": [[r.get("d"), r.get("nav"), r.get("close"),
                          r.get("premium")]
                         for r in (nav.get("rows") or [])],
            },
            "perf": {k: perf.get("ret_" + k) for k in
                     ["1m", "3m", "6m", "1y", "2y", "3y", "5y", "ytd",
                      "since"]},
            "div": {
                "yield": yld, "ttm_sum": ttm_sum, "ttm_count": len(ttm),
                "ytd_sum": ytd_sum, "events": ev_out,
                "upcoming": {"ex": up.get("ex_date"),
                             "amount": up.get("amount"),
                             "pay": up.get("pay_date"),
                             "note": up.get("note")} if up else None,
            },
            "holdings": {
                "asof": hold.get("as_of"),
                "total": len(hold.get("holdings") or []),
                "top": [[h.get("name"), h.get("weight"),
                         h.get("shares_k")]
                        for h in sorted(hold.get("holdings") or [],
                                        key=lambda h: -(h.get("weight")
                                                        or 0))[:20]],
                "industries": [[i.get("name"), i.get("weight")]
                               for i in (hold.get("industries") or [])],
                "industries_asof": hold.get("industries_as_of"),
            },
            "tdcc": {
                "asof": t.get("as_of"), "total": t.get("total_holders"),
                "b1000p": t.get("big1000_people"),
                "b1000pct": t.get("big1000_pct"),
                "b400p": t.get("big400_people"),
                "b400pct": t.get("big400_pct"),
                "history": [[h.get("d"), h.get("total"),
                             h.get("b1000_pct"), h.get("b400_pct")]
                            for h in (t.get("history") or [])],
            } if t else None,
            "snap": [{"d": s.get("d"),
                      "top10": [[h.get("name"), h.get("weight")]
                                for h in (s.get("top10") or [])]}
                     for s in snap_list],
            "bars": {
                "d": [b["d"] for b in bars[-180:]],
                "o": [r2(b.get("o")) for b in bars[-180:]],
                "h": [r2(b.get("h")) for b in bars[-180:]],
                "l": [r2(b.get("l")) for b in bars[-180:]],
                "c": [r2(b.get("c")) for b in bars[-180:]],
                "v": [round((b.get("v") or 0) / 1000)
                      for b in bars[-180:]],
            },
        }
        details_chunks[sum(code.encode()) % 4][code] = detail

    for i, chunk in enumerate(details_chunks):
        (DATA / f"details-{i}.json").write_text(
            json.dumps(chunk, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8")
    (DATA / "board.json").write_text(json.dumps(
        {"trade_date": trade_date, "count": len(board), "rows": board},
        ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    err_file = DATA / "export-error.txt"
    if err_file.exists():
        err_file.unlink()
    print(f"board rows={len(board)} trade_date={trade_date}")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        import traceback
        DATA.mkdir(parents=True, exist_ok=True)
        (DATA / "export-error.txt").write_text(
            traceback.format_exc(), encoding="utf-8")
        traceback.print_exc()
        # 暫時診斷：回 0 讓 commit 步驟把錯誤檔推上來供查閱
        sys.exit(0)
