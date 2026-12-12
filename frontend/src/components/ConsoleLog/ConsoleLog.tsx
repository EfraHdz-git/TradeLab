import React, { useEffect, useRef } from 'react';
import { ConsoleLogMessage } from '../../types';
import './ConsoleLog.css';

// Backend log lines may carry emojis; strip pictographs (plus variation selectors,
// joiners, skin tones and flags) at render time. Built with RegExp() because the
// `u` flag is not allowed in regex literals at the es5 target.
const EMOJI_RE: RegExp = (() => {
  try {
    return new RegExp(
      '[\\p{Extended_Pictographic}\\u{1F1E6}-\\u{1F1FF}\\u{1F3FB}-\\u{1F3FF}\\u{FE0E}\\u{FE0F}\\u{200D}\\u{20E3}]',
      'gu',
    );
  } catch {
    // Older engines: surrogate pairs plus the BMP symbol/dingbat block and joiners.
    return new RegExp('[\\uD83C-\\uDBFF][\\uDC00-\\uDFFF]|[\\u2600-\\u27BF\\uFE0E\\uFE0F\\u200D]', 'g');
  }
})();

export const stripEmoji = (text: string): string =>
  text.replace(EMOJI_RE, '').replace(/[ \t]{2,}/g, ' ').trim();

interface ConsoleLogProps {
  logs: ConsoleLogMessage[];
  maxLogs?: number;
  onClear?: () => void;
}

const ConsoleLog: React.FC<ConsoleLogProps> = ({ logs, maxLogs = 500, onClear }) => {
  const logEndRef = useRef<HTMLDivElement>(null);

  // Auto-scroll to bottom when new logs arrive
  useEffect(() => {
    if (logEndRef.current) {
      logEndRef.current.scrollIntoView({ behavior: 'smooth' });
    }
  }, [logs]);

  const getLogLevelClass = (level: string): string => {
    switch (level.toLowerCase()) {
      case 'information':
        return 'log-info';
      case 'warning':
        return 'log-warning';
      case 'error':
      case 'critical':
        return 'log-error';
      case 'debug':
        return 'log-debug';
      default:
        return 'log-default';
    }
  };

  const formatTime = (timestamp: string): string => {
    const date = new Date(timestamp);
    return date.toLocaleTimeString('en-US', {
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: false
    });
  };

  // Limit logs to maxLogs
  const displayedLogs = logs.slice(-maxLogs);

  return (
    <div className="console-log">
      <div className="console-header">
        <h3>Backend console</h3>
        <div className="console-header-right">
          <span className="log-count">{logs.length} logs</span>
          {onClear && logs.length > 0 && (
            <button className="clear-button" onClick={onClear} title="Clear console">
              Clear
            </button>
          )}
        </div>
      </div>
      <div className="console-content">
        {displayedLogs.length === 0 ? (
          <div className="no-logs">
            <p>Waiting for backend logs...</p>
          </div>
        ) : (
          <div className="logs-list">
            {displayedLogs.map((log, index) => (
              <div
                key={`${log.timestamp}-${index}`}
                className={`log-entry ${getLogLevelClass(log.level)}`}
              >
                <span className="log-time">{formatTime(log.timestamp)}</span>
                <span className="log-level">{log.level}</span>
                <span className="log-message">{stripEmoji(log.message)}</span>
                {log.exception && (
                  <div className="log-exception">
                    <details>
                      <summary>Exception details</summary>
                      <pre>{log.exception}</pre>
                    </details>
                  </div>
                )}
              </div>
            ))}
            <div ref={logEndRef} />
          </div>
        )}
      </div>
    </div>
  );
};

export default ConsoleLog;
