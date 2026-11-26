using System.Data;
using Dapper;
using Microsoft.Data.SqlClient;
using TradeLab.Core.Interfaces;

namespace TradeLab.Services;

public interface ISnapshotDataCollector
{
    Task SaveSnapshotAsync(SnapshotData snapshot);
    Task UpdateSnapshotLabelsAsync(int backtestId, int tradeId, bool didRecover, decimal? recoveryTimeHours, decimal finalProfitLoss, string exitReason, DateTime exitTime);
    Task UpdateProfitReversalLabelsAsync(int backtestId, int tradeId, int snapshotIndex, decimal profitChange3, decimal profitChange5, bool isReversing3, bool isReversing5);
}

public class SnapshotData
{
    public int BacktestId { get; set; }
    public int TradeId { get; set; }
    public string SnapshotType { get; set; } = "red_checkpoint";
    public DateTime SnapshotTime { get; set; }
    public decimal TimeInTradeHours { get; set; }
    public decimal SnapshotProfitLoss { get; set; }
    public decimal SnapshotProfitLossPercent { get; set; }
    public decimal SnapshotMaxDrawdown { get; set; }
    public decimal SnapshotPrice { get; set; }
    public decimal? SnapshotRsi { get; set; }
    public decimal? SnapshotEma9 { get; set; }
    public decimal? SnapshotEma21 { get; set; }
    public decimal? SnapshotEma50 { get; set; }
    public decimal? SnapshotAtr { get; set; }
    public decimal? SnapshotAdx { get; set; }
    public decimal? SnapshotMacd { get; set; }
    public decimal? SnapshotMacdSignal { get; set; }
    public decimal? SnapshotMacdHistogram { get; set; }
    public decimal? SnapshotBbUpper { get; set; }
    public decimal? SnapshotBbMiddle { get; set; }
    public decimal? SnapshotBbLower { get; set; }
    public decimal? SnapshotBbWidth { get; set; }
    public decimal? SnapshotVolume { get; set; }
    public decimal? SnapshotVolumeSma { get; set; }
    public decimal? SnapshotVolumeRatio { get; set; }
    public string Direction { get; set; } = string.Empty;
    public decimal EntryPrice { get; set; }
    public string? EntryReason { get; set; }
    public decimal? PriceDistanceFromEma21Percent { get; set; }
    public string? RsiDirection { get; set; }
    public string? MacdTrend { get; set; }
}

public class SnapshotDataCollector : ISnapshotDataCollector
{
    private readonly string _connectionString;
    private readonly ILogger<SnapshotDataCollector> _logger;

    public SnapshotDataCollector(IConfiguration configuration, ILogger<SnapshotDataCollector> logger)
    {
        _connectionString = configuration.GetConnectionString("TradingDatabase")
            ?? throw new InvalidOperationException("Connection string 'TradingDatabase' not found");
        _logger = logger;
    }

