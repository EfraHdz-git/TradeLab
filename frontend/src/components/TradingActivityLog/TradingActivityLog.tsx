import React, { useEffect, useRef, useMemo } from 'react';
import { AnalysisEvent } from '../../types';
import Icon, { IconName } from '../common/Icon';
import { stripEmoji } from '../ConsoleLog/ConsoleLog';
import './TradingActivityLog.css';

interface TradingActivityLogProps {
  events: AnalysisEvent[];
  maxEvents?: number;
  onClear?: () => void;
}

interface AnalysisCycle {
  timestamp: string;
  instrument: string;
  resolution: string;
  candleTime?: string;
  strategy?: string;
  signal?: {
    type: string;
    reason: string;
  };
  mlValidation?: {
    approved: boolean;
    confidence?: number;
    models?: { model: string; prediction: boolean }[];
  };
  trade?: {
    direction: string;
    entryPrice: number;
    size: number;
  };
  error?: string;
}

const TradingActivityLog: React.FC<TradingActivityLogProps> = ({ events, maxEvents = 100, onClear }) => {
  const logEndRef = useRef<HTMLDivElement>(null);
  const containerRef = useRef<HTMLDivElement>(null);

  // Auto-scroll to bottom when new cycles arrive
  useEffect(() => {
    if (logEndRef.current) {
      logEndRef.current.scrollIntoView({ behavior: 'smooth' });
    }
  }, [events]);

  const formatTime = (timestamp: string): string => {
    const date = new Date(timestamp);
    return date.toLocaleTimeString('en-US', {
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: false
    });
  };

  // Group events into analysis cycles
  const analysisCycles = useMemo(() => {
    const cycles: AnalysisCycle[] = [];
    let currentCycle: Partial<AnalysisCycle> | null = null;

    for (const event of events) {
      if (event.eventType === 'CANDLE_RECEIVED') {
        // Save previous cycle if exists
        if (currentCycle && currentCycle.timestamp) {
          cycles.push(currentCycle as AnalysisCycle);
        }
        // Start new cycle
        currentCycle = {
          timestamp: event.timestamp,
          instrument: event.instrument,
          resolution: event.resolution,
          candleTime: event.candleTime,
        };
      } else if (currentCycle) {
        // Add event to current cycle
        switch (event.eventType) {
          case 'STRATEGY_ANALYZING':
            currentCycle.strategy = event.message.split('strategy ')[1] || 'Unknown';
            break;
          case 'SIGNAL_DETECTED':
            currentCycle.signal = {
              type: event.details?.signalType || 'Unknown',
              reason: event.details?.signalReason || 'Unknown',
            };
            break;
          case 'ML_APPROVED':
            currentCycle.mlValidation = {
              approved: true,
              confidence: event.details?.mlConfidence,
              models: event.details?.mlModels,
            };
            break;
          case 'ML_REJECTED':
            currentCycle.mlValidation = {
              approved: false,
              confidence: event.details?.mlConfidence,
              models: event.details?.mlModels,
            };
            break;
          case 'TRADE_PLACED':
            const direction = event.message.includes('BUY') ? 'BUY' : 'SELL';
            currentCycle.trade = {
              direction,
              entryPrice: event.details?.entryPrice || 0,
              size: event.message.match(/Size: (\d+)/)?.[1] ? parseFloat(event.message.match(/Size: (\d+)/)?.[1]!) : 0,
            };
            break;
          case 'ERROR':
            currentCycle.error = event.details?.errorMessage || event.message;
            break;
        }
      }
    }

    // Save last cycle
    if (currentCycle && currentCycle.timestamp) {
      cycles.push(currentCycle as AnalysisCycle);
    }

    return cycles.slice(-maxEvents);
  }, [events, maxEvents]);

  // icon + indicator color (.status-indicator.<tone>) + label + card modifier class
  const getCycleStatus = (cycle: AnalysisCycle): { icon: IconName; tone: string; label: string; className: string } => {
    if (cycle.error) {
      return { icon: 'status-warning', tone: 'warning', label: 'Error', className: 'status-error' };
    }
    if (cycle.trade) {
      return { icon: 'status-positive', tone: 'success', label: 'Trade placed', className: 'status-trade' };
    }
    if (cycle.mlValidation?.approved === false) {
      return { icon: 'status-negative', tone: 'error', label: 'ML rejected', className: 'status-rejected' };
    }
    if (cycle.mlValidation?.approved === true) {
      return { icon: 'status-positive', tone: 'success', label: 'ML approved', className: 'status-approved' };
    }
    if (cycle.signal) {
      return { icon: 'status-info', tone: 'info', label: 'Signal detected', className: 'status-signal' };
    }
    return { icon: 'status-pending', tone: 'stopped', label: 'No signal', className: 'status-no-signal' };
  };

  return (
    <div className="trading-activity-log" ref={containerRef}>
      <div className="log-header">
        <h3>Live trading analysis</h3>
        <div className="console-header-right">
          <span className="event-count">{analysisCycles.length} cycles</span>
          {onClear && analysisCycles.length > 0 && (
            <button className="clear-button" onClick={onClear} title="Clear analysis">
              Clear
            </button>
          )}
        </div>
      </div>
      <div className="log-content">
        {analysisCycles.length === 0 ? (
          <div className="no-events">
            <p>Waiting for trading activity...</p>
            <p className="subtitle">Analysis cycles will appear here when the backend analyzes candles</p>
          </div>
        ) : (
          <div className="cycles-list">
            {analysisCycles.map((cycle, index) => {
              const status = getCycleStatus(cycle);
              return (
                <div
                  key={`${cycle.timestamp}-${index}`}
                  className={`cycle-card ${status.className}`}
                >
                  <div className="cycle-header">
                    <span className={`cycle-status status-indicator ${status.tone}`}>
                      <Icon name={status.icon} />
                      <span className="status-label">{status.label}</span>
                    </span>
                    <div className="cycle-meta">
                      <span className="cycle-time">{formatTime(cycle.timestamp)}</span>
                    </div>
                  </div>

                  <div className="cycle-info">
                    <div className="info-row">
                      <span className="info-label">Instrument</span>
                      <span className="info-value highlight">{cycle.instrument}</span>
                    </div>
                    <div className="info-row">
                      <span className="info-label">Resolution</span>
                      <span className="info-value">{cycle.resolution}</span>
                    </div>
                    {cycle.candleTime && (
                      <div className="info-row">
                        <span className="info-label">Candle time</span>
                        <span className="info-value">{new Date(cycle.candleTime).toLocaleString()}</span>
                      </div>
                    )}
                    {cycle.strategy && (
                      <div className="info-row">
                        <span className="info-label">Strategy</span>
                        <span className="info-value">{cycle.strategy}</span>
                      </div>
                    )}
                  </div>

                  {cycle.signal && (
                    <div className="cycle-section signal-section">
                      <div className="section-title">Signal</div>
                      <div className="signal-badge">{cycle.signal.type}</div>
                      <div className="signal-reason">{stripEmoji(cycle.signal.reason)}</div>
                    </div>
                  )}

                  {cycle.mlValidation && (
                    <div className="cycle-section ml-section">
                      <div className="section-title">ML validation</div>
                      <div className="ml-result">
                        <span className={`ml-verdict status-indicator ${cycle.mlValidation.approved ? 'approved success' : 'rejected error'}`}>
                          <Icon name={cycle.mlValidation.approved ? 'status-positive' : 'status-negative'} />
                          {cycle.mlValidation.approved ? 'Approved' : 'Rejected'}
                        </span>
                        {cycle.mlValidation.confidence !== undefined && (
                          <span className="ml-confidence">
                            {(cycle.mlValidation.confidence * 100).toFixed(1)}% confidence
                          </span>
                        )}
                      </div>
                      {cycle.mlValidation.models && cycle.mlValidation.models.length > 0 && (
                        <div className="ml-models">
                          {cycle.mlValidation.models.map((model, idx) => (
                            <span
                              key={idx}
                              className={`model-vote status-indicator ${model.prediction ? 'vote-yes success' : 'vote-no error'}`}
                            >
                              <Icon name={model.prediction ? 'check' : 'close'} title={model.prediction ? 'Yes' : 'No'} />
                              {model.model}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                  )}

                  {cycle.trade && (
                    <div className="cycle-section trade-section">
                      <div className="section-title">Trade executed</div>
                      <div className="trade-details">
                        <span className={`trade-direction ${cycle.trade.direction.toLowerCase()}`}>
                          {cycle.trade.direction === 'BUY' ? 'Buy' : 'Sell'}
                        </span>
                        <span className="trade-info">
                          Entry: <strong>${cycle.trade.entryPrice.toFixed(2)}</strong>
                        </span>
                        <span className="trade-info">
                          Size: <strong>{cycle.trade.size}</strong>
                        </span>
                      </div>
                    </div>
                  )}

                  {cycle.error && (
                    <div className="cycle-section error-section">
                      <div className="section-title">Error</div>
                      <div className="error-message">{stripEmoji(cycle.error)}</div>
                    </div>
                  )}
                </div>
              );
            })}
            <div ref={logEndRef} />
          </div>
        )}
      </div>
    </div>
  );
};

export default TradingActivityLog;
