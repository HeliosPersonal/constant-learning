using AwesomeAssertions;
using ConstantLearning.Platform.Telemetry;
using Microsoft.Extensions.Configuration;

namespace ConstantLearning.Tests.Platform;

public class ResourceAttributesTests
{
    [Fact]
    public void Build_WithoutConfiguration_ReturnsDefaults()
    {
        var attributes = ResourceAttributes.Build(Config(), "Production", "1.2.3");

        attributes.Should().BeEquivalentTo(new Dictionary<string, string>
        {
            ["service.name"] = "constant-learning",
            ["service.namespace"] = "constant-learning",
            ["service.version"] = "1.2.3",
            ["deployment.environment.name"] = "production"
        });
    }

    [Theory]
    [InlineData("Development", "local")]
    [InlineData("Staging", "staging")]
    [InlineData("Production", "production")]
    [InlineData("Testing", "local")]
    public void Build_MapsAspNetEnvironment(string environment, string expected)
    {
        var attributes = ResourceAttributes.Build(Config(), environment, "1.0.0");

        attributes["deployment.environment.name"].Should().Be(expected);
    }

    [Fact]
    public void Build_StripsBuildMetadataFromVersion()
    {
        var attributes = ResourceAttributes.Build(Config(), "Production", "1.2.3+abcdef0");

        attributes["service.version"].Should().Be("1.2.3");
    }

    [Fact]
    public void Build_ResourceAttributesOverrideDefaults()
    {
        var attributes = ResourceAttributes.Build(
            Config(("OTEL_RESOURCE_ATTRIBUTES", " service.namespace = custom , deployment.environment.name=staging,team=core ")),
            "Production",
            "1.0.0");

        attributes["service.namespace"].Should().Be("custom");
        attributes["deployment.environment.name"].Should().Be("staging");
        attributes["team"].Should().Be("core");
    }

    [Fact]
    public void Build_ServiceNameVariableWinsOverResourceAttributes()
    {
        var attributes = ResourceAttributes.Build(
            Config(("OTEL_RESOURCE_ATTRIBUTES", "service.name=from-attrs"), ("OTEL_SERVICE_NAME", "from-env")),
            "Production",
            "1.0.0");

        attributes["service.name"].Should().Be("from-env");
    }

    [Fact]
    public void Build_IgnoresMalformedPairs()
    {
        var attributes = ResourceAttributes.Build(
            Config(("OTEL_RESOURCE_ATTRIBUTES", "broken,=novalue,nokey=,,ok=1,a=b=c")),
            "Production",
            "1.0.0");

        attributes["ok"].Should().Be("1");
        attributes["a"].Should().Be("b=c");
        attributes.Keys.Should().NotContain(["broken", "nokey", ""]);
    }

    private static IConfiguration Config(params (string Key, string Value)[] values) =>
        new ConfigurationBuilder()
            .AddInMemoryCollection(values.Select(v => new KeyValuePair<string, string?>(v.Key, v.Value)))
            .Build();
}
