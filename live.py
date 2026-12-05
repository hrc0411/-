#!/usr/bin/env python3
"""Small LIVE mirror of one paper account on Crypto.com Exchange perpetuals (rules: LIVE.md).

Copies the opens/closes of the paper account LIVE_ACCOUNT (default 4h-v4) with a tiny fixed notional.
Exchange-side protection: every position gets a STOP_LOSS and a TAKE_PROFIT trigger order that is
REDUCE_ONLY and attached to the position, so a leftover trigger can never open a new position.

Modes
  shadow : default. No orders. Fills are recorded at the real Crypto.com order book (best bid/ask),
           so slippage vs. the paper account is still measured.
  live   : only when env CDC_API_KEY, CDC_API_SECRET are set AND env LIVE_ENABLED == "1" AND the
           file live/STOP does not exist. Sends REAL orders.
  STOP   : if live/STOP exists, every live position is closed at market, all orders are cancelled
           and no new trades are opened.

Run after engine.py. Idempotent. Stdlib only.
"""
import csv, hashlib, hmac, json, os, sys, time, urllib.request
from datetime import datetime, timezone, timedelta
from decimal import Decimal, ROUND_DOWN

import engine as E

ROOT = E.ROOT
DIR = os.path.join(ROOT, "live")
BASE = "https://api.crypto.com/exchange/v1/"
SGT = timezone(timedelta(hours=8))

LIVE_ACCOUNT = "4h-v4"
NOTIONAL = 20.0            # USD per trade
MAX_OPEN = 4               # positions at the same time
DAILY_LOSS = 5.0           # USD; once today's loss reaches this, no new trades until the next SGT day
MIN_USD_CASH = 800.0       # USD; live mode opens nothing new while the account's USD cash is below this
ENTRY_MAX_AGE = 50 * 60_000  # only copy a paper entry if it happened in the last 50 minutes
REF_PRICE_TYPE = "MARK_PRICE"  # trigger reference: mark price is harder to spike than last trade
INST = {c: f"{c}USD-PERP" for c in E.COINS}

KEY, SECRET = os.environ.get("CDC_API_KEY", ""), os.environ.get("CDC_API_SECRET", "")
STOP_FILE = os.path.join(DIR, "STOP")


# ---------------------------------------------------------------- API
def _http(url, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", "User-Agent": "paper-sim/0.1"},
                                 method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode())
        except Exception:
            return {"code": e.code, "message": str(e)}


def public(method, **params):
    q = "&".join(f"{k}={v}" for k, v in params.items())
    j = _http(BASE + method + ("?" + q if q else ""))
    if j.get("code") != 0:
        raise RuntimeError(f"{method}: {j.get('code')} {j.get('message')}")
    return j["result"]


def _pstr(obj, level=0):
    """Parameter string for the signature (official algorithm, MAX_LEVEL = 3)."""
    if level >= 3:
        return str(obj)
    out = ""
    for k in sorted(obj):
        out += k
        v = obj[k]
        if v is None:
            out += "null"
        elif isinstance(v, list):
            for x in v:
                out += _pstr(x, level + 1) if isinstance(x, dict) else str(x)
        else:
            out += str(v)
    return out


