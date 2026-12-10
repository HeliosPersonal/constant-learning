using ConstantLearning.Features.Identity.Settings;
using ConstantLearning.Features.Notifications.Dispatch;
using Microsoft.Extensions.DependencyInjection.Extensions;
using ConstantLearning.Platform.Resilience;
using Quartz;

namespace ConstantLearning.Features.Notifications.Reminders;

public static class RemindersModule
{
    public static IServiceCollection AddReminders(this IServiceCollection services)
    {
        services.TryAddScoped<ReminderPlanner>();
        services.TryAddEnumerable(ServiceDescriptor.Scoped<INotificationHandler, ReminderHandler>());
        services.TryAddEnumerable(ServiceDescriptor.Scoped<ILearnerSettingsChangedHandler, ReminderSettingsChangedHandler>());
        services.AddQuartz(options =>
        {
            var key = new JobKey("ReminderPlanner");
            options.AddJob<ReminderPlannerJob>(job => job.WithIdentity(key));
            options.AddTrigger(trigger => trigger.ForJob(key).WithIdentity("ReminderPlanner-trigger")
                .WithSimpleSchedule(schedule => schedule.WithInterval(TimeSpan.FromSeconds(30)).RepeatForever()));
        });
        return services;
    }
}

[DisallowConcurrentExecution]
public sealed class ReminderPlannerJob(ReminderPlanner planner, ILogger<ReminderPlannerJob> logger) : IJob
{
    public async ValueTask Execute(IJobExecutionContext context, CancellationToken cancellationToken) => await TransientJobGuard.RunAsync(logger, "ReminderPlanner", planner.TickAsync, cancellationToken);
}
