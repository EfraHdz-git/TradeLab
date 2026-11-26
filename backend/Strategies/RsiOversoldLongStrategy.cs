using TradeLab.Core.Interfaces;
using TradeLab.Services;

namespace TradeLab.Strategies;

public class RsiOversoldLongStrategy : IStrategy
{
    public string StrategyName => "RSI Oversold Long Strategy";
    public string StrategyType => "RsiOversoldLong";

    private readonly ILogger<RsiOversoldLongStrategy> _logger;
    private readonly IIndicatorService _indicatorService;

    // SIMPLIFIED FOR ML TRAINING DATA GENERATION
    // Entry: RSI oversold + strong bullish reversal candle
    // Exit: 1% profit target OR EMA50 stop
    // Label: 1 if win (reached 1%), 0 if loss (hit EMA50)

    private readonly decimal _rsiOversold = 30m;
    private readonly decimal _profitTarget = 0.01m; // 1% profit

    public RsiOversoldLongStrategy(
        ILogger<RsiOversoldLongStrategy> logger,
        IIndicatorService indicatorService)
    {
        _logger = logger;
        _indicatorService = indicatorService;
    }

    public SignalResult? CheckEntry(StrategyContext context)
    {
        if (context.PreviousCandle == null)
            return null;

        // LONG ENTRY: Extreme RSI oversold + bullish reversal candle
        if (context.Rsi < _rsiOversold &&
            context.CurrentCandle.ClosePrice > context.CurrentCandle.OpenPrice &&
            (context.CurrentCandle.ClosePrice - context.CurrentCandle.OpenPrice) >
            (context.CurrentCandle.HighPrice - context.CurrentCandle.LowPrice) * 0.6m) // Strong bullish candle
        {
            return new SignalResult
            {
                SignalType = "ENTRY_LONG",
                Reason = "rsi_oversold_confirmed",
                StopLoss = null,
                TakeProfit = null
            };
        }

        return null;
    }

    public SignalResult? CheckExit(StrategyContext context)
    {
        if (context.CurrentPosition == null)
            return null;

        var position = context.CurrentPosition;
        var currentPrice = context.CurrentCandle.ClosePrice;

        // Only handle LONG positions
        if (position.Direction != "BUY")
            return null;

        // Calculate current profit/loss percentage
        var profitLossPercent = (currentPrice - position.EntryPrice) / position.EntryPrice;

        // WIN: Reached 1% profit target
        if (profitLossPercent >= _profitTarget)
        {
            return new SignalResult
            {
                SignalType = "EXIT",
                Reason = "profit_target_reached"
            };
        }

        // STOP: Close below EMA50
        if (currentPrice < context.Ema50)
        {
            return new SignalResult
            {
                SignalType = "EXIT",
                Reason = "ema50_stop"
            };
        }

        return null;
    }
}
