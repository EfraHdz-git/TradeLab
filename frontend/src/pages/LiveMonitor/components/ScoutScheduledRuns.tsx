import React, { useState } from 'react';
import ReactMarkdown from 'react-markdown';
import { ScoutScheduledRun } from '../../../services/api';
import { formatTimeUTC6, formatDateTimeUTC6 } from '../../../utils/formatters';

interface Props {
  runs: ScoutScheduledRun[];
  loading: boolean;
  onRefresh: () => void;
  showDate?: boolean;
}

const actionClass = (a: string): string => {
  switch (a) {
    case 'WATCH': return 'agent-action-watch';
    case 'TRADE': return 'agent-action-placed';
    case 'PASS': return 'agent-action-pass';
    case 'SKIPPED': return 'agent-action-blocked';
    case 'AGENT_ERROR': return 'agent-action-blocked';
    default: return '';
  }
};

const ScoutScheduledRuns: React.FC<Props> = ({ runs, loading, onRefresh, showDate = false }) => {
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const toggle = (id: string) => setExpandedId(prev => (prev === id ? null : id));

  if (loading && runs.length === 0) {
    return (
      <div className="agent-signals-section">
        <p className="agent-signals-empty">Loading scheduled scout runs...</p>
      </div>
    );
  }

  if (runs.length === 0) {
    return (
      <div className="agent-signals-section">
        <div className="agent-signals-header">
          <button className="reviews-refresh-btn" onClick={onRefresh}>↻ Refresh</button>
        </div>
        <p className="agent-signals-empty">
          No scheduled scout runs yet. The experimental NG scout fires hourly :05 from 10:00–17:00 UTC weekdays.
        </p>
      </div>
    );
  }

  const tradeCount = runs.filter(r => r.action === 'TRADE').length;
  const passCount = runs.filter(r => r.action === 'PASS').length;
  const skippedCount = runs.filter(r => r.action === 'SKIPPED').length;
  const errorCount = runs.filter(r => r.action === 'AGENT_ERROR').length;

  return (
    <div className="agent-signals-section">
      <div className="agent-signals-header">
        <span className="agent-signals-stats">
          <span className="agent-stat-total">{runs.length} runs</span>
          <span className="agent-stat-divider">·</span>
          <span className="agent-stat-trade">{tradeCount} TRADE</span>
          <span className="agent-stat-divider">·</span>
          <span style={{ color: '#95a5a6' }}>{passCount} PASS</span>
          {skippedCount > 0 && (
            <>
              <span className="agent-stat-divider">·</span>
              <span style={{ color: '#f1c40f' }}>{skippedCount} SKIPPED</span>
            </>
          )}
          {errorCount > 0 && (
            <>
              <span className="agent-stat-divider">·</span>
              <span style={{ color: '#ef5350' }}>{errorCount} ERROR</span>
            </>
          )}
        </span>
        <button className="reviews-refresh-btn" onClick={onRefresh}>↻ Refresh</button>
      </div>
      <div className="agent-signals-table-wrap">
        <table className="agent-signals-table">
          <thead>
            <tr>
              <th></th>
              <th>Time</th>
              <th>Action</th>
              <th>Dir</th>
              <th>Setup</th>
              <th className="hide-mobile">Conf</th>
              <th className="hide-mobile">Entry</th>
              <th className="hide-mobile">Trade?</th>
              <th className="hide-mobile">Tools</th>
              <th className="hide-mobile">Latency</th>
            </tr>
          </thead>
          <tbody>
            {runs.map(r => {
              const expanded = expandedId === r.run_id;
              return (
                <React.Fragment key={r.run_id}>
                  <tr
                    className={`review-row ${expanded ? 'review-row-expanded' : ''}`}
                    onClick={() => toggle(r.run_id)}
                  >
                    <td className="td-chevron">{expanded ? '▾' : '▸'}</td>
                    <td className="td-time">
                      {showDate ? formatDateTimeUTC6(r.ran_at) : formatTimeUTC6(r.ran_at)}
                    </td>
                    <td>
                      <span className={`agent-action-badge ${actionClass(r.action)}`}>
                        {r.action}
                      </span>
                    </td>
                    <td>
                      {r.direction
                        ? <span className={`dir-tag ${r.direction === 'BUY' ? 'dir-buy' : 'dir-sell'}`}>{r.direction}</span>
                        : <span className="dim">—</span>}
                    </td>
                    <td className="td-mono">{r.setup_type ?? '—'}</td>
                    <td className="td-mono hide-mobile">
                      {r.confidence != null ? `${Math.round(r.confidence * 100)}%` : '—'}
                    </td>
                    <td className="td-mono hide-mobile">
                      {r.entry_price != null ? r.entry_price.toFixed(4) : '—'}
                    </td>
                    <td className="hide-mobile">
                      {r.trade_id
                        ? <span className="agent-action-badge agent-action-placed">PLACED</span>
                        : r.placement_status === 'confidence_floor'
                          ? <span className="dim">conf floor</span>
                          : r.placement_status === 'missing_fields'
                            ? <span className="dim">incomplete</span>
                            : <span className="dim">—</span>}
                    </td>
                    <td className="td-mono hide-mobile">{r.tools_used ?? '—'}</td>
                    <td className="td-mono hide-mobile">
                      {r.latency_ms != null ? `${(r.latency_ms / 1000).toFixed(0)}s` : '—'}
                    </td>
                  </tr>
                  {expanded && (
                    <tr className="review-detail-row">
                      <td colSpan={10}>
                        <div className="review-detail">
                          {r.skip_reason && (
                            <div className="review-section">
                              <div className="review-section-title">Skip reason ({r.skipped_at_step})</div>
                              <div className="review-reasoning">{r.skip_reason}</div>
                            </div>
                          )}
                          {r.plain_english_summary && (
                            <div className="review-section">
                              <div className="review-section-title">Plain-English summary</div>
                              <div className="advisor-markdown">
                                <ReactMarkdown>{r.plain_english_summary}</ReactMarkdown>
                              </div>
                            </div>
                          )}
                          {r.reasoning && (
                            <div className="review-section">
                              <div className="review-section-title">Technical reasoning</div>
                              <div className="review-reasoning">{r.reasoning}</div>
                            </div>
                          )}
                          <div className="review-meta">
                            <span><b>run_id:</b> {r.run_id}</span>
                            {r.trade_id && <span><b>trade_id:</b> {r.trade_id}</span>}
                            {r.placement_status && <span><b>placement:</b> {r.placement_status}</span>}
                            {r.model && <span><b>model:</b> {r.model}</span>}
                          </div>
                        </div>
                      </td>
                    </tr>
                  )}
                </React.Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
};

export default ScoutScheduledRuns;
