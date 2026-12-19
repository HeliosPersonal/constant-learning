using System.Net;
using System.Text;
using ConstantLearning.Tests.Infrastructure;
using ConstantLearning.Tests.Platform.Metrics;
using AwesomeAssertions;
using ConstantLearning.Platform.Metrics;
using Microsoft.Extensions.Diagnostics.Metrics.Testing;

namespace ConstantLearning.Tests.Learning.Telemetry;

public class ClientTimingControllerTests
{
    [Theory]
    [InlineData("0", 0.0)]
    [InlineData("840", 0.84)]
    [InlineData("60000", 60.0)]
    [InlineData("1.0", 0.001)]
    [InlineData("1e2", 0.1)]
    [InlineData("-0e99999999999999999999", 0.0)]
    public async Task ReportClientTiming_RecordsContractIntegerAsSecondsAndReturnsEmpty204(string value, double seconds)
    {
        await using var application = await MetricsTestApplication.StartAsync();
        application.Client.DefaultRequestHeaders.Authorization = new("tma", "private-init-data");
        var today = Collector(application, "trainer.today.ready");

        using var response = await PostAsync(application.Client, $$"""{"metric":"today_ready_ms","value_ms":{{value}}}""");

        response.StatusCode.Should().Be(HttpStatusCode.NoContent);
        await ContractAssert.ResponseAsync("reportClientTiming", response);
        var measurement = today.GetMeasurementSnapshot().Should().ContainSingle().Subject;
        measurement.Value.Should().BeApproximately(seconds, 1e-9);
        // Жодних персональних даних у мітках вимірювання.
        measurement.Tags.Should().BeEmpty();
    }

    [Theory]
    [InlineData("{\"metric\":\"other\",\"value_ms\":840}")]
    [InlineData("{\"metric\":\"TODAY_READY_MS\",\"value_ms\":840}")]
    [InlineData("{\"metric\":\"today_ready_ms\",\"value_ms\":-1}")]
    [InlineData("{\"metric\":\"today_ready_ms\",\"value_ms\":60001}")]
    [InlineData("{\"metric\":\"today_ready_ms\",\"value_ms\":1.5}")]
    [InlineData("{\"metric\":\"today_ready_ms\",\"value_ms\":1.000000000000000000000000000001}")]
    [InlineData("{\"metric\":\"today_ready_ms\",\"value_ms\":0.000000000000000000000000000001}")]
    [InlineData("{\"metric\":\"today_ready_ms\",\"value_ms\":60000.00000000000000000000000001}")]
    [InlineData("{\"metric\":\"today_ready_ms\",\"value_ms\":1e400}")]
    [InlineData("{\"metric\":\"today_ready_ms\",\"value_ms\":\"840\"}")]
    [InlineData("{\"metric\":\"today_ready_ms\",\"value_ms\":null}")]
    [InlineData("{\"metric\":null,\"value_ms\":840}")]
    [InlineData("{\"metric\":7,\"value_ms\":840}")]
    [InlineData("{\"metric\":\"today_ready_ms\"}")]
    [InlineData("{\"value_ms\":840}")]
    [InlineData("{\"metric\":\"today_ready_ms\",\"value_ms\":840,\"telegram_id\":987654321}")]
    [InlineData("{\"Metric\":\"today_ready_ms\",\"value_ms\":840}")]
    [InlineData("null")]
    [InlineData("[]")]
    [InlineData("{")]
    [InlineData("")]
    public async Task ReportClientTiming_RejectsInvalidBodyWithContractError(string body)
    {
        await using var application = await MetricsTestApplication.StartAsync();
        application.Client.DefaultRequestHeaders.Authorization = new("tma", "private-init-data");
        var today = Collector(application, "trainer.today.ready");
        var language = Collector(application, "trainer.language.switch");

        using var response = await PostAsync(application.Client, body);

        response.StatusCode.Should().Be(HttpStatusCode.BadRequest);
        await ContractAssert.ResponseAsync("reportClientTiming", response);
        (await response.Content.ReadAsStringAsync()).Should().Contain("telemetry.invalid_metric");
        today.GetMeasurementSnapshot().Should().BeEmpty();
        language.GetMeasurementSnapshot().Should().BeEmpty();
    }

    [Fact]
    public async Task ReportClientTiming_RecordsLanguageSwitchMetricSeparately()
    {
        await using var application = await MetricsTestApplication.StartAsync();
        application.Client.DefaultRequestHeaders.Authorization = new("tma", "private-init-data");
        var today = Collector(application, "trainer.today.ready");
        var language = Collector(application, "trainer.language.switch");

        using var response = await PostAsync(application.Client, """{"metric":"language_switch_ms","value_ms":620}""");

        response.StatusCode.Should().Be(HttpStatusCode.NoContent);
        await ContractAssert.ResponseAsync("reportClientTiming", response);
        language.GetMeasurementSnapshot().Should().ContainSingle().Which.Value.Should().BeApproximately(0.62, 1e-9);
        // Перемикання мови не підмішується в метрику відкриття «Сьогодні» — інструменти окремі.
        today.GetMeasurementSnapshot().Should().BeEmpty();
    }

    [Fact]
    public async Task ReportClientTiming_RequiresAuthenticationBeforeRecording()
    {
        await using var application = await MetricsTestApplication.StartAsync();
        var today = Collector(application, "trainer.today.ready");

        using var response = await PostAsync(application.Client, """{"metric":"today_ready_ms","value_ms":840}""");

        response.StatusCode.Should().Be(HttpStatusCode.Unauthorized);
        today.GetMeasurementSnapshot().Should().BeEmpty();
    }

    private static MetricCollector<double> Collector(MetricsTestApplication application, string instrument) =>
        new(application.MeterFactory, TrainerMetrics.MeterName, instrument);

    private static Task<HttpResponseMessage> PostAsync(HttpClient client, string body) =>
        client.PostAsync("/api/v1/telemetry/client-timings", new StringContent(body, Encoding.UTF8, "application/json"));
}
