using AwesomeAssertions;
using ConstantLearning.Platform.Telemetry;
using Microsoft.Extensions.Configuration;
using Microsoft.Extensions.DependencyInjection;
using OpenTelemetry.Metrics;
using OpenTelemetry.Trace;

namespace ConstantLearning.Tests.Platform;

public class TelemetryModuleTests
{
    private const string EndpointKey = "OTEL_EXPORTER_OTLP_ENDPOINT";

    [Fact]
    public void AddTelemetry_WithoutEndpoint_RegistersNoProviders()
    {
        using var provider = CreateProvider(new Dictionary<string, string?>());

        provider.GetService<TracerProvider>().Should().BeNull();
        provider.GetService<MeterProvider>().Should().BeNull();
    }

    [Fact]
    public void AddTelemetry_WithEndpoint_RegistersTracerAndMeterProviders()
    {
        using var provider = CreateProvider(new Dictionary<string, string?>
        {
            [EndpointKey] = "http://localhost:4318",
            ["OTEL_EXPORTER_OTLP_PROTOCOL"] = "http/protobuf",
            ["OTEL_SERVICE_NAME"] = "constant-learning"
        });

        provider.GetService<TracerProvider>().Should().NotBeNull();
        provider.GetService<MeterProvider>().Should().NotBeNull();
    }

    [Fact]
    public void AddTelemetry_WithBlankEndpoint_RegistersNoProviders()
    {
        using var provider = CreateProvider(new Dictionary<string, string?> { [EndpointKey] = "  " });

        provider.GetService<TracerProvider>().Should().BeNull();
        provider.GetService<MeterProvider>().Should().BeNull();
    }

    private static ServiceProvider CreateProvider(Dictionary<string, string?> settings)
    {
        var configuration = new ConfigurationBuilder().AddInMemoryCollection(settings).Build();
        var services = new ServiceCollection();
        services.AddLogging();
        services.AddTelemetry(configuration);
        return services.BuildServiceProvider();
    }
}
