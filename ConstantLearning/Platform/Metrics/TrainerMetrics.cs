using System.Diagnostics.Metrics;

namespace ConstantLearning.Platform.Metrics;

/// <summary>
/// Метрики trainer на System.Diagnostics.Metrics. Тривалості записуються в секундах (одиниця "s"),
/// єдина мітка — <c>outcome</c> у лічильника скидань. Експорт у Prometheus-форму виконує OpenTelemetry.
/// </summary>
public sealed class TrainerMetrics
{
    public const string MeterName = "ConstantLearning";

    /// <summary>Межі кошиків у секундах; 1.5 відповідає NFR перемикання мови (≤1.5 с).</summary>
    public static readonly double[] BucketBoundaries = [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 1.5, 2.5, 5, 10, 30, 60];

    private readonly Histogram<double> _todayReady;
    private readonly Histogram<double> _languageSwitch;
    private readonly Histogram<double> _answer;
    private readonly Histogram<double> _search;
    private readonly Counter<long> _progressReset;
    private readonly Histogram<double> _progressResetDuration;
    private readonly Histogram<double> _extraWordStart;
    private readonly Histogram<double> _extraPracticeStart;
    private readonly Histogram<double> _statsQuery;

    // Назви й описи інструментів — англійською: вони потрапляють у HELP/metadata (стандарт observability).
    public TrainerMetrics(IMeterFactory meterFactory)
    {
        var meter = meterFactory.Create(MeterName);
        _todayReady = Timing(meter, "trainer.today.ready", "Time to open the Today screen in the client.");
        _languageSwitch = Timing(meter, "trainer.language.switch", "Time to switch the active language in the client (NFR <= 1.5 s).");
        _answer = Timing(meter, "trainer.answer.duration", "Duration of the answer evaluation HTTP request.");
        _search = Timing(meter, "trainer.dictionary.search.duration", "Duration of the dictionary search HTTP request.");
        _progressReset = meter.CreateCounter<long>("trainer.progress.reset",
            description: "Outcomes of learner progress resets (no personal data).");
        _progressResetDuration = Timing(meter, "trainer.progress.reset.duration", "Duration of a learner progress reset.");
        _extraWordStart = Timing(meter, "trainer.extra.word.start", "Duration of starting an extra word.");
        _extraPracticeStart = Timing(meter, "trainer.extra.practice.start", "Duration of starting an extra practice.");
        _statsQuery = Timing(meter, "trainer.stats.query", "Duration of the learned words statistics query.");
    }

    public void RecordTodayReady(int milliseconds) => Record(_todayReady, TimeSpan.FromMilliseconds(milliseconds));

    public void RecordLanguageSwitch(int milliseconds) => Record(_languageSwitch, TimeSpan.FromMilliseconds(milliseconds));

    public void RecordAnswer(TimeSpan duration) => Record(_answer, duration);

    public void RecordDictionarySearch(TimeSpan duration) => Record(_search, duration);

    public void RecordProgressReset(string outcome)
    {
        ArgumentException.ThrowIfNullOrEmpty(outcome);
        _progressReset.Add(1, new KeyValuePair<string, object?>("outcome", outcome));
    }

    public void RecordProgressResetDuration(TimeSpan duration) => Record(_progressResetDuration, duration);

    public void RecordExtraWordStart(TimeSpan duration) => Record(_extraWordStart, duration);

    public void RecordExtraPracticeStart(TimeSpan duration) => Record(_extraPracticeStart, duration);

    public void RecordStatsQuery(TimeSpan duration) => Record(_statsQuery, duration);

    private static Histogram<double> Timing(Meter meter, string name, string description) =>
        meter.CreateHistogram(name, "s", description,
            tags: null, advice: new InstrumentAdvice<double> { HistogramBucketBoundaries = BucketBoundaries });

    private static void Record(Histogram<double> histogram, TimeSpan duration)
    {
        ArgumentOutOfRangeException.ThrowIfLessThan(duration, TimeSpan.Zero);
        histogram.Record(duration.TotalSeconds);
    }
}
