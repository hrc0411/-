#!/usr/bin/env bash
# Runs inside GitHub Actions: crypto at :07 every hour, US stocks every 15 min, for ~5.5h, then the
# workflow re-dispatches itself. Independent of GitHub's (unreliable) cron.
set -u
BR="${GITHUB_REF_NAME:-claude/ecstatic-hawking-mdyk0r}"
git config user.name "paper-sim-bot"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
END=$(( $(date +%s) + 330 * 60 ))

tick() {
  git pull -q --rebase origin "$BR" || git rebase --abort || true
  if [ "$(date +%M)" -lt 15 ]; then python3 engine.py || echo "engine failed"; python3 live.py || echo "live failed"; python3 notify.py || echo "notify failed"; fi
  python3 stocks.py || echo "stocks failed"
  python3 stocks_short.py || echo "stocks_short failed"
  if [ "$(TZ=Asia/Singapore date +%u%H)" = "612" ] && [ ! -f "weekly/$(TZ=Asia/Singapore date +%F).md" ]; then
    python3 report.py || echo "report failed"
  fi
  git add -A accounts docs weekly live
  if ! git diff --cached --quiet; then
    git commit -qm "sim: $(TZ=Asia/Singapore date '+%Y-%m-%d %H:%M') SGT"
    for i in 1 2 3 4; do
      git pull -q --rebase -X theirs origin "$BR" && git push -q origin "HEAD:$BR" && break
      sleep $(( i * 5 ))
    done
  fi
}

tick
while :; do
  now=$(date +%s)
  next=$(( now / 900 * 900 + 420 ))   # :07 :22 :37 :52
  [ "$next" -le "$now" ] && next=$(( next + 900 ))
  [ "$next" -gt "$END" ] && break
  sleep $(( next - now ))
  tick
done
