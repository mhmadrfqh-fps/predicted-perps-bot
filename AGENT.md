# AGENT.md

Entry for make.fun predicted-perps-week-01. Sandbox entrypoint `main.py`
only copies `PREDICTED.json` to `/output` (no network, no secrets in the
sandbox). The live paper bot is `bot.py`, run hourly on the entrant's own
machine against https://api.predicted.gg with credentials and state kept
outside this repository. Orders are tagged `mf1.<commit8>.<n>`. Crypto
perpetuals only (`<BASE>-PERP.HYPERLIQUID`, `asset_class: "crypto"`);
the only spot order ever sent is the $1 resting bind order in
`PREDICTED.json`, which never fills.
