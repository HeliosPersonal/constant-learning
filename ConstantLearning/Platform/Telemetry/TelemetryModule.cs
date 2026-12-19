using System.Reflection;
using ConstantLearning.Platform.Metrics;
using OpenTelemetry.Metrics;
using OpenTelemetry.Resources;
using OpenTelemetry.Trace;

namespace ConstantLearning.Platform.Telemetry;

/// <summary>
/// Експорт трейсів і метрик через OTLP. Вмикається лише коли задано
/// <c>OTEL_EXPORTER_OTLP_ENDPOINT</c> (у кластері його надає Infisical), тому локально й у тестах
/// нічого не експортується.
/// </summary>
public static class TelemetryModule
{
    private const string EndpointKey = "OTEL_EXPORTER_OTLP_ENDPOINT";

    public static IServiceCollection AddTelemetry(this IServiceCollection services, IConfiguration configuration, IHostEnvironment environment)
    {
        // Експорт вимкнено без endpoint або з OTEL_SDK_DISABLED=true (стандарт observability).
        if (string.IsNullOrWhiteSpace(configuration[EndpointKey])
            || string.Equals(configuration["OTEL_SDK_DISABLED"]?.Trim(), "true", StringComparison.OrdinalIgnoreCase))
        {
            return services;
        }

        var version = typeof(TelemetryModule).Assembly
            .GetCustomAttribute<AssemblyInformationalVersionAttribute>()?.InformationalVersion ?? "0.0.0";
        var attributes = ResourceAttributes.Build(configuration, environment.EnvironmentName, version);

        services.AddOpenTelemetry()
            .ConfigureResource(resource => resource.AddAttributes(attributes.Select(a => new KeyValuePair<string, object>(a.Key, a.Value))))
            .WithTracing(tracing => tracing
                .AddAspNetCoreInstrumentation()
                .AddHttpClientInstrumentation()
                .AddOtlpExporter())
            .WithMetrics(metrics => metrics
                .AddAspNetCoreInstrumentation()
                .AddHttpClientInstrumentation()
                .AddRuntimeInstrumentation()
                .AddMeter(TrainerMetrics.MeterName)
                .AddOtlpExporter());

        return services;
    }
}
