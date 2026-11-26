using TradeLab.Core.Interfaces;
using TradeLab.Services;

namespace TradeLab.Strategies;

public class RsiOverboughtShortStrategy : IStrategy
{
    public string StrategyName => "RSI Overbought Short Strategy";
    public string StrategyType => "RsiOverboughtShort";

    private readonly ILogger<RsiOverboughtShortStrategy> _logger;
    private readonly IIndicatorService _indicatorService;

    // SIMPLIFIED FOR ML TRAINING DATA GENERATION
    // Entry: RSI overbought + strong bearish reversal candle
    // Exit: 1% profit target OR EMA50 stop
    // Label: 1 if win (reached 1%), 0 if loss (hit EMA50)

    private readonly decimal _rsiOverbought = 70m;
    private readonly decimal _profitTarget = 0.01m; // 1% profit

    public RsiOverboughtShortStrategy(
        ILogger<RsiOverboughtShortStrategy> logger,
        IIndicatorService indicatorService)
    {
        _logger = logger;
        _indicatorService = indicatorService;
    }

    public SignalResult? CheckEntry(StrategyContext context)
    {
        if (context.PreviousCandle == null)
            return null;

        // SHORT ENTRY: Extreme RSI overbought + bearish reversal candle
        if (context.Rsi > _rsiOverbought &&
            context.CurrentCandle.ClosePrice < context.CurrentCandle.OpenPrice &&
            (context.CurrentCandle.OpenPrice - context.CurrentCandle.ClosePrice) >
            (context.CurrentCandle.HighPrice - context.CurrentCandle.LowPrice) * 0.6m) // Strong bearish candle
        {
            return new SignalResult
            {
                SignalType = "ENTRY_SHORT",
                Reason = "rsi_overbought_confirmed",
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

        // Only handle SHORT positions
        if (position.Direction != "SELL")
            return null;

        // Calculate current profit/loss percentage (for shorts, profit when price goes down)
        var profitLossPercent = (position.EntryPrice - currentPrice) / position.EntryPrice;

        // WIN: Reached 1% profit target
        if (profitLossPercent >= _profitTarget)
        {
            return new SignalResult
            {
                SignalType = "EXIT",
                Reason = "profit_target_reached"
            };
        }

        // STOP: Close above EMA50
        if (currentPrice > context.Ema50)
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
