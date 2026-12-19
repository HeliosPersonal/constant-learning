using AwesomeAssertions;
using ConstantLearning.Platform.Telemetry;
using Microsoft.Extensions.Configuration;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;
using OpenTelemetry;
using OpenTelemetry.Resources;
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
    public void AddTelemetry_WithEndpointButSdkDisabled_RegistersNoProviders()
    {
        using var provider = CreateProvider(new Dictionary<string, string?>
        {
            [EndpointKey] = "http://localhost:4318",
            ["OTEL_SDK_DISABLED"] = "true"
        });

        provider.GetService<TracerProvider>().Should().BeNull();
        provider.GetService<MeterProvider>().Should().BeNull();
    }

    [Fact]
    public void AddTelemetry_WithBlankEndpoint_RegistersNoProviders()
    {
        using var provider = CreateProvider(new Dictionary<string, string?> { [EndpointKey] = "  " });

        provider.GetService<TracerProvider>().Should().BeNull();
        provider.GetService<MeterProvider>().Should().BeNull();
    }

    [Fact]
    public void AddTelemetry_WithEndpoint_ResourceCarriesStandardAttributes()
    {
        using var provider = CreateProvider(
            new Dictionary<string, string?> { [EndpointKey] = "http://localhost:4318" },
            Environments.Staging);

        var attributes = ResourceOf(provider);

        attributes["service.name"].Should().Be("constant-learning");
        attributes["service.namespace"].Should().Be("constant-learning");
        attributes["deployment.environment.name"].Should().Be("staging");
        attributes.Should().ContainKey("service.version");
    }

    [Fact]
    public void AddTelemetry_ResourceAttributesOverrideIsNotClobberedByDefaults()
    {
        using var provider = CreateProvider(new Dictionary<string, string?>
        {
            [EndpointKey] = "http://localhost:4318",
            ["OTEL_RESOURCE_ATTRIBUTES"] = "service.namespace=custom,deployment.environment.name=production",
            ["OTEL_SERVICE_NAME"] = "svc"
        });

        var attributes = ResourceOf(provider);

        attributes["service.namespace"].Should().Be("custom");
        attributes["deployment.environment.name"].Should().Be("production");
        attributes["service.name"].Should().Be("svc");
    }

    private static Dictionary<string, object> ResourceOf(ServiceProvider provider) =>
        provider.GetRequiredService<TracerProvider>().GetResource().Attributes
            .ToDictionary(a => a.Key, a => a.Value);

    private static ServiceProvider CreateProvider(Dictionary<string, string?> settings, string environment = "Development")
    {
        var configuration = new ConfigurationBuilder().AddInMemoryCollection(settings).Build();
        var services = new ServiceCollection();
        services.AddLogging();
        services.AddTelemetry(configuration, new TestEnvironment(environment));
        return services.BuildServiceProvider();
    }

    private sealed class TestEnvironment(string name) : IHostEnvironment
    {
        public string EnvironmentName { get; set; } = name;
        public string ApplicationName { get; set; } = "ConstantLearning";
        public string ContentRootPath { get; set; } = AppContext.BaseDirectory;
        public Microsoft.Extensions.FileProviders.IFileProvider ContentRootFileProvider { get; set; } = null!;
    }
}
