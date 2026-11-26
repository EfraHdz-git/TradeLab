using TradeLab.Core.Models;

namespace TradeLab.Services;

public class BollingerBands
{
    public decimal Upper { get; set; }
    public decimal Middle { get; set; }
    public decimal Lower { get; set; }
    public decimal Width { get; set; }
}

public class MACDResult
{
    public decimal MACD { get; set; }
    public decimal Signal { get; set; }
    public decimal Histogram { get; set; }
}

public interface IIndicatorService
{
    Dictionary<DateTime, decimal> CalculateEMA(List<HistoricalCandle> candles, int period);
    Dictionary<DateTime, decimal> CalculateRSI(List<HistoricalCandle> candles, int period = 14);
    Dictionary<DateTime, decimal> CalculateADX(List<HistoricalCandle> candles, int period = 14);
    Dictionary<DateTime, BollingerBands> CalculateBollingerBands(List<HistoricalCandle> candles, int period = 20, decimal stdDevMultiplier = 2.0m);
    Dictionary<DateTime, decimal> CalculateATR(List<HistoricalCandle> candles, int period = 14);
    Dictionary<DateTime, MACDResult> CalculateMACD(List<HistoricalCandle> candles, int fastPeriod = 12, int slowPeriod = 26, int signalPeriod = 9);
    Dictionary<DateTime, decimal> CalculateVolumeSMA(List<HistoricalCandle> candles, int period = 20);
    bool IsUptrend(decimal ema9, decimal ema21, decimal ema50);
    bool IsDowntrend(decimal ema9, decimal ema21, decimal ema50);
}

public class IndicatorService : IIndicatorService
{
    private readonly ILogger<IndicatorService> _logger;

    public IndicatorService(ILogger<IndicatorService> logger)
    {
        _logger = logger;
    }

    public Dictionary<DateTime, decimal> CalculateEMA(List<HistoricalCandle> candles, int period)
    {
        var emaValues = new Dictionary<DateTime, decimal>();

        if (candles.Count < period)
        {
            _logger.LogWarning("Not enough candles to calculate {Period}-period EMA. Need at least {Period} candles, got {Count}",
                period, period, candles.Count);
            return emaValues;
        }

        // Sort by timestamp to ensure chronological order
        var sortedCandles = candles.OrderBy(c => c.Timestamp).ToList();

        // Calculate smoothing multiplier: k = 2 / (N + 1)
        decimal k = 2m / (period + 1);

        // Calculate initial SMA for first EMA value
        decimal sma = sortedCandles.Take(period).Average(c => c.ClosePrice);
        emaValues[sortedCandles[period - 1].Timestamp] = sma;

        decimal previousEma = sma;

        // Calculate EMA for remaining candles
        for (int i = period; i < sortedCandles.Count; i++)
        {
            var candle = sortedCandles[i];
            // EMA = (Close × k) + (Previous EMA × (1 - k))
            decimal ema = (candle.ClosePrice * k) + (previousEma * (1 - k));
            emaValues[candle.Timestamp] = ema;
            previousEma = ema;
        }

        _logger.LogDebug("Calculated {Period}-period EMA for {Count} candles", period, emaValues.Count);
        return emaValues;
    }

    public Dictionary<DateTime, decimal> CalculateRSI(List<HistoricalCandle> candles, int period = 14)
    {
        var rsiValues = new Dictionary<DateTime, decimal>();

        if (candles.Count <= period)
        {
            _logger.LogWarning("Not enough candles to calculate RSI. Need more than {Period} candles, got {Count}",
                period, candles.Count);
            return rsiValues;
        }

        var sortedCandles = candles.OrderBy(c => c.Timestamp).ToList();

        // Calculate price changes
        var gains = new List<decimal>();
        var losses = new List<decimal>();

        for (int i = 1; i < sortedCandles.Count; i++)
        {
            decimal change = sortedCandles[i].ClosePrice - sortedCandles[i - 1].ClosePrice;

            if (change > 0)
            {
                gains.Add(change);
                losses.Add(0);
            }
            else
            {
                gains.Add(0);
                losses.Add(Math.Abs(change));
            }
        }

        // Calculate initial average gain and loss (SMA for first period)
        decimal avgGain = gains.Take(period).Average();
        decimal avgLoss = losses.Take(period).Average();

        // Calculate first RSI
        decimal rs = avgLoss == 0 ? 100 : avgGain / avgLoss;
        decimal rsi = 100 - (100 / (1 + rs));
        rsiValues[sortedCandles[period].Timestamp] = rsi;

        // Calculate RSI for remaining candles using smoothed averages
        for (int i = period; i < gains.Count; i++)
        {
            // Smoothed average: ((Previous Avg × (period - 1)) + Current Value) / period
            avgGain = ((avgGain * (period - 1)) + gains[i]) / period;
            avgLoss = ((avgLoss * (period - 1)) + losses[i]) / period;

            rs = avgLoss == 0 ? 100 : avgGain / avgLoss;
            rsi = 100 - (100 / (1 + rs));

            rsiValues[sortedCandles[i + 1].Timestamp] = rsi;
        }

        _logger.LogDebug("Calculated {Period}-period RSI for {Count} candles", period, rsiValues.Count);
        return rsiValues;
    }

