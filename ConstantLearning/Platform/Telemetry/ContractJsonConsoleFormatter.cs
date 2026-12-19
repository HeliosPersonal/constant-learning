using System.Diagnostics;
using System.Globalization;
using System.Text;
using System.Text.Json;
using Microsoft.Extensions.Logging.Abstractions;
using Microsoft.Extensions.Logging.Console;

namespace ConstantLearning.Platform.Telemetry;

/// <summary>
/// Консольний форматер, що пише кожен лог як один JSON-об'єкт на рядок за контрактом
/// стандарту observability Olympus (timestamp, level, message, service.name, trace_id, span_id, error.*).
/// Скоупи не пишуться, щоб випадково не потрапили чутливі дані.
/// </summary>
public sealed class ContractJsonConsoleFormatter : ConsoleFormatter
{
    public const string FormatterName = "olympus-json";

    private const string DefaultServiceName = "constant-learning";
    private const string OriginalFormatKey = "{OriginalFormat}";

    // Зарезервовані ключі: поле стану з такою назвою пишеться як fields.<name>.
    private static readonly HashSet<string> ReservedKeys = new(StringComparer.Ordinal)
    {
        "timestamp", "level", "severity", "message", "service.name", "trace_id", "span_id",
        "error.type", "error.message", "error.stack", "logger"
    };

    private readonly string _serviceName;

    public ContractJsonConsoleFormatter(IConfiguration configuration) : base(FormatterName)
    {
        _serviceName = configuration["OTEL_SERVICE_NAME"] is { Length: > 0 } name ? name : DefaultServiceName;
    }

    public override void Write<TState>(
        in LogEntry<TState> logEntry, IExternalScopeProvider? scopeProvider, TextWriter textWriter)
    {
        if (logEntry.LogLevel == LogLevel.None)
        {
            return;
        }

        var message = logEntry.Formatter?.Invoke(logEntry.State, logEntry.Exception) ?? string.Empty;
        using var stream = new MemoryStream();
        using (var writer = new Utf8JsonWriter(stream))
        {
            writer.WriteStartObject();
            writer.WriteString("timestamp",
                DateTime.UtcNow.ToString("yyyy-MM-dd'T'HH:mm:ss.fff'Z'", CultureInfo.InvariantCulture));
            writer.WriteString("level", MapLevel(logEntry.LogLevel));
            if (logEntry.LogLevel == LogLevel.Critical)
            {
                writer.WriteString("severity", "critical");
            }

            writer.WriteString("message", message);
            writer.WriteString("service.name", _serviceName);
            writer.WriteString("logger", logEntry.Category);

            var activity = Activity.Current;
            if (activity is not null && activity.TraceId != default)
            {
                writer.WriteString("trace_id", activity.TraceId.ToHexString());
                writer.WriteString("span_id", activity.SpanId.ToHexString());
            }

            if (logEntry.Exception is { } exception)
            {
                writer.WriteString("error.type", exception.GetType().FullName);
                writer.WriteString("error.message", exception.Message);
                writer.WriteString("error.stack", exception.ToString());
            }

            if (logEntry.State is IEnumerable<KeyValuePair<string, object?>> state)
            {
                foreach (var (key, value) in state)
                {
                    if (key == OriginalFormatKey)
                    {
                        continue;
                    }

                    WriteField(writer, ReservedKeys.Contains(key) ? "fields." + key : key, value);
                }
            }

            writer.WriteEndObject();
        }

        textWriter.Write(Encoding.UTF8.GetString(stream.GetBuffer(), 0, (int)stream.Length));
        textWriter.Write('\n');
    }

    private static string MapLevel(LogLevel level) => level switch
    {
        LogLevel.Trace => "trace",
        LogLevel.Debug => "debug",
        LogLevel.Information => "info",
        LogLevel.Warning => "warn",
        _ => "error"
    };

    private static void WriteField(Utf8JsonWriter writer, string name, object? value)
    {
        switch (value)
        {
            case null:
                writer.WriteNull(name);
                break;
            case string s:
                writer.WriteString(name, s);
                break;
            case bool b:
                writer.WriteBoolean(name, b);
                break;
            case int or long or short or byte or sbyte or ushort or uint or ulong:
                writer.WriteNumber(name, Convert.ToDecimal(value, CultureInfo.InvariantCulture));
                break;
            case float f when float.IsFinite(f):
                writer.WriteNumber(name, f);
                break;
            case double d when double.IsFinite(d):
                writer.WriteNumber(name, d);
                break;
            case decimal m:
                writer.WriteNumber(name, m);
                break;
            default:
                writer.WriteString(name, Convert.ToString(value, CultureInfo.InvariantCulture));
                break;
        }
    }
}

/// <summary>Реєстрація JSON-форматера в консольному логуванні.</summary>
public static class ContractJsonConsoleExtensions
{
    /// <summary>
    /// Вмикає консольний лог у форматі контракту. Рівні логування, як і раніше,
    /// беруться з налаштувань <c>Logging:LogLevel</c>.
    /// </summary>
    public static ILoggingBuilder AddContractJsonConsole(this ILoggingBuilder logging)
    {
        logging.AddConsole(options => options.FormatterName = ContractJsonConsoleFormatter.FormatterName);
        logging.AddConsoleFormatter<ContractJsonConsoleFormatter, ConsoleFormatterOptions>();
        return logging;
    }
}
