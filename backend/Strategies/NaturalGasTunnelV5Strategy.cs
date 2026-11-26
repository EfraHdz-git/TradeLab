using TradeLab.Core.Interfaces;
using TradeLab.Services;

namespace TradeLab.Strategies;

public class NaturalGasTunnelV5Strategy : IStrategy
{
    public string StrategyName => "Natural Gas Tunnel V5 - Auto Hedge";
    public string StrategyType => "NaturalGasTunnelV5";

    private readonly ILogger<NaturalGasTunnelV5Strategy> _logger;
    private readonly IIndicatorService _indicatorService;

    // OPTIMIZED PARAMETERS V5 - Auto-Hedging System
    private readonly decimal _quickProfitTarget = 0.20m; // Take profit at $0.20
    private readonly decimal _breakevenStop = 0.05m; // Lock in $0.05 profit after breakeven
    private readonly decimal _maxLossBeforeExit = 0.30m; // Hard exit at -$0.30 (if no hedge active)
    private readonly decimal _trailingStopPercent = 0.015m; // 1.5% trailing after breakeven

    // V5: HEDGING PARAMETERS
    private readonly decimal _hedgeActivationDrawdown = 0.15m; // Activate hedge when down -$0.15 (50% of max loss)
    private readonly decimal _hedgeSize = 1.0m; // Same size as original position (full hedge)

    // Entry filters - REQUIRE CONFIRMATION
    private readonly decimal _rsiOversold = 30m;
    private readonly decimal _rsiOverbought = 70m;

    public NaturalGasTunnelV5Strategy(
        ILogger<NaturalGasTunnelV5Strategy> _logger,
        IIndicatorService indicatorService)
    {
        this._logger = _logger;
        this._indicatorService = indicatorService;
    }

    public SignalResult? CheckEntry(StrategyContext context)
    {
        if (context.PreviousCandle == null)
            return null;

        var currentPrice = context.CurrentCandle.ClosePrice;
        var prevPrice = context.PreviousCandle.ClosePrice;

        // LONG ENTRY: Confirmed bounce from 21 EMA support
        if (context.PreviousCandle.LowPrice <= context.Ema21 * 1.005m &&
            prevPrice < context.Ema21 &&
            currentPrice > context.Ema21 &&
            context.CurrentCandle.ClosePrice > context.CurrentCandle.OpenPrice &&
            context.Rsi < 65)
        {
            return new SignalResult
            {
                SignalType = "ENTRY_LONG",
                Reason = "confirmed_bounce_long",
                StopLoss = null,
                TakeProfit = currentPrice + _quickProfitTarget
            };
        }

        // SHORT ENTRY: Confirmed rejection from 21 EMA resistance
        if (context.PreviousCandle.HighPrice >= context.Ema21 * 0.995m &&
            prevPrice > context.Ema21 &&
            currentPrice < context.Ema21 &&
            context.CurrentCandle.ClosePrice < context.CurrentCandle.OpenPrice &&
            context.Rsi > 35)
        {
            return new SignalResult
            {
                SignalType = "ENTRY_SHORT",
                Reason = "confirmed_rejection_short",
                StopLoss = null,
                TakeProfit = currentPrice - _quickProfitTarget
            };
        }

        // LONG ENTRY: Extreme RSI oversold + bullish reversal candle
        if (context.Rsi < _rsiOversold &&
            context.CurrentCandle.ClosePrice > context.CurrentCandle.OpenPrice &&
            (context.CurrentCandle.ClosePrice - context.CurrentCandle.OpenPrice) >
            (context.CurrentCandle.HighPrice - context.CurrentCandle.LowPrice) * 0.6m)
        {
            return new SignalResult
            {
                SignalType = "ENTRY_LONG",
                Reason = "rsi_oversold_confirmed",
                StopLoss = null,
                TakeProfit = currentPrice + _quickProfitTarget
            };
        }

        // SHORT ENTRY: Extreme RSI overbought + bearish reversal candle
        if (context.Rsi > _rsiOverbought &&
            context.CurrentCandle.ClosePrice < context.CurrentCandle.OpenPrice &&
            (context.CurrentCandle.OpenPrice - context.CurrentCandle.ClosePrice) >
            (context.CurrentCandle.HighPrice - context.CurrentCandle.LowPrice) * 0.6m)
        {
            return new SignalResult
            {
                SignalType = "ENTRY_SHORT",
                Reason = "rsi_overbought_confirmed",
                StopLoss = null,
                TakeProfit = currentPrice - _quickProfitTarget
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
        decimal currentProfitLoss;
        decimal hedgeProfitLoss = 0m;
        decimal netProfitLoss;

        if (position.Direction == "BUY")
        {
            // Calculate main position P/L
            currentProfitLoss = (currentPrice - position.EntryPrice) * position.Size * 10m;

            // Calculate hedge P/L if active
            if (position.HedgeActivated)
            {
                // Hedge is a SHORT position
                hedgeProfitLoss = (position.HedgeEntryPrice - currentPrice) * position.HedgeSize * 10m;
            }

            // Net P/L combines both positions
            netProfitLoss = currentProfitLoss + hedgeProfitLoss;

            // V5: HEDGE ACTIVATION LOGIC
            // If we're down -$0.15 or more AND hedge not yet activated, open hedge
            if (!position.HedgeActivated && currentProfitLoss <= -_hedgeActivationDrawdown)
            {
                position.HedgeActivated = true;
                position.HedgeDirection = "SELL"; // Opposite of BUY
                position.HedgeEntryPrice = currentPrice;
                position.HedgeSize = _hedgeSize * position.Size; // Same size as main position
                position.HedgeEntryTime = context.CurrentCandle.Timestamp;

                _logger.LogInformation("HEDGE ACTIVATED: LONG position down ${Loss}, opened SHORT hedge at {Price}",
                    currentProfitLoss, currentPrice);
            }

            // V5: HEDGE EXIT LOGIC
            // If hedge is active and hedge profit >= main position loss, exit both
            if (position.HedgeActivated && hedgeProfitLoss >= Math.Abs(currentProfitLoss))
            {
                _logger.LogInformation("HEDGE COVERED LOSS: Main PL=${MainPL}, Hedge PL=${HedgePL}, Net=${NetPL}",
                    currentProfitLoss, hedgeProfitLoss, netProfitLoss);

                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = "hedge_covered_loss"
                };
            }

            // 1. QUICK PROFIT - Take $0.20 and run (use net P/L if hedged)
            decimal profitToCheck = position.HedgeActivated ? netProfitLoss : currentProfitLoss;
            if (profitToCheck >= _quickProfitTarget)
            {
                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = position.HedgeActivated ? "quick_profit_hedged" : "quick_profit"
                };
            }

            // 2. MAX LOSS PROTECTION - Only if hedge NOT active
            if (!position.HedgeActivated && currentProfitLoss <= -_maxLossBeforeExit)
            {
                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = "max_loss_hit"
                };
            }

            // 3. BREAKEVEN PROTECTION
            if (position.BreakevenActivated)
            {
                decimal plToCheck = position.HedgeActivated ? netProfitLoss : currentProfitLoss;

                if (plToCheck < _breakevenStop)
                {
                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "breakeven_stop"
                    };
                }

                if (currentPrice < context.Ema21 && plToCheck >= _breakevenStop)
                {
                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "ema21_cross_down"
                    };
                }

