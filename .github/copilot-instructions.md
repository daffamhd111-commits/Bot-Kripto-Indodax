# Project instructions

- Preserve the existing boundaries: `signals.py` computes deterministic signals, `risk.py` is the final order gate, `broker.py` executes paper/live orders, `runner.py` orchestrates, and `ai.py` is advisory only.
- Keep `mode: paper` as the default. Never enable live trading, relax risk checks, or broaden exchange permissions without explicit user approval.
- Never inspect or print the `.env` file, commit secrets, or include secret values in prompts, logs, examples, or diagnostics. Load credentials at runtime and send them only through the intended API client's authentication mechanism. Indodax API keys must not have withdrawal permission.
- Telegram commands and chat messages must remain restricted to the configured chat and authorized user. Natural-language chat must never execute orders.
- For market scans, batch public tickers, keep historical-candle analysis bounded, respect provider rate limits, and label each source and data freshness.
- Changes to live order handling must consider timeouts, partial fills, cancellation failures, duplicate orders, and exchange/database reconciliation. Fail closed when order status is uncertain and make the required manual action explicit.
- Add focused tests for changed behavior, especially risk gates, HALT, and paper/live separation. Run the smallest relevant test set, then the full suite for changes affecting order or risk paths.
- Prefer small changes that fit the current Python CLI architecture. Do not add web/API layers, mandatory RBAC, or abstractions that the project does not use.
