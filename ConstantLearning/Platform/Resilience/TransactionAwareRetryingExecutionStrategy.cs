using Microsoft.EntityFrameworkCore;
using Microsoft.EntityFrameworkCore.Storage;
using Npgsql.EntityFrameworkCore.PostgreSQL;

namespace ConstantLearning.Platform.Resilience;

/// <summary>
/// Retry для окремих (autocommit) команд. Код застосунку відкриває ручні транзакції
/// (<c>BeginTransactionAsync</c>, <c>FOR UPDATE SKIP LOCKED</c>), а стандартна стратегія EF
/// кидає виняток для будь-якої команди всередині такої транзакції. Тут команди в користувацькій
/// транзакції виконуються без повторів: повтор однієї команди на новому зʼєднанні втратив би
/// транзакцію та блокування, тож збій піднімається до викликача (Quartz-джоб логує його й
/// повторює на наступному тригері).
/// </summary>
public sealed class TransactionAwareRetryingExecutionStrategy(
    ExecutionStrategyDependencies dependencies, int maxRetryCount, TimeSpan maxRetryDelay)
    : NpgsqlRetryingExecutionStrategy(dependencies, maxRetryCount, maxRetryDelay, errorCodesToAdd: null)
{
    private bool InUserTransaction => Dependencies.CurrentContext.Context.Database.CurrentTransaction is not null;

    protected override bool ShouldRetryOn(Exception exception) =>
        base.ShouldRetryOn(exception) || TransientDatabaseErrors.IsTransient(exception);

    public override TResult Execute<TState, TResult>(TState state,
        Func<DbContext, TState, TResult> operation, Func<DbContext, TState, ExecutionResult<TResult>>? verifySucceeded) =>
        InUserTransaction
            ? operation(Dependencies.CurrentContext.Context, state)
            : base.Execute(state, operation, verifySucceeded);

    public override Task<TResult> ExecuteAsync<TState, TResult>(TState state,
        Func<DbContext, TState, CancellationToken, Task<TResult>> operation,
        Func<DbContext, TState, CancellationToken, Task<ExecutionResult<TResult>>>? verifySucceeded,
        CancellationToken cancellationToken) =>
        InUserTransaction
            ? operation(Dependencies.CurrentContext.Context, state, cancellationToken)
            : base.ExecuteAsync(state, operation, verifySucceeded, cancellationToken);
}
