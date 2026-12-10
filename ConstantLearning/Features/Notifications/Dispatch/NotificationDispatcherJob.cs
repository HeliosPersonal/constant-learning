using ConstantLearning.Platform.Resilience;
using Quartz;

namespace ConstantLearning.Features.Notifications.Dispatch;

[DisallowConcurrentExecution]
public sealed class NotificationDispatcherJob(NotificationDispatcher dispatcher, ILogger<NotificationDispatcherJob> logger) : IJob
{
    public async ValueTask Execute(IJobExecutionContext context, CancellationToken cancellationToken) =>
        await TransientJobGuard.RunAsync(logger, "NotificationDispatcher", dispatcher.TickAsync, cancellationToken);
}
