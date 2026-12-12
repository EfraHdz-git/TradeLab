import React, { useState, useEffect } from 'react';
import { lookupsApi, backtestApi } from '../../services/api';
import { Strategy, Instrument, Resolution } from '../../types';
import Dropdown from '../../components/common/Dropdown';
import Button from '../../components/common/Button';
import ResultModal from '../../components/common/ResultModal';
import Icon from '../../components/common/Icon';
import './RunBacktest.css';

const RunBacktest: React.FC = () => {
  const [strategies, setStrategies] = useState<Strategy[]>([]);
  const [instruments, setInstruments] = useState<Instrument[]>([]);
  const [resolutions, setResolutions] = useState<Resolution[]>([]);

  const [selectedStrategy, setSelectedStrategy] = useState('');
  const [selectedInstrument, setSelectedInstrument] = useState('');
  const [selectedResolution, setSelectedResolution] = useState('');
  const [fromDate, setFromDate] = useState('2024-01-01');
  const [toDate, setToDate] = useState('2025-01-01');

  // Position size for backtests
  const [positionSize, setPositionSize] = useState(500);

  const [loading, setLoading] = useState(false);

  // Modal state
  const [showModal, setShowModal] = useState(false);
  const [modalVariant, setModalVariant] = useState<'success' | 'error' | 'warning'>('success');
  const [modalTitle, setModalTitle] = useState('');
  const [modalContent, setModalContent] = useState<any>(null);

  useEffect(() => {
    loadData();
  }, []);

  const loadData = async () => {
    try {
      const [strats, insts, ress] = await Promise.all([
        lookupsApi.getStrategies(),
        lookupsApi.getInstruments(),
        lookupsApi.getResolutions()
      ]);
      setStrategies(strats);
      setInstruments(insts);
      setResolutions(ress);
    } catch (error) {
      console.error('Error loading data:', error);
    }
  };

  const handleRunBacktest = async () => {
    if (!selectedStrategy || !selectedInstrument || !selectedResolution) {
      alert('Please select strategy, instrument, and resolution');
      return;
    }

    setLoading(true);
    try {
      const requestPayload = {
        userId: 1,
        strategyId: Number(selectedStrategy),
        epic: selectedInstrument,
        resolution: selectedResolution,
        fromDate: `${fromDate}T00:00:00`,
        toDate: `${toDate}T00:00:00`,
        positionSize: positionSize
      };

      const result = await backtestApi.runBacktest(requestPayload);

      console.log('Backtest result:', result);

      // Extract values with fallback for both naming conventions
      const totalTrades = result.totalTrades || result.total_trades || 0;
      const winningTrades = result.winningTrades || result.winning_trades || 0;
      const losingTrades = result.losingTrades || result.losing_trades || 0;
      const winRate = result.winRate || result.win_rate || 0;
      const totalProfitLoss = result.totalProfitLoss || result.total_profit_loss || 0;
      const mlStatus = result.mlStatus;
      const mlWarning = result.mlWarning;

      // Prepare modal content
      const content = (
        <div className="backtest-summary">
          <div className="summary-cards-grid">
            <div className="summary-card">
              <span className="summary-label">Total trades</span>
              <span className="summary-value">{totalTrades}</span>
            </div>
            <div className="summary-card">
              <span className="summary-label">Winning trades</span>
              <span className="summary-value success-text">{winningTrades}</span>
            </div>
            <div className="summary-card">
              <span className="summary-label">Losing trades</span>
              <span className="summary-value error-text">{losingTrades}</span>
            </div>
            <div className="summary-card">
              <span className="summary-label">Win rate</span>
              <span className="summary-value">{winRate.toFixed(2)}%</span>
            </div>
            <div className="summary-card">
              <span className="summary-label">Total P/L</span>
              <span className={`summary-value ${totalProfitLoss >= 0 ? 'success-text' : 'error-text'}`}>
                ${totalProfitLoss.toFixed(2)}
              </span>
            </div>
          </div>
          {mlStatus && (
            <div className="ml-status-section">
              <div className="ml-status-card">
                <span className="summary-label">ML status</span>
                <span className="summary-value">{mlStatus}</span>
              </div>
            </div>
          )}
          {mlWarning && (
            <div className="ml-warning-box" role="alert">
              <Icon name="status-warning" />
              <span><strong>ML warning:</strong> {mlWarning}</span>
            </div>
          )}
        </div>
      );

      setModalTitle('Backtest completed');
      setModalVariant('success');
      setModalContent(content);
      setShowModal(true);
    } catch (error: any) {
      console.error('Error running backtest:', error);

      // Extract error message from axios error response
      let errorMessage = 'Failed to run backtest.';

      if (error.response?.data?.message) {
        errorMessage = error.response.data.message;
      } else if (error.response?.data) {
        errorMessage = typeof error.response.data === 'string'
          ? error.response.data
          : 'Failed to run backtest. Check console for details.';
      } else if (error.message) {
        errorMessage = error.message;
      }

      setModalTitle('Backtest failed');
      setModalVariant('error');
      setModalContent(<div className="run-backtest-error" role="alert"><Icon name="status-negative" /><span>{errorMessage}</span></div>);
      setShowModal(true);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="run-backtest-page">
      <div className="page-header">
        <h1>Run new backtest</h1>
        <p className="page-description">Configure and execute a new backtest with your chosen strategy and parameters</p>
      </div>

      <div className="backtest-config-card">
        <div className="form-grid">
          <Dropdown
            label="Strategy"
            value={selectedStrategy}
            onChange={setSelectedStrategy}
            options={strategies.map(s => ({
              value: s.strategy_id,
              label: s.strategy_name
            }))}
            placeholder="Select strategy"
          />

          <Dropdown
            label="Instrument"
            value={selectedInstrument}
            onChange={setSelectedInstrument}
            options={instruments.map(i => ({
              value: i.epic,
              label: `${i.name} (${i.epic})`
            }))}
            placeholder="Select instrument"
          />

          <Dropdown
            label="Resolution"
            value={selectedResolution}
            onChange={setSelectedResolution}
            options={resolutions.map(r => ({
              value: r.value,
              label: r.label
            }))}
            placeholder="Select resolution"
          />

          <div className="date-input-container">
            <label htmlFor="bt-from">From date</label>
            <input
              id="bt-from"
              type="date"
              value={fromDate}
              onChange={(e) => setFromDate(e.target.value)}
              className="date-input"
            />
          </div>

          <div className="date-input-container">
            <label htmlFor="bt-to">To date</label>
            <input
              id="bt-to"
              type="date"
              value={toDate}
              onChange={(e) => setToDate(e.target.value)}
              min={fromDate}
              className="date-input"
            />
          </div>

          <div className="date-input-container">
            <label htmlFor="bt-size">Position size</label>
            <input
              id="bt-size"
              type="number"
              value={positionSize}
              onChange={(e) => setPositionSize(Number(e.target.value))}
              className="date-input"
              min={100}
              step={100}
            />
          </div>
        </div>

        <Button
          onClick={handleRunBacktest}
          loading={loading}
          disabled={loading || !selectedStrategy || !selectedInstrument || !selectedResolution}
        >
          Run backtest
        </Button>
      </div>

      <ResultModal
        isOpen={showModal}
        onClose={() => setShowModal(false)}
        title={modalTitle}
        variant={modalVariant}
      >
        {modalContent}
      </ResultModal>
    </div>
  );
};

export default RunBacktest;