    public async Task SaveSnapshotAsync(SnapshotData snapshot)
    {
        using var connection = new SqlConnection(_connectionString);

        var sql = @"
            INSERT INTO backtest_trade_snapshots
            (backtest_id, trade_id, snapshot_type, snapshot_time, time_in_trade_hours,
             snapshot_profit_loss, snapshot_profit_loss_percent, snapshot_max_drawdown,
             snapshot_price, snapshot_rsi, snapshot_ema9, snapshot_ema21, snapshot_ema50,
             snapshot_atr, snapshot_adx,
             snapshot_macd, snapshot_macd_signal, snapshot_macd_histogram,
             snapshot_bb_upper, snapshot_bb_middle, snapshot_bb_lower, snapshot_bb_width,
             snapshot_volume, snapshot_volume_sma, snapshot_volume_ratio,
             direction, entry_price, entry_reason,
             price_distance_from_ema21_percent, rsi_direction, macd_trend,
             created_at)
            VALUES
            (@BacktestId, @TradeId, @SnapshotType, @SnapshotTime, @TimeInTradeHours,
             @SnapshotProfitLoss, @SnapshotProfitLossPercent, @SnapshotMaxDrawdown,
             @SnapshotPrice, @SnapshotRsi, @SnapshotEma9, @SnapshotEma21, @SnapshotEma50,
             @SnapshotAtr, @SnapshotAdx,
             @SnapshotMacd, @SnapshotMacdSignal, @SnapshotMacdHistogram,
             @SnapshotBbUpper, @SnapshotBbMiddle, @SnapshotBbLower, @SnapshotBbWidth,
             @SnapshotVolume, @SnapshotVolumeSma, @SnapshotVolumeRatio,
             @Direction, @EntryPrice, @EntryReason,
             @PriceDistanceFromEma21Percent, @RsiDirection, @MacdTrend,
             GETDATE())";

        try
        {
            await connection.ExecuteAsync(sql, snapshot);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Failed to save snapshot for trade {TradeId} at checkpoint {PL}",
                snapshot.TradeId, snapshot.SnapshotProfitLoss);
            throw;
        }
    }

    public async Task UpdateSnapshotLabelsAsync(int backtestId, int tradeId, bool didRecover,
        decimal? recoveryTimeHours, decimal finalProfitLoss, string exitReason, DateTime exitTime)
    {
        using var connection = new SqlConnection(_connectionString);

        var sql = @"
            UPDATE backtest_trade_snapshots
            SET did_recover_to_green = @DidRecover,
                recovery_time_hours = @RecoveryTimeHours,
                final_profit_loss = @FinalProfitLoss,
                final_exit_reason = @ExitReason,
                final_exit_time = @ExitTime
            WHERE backtest_id = @BacktestId
              AND trade_id = @TradeId";

        try
        {
            var rowsAffected = await connection.ExecuteAsync(sql, new
            {
                BacktestId = backtestId,
                TradeId = tradeId,
                DidRecover = didRecover,
                RecoveryTimeHours = recoveryTimeHours,
                FinalProfitLoss = finalProfitLoss,
                ExitReason = exitReason,
                ExitTime = exitTime
            });

            _logger.LogInformation("Updated {Count} snapshots for trade {TradeId} with recovery label: {DidRecover}",
                rowsAffected, tradeId, didRecover);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Failed to update snapshot labels for trade {TradeId}", tradeId);
            throw;
        }
    }

    public async Task UpdateProfitReversalLabelsAsync(int backtestId, int tradeId, int snapshotIndex,
        decimal profitChange3, decimal profitChange5, bool isReversing3, bool isReversing5)
    {
        using var connection = new SqlConnection(_connectionString);

        var sql = @"
            UPDATE backtest_trade_snapshots
            SET profit_change_next_3_candles = @ProfitChange3,
                profit_change_next_5_candles = @ProfitChange5,
                is_reversing_next_3 = @IsReversing3,
                is_reversing_next_5 = @IsReversing5
            WHERE backtest_id = @BacktestId
              AND trade_id = @TradeId
              AND snapshot_time = (
                  SELECT snapshot_time FROM (
                      SELECT snapshot_time, ROW_NUMBER() OVER (ORDER BY snapshot_time) as rn
                      FROM backtest_trade_snapshots
                      WHERE backtest_id = @BacktestId AND trade_id = @TradeId
                  ) sub WHERE rn = @SnapshotIndex + 1
              )";

        try
        {
            var rowsAffected = await connection.ExecuteAsync(sql, new
            {
                BacktestId = backtestId,
                TradeId = tradeId,
                SnapshotIndex = snapshotIndex,
                ProfitChange3 = profitChange3,
                ProfitChange5 = profitChange5,
                IsReversing3 = isReversing3,
                IsReversing5 = isReversing5
            });

            if (rowsAffected == 0)
            {
                _logger.LogWarning("No snapshot found to update for trade {TradeId}, index {Index}", tradeId, snapshotIndex);
            }
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Failed to update profit reversal labels for trade {TradeId}, snapshot {Index}", tradeId, snapshotIndex);
            throw;
        }
    }
}