    public bool IsUptrend(decimal ema9, decimal ema21, decimal ema50)
    {
        return ema9 > ema21 && ema21 > ema50;
    }

    public bool IsDowntrend(decimal ema9, decimal ema21, decimal ema50)
    {
        return ema9 < ema21 && ema21 < ema50;
    }

    public Dictionary<DateTime, decimal> CalculateADX(List<HistoricalCandle> candles, int period = 14)
    {
        var adxValues = new Dictionary<DateTime, decimal>();

        if (candles.Count < period * 2)
        {
            _logger.LogWarning("Not enough candles to calculate ADX. Need at least {MinCandles} candles, got {Count}",
                period * 2, candles.Count);
            return adxValues;
        }

        var sortedCandles = candles.OrderBy(c => c.Timestamp).ToList();

        // Step 1: Calculate True Range (TR), +DM, -DM
        var trList = new List<decimal>();
        var plusDMList = new List<decimal>();
        var minusDMList = new List<decimal>();

        for (int i = 1; i < sortedCandles.Count; i++)
        {
            var current = sortedCandles[i];
            var previous = sortedCandles[i - 1];

            // True Range = max(High - Low, |High - PrevClose|, |Low - PrevClose|)
            decimal tr = Math.Max(
                current.HighPrice - current.LowPrice,
                Math.Max(
                    Math.Abs(current.HighPrice - previous.ClosePrice),
                    Math.Abs(current.LowPrice - previous.ClosePrice)
                )
            );
            trList.Add(tr);

            // Directional Movement
            decimal highDiff = current.HighPrice - previous.HighPrice;
            decimal lowDiff = previous.LowPrice - current.LowPrice;

            decimal plusDM = (highDiff > lowDiff && highDiff > 0) ? highDiff : 0;
            decimal minusDM = (lowDiff > highDiff && lowDiff > 0) ? lowDiff : 0;

            plusDMList.Add(plusDM);
            minusDMList.Add(minusDM);
        }

        // Step 2: Smooth TR, +DM, -DM using Wilder's smoothing
        var smoothedTR = new List<decimal>();
        var smoothedPlusDM = new List<decimal>();
        var smoothedMinusDM = new List<decimal>();

        // First smoothed value is simple average
        decimal firstTR = trList.Take(period).Average();
        decimal firstPlusDM = plusDMList.Take(period).Average();
        decimal firstMinusDM = minusDMList.Take(period).Average();

        smoothedTR.Add(firstTR);
        smoothedPlusDM.Add(firstPlusDM);
        smoothedMinusDM.Add(firstMinusDM);

        // Subsequent values: Smoothed = ((Previous × (period - 1)) + Current) / period
        for (int i = period; i < trList.Count; i++)
        {
            decimal smoothTR = ((smoothedTR[^1] * (period - 1)) + trList[i]) / period;
            decimal smoothPlusDM = ((smoothedPlusDM[^1] * (period - 1)) + plusDMList[i]) / period;
            decimal smoothMinusDM = ((smoothedMinusDM[^1] * (period - 1)) + minusDMList[i]) / period;

            smoothedTR.Add(smoothTR);
            smoothedPlusDM.Add(smoothPlusDM);
            smoothedMinusDM.Add(smoothMinusDM);
        }

        // Step 3: Calculate +DI and -DI
        var plusDI = new List<decimal>();
        var minusDI = new List<decimal>();

        for (int i = 0; i < smoothedTR.Count; i++)
        {
            decimal pdi = smoothedTR[i] == 0 ? 0 : (smoothedPlusDM[i] / smoothedTR[i]) * 100;
            decimal mdi = smoothedTR[i] == 0 ? 0 : (smoothedMinusDM[i] / smoothedTR[i]) * 100;

            plusDI.Add(pdi);
            minusDI.Add(mdi);
        }

        // Step 4: Calculate DX (Directional Index)
        var dxList = new List<decimal>();

        for (int i = 0; i < plusDI.Count; i++)
        {
            decimal diSum = plusDI[i] + minusDI[i];
            decimal diDiff = Math.Abs(plusDI[i] - minusDI[i]);
            decimal dx = diSum == 0 ? 0 : (diDiff / diSum) * 100;

            dxList.Add(dx);
        }

        // Step 5: Calculate ADX (smoothed DX)
        if (dxList.Count < period)
        {
            return adxValues;
        }

        // First ADX is simple average of first 'period' DX values
        decimal firstADX = dxList.Take(period).Average();
        int startIndex = period + period; // offset for initial calculations
        if (startIndex < sortedCandles.Count)
        {
            adxValues[sortedCandles[startIndex].Timestamp] = firstADX;
        }

        decimal previousADX = firstADX;

        // Subsequent ADX values: ADX = ((Previous ADX × (period - 1)) + Current DX) / period
        for (int i = period; i < dxList.Count; i++)
        {
            decimal adx = ((previousADX * (period - 1)) + dxList[i]) / period;
            int candleIndex = i + period;

            if (candleIndex < sortedCandles.Count)
            {
                adxValues[sortedCandles[candleIndex].Timestamp] = adx;
            }

            previousADX = adx;
        }

        _logger.LogDebug("Calculated {Period}-period ADX for {Count} candles", period, adxValues.Count);
        return adxValues;
    }

