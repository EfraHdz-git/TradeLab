using System.Collections.Generic;

namespace TradeLab.Services;

/// <summary>
/// Translation layer between our internal instrument names and Capital.com's
/// broker symbol names.
///
/// Background: on 2026-05-16 Capital.com renamed several CFD symbols
/// (OIL_CRUDE → USOIL, GOLD → XAUUSD, SILVER → XAGUSD, COPPER → XCUUSD,
/// US100 → NAS100, US500 → SPX500). To keep the existing database (trades,
/// historical_candles, dca_groups, analyst_reviews, agent_signals…), configs
/// (tradingsettings.json), and ML models working unchanged, we keep using the
/// original names INTERNALLY and translate ONLY at the Capital.com API boundary.
///
/// Apply <see cref="ToBroker"/> on any string heading TO Capital.com (REST
/// payloads, URL path segments, query params). Apply <see cref="ToInternal"/>
/// on any string coming FROM Capital.com (response Epic fields, activity
/// records) before it touches the rest of the system.
///
/// NATURALGAS, EURUSD, GBPUSD, USDJPY, AUDUSD are unchanged on both sides and
/// pass through both methods as-is.
/// </summary>
public static class BrokerSymbolMap
{
    // IMPORTANT (2026-05-18): the Capital.com rename announced for 2026-05-16 did
    // NOT actually go live on our account. Direct API probe confirmed old names
    // still return HTTP 200 (US100, GOLD, OIL_CRUDE, SILVER, US500, COPPER) while
    // the new names all return HTTP 404. Until the broker actually cuts over, the
    // map is EMPTY so ToBroker/ToInternal pass through unchanged. To re-enable,
    // restore the entries below.
    //
    //   { "OIL_CRUDE", "USOIL" },
    //   { "GOLD",      "XAUUSD" },
    //   { "SILVER",    "XAGUSD" },
    //   { "COPPER",    "XCUUSD" },
    //   { "US100",     "NAS100" },
    //   { "US500",     "SPX500" },
    private static readonly Dictionary<string, string> _toBroker = new(System.StringComparer.OrdinalIgnoreCase)
    {
        // intentionally empty — see comment above
    };

    // Inverted view built once at startup
    private static readonly Dictionary<string, string> _toInternal = BuildInverse(_toBroker);

    private static Dictionary<string, string> BuildInverse(Dictionary<string, string> forward)
    {
        var inverse = new Dictionary<string, string>(System.StringComparer.OrdinalIgnoreCase);
        foreach (var kv in forward) inverse[kv.Value] = kv.Key;
        return inverse;
    }

    /// <summary>Internal name → broker symbol. Unmapped names pass through.</summary>
    public static string ToBroker(string internalName)
    {
        if (string.IsNullOrEmpty(internalName)) return internalName;
        return _toBroker.TryGetValue(internalName, out var broker) ? broker : internalName;
    }

    /// <summary>Broker symbol → internal name. Unmapped symbols pass through.</summary>
    public static string ToInternal(string brokerSymbol)
    {
        if (string.IsNullOrEmpty(brokerSymbol)) return brokerSymbol;
        return _toInternal.TryGetValue(brokerSymbol, out var internalName) ? internalName : brokerSymbol;
    }
}
