import React, { useState } from 'react';
import { TradeDetail, BacktestRunResult } from '../../types';
import '../common/Button.css';
import '../TradeHistory/TradeHistory.css';
import './BacktestResults.css';

interface BacktestResultsProps {
  results: BacktestRunResult | null;
  trades: TradeDetail[];
}

const BacktestResults: React.FC<BacktestResultsProps> = ({ results, trades }) => {
  const [currentPage, setCurrentPage] = useState(1);
  const tradesPerPage = 15;

  if (!results) {
    return (
      <div className="backtest-results">
        <h2>Backtest results</h2>
        <div className="no-results">
          No results available. Run a backtest to see results.
        </div>
      </div>
    );
  }

  // Handle both camelCase and snake_case property names
  const backtestId = (results as any).backtestId || (results as any).backtest_id;
  const totalTrades = (results as any).totalTrades || (results as any).total_trades || 0;

  // Check if data comes from analyze-trades endpoint (has winners_analysis/losers_analysis)
  const winningTrades = (results as any).winningTrades || (results as any).winning_trades ||
                        (results as any).winners_analysis?.count || 0;
  const losingTrades = (results as any).losingTrades || (results as any).losing_trades ||
                       (results as any).losers_analysis?.count || 0;

  // Calculate total profit/loss from trades if not provided
  let totalProfitLoss = (results as any).totalProfitLoss || (results as any).total_profit_loss;
  if (totalProfitLoss === undefined && trades.length > 0) {
    totalProfitLoss = trades.reduce((sum, trade) => {
      const pl = trade.profitLoss !== undefined ? trade.profitLoss : trade.profit_loss;
      return sum + (pl || 0);
    }, 0);
  }
  totalProfitLoss = totalProfitLoss || 0;

  const sharpeRatio = (results as any).sharpeRatio || (results as any).sharpe_ratio;

  // Calculate win rate
  const winRate = totalTrades > 0 ? (winningTrades / totalTrades) * 100 : 0;

  // Pagination logic
  const indexOfLastTrade = currentPage * tradesPerPage;
  const indexOfFirstTrade = indexOfLastTrade - tradesPerPage;
  const currentTrades = trades.slice(indexOfFirstTrade, indexOfLastTrade);
  const totalPages = Math.ceil(trades.length / tradesPerPage);

  const handlePageChange = (pageNumber: number) => {
    setCurrentPage(pageNumber);
  };

  const exportToExcel = () => {
    // Create CSV content
    const headers = [
      'Trade #',
      'Direction',
      'Entry Time',
      'Entry Price',
      'Entry Reason',
      'Exit Time',
      'Exit Price',
      'Exit Reason',
      'P/L',
      'Max Profit',
      'Max Drawdown'
    ];

    const csvRows = [headers.join(',')];

    trades.forEach((trade, index) => {
      const tradeNum = trade.tradeNumber || trade.trade_number || index + 1;
      const entryTime = trade.entryTime || trade.entry_time || '';
      const entryPrice = trade.entryPrice || trade.entry_price || 0;
      const entryReason = (trade as any).entryReason || (trade as any).entry_reason || '';
      const exitTime = trade.exitTime || trade.exit_time || '';
      const exitPrice = trade.exitPrice || trade.exit_price || 0;
      const exitReason = trade.exitReason || trade.exit_reason || '';
      const profitLoss = trade.profitLoss !== undefined ? trade.profitLoss : trade.profit_loss || 0;
      const maxProfit = (trade as any).maxProfit || (trade as any).max_profit || 0;
      const maxDrawdown = (trade as any).maxDrawdown || (trade as any).max_drawdown || 0;

      const row = [
        tradeNum,
        trade.direction || '',
        entryTime ? new Date(entryTime).toLocaleString() : '',
        entryPrice,
        entryReason,
        exitTime ? new Date(exitTime).toLocaleString() : '',
        exitPrice,
        exitReason,
        profitLoss,
        maxProfit,
        maxDrawdown
      ];

      csvRows.push(row.join(','));
    });

    const csvContent = csvRows.join('\n');
    const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' });
    const link = document.createElement('a');
    const url = URL.createObjectURL(blob);
    link.setAttribute('href', url);
    link.setAttribute('download', `backtest_${backtestId}_results.csv`);
    link.style.visibility = 'hidden';
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
  };

  return (
    <div className="backtest-results">
      <div className="results-header">
        <h2>Backtest results <span className="history-count">ID #{backtestId}</span></h2>
        <button onClick={exportToExcel} className="btn btn-secondary export-button">
          Export to Excel
        </button>
      </div>

      <div className="metrics-grid">
        <div className="metric-card">
          <div className="metric-label">Total trades</div>
          <div className="metric-value">{totalTrades}</div>
        </div>

        <div className="metric-card">
          <div className="metric-label">Win rate</div>
          <div className="metric-value success">
            {winRate.toFixed(2)}%
          </div>
        </div>

        <div className="metric-card">
          <div className="metric-label">Profit/Loss</div>
          <div className={`metric-value ${totalProfitLoss >= 0 ? 'success' : 'error'}`}>
            ${totalProfitLoss.toFixed(2)}
          </div>
        </div>

        <div className="metric-card">
          <div className="metric-label">Sharpe ratio</div>
          <div className="metric-value">{sharpeRatio ? sharpeRatio.toFixed(2) : 'N/A'}</div>
        </div>
      </div>

      <div className="trades-table">
        <h3>Trade history <span className="history-count">({trades.length} trades)</span></h3>
        <div className="table-wrapper">
        <table>
          <thead>
            <tr>
              <th>#</th>
              <th>Direction</th>
              <th>Entry time</th>
              <th>Entry price</th>
              <th>Entry reason</th>
              <th>Exit time</th>
              <th>Exit price</th>
              <th>Exit reason</th>
              <th>P/L</th>
              <th>Max profit</th>
              <th>Max drawdown</th>
            </tr>
          </thead>
          <tbody>
            {currentTrades.map((trade, index) => {
              const actualIndex = indexOfFirstTrade + index;
              const tradeNum = trade.tradeNumber || trade.trade_number || actualIndex + 1;
              const entryTime = trade.entryTime || trade.entry_time;
              const entryPrice = trade.entryPrice || trade.entry_price;
              const entryReason = (trade as any).entryReason || (trade as any).entry_reason;
              const exitTime = trade.exitTime || trade.exit_time;
              const exitPrice = trade.exitPrice || trade.exit_price;
              const exitReason = trade.exitReason || trade.exit_reason;
              const profitLoss = trade.profitLoss !== undefined ? trade.profitLoss : trade.profit_loss;
              const maxProfit = (trade as any).maxProfit || (trade as any).max_profit;
              const maxDrawdown = (trade as any).maxDrawdown || (trade as any).max_drawdown;

              return (
                <tr key={trade.trade_id || trade.tradeId || actualIndex}>
                  <td>{tradeNum}</td>
                  <td className={trade.direction === 'BUY' ? 'direction-buy' : 'direction-sell'}>
                    {trade.direction || 'N/A'}
                  </td>
                  <td>{entryTime ? new Date(entryTime).toLocaleString() : '-'}</td>
                  <td>${entryPrice ? entryPrice.toFixed(4) : '-'}</td>
                  <td>{entryReason || '-'}</td>
                  <td>{exitTime ? new Date(exitTime).toLocaleString() : '-'}</td>
                  <td>${exitPrice ? exitPrice.toFixed(4) : '-'}</td>
                  <td>{exitReason || '-'}</td>
                  <td className={profitLoss && profitLoss >= 0 ? 'profit' : 'loss'}>
                    {profitLoss !== null && profitLoss !== undefined ? `$${profitLoss.toFixed(2)}` : '-'}
                  </td>
                  <td className="profit">
                    {maxProfit !== null && maxProfit !== undefined ? `$${maxProfit.toFixed(2)}` : '-'}
                  </td>
                  <td className="loss">
                    {maxDrawdown !== null && maxDrawdown !== undefined ? `$${Math.abs(maxDrawdown).toFixed(2)}` : '-'}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
        </div>

        {totalPages > 1 && (
          <div className="pagination">
            <button
              onClick={() => handlePageChange(currentPage - 1)}
              disabled={currentPage === 1}
              className="page-button"
            >
              Previous
            </button>

            {Array.from({ length: totalPages }, (_, i) => i + 1).map((pageNum) => (
              <button
                key={pageNum}
                onClick={() => handlePageChange(pageNum)}
                className={`page-button ${currentPage === pageNum ? 'active' : ''}`}
              >
                {pageNum}
              </button>
            ))}

            <button
              onClick={() => handlePageChange(currentPage + 1)}
              disabled={currentPage === totalPages}
              className="page-button"
            >
              Next
            </button>
          </div>
        )}
      </div>
    </div>
  );
};

export default BacktestResults;
