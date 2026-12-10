using System.Net.Sockets;
using Npgsql;

namespace ConstantLearning.Platform.Resilience;

/// <summary>
/// Визначає короткочасні збої зʼєднання з Postgres (рестарт, обрив, connection refused).
/// Єдина класифікація для EF execution strategy і для Quartz-джобів.
/// </summary>
public static class TransientDatabaseErrors
{
    public static bool IsTransient(Exception? error)
    {
        for (var cause = error; cause is not null; cause = cause.InnerException)
        {
            if (cause is OperationCanceledException) return false;
            if (cause is NpgsqlException { IsTransient: true } or SocketException or IOException) return true;
            if (cause is AggregateException aggregate && aggregate.InnerExceptions.Any(IsTransient)) return true;
        }
        return false;
    }
}
