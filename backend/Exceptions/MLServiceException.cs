namespace TradeLab.Exceptions;

/// <summary>
/// Exception thrown when ML service fails to provide predictions
/// This is a critical error that should stop trading operations
/// </summary>
public class MLServiceException : Exception
{
    public string? ServiceUrl { get; set; }
    public string? Resolution { get; set; }
    public int? StatusCode { get; set; }

    public MLServiceException(string message) : base(message)
    {
    }

    public MLServiceException(string message, Exception innerException) : base(message, innerException)
    {
    }

    public MLServiceException(string message, string serviceUrl, string resolution, int? statusCode = null)
        : base(message)
    {
        ServiceUrl = serviceUrl;
        Resolution = resolution;
        StatusCode = statusCode;
    }
}
