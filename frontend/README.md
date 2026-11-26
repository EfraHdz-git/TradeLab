# TradeLab frontend

React 19 and TypeScript single-page app for operating and observing the pipeline.

## Pages

- **Live Monitor:** open positions, P/L and decisions streamed over Server-Sent Events.
- **Trading Floor:** a PixiJS office where each model is a trader at its desk, animated from the live event stream.
- **Analytics and Historical:** per-model and per-instrument performance.
- **Run / Load Backtest:** run strategies over stored history and inspect results with Lightweight Charts.
- **Advisor and LLM:** analyst reviews and the long-horizon advisor.
- **Fund Management, Configuration, Manual Trading.**
- **Login:** the public sign-in page, which explains the pipeline end to end.

## Run

```
npm install
REACT_APP_API_BASE_URL=http://localhost:5010 npm start
```

Optional build-time variables: `REACT_APP_MANUAL_ACCOUNT_ID` and `REACT_APP_UNIFIED_ACCOUNT_ID` (broker account ids used to separate manual from automated trades in the views).
