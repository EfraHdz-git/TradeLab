using TradeLab.Core.Interfaces;
using TradeLab.Services;

namespace TradeLab.Strategies;

public class NaturalGasTunnelStrategy : IStrategy
{
    public string StrategyName => "Natural Gas Tunnel Strategy";
    public string StrategyType => "NaturalGasTunnel";

    private readonly ILogger<NaturalGasTunnelStrategy> _logger;
    private readonly IIndicatorService _indicatorService;

    // OPTIMIZED PARAMETERS V8 - Monitor handles ALL exits (loss, profit, breakeven, trailing, tiered protection)
    // Strategy ONLY handles EMA crossing exits as invalidation signals
    // NO TAKE PROFIT TARGET - Position Monitor manages all profit exits dynamically

    // Entry filters - REQUIRE CONFIRMATION
    private readonly decimal _rsiOversold = 30m;
    private readonly decimal _rsiOverbought = 70m;

    public NaturalGasTunnelStrategy(
        ILogger<NaturalGasTunnelStrategy> logger,
        IIndicatorService indicatorService)
    {
        _logger = logger;
        _indicatorService = indicatorService;
    }

    public SignalResult? CheckEntry(StrategyContext context)
    {
        if (context.PreviousCandle == null)
            return null;

        var currentPrice = context.CurrentCandle.ClosePrice;
        var prevPrice = context.PreviousCandle.ClosePrice;

        // LONG ENTRY: Confirmed bounce from 21 EMA support
        // REQUIRES: Previous candle tested 21 EMA AND current candle closed ABOVE it
        if (context.PreviousCandle.LowPrice <= context.Ema21 * 1.005m && // Prev touched 21 EMA
            prevPrice < context.Ema21 && // Prev closed below
            currentPrice > context.Ema21 && // Current closed ABOVE - CONFIRMATION!
            context.CurrentCandle.ClosePrice > context.CurrentCandle.OpenPrice && // Bullish candle
            context.Rsi < 65) // Not overbought
        {
            return new SignalResult
            {
                SignalType = "ENTRY_LONG",
                Reason = "confirmed_bounce_long",
                StopLoss = null, // NO FIXED STOP - Monitor handles dynamic stops
                TakeProfit = null // NO FIXED TARGET - Monitor handles profit exits
            };
        }

        // SHORT ENTRY: Confirmed rejection from 21 EMA resistance
        // REQUIRES: Previous candle tested 21 EMA AND current candle closed BELOW it
        if (context.PreviousCandle.HighPrice >= context.Ema21 * 0.995m && // Prev touched 21 EMA
            prevPrice > context.Ema21 && // Prev closed above
            currentPrice < context.Ema21 && // Current closed BELOW - CONFIRMATION!
            context.CurrentCandle.ClosePrice < context.CurrentCandle.OpenPrice && // Bearish candle
            context.Rsi > 35) // Not oversold
        {
            return new SignalResult
            {
                SignalType = "ENTRY_SHORT",
                Reason = "confirmed_rejection_short",
                StopLoss = null, // NO FIXED STOP - Monitor handles dynamic stops
                TakeProfit = null // NO FIXED TARGET - Monitor handles profit exits
            };
        }

        // LONG ENTRY: Extreme RSI oversold + bullish reversal candle
        if (context.Rsi < _rsiOversold &&
            context.CurrentCandle.ClosePrice > context.CurrentCandle.OpenPrice &&
            (context.CurrentCandle.ClosePrice - context.CurrentCandle.OpenPrice) > (context.CurrentCandle.HighPrice - context.CurrentCandle.LowPrice) * 0.6m) // Strong bullish candle
        {
            return new SignalResult
            {
                SignalType = "ENTRY_LONG",
                Reason = "rsi_oversold_confirmed",
                StopLoss = null, // NO FIXED STOP - Monitor handles dynamic stops
                TakeProfit = null // NO FIXED TARGET - Monitor handles profit exits
            };
        }

        // SHORT ENTRY: Extreme RSI overbought + bearish reversal candle
        if (context.Rsi > _rsiOverbought &&
            context.CurrentCandle.ClosePrice < context.CurrentCandle.OpenPrice &&
            (context.CurrentCandle.OpenPrice - context.CurrentCandle.ClosePrice) > (context.CurrentCandle.HighPrice - context.CurrentCandle.LowPrice) * 0.6m) // Strong bearish candle
        {
            return new SignalResult
            {
                SignalType = "ENTRY_SHORT",
                Reason = "rsi_overbought_confirmed",
                StopLoss = null, // NO FIXED STOP - Monitor handles dynamic stops
                TakeProfit = null // NO FIXED TARGET - Monitor handles profit exits
            };
        }

        return null;
    }

    public SignalResult? CheckExit(StrategyContext context)
    {
        // NO EXITS - Position Monitor handles ALL exit logic
        // This includes: stops, profit targets, breakeven, trailing stops, ML exits, and reversal detection
        // Strategy only focuses on finding high-quality entry signals
        return null;
    }
}
