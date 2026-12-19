using System.Diagnostics.Metrics;
using System.Globalization;
using System.Text;
using ConstantLearning.Platform.Metrics;

/// <summary>
/// Збирає інструменти метра <see cref="TrainerMetrics.MeterName"/> через <see cref="MeterListener"/>
/// і віддає знімок у текстовому форматі Prometheus з тими самими іменами, що й після експорту OpenTelemetry.
/// Живе лише в навантажувальному стенді, щоб продуктовий проєкт не мав власного експортера.
/// </summary>
sealed class MetricsSnapshot : IDisposable
{
    private readonly object _gate = new();
    private readonly MeterListener _listener = new();
    private readonly SortedDictionary<string, Series> _series = new(StringComparer.Ordinal);

    public MetricsSnapshot()
    {
        _listener.InstrumentPublished = (instrument, listener) =>
        {
            if (instrument.Meter.Name == TrainerMetrics.MeterName) listener.EnableMeasurementEvents(instrument);
        };
        _listener.SetMeasurementEventCallback<double>((instrument, value, tags, _) => Record(instrument, value, tags));
        _listener.SetMeasurementEventCallback<long>((instrument, value, tags, _) => Record(instrument, value, tags));
        _listener.Start();
    }

    private void Record(Instrument instrument, double value, ReadOnlySpan<KeyValuePair<string, object?>> tags)
    {
        var labels = string.Join(",", tags.ToArray().OrderBy(t => t.Key, StringComparer.Ordinal)
            .Select(t => $"{t.Key}=\"{Convert.ToString(t.Value, CultureInfo.InvariantCulture)}\""));
        var histogram = instrument.GetType().Name.StartsWith("Histogram", StringComparison.Ordinal);
        var name = instrument.Name.Replace('.', '_') + (histogram ? (instrument.Unit == "s" ? "_seconds" : "") : "_total");
        lock (_gate)
        {
            var key = name + "{" + labels + "}";
            if (!_series.TryGetValue(key, out var series))
                _series[key] = series = new Series(name, labels, histogram, instrument.Description);
            series.Add(value);
        }
    }

    /// <summary>Повертає поточний стан у форматі Prometheus text exposition.</summary>
    public string Render()
    {
        var text = new StringBuilder();
        lock (_gate)
        {
            foreach (var group in _series.Values.GroupBy(s => s.Name))
            {
                var first = group.First();
                text.Append("# HELP ").Append(group.Key).Append(' ').AppendLine(first.Help);
                text.Append("# TYPE ").Append(group.Key).AppendLine(first.Histogram ? " histogram" : " counter");
                foreach (var series in group)
                {
                    var prefix = series.Labels.Length == 0 ? "" : series.Labels + ",";
                    if (!series.Histogram)
                    {
                        text.Append(group.Key).Append(series.Labels.Length == 0 ? "" : "{" + series.Labels + "}")
                            .Append(' ').AppendLine(Format(series.Sum));
                        continue;
                    }
                    long cumulative = 0;
                    for (var i = 0; i < TrainerMetrics.BucketBoundaries.Length; i++)
                    {
                        cumulative += series.Buckets[i];
                        text.Append(group.Key).Append("_bucket{").Append(prefix).Append("le=\"")
                            .Append(Format(TrainerMetrics.BucketBoundaries[i])).Append("\"} ").Append(cumulative).AppendLine();
                    }
                    text.Append(group.Key).Append("_bucket{").Append(prefix).Append("le=\"+Inf\"} ").Append(series.Count).AppendLine();
                    var suffix = series.Labels.Length == 0 ? "" : "{" + series.Labels + "}";
                    text.Append(group.Key).Append("_sum").Append(suffix).Append(' ').AppendLine(Format(series.Sum));
                    text.Append(group.Key).Append("_count").Append(suffix).Append(' ').Append(series.Count).AppendLine();
                }
            }
        }
        return text.ToString();
    }

    private static string Format(double value) => value.ToString("R", CultureInfo.InvariantCulture);

    public void Dispose() => _listener.Dispose();

    private sealed class Series(string name, string labels, bool histogram, string? help)
    {
        public string Name { get; } = name;
        public string Labels { get; } = labels;
        public bool Histogram { get; } = histogram;
        public string Help { get; } = help ?? "";
        public long[] Buckets { get; } = new long[TrainerMetrics.BucketBoundaries.Length];
        public long Count { get; private set; }
        public double Sum { get; private set; }

        public void Add(double value)
        {
            Count++;
            Sum += value;
            if (!Histogram) return;
            // Некумулятивний кошик: перший, чия верхня межа не менша за значення (le — включно).
            var index = Array.FindIndex(TrainerMetrics.BucketBoundaries, bound => value <= bound);
            if (index >= 0) Buckets[index]++;
        }
    }
}
