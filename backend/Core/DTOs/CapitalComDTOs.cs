using System.Text.Json.Serialization;

namespace TradeLab.Core.DTOs;

public class CreateSessionRequest
{
    [JsonPropertyName("identifier")]
    public string Identifier { get; set; } = string.Empty;

    [JsonPropertyName("password")]
    public string Password { get; set; } = string.Empty;

    [JsonPropertyName("encryptedPassword")]
    public bool EncryptedPassword { get; set; } = false;
}

public class CreatePositionRequest
{
    [JsonPropertyName("epic")]
    public string Epic { get; set; } = string.Empty;

    [JsonPropertyName("direction")]
    public string Direction { get; set; } = string.Empty; // BUY or SELL

    [JsonPropertyName("size")]
    public decimal Size { get; set; }

    [JsonPropertyName("guaranteedStop")]
    public bool GuaranteedStop { get; set; } = false;

    [JsonPropertyName("trailingStop")]
    public bool TrailingStop { get; set; } = false;

    [JsonPropertyName("stopLevel")]
    public decimal? StopLevel { get; set; }

    [JsonPropertyName("stopDistance")]
    public decimal? StopDistance { get; set; }

    [JsonPropertyName("stopAmount")]
    public decimal? StopAmount { get; set; }

    [JsonPropertyName("profitLevel")]
    public decimal? ProfitLevel { get; set; }

    [JsonPropertyName("profitDistance")]
    public decimal? ProfitDistance { get; set; }

    [JsonPropertyName("profitAmount")]
    public decimal? ProfitAmount { get; set; }
}

public class CreatePositionResponse
{
    [JsonPropertyName("dealReference")]
    public string DealReference { get; set; } = string.Empty;
}

public class UpdatePositionResponse
{
    [JsonPropertyName("dealReference")]
    public string DealReference { get; set; } = string.Empty;
}

public class ClosePositionResponse
{
    [JsonPropertyName("dealReference")]
    public string DealReference { get; set; } = string.Empty;
}

public class DealConfirmationResponse
{
    [JsonPropertyName("date")]
    public DateTime Date { get; set; }

    [JsonPropertyName("status")]
    public string Status { get; set; } = string.Empty;

    [JsonPropertyName("dealStatus")]
    public string DealStatus { get; set; } = string.Empty;

    [JsonPropertyName("epic")]
    public string Epic { get; set; } = string.Empty;

    [JsonPropertyName("dealReference")]
    public string DealReference { get; set; } = string.Empty;

    [JsonPropertyName("dealId")]
    public string DealId { get; set; } = string.Empty;

    [JsonPropertyName("affectedDeals")]
    public List<AffectedDeal> AffectedDeals { get; set; } = new();

    [JsonPropertyName("level")]
    public decimal Level { get; set; }

    [JsonPropertyName("size")]
    public decimal Size { get; set; }

    [JsonPropertyName("direction")]
    public string Direction { get; set; } = string.Empty;

    [JsonPropertyName("guaranteedStop")]
    public bool GuaranteedStop { get; set; }

    [JsonPropertyName("trailingStop")]
    public bool TrailingStop { get; set; }

    [JsonPropertyName("profit")]
    public decimal? Profit { get; set; }

    [JsonPropertyName("profitCurrency")]
    public string? ProfitCurrency { get; set; }
}

public class AffectedDeal
{
    public string DealId { get; set; } = string.Empty;
    public string Status { get; set; } = string.Empty;
}

public class PositionsResponse
{
    [JsonPropertyName("positions")]
    public List<Position> Positions { get; set; } = new();
}

public class Position
{
    [JsonPropertyName("position")]
    public PositionDetails PositionDetails { get; set; } = new();

    [JsonPropertyName("market")]
    public MarketDetails Market { get; set; } = new();

    // Convenience properties for easy access
    [JsonIgnore]
    public string DealId => PositionDetails.DealId;

    [JsonIgnore]
    public string DealReference => PositionDetails.DealReference;

    [JsonIgnore]
    public string? WorkingOrderId => PositionDetails.WorkingOrderId;

    [JsonIgnore]
    public string Epic => Market.Epic;

    [JsonIgnore]
    public decimal Size => PositionDetails.Size;

    [JsonIgnore]
    public string Direction => PositionDetails.Direction;

    [JsonIgnore]
    public decimal Level => PositionDetails.Level;

    [JsonIgnore]
    public string Currency => PositionDetails.Currency;

