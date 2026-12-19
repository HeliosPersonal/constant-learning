namespace ConstantLearning.Platform.Resilience;

/// <summary>
/// Обгортка для Quartz-джобів: короткочасну помилку БД логує одним коротким попередженням
/// і не пробиває до Quartz (наступний тригер повторить роботу). Усе інше піднімається як є.
/// </summary>
public static class TransientJobGuard
{
    public static async ValueTask RunAsync(ILogger logger, string jobName, Func<CancellationToken, Task> work,
        CancellationToken cancellationToken)
    {
        try
        {
            await work(cancellationToken);
        }
        catch (Exception error) when (!cancellationToken.IsCancellationRequested
                                      && TransientDatabaseErrors.IsTransient(error))
        {
            logger.LogWarning(
                "Job {JobName}: database temporarily unavailable ({FailureType}), retrying on the next trigger",
                jobName, error.GetBaseException().GetType().Name);
        }
    }
}
