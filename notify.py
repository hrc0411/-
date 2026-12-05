#!/usr/bin/env python3
"""Push the 4h-v4 paper account's actions to the user's phone after every 4h decision (manual trading).

Message: what to open (side, reference price, stop, target, size for 20 USD), what to close, and which
stops/targets to move. Sent through ntfy (https://ntfy.sh) to the topic in env NTFY_TOPIC.
Runs after engine.py; sends only when 4h-v4 has processed a new 4h bar. Stdlib only.
`python3 notify.py --test` sends a test message.
"""
import csv, json, os, sys, urllib.request

import engine as E

ACCOUNT = "4h-v4"
NOTIONAL = 20.0
TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
SNAP = os.path.join(E.ROOT, "live", "notify_state.json")
LOGP = os.path.join(E.ROOT, "live", "notify_log.md")


def cdc_price(coin):
    try:
        j = E.get_json(f"https://api.crypto.com/exchange/v1/public/get-tickers?instrument_name={coin}USD-PERP", tries=2)
        return float(j["result"]["data"][0]["a"])
    except Exception:
        return None


def send(title, body):
    if not TOPIC:
        print("[notify] NTFY_TOPIC not set; message only logged")
        return False
    req = urllib.request.Request(f"https://ntfy.sh/{TOPIC}", data=body.encode("utf-8"), method="POST",
                                 headers={"Title": title, "Tags": "chart_with_downwards_trend", "Priority": "high"})
    try:
        urllib.request.urlopen(req, timeout=20).read()
        return True
    except Exception as e:
        print(f"[notify] send failed: {e}", file=sys.stderr)
        return False


def side_cn(s):
    return "空" if s == "short" else "多"


def pct(a, b):
    return f"{(a / b - 1) * 100:+.1f}%"


def main():
    st = E.load_state(ACCOUNT)
    if not st:
        return
    bar = max(st["last_bar"].values())
    snap = json.load(open(SNAP)) if os.path.exists(SNAP) else None
    if snap and snap.get("bar") == bar:
        print("[notify] no new 4h bar")
        return
    pos = st["positions"]
    bar_close = E.fmt_t(bar + E.ACCOUNTS[ACCOUNT]["ms"])
    lines = []
    if snap is None:
        lines.append("推送已开启。以下是模拟盘已有持仓（旧信号，价格已变，不建议追入）：")
        for c, p in pos.items():
            lines.append(f"· {c} {side_cn(p['side'])} @ {p['entry']:.6g}，止损 {p['stop']:.6g}，止盈 {p['target']:.6g}")
    else:
        old = snap["positions"]
        tp = os.path.join(E.acct_dir(ACCOUNT), "trades.csv")
        trades = list(csv.DictReader(open(tp))) if os.path.exists(tp) else []
        # closes
        for c, p in old.items():
            if c in pos and pos[c]["entry_ms"] == p["entry_ms"]:
                continue
            row = next((r for r in reversed(trades) if r["coin"] == c and r["entry_time"] == E.fmt_t(p["entry_ms"])), None)
            why = row["reason"] if row else "已平仓"
            px = f" @ {float(row['exit']):.6g}" if row else ""
            if row and any(k in why for k in ("止损", "止盈")) and "时间" not in why:
                act = "如果交易所挂了 TP/SL 应已自动成交；若还持有请现在市价平仓"
            else:
                act = "请现在市价平仓"
            lines.append(f"【平仓】{c} {side_cn(p['side'])}单：{why}{px} → {act}")
        # adjustments
        for c, p in pos.items():
            o = old.get(c)
            if not o or o["entry_ms"] != p["entry_ms"]:
                continue
            if abs(o["stop"] - p["stop"]) > 1e-12 or abs((o.get("target") or 0) - (p.get("target") or 0)) > 1e-12:
                be = "（保本）" if abs(p["stop"] - p["entry"]) < 1e-12 else ""
                lines.append(f"【改单】{c} {side_cn(p['side'])}单：止损改为 {p['stop']:.6g}{be}，止盈改为 {p['target']:.6g} → 请修改交易所的 TP/SL")
        # opens
        for c, p in pos.items():
            o = old.get(c)
            if o and o["entry_ms"] == p["entry_ms"]:
                continue
            now_px = cdc_price(c)
            ref = now_px or p["entry"]
            lines.append(f"【开仓】{c} 开{side_cn(p['side'])}（{c}USD-PERP）\n"
                         f"  信号价 {p['entry']:.6g}" + (f"，Crypto.com 现价约 {now_px:.6g}" if now_px else "") + "\n"
                         f"  止损 {p['stop']:.6g}（{pct(p['stop'], p['entry'])}），止盈 {p['target']:.6g}（{pct(p['target'], p['entry'])}）\n"
                         f"  名义 {NOTIONAL:.0f} USD ≈ {NOTIONAL / ref:.4g} {c}；下单时勾选 TP/SL 填上面两个价")
        if not lines:
            lines.append("【无操作】本根 K 线没有开仓、平仓或改单。")
        if pos:
            lines.append("当前持仓：" + "；".join(f"{c}{side_cn(p['side'])} 止损 {p['stop']:.6g} 止盈 {p['target']:.6g} "
                                              f"已持 {p['bars_held']}/12 根" for c, p in pos.items()))
        else:
            lines.append("当前持仓：无")
    lines.append(f"详情 https://hrc0411.github.io/-/#v4")
    title = f"4h-v4 {bar_close[5:]} SGT"
    body = "\n".join(lines)
    print(title + "\n" + body)
    send(title, body)
    os.makedirs(os.path.dirname(SNAP), exist_ok=True)
    json.dump({"bar": bar, "positions": {c: {k: p[k] for k in ("side", "entry", "entry_ms", "stop", "target")} for c, p in pos.items()}},
              open(SNAP, "w"), ensure_ascii=False)
    with open(LOGP, "a") as f:
        f.write(f"## {title}\n\n{body}\n\n")


def history():
    """List messages ntfy.sh still holds for the topic (it keeps them ~12h)."""
    with urllib.request.urlopen(f"https://ntfy.sh/{TOPIC}/json?poll=1&since=all", timeout=20) as r:
        for line in r.read().decode().splitlines():
            m = json.loads(line)
            if m.get("event") == "message":
                print(f"HIST {m['time']} {m.get('title')} | {m.get('message', '')[:60]!r}")


if __name__ == "__main__":
    if "--history" in sys.argv:
        history()
        sys.exit(0)
    if "--test" in sys.argv:
        ok = send("4h-v4 test", "测试推送：如果你在手机上看到这条，推送已接通。")
        print("sent" if ok else "NOT sent")
        sys.exit(0 if ok else 1)
    main()
