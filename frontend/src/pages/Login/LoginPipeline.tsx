import React from 'react';

// Public, recruiter-facing explanation of the production pipeline, shown next to the sign-in form.
// Every claim is verified against production (2026-11-25): keep it that way when editing.
const STATS = [
  { value: '11', label: 'instruments' },
  { value: '8 yrs', label: 'hourly history' },
  { value: '11', label: 'ML models' },
  { value: '21', label: 'agent tools (MCP)' },
];

const STEPS = [
  {
    title: 'Market data ingestion',
    text: 'Hourly and 15-minute candles for energy, metals, indices and FX stream from the broker API into SQL Server, on top of 2018-2026 history (about 578k hourly bars).',
    tags: ['Capital.com API', 'SQL Server', '.NET 9'],
  },
  {
    title: 'Deterministic signal engine',
    text: 'Rule-based setups (EMA9 bounce, break of structure, EMA crossover) fire on each hourly close. Every signal stores a full indicator snapshot: EMA, RSI, ATR, MACD, ADX and Bollinger Bands.',
    tags: ['C#', 'Rules engine', 'Backtester'],
  },
  {
    title: 'ML gate',
    text: 'Eleven XGBoost classifiers, one per instrument, score each setup across 8 event types, plus a regression model that predicts the maximum favourable move on natural gas. Trained on 2018-2025 and validated out of sample on about 5k held-out events each (AUC 0.57-0.69).',
    tags: ['Python', 'XGBoost', 'Out-of-sample eval'],
  },
  {
    title: 'Claude analyst (optional gate)',
    text: 'A Claude Agent SDK agent (Claude on Amazon Bedrock) with 21 read-only tools served through an in-process MCP server: market structure, volume profile, news (Finnhub, GDELT), economic calendar, EIA and COT reports, plus RAG over its own past reviews. Hard rules run first; it returns ALLOW or BLOCK with reasoning and fails open.',
    tags: ['Claude Agent SDK', 'MCP', 'Amazon Bedrock'],
  },
  {
    title: 'Execution and risk',
    text: 'Approved signals become orders through the broker API with per-strategy sizing, R-based stops and targets, and scale-in of up to three entries per position.',
    tags: ['Broker API', 'Position sizing', 'Risk in code'],
  },
  {
    title: 'Autonomous position monitor',
    text: 'A one-minute loop manages every open position: take-profit, trailing exits, loss limits and emergency stops, with each action logged for review.',
    tags: ['Background services', 'Audit trail'],
  },
  {
    title: 'Real-time visibility',
    text: 'Server-Sent Events stream positions and decisions to the dashboards, the live Trading Floor (each model is a trader at its desk) and the iOS app. Daily status and weekly performance reports go out by email.',
    tags: ['SSE', 'PixiJS', 'iOS', 'Amazon SES'],
  },
];

const LoginPipeline: React.FC = () => (
  <section className="login-pipeline" aria-labelledby="pipeline-title">
    <p className="login-pipeline-eyebrow">Autonomous trading pipeline</p>
    <h2 id="pipeline-title">From candle to exit with no human in the loop</h2>
    <p className="login-pipeline-intro">
      Rules find the setups, machine learning filters them, an AI agent can veto them, and code executes and manages
      every position. People only read the reports.
    </p>
    <dl className="login-pipeline-stats">
      {STATS.map((s) => (
        <div key={s.label}>
          <dt>{s.value}</dt>
          <dd>{s.label}</dd>
        </div>
      ))}
    </dl>
    <ol>
      {STEPS.map((step, i) => (
        <li key={step.title}>
          <span className="login-pipeline-num">{i + 1}</span>
          <div>
            <h3>{step.title}</h3>
            <p>{step.text}</p>
            <div className="login-pipeline-tags">
              {step.tags.map((t) => <span key={t}>{t}</span>)}
            </div>
          </div>
        </li>
      ))}
    </ol>
  </section>
);

export default LoginPipeline;