    public Dictionary<DateTime, BollingerBands> CalculateBollingerBands(List<HistoricalCandle> candles, int period = 20, decimal stdDevMultiplier = 2.0m)
    {
        var bbValues = new Dictionary<DateTime, BollingerBands>();

        if (candles.Count < period)
        {
            _logger.LogWarning("Not enough candles to calculate Bollinger Bands. Need at least {Period} candles, got {Count}",
                period, candles.Count);
            return bbValues;
        }

        var sortedCandles = candles.OrderBy(c => c.Timestamp).ToList();

        // Calculate Bollinger Bands for each candle (after warmup period)
        for (int i = period - 1; i < sortedCandles.Count; i++)
        {
            // Get last 'period' candles
            var windowCandles = sortedCandles.Skip(i - period + 1).Take(period).ToList();

            // Calculate SMA (middle band)
            decimal sma = windowCandles.Average(c => c.ClosePrice);

            // Calculate standard deviation
            decimal variance = windowCandles.Average(c => (c.ClosePrice - sma) * (c.ClosePrice - sma));
            decimal stdDev = (decimal)Math.Sqrt((double)variance);

            // Calculate upper and lower bands
            decimal upper = sma + (stdDev * stdDevMultiplier);
            decimal lower = sma - (stdDev * stdDevMultiplier);

            bbValues[sortedCandles[i].Timestamp] = new BollingerBands
            {
                Upper = upper,
                Middle = sma,
                Lower = lower,
                Width = upper - lower
            };
        }

        _logger.LogDebug("Calculated {Period}-period Bollinger Bands for {Count} candles", period, bbValues.Count);
        return bbValues;
    }

