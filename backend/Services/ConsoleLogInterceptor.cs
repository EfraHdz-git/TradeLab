using Microsoft.Extensions.Logging;

namespace TradeLab.Services;

/// <summary>
/// Custom logger provider that intercepts console logs and broadcasts them via SSE
/// </summary>
public class ConsoleLogInterceptor : ILoggerProvider
{
    private readonly ConsoleLogHub _logHub;

    public ConsoleLogInterceptor(ConsoleLogHub logHub)
    {
        _logHub = logHub;
    }

    public ILogger CreateLogger(string categoryName)
    {
        return new ConsoleLogger(categoryName, _logHub);
    }

    public void Dispose() { }

    private class ConsoleLogger : ILogger
    {
        private readonly string _categoryName;
        private readonly ConsoleLogHub _logHub;

        public ConsoleLogger(string categoryName, ConsoleLogHub logHub)
        {
            _categoryName = categoryName;
            _logHub = logHub;
        }

        public IDisposable? BeginScope<TState>(TState state) where TState : notnull => null;

        public bool IsEnabled(LogLevel logLevel) => logLevel >= LogLevel.Information;

        public void Log<TState>(
            LogLevel logLevel,
            EventId eventId,
            TState state,
            Exception? exception,
            Func<TState, Exception?, string> formatter)
        {
            if (!IsEnabled(logLevel)) return;

            var message = formatter(state, exception);

            var logMessage = new ConsoleLogMessage
            {
                Timestamp = DateTime.UtcNow,
                Level = logLevel.ToString(),
                Message = $"[{_categoryName}] {message}",
                Exception = exception?.ToString()
            };

            // Fire and forget - don't block the logging thread
            _ = Task.Run(async () => await _logHub.BroadcastLogAsync(logMessage));
        }
    }
}
