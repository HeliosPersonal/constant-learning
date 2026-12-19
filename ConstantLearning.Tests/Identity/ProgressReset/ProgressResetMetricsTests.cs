using System.Diagnostics.Metrics;
using ConstantLearning.Features.Identity.ProgressReset;
using ConstantLearning.Platform.Metrics;
using ConstantLearning.Tests.Platform.Metrics;
using Microsoft.Extensions.Diagnostics.Metrics.Testing;

namespace ConstantLearning.Tests.Identity.ProgressReset;

public sealed class ProgressResetMetricsTests
{
    [Fact]
    public void RecordReset_IncrementsCounterPerOutcome_AndRecordsDuration()
    {
        var factory = TestMeterFactory.Create();
        var counter = new MetricCollector<long>(factory, TrainerMetrics.MeterName, "trainer.progress.reset");
        var duration = new MetricCollector<double>(factory, TrainerMetrics.MeterName, "trainer.progress.reset.duration");
        var metrics = new TrainerProgressResetMetrics(new TrainerMetrics(factory));

        metrics.RecordReset(ProgressResetOutcomeKind.Erased, TimeSpan.FromMilliseconds(120));
        metrics.RecordReset(ProgressResetOutcomeKind.Erased, TimeSpan.FromMilliseconds(80));
        metrics.RecordReset(ProgressResetOutcomeKind.Empty, TimeSpan.Zero);
        metrics.RecordReset(ProgressResetOutcomeKind.IntegrityFailed, TimeSpan.FromMilliseconds(40));
        metrics.RecordReset(ProgressResetOutcomeKind.Failed, TimeSpan.FromMilliseconds(15));

        var byOutcome = counter.GetMeasurementSnapshot()
            .GroupBy(m => (string)m.Tags["outcome"]!)
            .ToDictionary(g => g.Key, g => g.Sum(m => m.Value));
        Assert.Equal(2, byOutcome["erased"]);
        Assert.Equal(1, byOutcome["empty"]);
        Assert.Equal(1, byOutcome["integrity_failed"]);
        Assert.Equal(1, byOutcome["failed"]);
        Assert.Equal(5, duration.GetMeasurementSnapshot().Count);
        Assert.Equal(0.12, duration.GetMeasurementSnapshot()[0].Value, 9);
    }

    [Fact]
    public void ResetMetricTags_CarryNoLearnerOrTelegramIdentifier()
    {
        var factory = TestMeterFactory.Create();
        var counter = new MetricCollector<long>(factory, TrainerMetrics.MeterName, "trainer.progress.reset");
        var duration = new MetricCollector<double>(factory, TrainerMetrics.MeterName, "trainer.progress.reset.duration");
        var metrics = new TrainerProgressResetMetrics(new TrainerMetrics(factory));

        metrics.RecordReset(ProgressResetOutcomeKind.Erased, TimeSpan.FromMilliseconds(50));

        // Лічильник має лише мітку outcome, гістограма тривалості не має міток.
        foreach (var measurement in counter.GetMeasurementSnapshot())
        {
            Assert.Equal(["outcome"], measurement.Tags.Keys);
            Assert.DoesNotContain("learner", (string)measurement.Tags["outcome"]!, StringComparison.OrdinalIgnoreCase);
            Assert.DoesNotContain("telegram", (string)measurement.Tags["outcome"]!, StringComparison.OrdinalIgnoreCase);
        }

        Assert.All(duration.GetMeasurementSnapshot(), m => Assert.Empty(m.Tags));
    }
}