                var trailStop = position.HighestPrice * (1 - _trailingStopPercent);
                if (currentPrice < trailStop && plToCheck >= _breakevenStop)
                {
                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "trailing_stop"
                    };
                }
            }
        }
        else // SELL
        {
            // Calculate main position P/L
            currentProfitLoss = (position.EntryPrice - currentPrice) * position.Size * 10m;

            // Calculate hedge P/L if active
            if (position.HedgeActivated)
            {
                // Hedge is a LONG position
                hedgeProfitLoss = (currentPrice - position.HedgeEntryPrice) * position.HedgeSize * 10m;
            }

            // Net P/L combines both positions
            netProfitLoss = currentProfitLoss + hedgeProfitLoss;

            // V5: HEDGE ACTIVATION LOGIC
            if (!position.HedgeActivated && currentProfitLoss <= -_hedgeActivationDrawdown)
            {
                position.HedgeActivated = true;
                position.HedgeDirection = "BUY"; // Opposite of SELL
                position.HedgeEntryPrice = currentPrice;
                position.HedgeSize = _hedgeSize * position.Size;
                position.HedgeEntryTime = context.CurrentCandle.Timestamp;

                _logger.LogInformation("HEDGE ACTIVATED: SHORT position down ${Loss}, opened LONG hedge at {Price}",
                    currentProfitLoss, currentPrice);
            }

            // V5: HEDGE EXIT LOGIC
            if (position.HedgeActivated && hedgeProfitLoss >= Math.Abs(currentProfitLoss))
            {
                _logger.LogInformation("HEDGE COVERED LOSS: Main PL=${MainPL}, Hedge PL=${HedgePL}, Net=${NetPL}",
                    currentProfitLoss, hedgeProfitLoss, netProfitLoss);

                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = "hedge_covered_loss"
                };
            }

            // 1. QUICK PROFIT
            decimal profitToCheck = position.HedgeActivated ? netProfitLoss : currentProfitLoss;
            if (profitToCheck >= _quickProfitTarget)
            {
                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = position.HedgeActivated ? "quick_profit_hedged" : "quick_profit"
                };
            }

            // 2. MAX LOSS PROTECTION - Only if hedge NOT active
            if (!position.HedgeActivated && currentProfitLoss <= -_maxLossBeforeExit)
            {
                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = "max_loss_hit"
                };
            }

            // 3. BREAKEVEN PROTECTION
            if (position.BreakevenActivated)
            {
                decimal plToCheck = position.HedgeActivated ? netProfitLoss : currentProfitLoss;

                if (plToCheck < _breakevenStop)
                {
                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "breakeven_stop"
                    };
                }

                if (currentPrice > context.Ema21 && plToCheck >= _breakevenStop)
                {
                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "ema21_cross_up"
                    };
                }

                var trailStop = position.LowestPrice * (1 + _trailingStopPercent);
                if (currentPrice > trailStop && plToCheck >= _breakevenStop)
                {
                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "trailing_stop"
                    };
                }
            }
        }

        return null;
    }
}
