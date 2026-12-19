using System.Diagnostics.Metrics;
using Microsoft.Extensions.DependencyInjection;

namespace ConstantLearning.Tests.Platform.Metrics;

/// <summary>Створює ізольований <see cref="IMeterFactory"/> для тестів, які будують TrainerMetrics напряму.</summary>
internal static class TestMeterFactory
{
    public static IMeterFactory Create() =>
        new ServiceCollection().AddMetrics().BuildServiceProvider().GetRequiredService<IMeterFactory>();
}
