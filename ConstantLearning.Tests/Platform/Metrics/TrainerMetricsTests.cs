using System.Diagnostics.Metrics;
using AwesomeAssertions;
using ConstantLearning.Platform.Metrics;
using Microsoft.Extensions.Diagnostics.Metrics.Testing;

namespace ConstantLearning.Tests.Platform.Metrics;

public class TrainerMetricsTests
{
    private readonly IMeterFactory _factory = TestMeterFactory.Create();

    private MetricCollector<double> Histogram(string name) => new(_factory, TrainerMetrics.MeterName, name);

    [Fact]
    public void Meter_HasStableName()
    {
        TrainerMetrics.MeterName.Should().Be("ConstantLearning");
    }

    [Fact]
    public void Record_ConvertsMillisecondsToSeconds()
    {
        var metrics = new TrainerMetrics(_factory);
        var today = Histogram("trainer.today.ready");
        var language = Histogram("trainer.language.switch");
        var answer = Histogram("trainer.answer.duration");

        metrics.RecordTodayReady(840);
        metrics.RecordTodayReady(60000);
        metrics.RecordLanguageSwitch(1500);
        metrics.RecordAnswer(TimeSpan.FromMilliseconds(300.5));

        today.GetMeasurementSnapshot().Select(m => m.Value).Should().Equal(0.84, 60.0);
        language.LastMeasurement!.Value.Should().Be(1.5);
        answer.LastMeasurement!.Value.Should().BeApproximately(0.3005, 1e-9);
    }

    [Theory]
    [InlineData("trainer.today.ready")]
    [InlineData("trainer.language.switch")]
    [InlineData("trainer.answer.duration")]
    [InlineData("trainer.dictionary.search.duration")]
    [InlineData("trainer.progress.reset.duration")]
    [InlineData("trainer.extra.word.start")]
    [InlineData("trainer.extra.practice.start")]
    [InlineData("trainer.stats.query")]
    public void Histograms_UseSecondsUnitAndNoTags(string name)
    {
        var metrics = new TrainerMetrics(_factory);
        var collector = Histogram(name);

        RecordEvery(metrics);

        var measurement = collector.GetMeasurementSnapshot().Should().ContainSingle().Subject;
        collector.Instrument.Unit.Should().Be("s");
        collector.Instrument.Description.Should().NotBeNullOrWhiteSpace();
        measurement.Tags.Should().BeEmpty();
        measurement.Value.Should().BeApproximately(0.25, 1e-9);
    }

    [Fact]
    public void ProgressResetCounter_CountsPerOutcomeTag()
    {
        var metrics = new TrainerMetrics(_factory);
        var counter = new MetricCollector<long>(_factory, TrainerMetrics.MeterName, "trainer.progress.reset");

        metrics.RecordProgressReset("erased");
        metrics.RecordProgressReset("erased");
        metrics.RecordProgressReset("failed");

        counter.Instrument.Unit.Should().BeNull();
        var snapshot = counter.GetMeasurementSnapshot();
        snapshot.Should().HaveCount(3);
        snapshot.Should().OnlyContain(m => m.Value == 1 && m.Tags.Count == 1 && m.Tags.ContainsKey("outcome"));
        snapshot.Count(m => (string?)m.Tags["outcome"] == "erased").Should().Be(2);
        snapshot.Count(m => (string?)m.Tags["outcome"] == "failed").Should().Be(1);
    }

    [Fact]
    public async Task Histograms_KeepConcurrentObservations()
    {
        var metrics = new TrainerMetrics(_factory);
        var collector = Histogram("trainer.today.ready");

        await Parallel.ForAsync(0, 1000, (_, _) =>
        {
            metrics.RecordTodayReady(1);
            return ValueTask.CompletedTask;
        });

        collector.GetMeasurementSnapshot().Should().HaveCount(1000);
    }

    [Fact]
    public void Histograms_RejectInvalidDurations()
    {
        var metrics = new TrainerMetrics(_factory);
        var collector = Histogram("trainer.answer.duration");

        var action = () => metrics.RecordAnswer(TimeSpan.FromMilliseconds(-1));

        action.Should().Throw<ArgumentException>();
        collector.GetMeasurementSnapshot().Should().BeEmpty();
    }

    [Fact]
    public void Histograms_UseSecondBucketBoundariesIncludingLanguageSwitchNfr()
    {
        TrainerMetrics.BucketBoundaries.Should().Equal(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 1.5, 2.5, 5, 10, 30, 60);
    }

    private static void RecordEvery(TrainerMetrics metrics)
    {
        var duration = TimeSpan.FromMilliseconds(250);
        metrics.RecordTodayReady(250);
        metrics.RecordLanguageSwitch(250);
        metrics.RecordAnswer(duration);
        metrics.RecordDictionarySearch(duration);
        metrics.RecordProgressResetDuration(duration);
        metrics.RecordExtraWordStart(duration);
        metrics.RecordExtraPracticeStart(duration);
        metrics.RecordStatsQuery(duration);
    }
}
