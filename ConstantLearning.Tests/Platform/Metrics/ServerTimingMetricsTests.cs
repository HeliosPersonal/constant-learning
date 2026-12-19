using System.Net;
using AwesomeAssertions;
using ConstantLearning.Platform.Metrics;
using Microsoft.Extensions.Diagnostics.Metrics.Testing;

namespace ConstantLearning.Tests.Platform.Metrics;

public class ServerTimingMetricsTests
{
    [Fact]
    public async Task ServerTiming_RecordsAnswerAndSearchWithoutQueryOrResourceTags()
    {
        await using var application = await MetricsTestApplication.StartAsync();
        var answerMetric = new MetricCollector<double>(application.MeterFactory, TrainerMetrics.MeterName, "trainer.answer.duration");
        var searchMetric = new MetricCollector<double>(application.MeterFactory, TrainerMetrics.MeterName, "trainer.dictionary.search.duration");

        const string sessionId = "019a3e5e-7880-7000-8000-000000000001";
        const string itemId = "019a3e5e-7880-7000-8000-000000000002";
        using var answer = await application.Client.PostAsync($"/api/v1/sessions/{sessionId}/items/{itemId}/answer", null);
        using var search = await application.Client.GetAsync("/api/v1/dictionary/search?q=private-search");
        using var failedSearch = await application.Client.GetAsync("/api/v1/dictionary/search?fail=true");

        answer.StatusCode.Should().Be(HttpStatusCode.NoContent);
        search.StatusCode.Should().Be(HttpStatusCode.OK);
        failedSearch.StatusCode.Should().Be(HttpStatusCode.InternalServerError);
        answerMetric.GetMeasurementSnapshot().Should().ContainSingle().Which.Tags.Should().BeEmpty();
        searchMetric.GetMeasurementSnapshot().Should().HaveCount(2).And.OnlyContain(m => m.Tags.Count == 0);
        answerMetric.Instrument.Unit.Should().Be("s");
        searchMetric.Instrument.Unit.Should().Be("s");
    }
}
