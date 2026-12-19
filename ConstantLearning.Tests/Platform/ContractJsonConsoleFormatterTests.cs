using System.Diagnostics;
using System.Text.Json;
using AwesomeAssertions;
using ConstantLearning.Platform.Telemetry;
using Microsoft.Extensions.Configuration;
using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Logging.Abstractions;
using Microsoft.Extensions.Logging.Console;

namespace ConstantLearning.Tests.Platform;

public class ContractJsonConsoleFormatterTests
{
    private static IConfiguration Config(string? serviceName = null) =>
        new ConfigurationBuilder()
            .AddInMemoryCollection(serviceName is null
                ? []
                : new Dictionary<string, string?> { ["OTEL_SERVICE_NAME"] = serviceName })
            .Build();

    private static JsonElement Write<TState>(
        LogLevel level, TState state, Exception? exception = null,
        string message = "повідомлення", string category = "Test.Category", IConfiguration? config = null)
    {
        var formatter = new ContractJsonConsoleFormatter(config ?? Config());
        var entry = new LogEntry<TState>(level, category, new EventId(0), state, exception, (_, _) => message);
        using var writer = new StringWriter();
        formatter.Write(entry, null, writer);
        var output = writer.ToString();
        output.Should().EndWith("\n");
        output.TrimEnd('\n').Should().NotContain("\n");
        return JsonDocument.Parse(output).RootElement.Clone();
    }

    [Fact]
    public void Write_EmitsRequiredFields()
    {
        var json = Write<object?>(LogLevel.Information, null);

        json.GetProperty("level").GetString().Should().Be("info");
        json.GetProperty("message").GetString().Should().Be("повідомлення");
        json.GetProperty("logger").GetString().Should().Be("Test.Category");
        json.GetProperty("service.name").GetString().Should().Be("constant-learning");
        json.GetProperty("timestamp").GetString().Should().MatchRegex(@"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$");
        json.TryGetProperty("trace_id", out _).Should().BeFalse();
        json.TryGetProperty("span_id", out _).Should().BeFalse();
        json.TryGetProperty("severity", out _).Should().BeFalse();
    }

    [Theory]
    [InlineData(LogLevel.Trace, "trace")]
    [InlineData(LogLevel.Debug, "debug")]
    [InlineData(LogLevel.Information, "info")]
    [InlineData(LogLevel.Warning, "warn")]
    [InlineData(LogLevel.Error, "error")]
    public void Write_MapsLevel(LogLevel level, string expected)
    {
        var json = Write<object?>(level, null);

        json.GetProperty("level").GetString().Should().Be(expected);
        json.TryGetProperty("severity", out _).Should().BeFalse();
    }

    [Fact]
    public void Write_Critical_MapsToErrorWithSeverity()
    {
        var json = Write<object?>(LogLevel.Critical, null);

        json.GetProperty("level").GetString().Should().Be("error");
        json.GetProperty("severity").GetString().Should().Be("critical");
    }

    [Fact]
    public void Write_LevelNone_WritesNothing()
    {
        var formatter = new ContractJsonConsoleFormatter(Config());
        var entry = new LogEntry<object?>(LogLevel.None, "c", new EventId(0), null, null, (_, _) => "x");
        using var writer = new StringWriter();

        formatter.Write(entry, null, writer);

        writer.ToString().Should().BeEmpty();
    }

    [Fact]
    public void Write_FlattensStructuredState_SkippingOriginalFormat()
    {
        var state = new List<KeyValuePair<string, object?>>
        {
            new("UserId", 42),
            new("Name", "Іра"),
            new("Active", true),
            new("Ratio", 1.5),
            new("Complex", new Uri("https://example.com/a")),
            new("{OriginalFormat}", "User {UserId}")
        };

        var json = Write(LogLevel.Information, state);

        json.GetProperty("UserId").GetInt32().Should().Be(42);
        json.GetProperty("Name").GetString().Should().Be("Іра");
        json.GetProperty("Active").GetBoolean().Should().BeTrue();
        json.GetProperty("Ratio").GetDouble().Should().Be(1.5);
        json.GetProperty("Complex").GetString().Should().Be("https://example.com/a");
        json.TryGetProperty("{OriginalFormat}", out _).Should().BeFalse();
    }

    [Fact]
    public void Write_ReservedKeyCollision_UsesFieldsPrefix()
    {
        var state = new List<KeyValuePair<string, object?>>
        {
            new("level", "custom"),
            new("message", "custom message"),
            new("trace_id", "x")
        };

        var json = Write(LogLevel.Warning, state);

        json.GetProperty("level").GetString().Should().Be("warn");
        json.GetProperty("message").GetString().Should().Be("повідомлення");
        json.GetProperty("fields.level").GetString().Should().Be("custom");
        json.GetProperty("fields.message").GetString().Should().Be("custom message");
        json.GetProperty("fields.trace_id").GetString().Should().Be("x");
    }

    [Fact]
    public void Write_WithException_AddsErrorFields()
    {
        var exception = new InvalidOperationException("boom");

        var json = Write<object?>(LogLevel.Error, null, exception);

        json.GetProperty("error.type").GetString().Should().Be("System.InvalidOperationException");
        json.GetProperty("error.message").GetString().Should().Be("boom");
        json.GetProperty("error.stack").GetString().Should().Be(exception.ToString());
    }

    [Fact]
    public void Write_WithoutException_OmitsErrorFields()
    {
        var json = Write<object?>(LogLevel.Error, null);

        json.TryGetProperty("error.type", out _).Should().BeFalse();
        json.TryGetProperty("error.message", out _).Should().BeFalse();
        json.TryGetProperty("error.stack", out _).Should().BeFalse();
    }

    [Fact]
    public void Write_InsideActivity_AddsTraceAndSpanIds()
    {
        using var source = new ActivitySource("ContractJson.Tests");
        using var listener = new ActivityListener
        {
            ShouldListenTo = s => s.Name == "ContractJson.Tests",
            Sample = (ref ActivityCreationOptions<ActivityContext> _) => ActivitySamplingResult.AllData
        };
        ActivitySource.AddActivityListener(listener);
        using var activity = source.StartActivity("op");
        activity.Should().NotBeNull();

        var json = Write<object?>(LogLevel.Information, null);

        json.GetProperty("trace_id").GetString().Should().Be(activity!.TraceId.ToHexString());
        json.GetProperty("span_id").GetString().Should().Be(activity.SpanId.ToHexString());
    }

    [Fact]
    public void Write_SpecialCharactersAndNewlines_StayOneValidJsonLine()
    {
        const string message = "рядок1\nрядок2\t\"лапки\" \\ \u0001 </script>";

        var json = Write<object?>(LogLevel.Information, null, message: message);

        json.GetProperty("message").GetString().Should().Be(message);
    }

    [Fact]
    public void Write_ServiceName_ComesFromConfiguration()
    {
        var json = Write<object?>(LogLevel.Information, null, config: Config("custom-service"));

        json.GetProperty("service.name").GetString().Should().Be("custom-service");
    }
}
