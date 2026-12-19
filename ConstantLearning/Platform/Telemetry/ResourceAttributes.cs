namespace ConstantLearning.Platform.Telemetry;

/// <summary>
/// Resource-атрибути за стандартом observability Olympus. Пріоритет (від найнижчого):
/// значення за замовчуванням у коді, <c>OTEL_RESOURCE_ATTRIBUTES</c>, <c>OTEL_SERVICE_NAME</c> (лише для service.name).
/// </summary>
public static class ResourceAttributes
{
    private const string ServiceNameKey = "service.name";
    private const string DefaultServiceName = "constant-learning";

    public static IReadOnlyDictionary<string, string> Build(
        IConfiguration configuration, string environmentName, string version)
    {
        var attributes = new Dictionary<string, string>
        {
            [ServiceNameKey] = DefaultServiceName,
            ["service.namespace"] = "constant-learning",
            ["service.version"] = StripBuildMetadata(version),
            ["deployment.environment.name"] = MapEnvironment(environmentName)
        };

        foreach (var pair in (configuration["OTEL_RESOURCE_ATTRIBUTES"] ?? string.Empty).Split(','))
        {
            var separator = pair.IndexOf('=');
            if (separator < 0)
            {
                continue;
            }

            var key = pair[..separator].Trim();
            var value = pair[(separator + 1)..].Trim();
            if (key.Length > 0 && value.Length > 0)
            {
                attributes[key] = value;
            }
        }

        if (configuration["OTEL_SERVICE_NAME"] is { Length: > 0 } serviceName)
        {
            attributes[ServiceNameKey] = serviceName;
        }

        return attributes;
    }

    private static string StripBuildMetadata(string version)
    {
        var plus = version.IndexOf('+');
        return plus >= 0 ? version[..plus] : version;
    }

    private static string MapEnvironment(string environmentName) => environmentName switch
    {
        "Production" => "production",
        "Staging" => "staging",
        _ => "local"
    };
}
