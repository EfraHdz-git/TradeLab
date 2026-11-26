using TradeLab.Core.Interfaces;
using TradeLab.Services;

namespace TradeLab.Strategies;

public class NaturalGasTunnelV6PureHedgeStrategy : IStrategy
{
    public string StrategyName => "Natural Gas Tunnel V6 - Pure Hedge Only";
    public string StrategyType => "NaturalGasTunnelV6PureHedge";

    private readonly ILogger<NaturalGasTunnelV6PureHedgeStrategy> _logger;
    private readonly IIndicatorService _indicatorService;

    // V6: QUICK PROFIT + HEDGE (with max loss cap)
    private readonly decimal _quickProfitTarget = 0.20m; // Take profit at $0.20
    private readonly decimal _hedgeActivationDrawdown = 0.15m; // Activate hedge when down -$0.15
    private readonly decimal _hedgeSize = 1.0m; // Same size as original position
    private readonly decimal _maxLossAfterHedge = 0.30m; // Maximum acceptable loss even when hedged

    // Entry filters - same as V5
    private readonly decimal _rsiOversold = 30m;
    private readonly decimal _rsiOverbought = 70m;

    public NaturalGasTunnelV6PureHedgeStrategy(
        ILogger<NaturalGasTunnelV6PureHedgeStrategy> logger,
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

        // SIMPLIFIED ENTRY: Just price crossing 21 EMA with basic RSI filter
        // Let the hedge protect us if we're wrong!

        // LONG ENTRY: Price crosses above 21 EMA
        if (prevPrice < context.Ema21 && currentPrice > context.Ema21 && context.Rsi < 70)
        {
            return new SignalResult
            {
                SignalType = "ENTRY_LONG",
                Reason = "ema21_cross_up",
                StopLoss = null,
                TakeProfit = null
            };
        }

        // SHORT ENTRY: Price crosses below 21 EMA
        if (prevPrice > context.Ema21 && currentPrice < context.Ema21 && context.Rsi > 30)
        {
            return new SignalResult
            {
                SignalType = "ENTRY_SHORT",
                Reason = "ema21_cross_down",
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
                hedgeProfitLoss = (position.HedgeEntryPrice - currentPrice) * position.HedgeSize * 10m;
            }

            // Net P/L combines both positions
            netProfitLoss = currentProfitLoss + hedgeProfitLoss;

            // 1. QUICK PROFIT EXIT - Take $0.20 and run (use net P/L if hedged)
            decimal profitToCheck = position.HedgeActivated ? netProfitLoss : currentProfitLoss;
            if (profitToCheck >= _quickProfitTarget)
            {
                _logger.LogInformation("V6 QUICK PROFIT: Main=${MainPL}, Hedge=${HedgePL}, Net=${NetPL}",
                    currentProfitLoss, hedgeProfitLoss, netProfitLoss);

                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = position.HedgeActivated ? "quick_profit_hedged" : "quick_profit"
                };
            }

            // 2. HEDGE ACTIVATION - Only stop loss mechanism!
            if (!position.HedgeActivated && currentProfitLoss <= -_hedgeActivationDrawdown)
            {
                position.HedgeActivated = true;
                position.HedgeDirection = "SELL";
                position.HedgeEntryPrice = currentPrice;
                position.HedgeSize = _hedgeSize * position.Size;
                position.HedgeEntryTime = context.CurrentCandle.Timestamp;

                _logger.LogInformation("V6 HEDGE ACTIVATED: LONG down ${Loss} at {Price}, opened SHORT hedge",
                    currentProfitLoss, currentPrice);
            }

            // 3. MAX LOSS STOP - Emergency exit if net loss exceeds maximum (even when hedged)
            if (position.HedgeActivated && netProfitLoss <= -_maxLossAfterHedge)
            {
                _logger.LogInformation("V6 MAX LOSS HIT: Main=${MainPL}, Hedge=${HedgePL}, Net=${NetPL}",
                    currentProfitLoss, hedgeProfitLoss, netProfitLoss);

                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = "max_loss_hedged"
                };
            }

            // 4. HEDGE EXIT - Exit with small acceptable loss (hedge reduced drawdown significantly)
            if (position.HedgeActivated && netProfitLoss >= -0.10m)
            {
                _logger.LogInformation("V6 HEDGE EXIT: Main=${MainPL}, Hedge=${HedgePL}, Net=${NetPL}",
                    currentProfitLoss, hedgeProfitLoss, netProfitLoss);

                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = "hedge_exit"
                };
            }
        }
        else // SELL
        {
            // Calculate main position P/L
            currentProfitLoss = (position.EntryPrice - currentPrice) * position.Size * 10m;

            // Calculate hedge P/L if active
            if (position.HedgeActivated)
            {
                hedgeProfitLoss = (currentPrice - position.HedgeEntryPrice) * position.HedgeSize * 10m;
            }

            // Net P/L combines both positions
            netProfitLoss = currentProfitLoss + hedgeProfitLoss;

            // 1. QUICK PROFIT EXIT - Take $0.20 and run (use net P/L if hedged)
            decimal profitToCheck = position.HedgeActivated ? netProfitLoss : currentProfitLoss;
            if (profitToCheck >= _quickProfitTarget)
            {
                _logger.LogInformation("V6 QUICK PROFIT: Main=${MainPL}, Hedge=${HedgePL}, Net=${NetPL}",
                    currentProfitLoss, hedgeProfitLoss, netProfitLoss);

                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = position.HedgeActivated ? "quick_profit_hedged" : "quick_profit"
                };
            }

            // 2. HEDGE ACTIVATION - Only stop loss mechanism!
            if (!position.HedgeActivated && currentProfitLoss <= -_hedgeActivationDrawdown)
            {
                position.HedgeActivated = true;
                position.HedgeDirection = "BUY";
                position.HedgeEntryPrice = currentPrice;
                position.HedgeSize = _hedgeSize * position.Size;
                position.HedgeEntryTime = context.CurrentCandle.Timestamp;

                _logger.LogInformation("V6 HEDGE ACTIVATED: SHORT down ${Loss} at {Price}, opened LONG hedge",
                    currentProfitLoss, currentPrice);
            }

            // 3. MAX LOSS STOP - Emergency exit if net loss exceeds maximum (even when hedged)
            if (position.HedgeActivated && netProfitLoss <= -_maxLossAfterHedge)
            {
                _logger.LogInformation("V6 MAX LOSS HIT: Main=${MainPL}, Hedge=${HedgePL}, Net=${NetPL}",
                    currentProfitLoss, hedgeProfitLoss, netProfitLoss);

                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = "max_loss_hedged"
                };
            }

            // 4. HEDGE EXIT - Exit with small acceptable loss (hedge reduced drawdown significantly)
            if (position.HedgeActivated && netProfitLoss >= -0.10m)
            {
                _logger.LogInformation("V6 HEDGE EXIT: Main=${MainPL}, Hedge=${HedgePL}, Net=${NetPL}",
                    currentProfitLoss, hedgeProfitLoss, netProfitLoss);

                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = "hedge_exit"
                };
            }
        }

        // Only 2 exit mechanisms: quick_profit or hedge_breakeven!
        return null;
    }
}
