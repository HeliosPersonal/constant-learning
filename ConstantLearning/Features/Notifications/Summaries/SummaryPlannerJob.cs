using ConstantLearning.Platform.Resilience;
using Quartz;

namespace ConstantLearning.Features.Notifications.Summaries;

[DisallowConcurrentExecution]
public sealed class SummaryPlannerJob(SummaryPlanner planner, ILogger<SummaryPlannerJob> logger) : IJob
{
    public async ValueTask Execute(IJobExecutionContext context, CancellationToken cancellationToken) => await TransientJobGuard.RunAsync(logger, "SummaryPlanner", planner.TickAsync, cancellationToken);
}
