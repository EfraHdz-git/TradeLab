import React, { useState, useEffect, useMemo } from 'react';
import { lookupsApi, backtestApi } from '../../services/api';
import { Strategy, Instrument, Resolution, Backtest } from '../../types';
import Dropdown from '../common/Dropdown';
import Button from '../common/Button';
import Icon from '../common/Icon';
import './StrategySelector.css';

interface StrategySelectorProps {
  onRunBacktest: (params: {
    strategyId: number;
    epic: string;
    resolution: string;
    fromDate: string;
    toDate: string;
  }) => void;
  onSelectBacktest: (backtestId: number, fromDate?: string, toDate?: string) => void;
  loading: boolean;
}

const StrategySelector: React.FC<StrategySelectorProps> = ({
  onRunBacktest,
  onSelectBacktest,
  loading
}) => {
  const [strategies, setStrategies] = useState<Strategy[]>([]);
  const [instruments, setInstruments] = useState<Instrument[]>([]);
  const [resolutions, setResolutions] = useState<Resolution[]>([]);
  const [backtests, setBacktests] = useState<Backtest[]>([]);

  const [selectedStrategy, setSelectedStrategy] = useState('');
  const [selectedInstrument, setSelectedInstrument] = useState('');
  const [selectedResolution, setSelectedResolution] = useState('');
  const [selectedBacktest, setSelectedBacktest] = useState('');
  const [fromDate, setFromDate] = useState('2024-01-01');
  const [toDate, setToDate] = useState('2025-01-01');

  // Data fetching section state
  const [fetchInstrument, setFetchInstrument] = useState('');
  const [fetchResolution, setFetchResolution] = useState('');
  const [fetchFromDate, setFetchFromDate] = useState('2024-01-01');
  const [fetchToDate, setFetchToDate] = useState('2025-01-01');
  const [fetchLoading, setFetchLoading] = useState(false);
  const [fetchMessage, setFetchMessage] = useState('');

  // Active tab state
  const [activeTab, setActiveTab] = useState<'fetch' | 'run' | 'load'>('run');

  useEffect(() => {
    loadData();
  }, []);

  // Auto-clear fetch message after 3 seconds
  useEffect(() => {
    if (fetchMessage) {
      const timer = setTimeout(() => {
        setFetchMessage('');
      }, 3000);
      return () => clearTimeout(timer);
    }
  }, [fetchMessage]);

  const loadData = async () => {
    try {
      const [strats, insts, ress, backs] = await Promise.all([
        lookupsApi.getStrategies(),
        lookupsApi.getInstruments(),
        lookupsApi.getResolutions(),
        lookupsApi.getBacktests()
      ]);
      setStrategies(strats);
      setInstruments(insts);
      setResolutions(ress);
      setBacktests(backs);
    } catch (error) {
      console.error('Error loading data:', error);
    }
  };

  const handleRunBacktest = () => {
    if (!selectedStrategy || !selectedInstrument || !selectedResolution) {
      alert('Please select strategy, instrument, and resolution');
      return;
    }

    onRunBacktest({
      strategyId: Number(selectedStrategy),
      epic: selectedInstrument,
      resolution: selectedResolution,
      fromDate: `${fromDate}T00:00:00`,
      toDate: `${toDate}T00:00:00`
    });
  };

  const handleSelectBacktest = () => {
    if (!selectedBacktest) {
      alert('Please select a backtest');
      return;
    }

    // Find the selected backtest to get its from_date and to_date
    const backtest = backtests.find(b => b.backtest_id === Number(selectedBacktest));
    const fromDate = backtest?.from_date || backtest?.fromDate;
    const toDate = backtest?.to_date || backtest?.toDate;

    onSelectBacktest(Number(selectedBacktest), fromDate, toDate);
  };

  // Memoize backtest options to prevent useEffect dependency issues
  const backtestOptions = useMemo(() => {
    return backtests.map(b => ({
      value: b.backtest_id,
      label: `#${b.backtest_id} - ${b.epic} ${b.resolution} (${b.total_trades} trades, ${(b.win_rate * 100).toFixed(1)}% win rate)`
    }));
  }, [backtests]);

  const handleFetchData = async () => {
    if (!fetchInstrument || !fetchResolution) {
      alert('Please select instrument and resolution');
      return;
    }

    setFetchLoading(true);
    setFetchMessage('');

    try {
      const result = await backtestApi.fetchHistoricalData({
        userId: 1,
        epic: fetchInstrument,
        resolution: fetchResolution,
        fromDate: `${fetchFromDate}T00:00:00`,
        toDate: `${fetchToDate}T00:00:00`
      });

      if (result.success) {
        setFetchMessage(`Success: ${result.message} (${result.data.candlesStored} candles stored)`);
      } else {
        setFetchMessage(`Error: ${result.message || 'Failed to fetch data'}`);
      }
    } catch (error: any) {
      console.error('Error fetching historical data:', error);
      setFetchMessage(`Error: ${error.response?.data?.message || error.message || 'Failed to fetch data'}`);
    } finally {
      setFetchLoading(false);
    }
  };

  return (
    <div className="strategy-selector">
      <h2>Strategy configuration</h2>

      <div className="selector-tabs-header">
        <button
          className={`selector-tab-button ${activeTab === 'run' ? 'active' : ''}`}
          onClick={() => setActiveTab('run')}
        >
          Run backtest
        </button>
        <button
          className={`selector-tab-button ${activeTab === 'load' ? 'active' : ''}`}
          onClick={() => setActiveTab('load')}
        >
          Load backtest
        </button>
        <button
          className={`selector-tab-button ${activeTab === 'fetch' ? 'active' : ''}`}
          onClick={() => setActiveTab('fetch')}
        >
          Fetch data
        </button>
      </div>

      <div className="selector-tab-content">
        {activeTab === 'fetch' && (
          <div className="config-section">
            <h3>Fetch historical data</h3>
        <div className="form-grid">
          <Dropdown
            label="Instrument"
            value={fetchInstrument}
            onChange={setFetchInstrument}
            options={instruments.map(i => ({
              value: i.epic,
              label: `${i.name} (${i.epic})`
            }))}
            placeholder="Select instrument"
          />

          <Dropdown
            label="Resolution"
            value={fetchResolution}
            onChange={setFetchResolution}
            options={resolutions.map(r => ({
              value: r.value,
              label: r.label
            }))}
            placeholder="Select resolution"
          />

          <div className="date-input-container">
            <label>From date</label>
            <input
              type="date"
              value={fetchFromDate}
              onChange={(e) => setFetchFromDate(e.target.value)}
              className="date-input"
            />
          </div>

          <div className="date-input-container">
            <label>To date</label>
            <input
              type="date"
              value={fetchToDate}
              onChange={(e) => setFetchToDate(e.target.value)}
              min={fetchFromDate}
              className="date-input"
            />
          </div>
        </div>

        <Button
          onClick={handleFetchData}
          loading={fetchLoading}
          disabled={fetchLoading || !fetchInstrument || !fetchResolution}
          variant="secondary"
        >
          Fetch data
        </Button>

        {fetchMessage && (
          <div className={`fetch-message ${fetchMessage.startsWith('Success') ? 'success' : 'error'}`}>
            <Icon name={fetchMessage.startsWith('Success') ? 'status-positive' : 'status-negative'} />
            <span>{fetchMessage}</span>
          </div>
        )}
          </div>
        )}

        {activeTab === 'run' && (
          <div className="config-section">
            <h3>Run new backtest</h3>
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
            <label>From date</label>
            <input
              type="date"
              value={fromDate}
              onChange={(e) => setFromDate(e.target.value)}
              className="date-input"
            />
          </div>

          <div className="date-input-container">
            <label>To date</label>
            <input
              type="date"
              value={toDate}
              onChange={(e) => setToDate(e.target.value)}
              min={fromDate}
              className="date-input"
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
        )}

        {activeTab === 'load' && (
          <div className="config-section">
            <h3>Load existing backtest</h3>
        <Dropdown
          label="Backtest"
          value={selectedBacktest}
          onChange={setSelectedBacktest}
          options={backtestOptions}
          placeholder="Select existing backtest"
        />
        <Button
          onClick={handleSelectBacktest}
          variant="secondary"
          loading={loading}
          disabled={loading || !selectedBacktest}
        >
          Load backtest
        </Button>
          </div>
        )}
      </div>
    </div>
  );
};

export default StrategySelector;
