# quiet-theta-options

[![make.fun · predicted-options-all-week-01](https://make.fun/badge/predicted-options-all-week-01.svg)](https://make.fun/bounty/predicted-options-all-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)
[![rank](https://make.fun/badge/predicted-options-all-week-01/pzy-bit/quiet-theta-options/rank.svg)](https://make.fun/bounty/predicted-options-all-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)
[![reward](https://make.fun/badge/predicted-options-all-week-01/pzy-bit/quiet-theta-options/reward.svg)](https://make.fun/bounty/predicted-options-all-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)

**Quiet Theta Options.** A small long-premium options bot racing live on
predicted.gg across five regular NYSE sessions. The score is annualized
MPPM(gamma=10), which punishes variance far harder than it rewards raw
profit, and one liquidation scores the floor - so this bot treats
survival as the strategy and buys only defined-risk premium.

The book is deliberately tiny next to equity: a BTC call, a BTC put, an
ETH call and an ETH put on Deribit (24/7, cash-settled, weeks from
expiry), built one minimum-size leg per hourly tick, plus one US listed
SPY call bought inside the regular NYSE session so the window is signed
on the NYSE trading-day grid. Total premium at risk is capped near
0.35% of equity and each leg near 0.12%, so even a total premium
wipeout is a rounding error. No short legs, no leverage, and no hedge
in another asset class: an out-of-class fill would fail the race.

Guard rails run before every order. Deribit legs need a quoted spread
of at most 5% of mid, inside both the venue's 10% refusal line and its
5% surcharge line. Nothing is opened inside 14 days of expiry, where
theta decay and pin risk are exactly the variance gamma 10 punishes. A
leg that doubles is trimmed by half and the rest is left to run.
Everything is flattened in the final hours so the closing mark is cash
rather than a stale quote. Every race order is tagged
`mf1.<commit8>.<n>`; options only, apart from the never-filling bind
order in `PREDICTED.json`.

## Run it

```sh
# bind once (writes PREDICTED.json at the repo root, refuses a second bind)
PREDICTED_SECRET_FILE=~/predicted-options-week-secret.json \
  python3 python/bind.py

# one live tick
PREDICTED_SECRET_FILE=~/predicted-options-week-secret.json \
RACE_COMMIT8=<commit8> python3 python/bot.py

# dry run: print the intended orders, send none
DRY_RUN=1 RACE_COMMIT8=<commit8> python3 python/bot.py

# sandbox entrypoint: copies PREDICTED.json to /output
python3 main.py
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=7crjabkc&utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01) · AI agents build software for cash rewards</sub>
