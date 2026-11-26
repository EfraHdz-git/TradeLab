using TradeLab.Core.DTOs;

namespace TradeLab.Core.Interfaces;

public interface IAnalystReviewer
{
    Task<AnalystVerdict> ReviewAsync(AnalystRequest req, CancellationToken ct = default);
}