def private(method, **params):
    nonce = int(time.time() * 1000)
    body = {"id": nonce, "method": method, "api_key": KEY, "params": params, "nonce": nonce}
    payload = method + str(nonce) + KEY + _pstr(params) + str(nonce)
    body["sig"] = hmac.new(SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()
    j = _http(BASE + method, body)
    time.sleep(0.25)
    if j.get("code") != 0:
        raise RuntimeError(f"{method}: {j.get('code')} {j.get('message')} {j.get('original', '')}")
    return j.get("result") or {}


# ---------------------------------------------------------------- helpers
_INSTR = {}


def instr(coin):
    if not _INSTR:
        for x in public("public/get-instruments")["data"]:
            _INSTR[x["symbol"]] = x
    return _INSTR[INST[coin]]


def fmt_px(coin, px):
    t = Decimal(instr(coin)["price_tick_size"])
    return format((Decimal(str(px)) / t).quantize(Decimal(1), rounding="ROUND_HALF_UP") * t, "f")


def fmt_qty(coin, q):
    t = Decimal(instr(coin)["qty_tick_size"])
    return format((Decimal(str(q)) / t).quantize(Decimal(1), rounding=ROUND_DOWN) * t, "f")


def book(coin):
    d = public("public/get-book", instrument_name=INST[coin], depth=10)["data"][0]
    return float(d["bids"][0][0]), float(d["asks"][0][0])


def now_ms():
    return int(time.time() * 1000)


def fmt_t(ms):
    return datetime.fromtimestamp(ms / 1000, SGT).strftime("%Y-%m-%d %H:%M")


def load():
    p = os.path.join(DIR, "state.json")
    if os.path.exists(p):
        return json.load(open(p))
    return {"account": LIVE_ACCOUNT, "notional": NOTIONAL, "start_ms": now_ms(), "positions": {}, "done": {},
            "realized": 0.0, "fees": 0.0, "closed": 0, "wins": 0, "daily": {}, "equity": [], "events": []}


def save(st):
    os.makedirs(DIR, exist_ok=True)
    json.dump(st, open(os.path.join(DIR, "state.json"), "w"), ensure_ascii=False, indent=1)


LOG = []


def log(msg):
    LOG.append(f"- {msg}")
    print("[live]", msg)


def trade_row(row):
    p = os.path.join(DIR, "trades.csv")
    new = not os.path.exists(p)
    with open(p, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["mode", "coin", "side", "qty", "entry_time", "entry", "paper_entry", "exit_time", "exit",
                        "paper_exit", "reason", "gross", "fees", "net"])
        w.writerow(row)


def paper_exit(coin, entry_ms):
    """Exit price/reason of the paper trade that started at entry_ms (None if not found)."""
    p = os.path.join(E.acct_dir(LIVE_ACCOUNT), "trades.csv")
    if not os.path.exists(p):
        return None, None
    for r in reversed(list(csv.DictReader(open(p)))):
        if r["coin"] == coin and r["entry_time"] == E.fmt_t(entry_ms):
            return float(r["exit"]), r["reason"]
    return None, None


# ---------------------------------------------------------------- live order flow
def wait_fill(order_id, tries=12):
    for _ in range(tries):
        try:
            o = private("private/get-order-detail", order_id=str(order_id))
        except RuntimeError:
            o = {}
        if o.get("status") in ("FILLED", "CANCELED", "REJECTED", "EXPIRED"):
            return o
        time.sleep(1)
    return o


def ex_positions():
    out = {}
    for x in private("private/get-positions").get("data", []):
        for c, name in INST.items():
            if x.get("instrument_name") == name and not x.get("isolation_id"):
                out[c] = float(x["quantity"])
    return out


def cancel_triggers(coin):
    for m, kw in (("private/advanced/cancel-all-orders", {"type": "ALL"}), ("private/cancel-all-orders", {"type": "ALL"})):
        try:
            private(m, instrument_name=INST[coin], **kw)
        except RuntimeError as e:
            log(f"{coin} 撤单提示：{e}")


def place_triggers(coin, p):
    """Reduce-only SL and TP attached to the cross-margin position."""
    close_side = "BUY" if p["side"] == "short" else "SELL"
    common = dict(instrument_name=INST[coin], side=close_side, quantity=p["qty"], exec_inst=["REDUCE_ONLY"],
                  attach_isolation_id="0", ref_price_type=REF_PRICE_TYPE)
    sl = private("private/advanced/create-order", type="STOP_LOSS", ref_price=fmt_px(coin, p["stop"]),
                 client_oid=f"sl{now_ms()}", **common)
    tp = private("private/advanced/create-order", type="TAKE_PROFIT", ref_price=fmt_px(coin, p["target"]),
                 client_oid=f"tp{now_ms()}", **common) if p.get("target") else {}
    p["sl_oid"], p["tp_oid"] = str(sl.get("order_id", "")), str(tp.get("order_id", ""))


def closing_fills(coin, p):
    """VWAP and fees of fills that reduced the position since it was opened."""
    close_side = "BUY" if p["side"] == "short" else "SELL"
    data = private("private/get-trades", instrument_name=INST[coin], start_time=p["open_ms"], limit=100).get("data", [])
    fills = [t for t in data if t.get("side") == close_side and str(t.get("order_id")) != str(p.get("open_oid"))]
    q = sum(float(t["traded_quantity"]) for t in fills)
    if not q:
        return None, 0.0
    vwap = sum(float(t["traded_quantity"]) * float(t["traded_price"]) for t in fills) / q
    return vwap, -sum(float(t.get("fees", 0)) for t in fills)


# ---------------------------------------------------------------- bookkeeping
def record_close(st, coin, p, exit_px, exit_fee, reason):
    q = float(p["qty"])
    d = 1 if p["side"] == "long" else -1
    gross = d * q * (exit_px - p["entry"])
    fees = p.get("entry_fee", 0.0) + exit_fee
    net = gross - fees
    pe, _ = paper_exit(coin, p["paper_entry_ms"])
    trade_row([p["mode"], coin, p["side"], p["qty"], fmt_t(p["open_ms"]), p["entry"], p["paper_entry"], fmt_t(now_ms()),
               round(exit_px, 8), pe if pe is not None else "", reason, round(gross, 4), round(fees, 4), round(net, 4)])
    st["realized"] += net
    st["fees"] += fees
    st["closed"] += 1
    st["wins"] += net > 0
    day = datetime.now(SGT).strftime("%Y-%m-%d")
    st["daily"][day] = round(st["daily"].get(day, 0.0) + net, 4)
    del st["positions"][coin]
    log(f"**平{'空' if p['side']=='short' else '多'} {coin}**（{p['mode']}）@ {exit_px:.6g}，{reason}；毛利 {gross:+.3f}，费 {fees:.3f}，净 {net:+.3f} USD")


def taker_fee(coin, notional):
    return notional * 0.0005   # shadow estimate only (live uses the exchange's reported fees)


def run():
    mode = "live" if (KEY and SECRET and os.environ.get("LIVE_ENABLED") == "1") else "shadow"
    stop_all = os.path.exists(STOP_FILE)
    st = load()
    sim = E.load_state(LIVE_ACCOUNT) or {"positions": {}}
    sim_pos = sim["positions"]
    t = now_ms()
    day = datetime.now(SGT).strftime("%Y-%m-%d")
    have_keys = bool(KEY and SECRET)
    exq = ex_positions() if have_keys and any(p["mode"] == "live" for p in st["positions"].values()) else {}

    # 1) manage what we hold
    for coin, p in list(st["positions"].items()):
        live = p["mode"] == "live"
        if live and not have_keys:
            log(f"{coin} 是实盘持仓，但本次运行没有 API 密钥 → 无法管理（交易所止损单仍在）")
            continue
        if live and abs(exq.get(coin, 0.0)) == 0:
            px, fee = closing_fills(coin, p)
            cancel_triggers(coin)
            record_close(st, coin, p, px if px else p["entry"], fee, "交易所止损/止盈单触发" if px else "交易所已无持仓（原因未知，请核对）")
            continue
        sp = sim_pos.get(coin)
        same = sp is not None and sp["entry_ms"] == p["paper_entry_ms"]
        if stop_all or not same:
            reason = "STOP 开关：全部平仓" if stop_all else "模拟盘已平仓 → 跟随平仓"
            if live:
                cancel_triggers(coin)
                private("private/close-position", instrument_name=INST[coin], type="MARKET")
                time.sleep(2)
                px, fee = closing_fills(coin, p)
                if px is None:
                    log(f"{coin} 平仓已提交，暂未查到成交，下次运行再核对")
                    continue
                record_close(st, coin, p, px, fee, reason)
            else:
                pe, pr = paper_exit(coin, p["paper_entry_ms"])
                if pr and ("止" in pr and "时间" not in pr):   # stop / target fills happen at the trigger level
                    px = pe
                else:
                    bid, ask = book(coin)
                    px = ask if p["side"] == "short" else bid
                record_close(st, coin, p, px, taker_fee(coin, float(p["qty"]) * px), reason + (f"（{pr}）" if pr else ""))
            continue
        if abs(sp["stop"] - p["stop"]) > 1e-12 or abs((sp.get("target") or 0) - (p.get("target") or 0)) > 1e-12:
            p["stop"], p["target"] = sp["stop"], sp.get("target")
            if live:
                cancel_triggers(coin)
                place_triggers(coin, p)
            log(f"{coin} 跟随模拟盘调整：止损 {p['stop']:.6g}，目标 {p['target']:.6g}")

    # 2) daily loss guard
    halted = st["daily"].get(day, 0.0) <= -DAILY_LOSS
    if halted:
        log(f"今日已亏 {st['daily'][day]:.2f} USD ≥ {DAILY_LOSS} → 今天不再开新仓")

    # 2b) USD cash guard (live only): losses are settled in USD; never let them eat into other assets
    if mode == "live" and not halted and any(f"{c}@{sp['entry_ms']}" not in st["done"] and c not in st["positions"] for c, sp in sim_pos.items()):
        try:
            b = private("private/user-balance").get("data", [{}])[0]
            usd = sum(float(a.get("quantity") or 0) for a in b.get("position_balances", []) if a.get("instrument_name") == "USD")
            st["usd_cash"] = round(usd, 2)
            if usd < MIN_USD_CASH:
                halted = True
                log(f"⚠ 账户 USD 现金 {usd:.2f} < {MIN_USD_CASH:.0f} → 不开新仓（已有仓位照常管理）。请检查账户")
        except RuntimeError as e:
            halted = True
            log(f"查询 USD 余额失败（{e}）→ 本次不开新仓")

    # 3) copy new paper entries
    for coin, sp in sim_pos.items():
        key = f"{coin}@{sp['entry_ms']}"
        if coin in st["positions"] or key in st["done"]:
            continue
        st["done"][key] = t
        age = t - sp["entry_ms"]
        if age > ENTRY_MAX_AGE:
            log(f"{coin} 模拟盘持仓开于 {E.fmt_t(sp['entry_ms'])}，已超过 {ENTRY_MAX_AGE // 60000} 分钟 → 不追")
            continue
        if stop_all or halted or len(st["positions"]) >= MAX_OPEN:
            log(f"{coin} 有新信号但{'STOP 开关已开' if stop_all else '今日亏损已到上限' if halted else f'已持仓 {MAX_OPEN} 笔'} → 不开")
            continue
        bid, ask = book(coin)
        side = sp["side"]
        ref = bid if side == "short" else ask
        qty = fmt_qty(coin, NOTIONAL / ref)
        if Decimal(qty) <= 0:
            log(f"{coin} 数量取整后为 0 → 不开")
            continue
        # stop must still be on the losing side of the current price, otherwise skip
        if (side == "short" and sp["stop"] <= ask) or (side == "long" and sp["stop"] >= bid):
            log(f"{coin} 现价已越过模拟盘止损 {sp['stop']:.6g} → 不开")
            continue
        p = {"mode": mode, "side": side, "qty": qty, "paper_entry": sp["entry"], "paper_entry_ms": sp["entry_ms"],
             "stop": sp["stop"], "target": sp.get("target"), "open_ms": t}
        if mode == "live":
            o = private("private/create-order", instrument_name=INST[coin], side="SELL" if side == "short" else "BUY",
                        type="MARKET", quantity=qty, client_oid=f"op{t}{coin}")
            f = wait_fill(o["order_id"])
            if f.get("status") != "FILLED":
                log(f"{coin} 市价单未成交（{f.get('status')}）→ 放弃")
                continue
            p.update(entry=float(f["avg_price"]), entry_fee=abs(float(f.get("cumulative_fee") or 0)), open_oid=str(o["order_id"]))
            st["positions"][coin] = p
            try:
                place_triggers(coin, p)
            except RuntimeError as e:
                log(f"{coin} 止损/止盈单挂单失败（{e}）→ 立即平仓")
                private("private/close-position", instrument_name=INST[coin], type="MARKET")
                time.sleep(2)
                px, fee = closing_fills(coin, p)
                record_close(st, coin, p, px or p["entry"], fee, "保护单挂单失败，立即平仓")
                continue
        else:
            p.update(entry=ref, entry_fee=taker_fee(coin, float(qty) * ref))
            st["positions"][coin] = p
        slip = (p["entry"] / sp["entry"] - 1) * (1 if side == "long" else -1)
        log(f"**开{'空' if side=='short' else '多'} {coin}**（{mode}）{qty} @ {p['entry']:.6g}（模拟盘 {sp['entry']:.6g}，"
            f"{'不利' if slip > 0 else '有利'}偏差 {abs(slip):.3%}）；止损 {p['stop']:.6g}，目标 {p['target']:.6g}")

    # 4) equity
    if have_keys:
        try:
            b = private("private/user-balance").get("data", [{}])[0]
            st["equity"].append({"t": t, "margin_balance": float(b.get("total_margin_balance", 0)),
                                 "available": float(b.get("total_available_balance", 0))})
            st["equity"] = st["equity"][-2000:]
        except RuntimeError as e:
            log(f"查询余额失败：{e}")
    if stop_all and not st["positions"]:
        st["stopped"] = True
    st["mode"], st["updated"], st["updated_ms"] = mode, fmt_t(t) + " SGT", t
    st["done"] = {k: v for k, v in st["done"].items() if t - v < 7 * 86_400_000}
    return st, mode


def main():
    try:
        st, mode = run()
    except Exception as e:  # never break the paper loop
        print(f"[live] ERROR {e}", file=sys.stderr)
        os.makedirs(DIR, exist_ok=True)
        with open(os.path.join(DIR, "log.md"), "a") as f:
            f.write(f"## {fmt_t(now_ms())} 运行出错\n\n- {e}\n\n")
        return
    old = load()
    changed = LOG or old.get("positions") != st["positions"] or (st["equity"] and st["equity"] != old.get("equity"))
    if not changed:
        print("[live] no change")
        return
    save(st)
    if LOG:
        p = os.path.join(DIR, "log.md")
        new = not os.path.exists(p)
        with open(p, "a") as f:
            if new:
                f.write(f"# Crypto.com 小额实盘日志（镜像 {LIVE_ACCOUNT}，每笔 {NOTIONAL:.0f} USD，时间为新加坡时间）\n\n")
            f.write(f"## {fmt_t(now_ms())}（{mode}）\n\n" + "\n".join(LOG) + "\n\n")
    tp = os.path.join(DIR, "trades.csv")
    trades = list(csv.DictReader(open(tp))) if os.path.exists(tp) else []
    json.dump({"state": st, "trades": trades, "config": {"account": LIVE_ACCOUNT, "notional": NOTIONAL, "max_open": MAX_OPEN,
               "daily_loss": DAILY_LOSS, "ref_price_type": REF_PRICE_TYPE}},
              open(os.path.join(ROOT, "docs", "live.json"), "w"), ensure_ascii=False)


def check():
    """Read-only key check: prints balance and open perpetual positions. No orders."""
    if not (KEY and SECRET):
        print("CHECK: CDC_API_KEY / CDC_API_SECRET not set")
        sys.exit(1)
    try:
        b = private("private/user-balance").get("data", [{}])[0]
        print(f"CHECK OK: key works. margin balance {float(b.get('total_margin_balance', 0)):.2f} USD, "
              f"available {float(b.get('total_available_balance', 0)):.2f} USD")
        for a in b.get("position_balances", []):
            print(f"CHECK asset {a.get('instrument_name')}: qty {a.get('quantity')}, market value {float(a.get('market_value') or 0):.2f} USD, "
                  f"collateral weight {a.get('collateral_weight')}, counts as margin {float(a.get('collateral_amount') or 0):.2f} USD")
        usd = sum(float(a.get("quantity") or 0) for a in b.get("position_balances", []) if a.get("instrument_name") == "USD")
        print(f"CHECK USD cash {usd:.2f} (guard: no new trades below {MIN_USD_CASH:.0f})")
        print(f"CHECK totals: cash balance {b.get('total_cash_balance')}, collateral value {b.get('total_collateral_value')}, "
              f"initial margin in use {b.get('total_initial_margin')}, position limit {b.get('position_limit')}")
        pos = [(x["instrument_name"], x["quantity"]) for x in private("private/get-positions").get("data", [])]
        print(f"CHECK open positions: {pos or 'none'}")
        print(f"CHECK LIVE_ENABLED={os.environ.get('LIVE_ENABLED') or '(not set)'} -> mode would be "
              f"{'live' if os.environ.get('LIVE_ENABLED') == '1' else 'shadow'}")
    except RuntimeError as e:
        print(f"CHECK FAILED: {e}")
        sys.exit(1)


def selftest():
    """Tiny REAL round trip on DOGEUSD-PERP: buy the minimum quantity, attach reduce-only SL/TP, verify,
    cancel them and close. Asks for confirmation. Writes no files."""
    coin, inst = "DOGE", INST["DOGE"]
    if not (KEY and SECRET):
        sys.exit("请先设置 CDC_API_KEY 和 CDC_API_SECRET")
    b = private("private/user-balance").get("data", [{}])[0]
    print(f"1) 密钥可读：保证金余额 {float(b.get('total_margin_balance', 0)):.2f} USD")
    if abs(ex_positions().get(coin, 0.0)) > 0:
        sys.exit("账户已有 DOGEUSD-PERP 持仓，为避免混淆不做测试")
    bid, ask = book(coin)
    qty = instr(coin)["qty_tick_size"]
    print(f"2) 将以市价 买入 {qty} DOGE（约 {float(qty) * ask:.2f} USD），随后立即平仓。")
    if input("   确认真实下单请输入 YES：").strip() != "YES":
        sys.exit("已取消，未下单")
    o = private("private/create-order", instrument_name=inst, side="BUY", type="MARKET", quantity=qty, client_oid=f"test{now_ms()}")
    f = wait_fill(o["order_id"])
    print(f"3) 开仓订单状态 {f.get('status')}，成交均价 {f.get('avg_price')}，手续费 {f.get('cumulative_fee')}")
    if f.get("status") != "FILLED":
        sys.exit("开仓未成交，测试结束（请在交易所确认没有挂单）")
    ok = False
    try:
        px = float(f["avg_price"])
        p = {"side": "long", "qty": qty, "stop": px * 0.9, "target": px * 1.1}
        place_triggers(coin, p)
        print(f"4) 止损单 {p['sl_oid']}（{fmt_px(coin, p['stop'])}）、止盈单 {p['tp_oid']}（{fmt_px(coin, p['target'])}）已提交")
        time.sleep(3)
        oo = private("private/advanced/get-open-orders", instrument_name=inst).get("data", [])
        for x in oo:
            print(f"   挂单：{x.get('order_type')} {x.get('side')} 数量 {x.get('quantity')} 触发价 {x.get('ref_price')} "
                  f"{x.get('ref_price_type')} {x.get('exec_inst')} 状态 {x.get('status')} 类型 {x.get('contingency_type')}")
        ok = len(oo) >= 2
        print("   ✅ 两张保护单都在" if ok else f"   ⚠ 只查到 {len(oo)} 张保护单")
    except RuntimeError as e:
        print(f"   ❌ 挂保护单失败：{e}")
    finally:
        cancel_triggers(coin)
        private("private/close-position", instrument_name=inst, type="MARKET")
        time.sleep(3)
        left = ex_positions().get(coin, 0.0)
        oo = private("private/advanced/get-open-orders", instrument_name=inst).get("data", [])
        print(f"5) 平仓后 DOGE 持仓 {left}，剩余保护单 {len(oo)} 张")
        print("✅ 测试通过：可以交易，保护单和平仓都正常" if ok and not left and not oo else
              "⚠ 测试未完全通过，请把以上输出发给 Claude，并在交易所检查 DOGEUSD-PERP 的持仓和挂单")


if __name__ == "__main__":
    selftest() if "--selftest" in sys.argv else check() if "--check" in sys.argv else main()
