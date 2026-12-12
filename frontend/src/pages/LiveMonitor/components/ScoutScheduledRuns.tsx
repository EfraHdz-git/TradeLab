import React, { useState } from 'react';
import ReactMarkdown from 'react-markdown';
import { ScoutScheduledRun } from '../../../services/api';
import { formatTimeUTC6, formatDateTimeUTC6 } from '../../../utils/formatters';
import Icon from '../../../components/common/Icon';
import StatusText, { StatusType, Direction, Chevron, EMPTY, toLabel } from './StatusText';

interface Props {
  runs: ScoutScheduledRun[];
  loading: boolean;
  onRefresh: () => void;
  showDate?: boolean;
}

const actionStatus = (a: string): StatusType => {
  switch (a) {
    case 'WATCH': return 'info';
    case 'TRADE': return 'success';
    case 'SKIPPED': return 'warning';
    case 'AGENT_ERROR': return 'error';
    default: return 'stopped';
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
          <button className="reviews-refresh-btn" onClick={onRefresh}><Icon name="refresh" />Refresh</button>
        </div>
        <p className="agent-signals-empty">
          No scheduled scout runs yet. The experimental NG scout fires hourly at :05 from 10:00 to 17:00 UTC on weekdays.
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
          <span className="agent-stat-trade">{tradeCount} trade</span>
          <span className="agent-stat-divider">·</span>
          <span className="agent-stat-total">{passCount} pass</span>
          {skippedCount > 0 && (
            <>
              <span className="agent-stat-divider">·</span>
              <span className="agent-stat-warning">{skippedCount} skipped</span>
            </>
          )}
          {errorCount > 0 && (
            <>
              <span className="agent-stat-divider">·</span>
              <span className="agent-stat-error">{errorCount} error</span>
            </>
          )}
        </span>
        <button className="reviews-refresh-btn" onClick={onRefresh}><Icon name="refresh" />Refresh</button>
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
                    <td className="td-chevron"><Chevron expanded={expanded} /></td>
                    <td className="td-time">
                      {showDate ? formatDateTimeUTC6(r.ran_at) : formatTimeUTC6(r.ran_at)}
                    </td>
                    <td>
                      <StatusText type={actionStatus(r.action)}>{toLabel(r.action)}</StatusText>
                    </td>
                    <td><Direction value={r.direction} /></td>
                    <td className="td-mono">{r.setup_type ?? EMPTY}</td>
                    <td className="td-mono hide-mobile">
                      {r.confidence != null ? `${Math.round(r.confidence * 100)}%` : EMPTY}
                    </td>
                    <td className="td-mono hide-mobile">
                      {r.entry_price != null ? r.entry_price.toFixed(4) : EMPTY}
                    </td>
                    <td className="hide-mobile">
                      {r.trade_id
                        ? <StatusText type="success">Placed</StatusText>
                        : r.placement_status === 'confidence_floor'
                          ? <span className="dim">conf floor</span>
                          : r.placement_status === 'missing_fields'
                            ? <span className="dim">incomplete</span>
                            : <span className="dim">{EMPTY}</span>}
                    </td>
                    <td className="td-mono hide-mobile">{r.tools_used ?? EMPTY}</td>
                    <td className="td-mono hide-mobile">
                      {r.latency_ms != null ? `${(r.latency_ms / 1000).toFixed(0)}s` : EMPTY}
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