    public Dictionary<DateTime, decimal> CalculateATR(List<HistoricalCandle> candles, int period = 14)
    {
        var atrValues = new Dictionary<DateTime, decimal>();

        if (candles.Count < period + 1)
        {
            _logger.LogWarning("Not enough candles to calculate ATR. Need at least {MinCandles} candles, got {Count}",
                period + 1, candles.Count);
            return atrValues;
        }

        var sortedCandles = candles.OrderBy(c => c.Timestamp).ToList();

        // Calculate True Range for each candle
        var trList = new List<decimal>();

        for (int i = 1; i < sortedCandles.Count; i++)
        {
            var current = sortedCandles[i];
            var previous = sortedCandles[i - 1];

            // True Range = max(High - Low, |High - PrevClose|, |Low - PrevClose|)
            decimal tr = Math.Max(
                current.HighPrice - current.LowPrice,
                Math.Max(
                    Math.Abs(current.HighPrice - previous.ClosePrice),
                    Math.Abs(current.LowPrice - previous.ClosePrice)
                )
            );
            trList.Add(tr);
        }

        // Calculate first ATR as simple average
        decimal firstATR = trList.Take(period).Average();
        atrValues[sortedCandles[period].Timestamp] = firstATR;

        decimal previousATR = firstATR;

        // Calculate smoothed ATR for remaining candles
        // ATR = ((Previous ATR × (period - 1)) + Current TR) / period
        for (int i = period; i < trList.Count; i++)
        {
            decimal atr = ((previousATR * (period - 1)) + trList[i]) / period;
            atrValues[sortedCandles[i + 1].Timestamp] = atr;
            previousATR = atr;
        }

        _logger.LogDebug("Calculated {Period}-period ATR for {Count} candles", period, atrValues.Count);
        return atrValues;
    }

    public Dictionary<DateTime, MACDResult> CalculateMACD(List<HistoricalCandle> candles, int fastPeriod = 12, int slowPeriod = 26, int signalPeriod = 9)
    {
        var macdValues = new Dictionary<DateTime, MACDResult>();

        if (candles.Count < slowPeriod + signalPeriod)
        {
            _logger.LogWarning("Not enough candles to calculate MACD. Need at least {MinCandles} candles, got {Count}",
                slowPeriod + signalPeriod, candles.Count);
            return macdValues;
        }

        var sortedCandles = candles.OrderBy(c => c.Timestamp).ToList();

        // Calculate fast and slow EMAs
        var fastEMA = CalculateEMA(sortedCandles, fastPeriod);
        var slowEMA = CalculateEMA(sortedCandles, slowPeriod);

        // Calculate MACD line (fast EMA - slow EMA)
        var macdLine = new Dictionary<DateTime, decimal>();
        foreach (var timestamp in fastEMA.Keys.Where(k => slowEMA.ContainsKey(k)))
        {
            macdLine[timestamp] = fastEMA[timestamp] - slowEMA[timestamp];
        }

        if (macdLine.Count < signalPeriod)
        {
            return macdValues;
        }

        // Calculate signal line (EMA of MACD line)
        var macdCandles = macdLine.Select(kvp => new HistoricalCandle
        {
            Timestamp = kvp.Key,
            ClosePrice = kvp.Value,
            OpenPrice = kvp.Value,
            HighPrice = kvp.Value,
            LowPrice = kvp.Value
        }).ToList();

        var signalLine = CalculateEMA(macdCandles, signalPeriod);

        // Calculate histogram (MACD - Signal)
        foreach (var timestamp in macdLine.Keys.Where(k => signalLine.ContainsKey(k)))
        {
            macdValues[timestamp] = new MACDResult
            {
                MACD = macdLine[timestamp],
                Signal = signalLine[timestamp],
                Histogram = macdLine[timestamp] - signalLine[timestamp]
            };
        }

        _logger.LogDebug("Calculated MACD ({Fast}/{Slow}/{Signal}) for {Count} candles",
            fastPeriod, slowPeriod, signalPeriod, macdValues.Count);
        return macdValues;
    }

    public Dictionary<DateTime, decimal> CalculateVolumeSMA(List<HistoricalCandle> candles, int period = 20)
    {
        var volumeSMAValues = new Dictionary<DateTime, decimal>();

        if (candles.Count < period)
        {
            _logger.LogWarning("Not enough candles to calculate Volume SMA. Need at least {Period} candles, got {Count}",
                period, candles.Count);
            return volumeSMAValues;
        }

        var sortedCandles = candles.OrderBy(c => c.Timestamp).ToList();

        // Calculate SMA of volume for each candle (after warmup period)
        for (int i = period - 1; i < sortedCandles.Count; i++)
        {
            var windowCandles = sortedCandles.Skip(i - period + 1).Take(period).ToList();
            decimal volumeSMA = windowCandles.Average(c => c.Volume ?? 0);
            volumeSMAValues[sortedCandles[i].Timestamp] = volumeSMA;
        }

        _logger.LogDebug("Calculated {Period}-period Volume SMA for {Count} candles", period, volumeSMAValues.Count);
        return volumeSMAValues;
    }
}
