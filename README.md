# Claude Code 模拟盘（纯模拟，不下真实订单）

- 加密盘规则：[RULES.md](RULES.md)（v0.1，12-02 已停止）、[RULES_v0.2.md](RULES_v0.2.md)（动态价位，4h-v2 / 1h-v2）、[RULES_v0.3.md](RULES_v0.3.md)（+ 移动止损，4h-v3 / 1h-v3）、[RULES_v0.4.md](RULES_v0.4.md)（TP1 = 1×ATR，4h-v4 / 1h-v4）、[RULES_v0.5.md](RULES_v0.5.md)（斐波那契价位，4h-v5 / 1h-v5）、[RULES_v0.6.md](RULES_v0.6.md)（去 B 形态 + 长目标 + 趋势过滤，4h-v6 / 1h-v6）、[RULES_v0.7.md](RULES_v0.7.md)（+ ADX 震荡过滤，4h-v7 / 1h-v7）；美股盘规则：[STOCK_RULES.md](STOCK_RULES.md)（只做多）、[STOCK_SHORT_RULES.md](STOCK_SHORT_RULES.md)（只做空）；Crypto.com 小额实盘：[LIVE.md](LIVE.md)（镜像 4h-v4，默认影子模式）
- Dashboard：https://hrc0411.github.io/-/ （需在仓库 Settings → Pages 选 "Deploy from a branch" → 本分支 `/docs`）
  备用（无需开 Pages）：https://htmlpreview.github.io/?https://github.com/hrc0411/-/blob/claude/ecstatic-hawking-mdyk0r/docs/index.html
- 日志：`accounts/4h/log.md`、`accounts/1h/log.md`、`accounts/us/log.md`；成交：`accounts/*/trades.csv`
- 周报：`weekly/`

本地运行：`python3 engine.py`（只需 Python 3.9+，无第三方依赖）。
