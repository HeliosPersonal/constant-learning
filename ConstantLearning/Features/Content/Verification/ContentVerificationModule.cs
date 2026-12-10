using ConstantLearning.Platform.Resilience;
using Quartz;

namespace ConstantLearning.Features.Content.Verification;

public static class ContentVerificationModule
{
    public static IServiceCollection AddContentVerification(this IServiceCollection services)
    {
        services.AddScoped<ContentVerificationWorker>();
        services.AddQuartz(options =>
        {
            var key = new JobKey("ContentVerification");
            options.AddJob<ContentVerificationJob>(job => job.WithIdentity(key));
            options.AddTrigger(trigger => trigger.ForJob(key).WithIdentity("ContentVerification-trigger")
                .WithSimpleSchedule(schedule => schedule.WithInterval(TimeSpan.FromSeconds(30)).RepeatForever()));
        });
        return services;
    }
}

[DisallowConcurrentExecution]
public sealed class ContentVerificationJob(ContentVerificationWorker worker, ILogger<ContentVerificationJob> logger) : IJob
{
    public async ValueTask Execute(IJobExecutionContext context, CancellationToken cancellationToken) => await TransientJobGuard.RunAsync(logger, "ContentVerification", worker.TickAsync, cancellationToken);
}