    [JsonIgnore]
    public DateTime CreatedDate => PositionDetails.CreatedDate;

    [JsonIgnore]
    public decimal? Upl => PositionDetails.Upl;

    [JsonIgnore]
    public decimal? StopLevel => PositionDetails.StopLevel;

    [JsonIgnore]
    public decimal? TrailingStopDistance => PositionDetails.TrailingStopDistance;

    [JsonIgnore]
    public bool? TrailingStop => PositionDetails.TrailingStop;
}

public class PositionDetails
{
    [JsonPropertyName("dealId")]
    public string DealId { get; set; } = string.Empty;

    [JsonPropertyName("dealReference")]
    public string DealReference { get; set; } = string.Empty;

    [JsonPropertyName("workingOrderId")]
    public string? WorkingOrderId { get; set; }

    [JsonPropertyName("size")]
    public decimal Size { get; set; }

    [JsonPropertyName("direction")]
    public string Direction { get; set; } = string.Empty;

    [JsonPropertyName("level")]
    public decimal Level { get; set; }

    [JsonPropertyName("currency")]
    public string Currency { get; set; } = string.Empty;

    [JsonPropertyName("createdDate")]
    public DateTime CreatedDate { get; set; }

    [JsonPropertyName("upl")]
    public decimal? Upl { get; set; }

    [JsonPropertyName("stopLevel")]
    public decimal? StopLevel { get; set; }

    [JsonPropertyName("trailingStopDistance")]
    public decimal? TrailingStopDistance { get; set; }

    [JsonPropertyName("trailingStop")]
    public bool? TrailingStop { get; set; }
}

public class MarketDetails
{
    [JsonPropertyName("epic")]
    public string Epic { get; set; } = string.Empty;

    [JsonPropertyName("instrumentName")]
    public string InstrumentName { get; set; } = string.Empty;

    [JsonPropertyName("instrumentType")]
    public string InstrumentType { get; set; } = string.Empty;

    [JsonPropertyName("bid")]
    public decimal Bid { get; set; }

    [JsonPropertyName("offer")]
    public decimal Offer { get; set; }
}

public class AccountActivityResponse
{
    [JsonPropertyName("activities")]
    public List<Activity> Activities { get; set; } = new();
}

public class Activity
{
    [JsonPropertyName("date")]
    public DateTime Date { get; set; }

    [JsonPropertyName("dateUTC")]
    public DateTime DateUTC { get; set; }

    [JsonPropertyName("epic")]
    public string Epic { get; set; } = string.Empty;

    [JsonPropertyName("dealId")]
    public string DealId { get; set; } = string.Empty;

    [JsonPropertyName("status")]
    public string Status { get; set; } = string.Empty;

    [JsonPropertyName("type")]
    public string Type { get; set; } = string.Empty;

    [JsonPropertyName("source")]
    public string Source { get; set; } = string.Empty;

    [JsonPropertyName("direction")]
    public string Direction { get; set; } = string.Empty;

    [JsonPropertyName("level")]
    public decimal? Level { get; set; }

    [JsonPropertyName("size")]
    public decimal? Size { get; set; }

    [JsonPropertyName("currency")]
    public string Currency { get; set; } = string.Empty;

    [JsonPropertyName("profitAndLoss")]
    public decimal? ProfitAndLoss { get; set; }
}

public class AccountsResponse
{
    [JsonPropertyName("accounts")]
    public List<AccountInfo> Accounts { get; set; } = new();
}

public class AccountInfo
{
    [JsonPropertyName("accountId")]
    public string AccountId { get; set; } = string.Empty;

    [JsonPropertyName("accountName")]
    public string AccountName { get; set; } = string.Empty;

    [JsonPropertyName("accountType")]
    public string AccountType { get; set; } = string.Empty;

    [JsonPropertyName("status")]
    public string Status { get; set; } = string.Empty;

    [JsonPropertyName("preferred")]
    public bool Preferred { get; set; }

    [JsonPropertyName("balance")]
    public AccountBalance? Balance { get; set; }

    [JsonPropertyName("currency")]
    public string Currency { get; set; } = string.Empty;
}

public class AccountBalance
{
    [JsonPropertyName("balance")]
    public decimal Balance { get; set; }

    [JsonPropertyName("deposit")]
    public decimal Deposit { get; set; }

    [JsonPropertyName("profitLoss")]
    public decimal ProfitLoss { get; set; }

    [JsonPropertyName("available")]
    public decimal Available { get; set; }
}
