using AwesomeAssertions;
using ConstantLearning.Platform.Resilience;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Logging.Testing;
using Npgsql;
using System.Net.Sockets;

namespace ConstantLearning.Tests.Platform;

public class TransientResilienceTests
{
    public static TheoryData<Exception, bool> Cases => new()
    {
        { new NpgsqlException("Failed to connect", new SocketException((int)SocketError.ConnectionRefused)), true },
        { new NpgsqlException("x", new EndOfStreamException()), true },
        { new InvalidOperationException("likely due to a transient failure", new NpgsqlException("x", new IOException())), true },
        { new TimeoutException(), false },
        { new InvalidOperationException("логічна помилка"), false },
        { new OperationCanceledException(), false },
    };

    [Theory]
    [MemberData(nameof(Cases))]
    public void Classifies(Exception error, bool expected) =>
        TransientDatabaseErrors.IsTransient(error).Should().Be(expected);

    [Fact]
    public async Task Guard_LogsSingleConciseWarningForTransientError()
    {
        var logger = new FakeLogger<TransientResilienceTests>();
        var error = new InvalidOperationException("wrapper",
            new NpgsqlException("Failed to connect", new SocketException((int)SocketError.ConnectionRefused)));

        await TransientJobGuard.RunAsync(logger, "Job", _ => throw error, CancellationToken.None);

        logger.Collector.GetSnapshot().Should().ContainSingle()
            .Which.Should().Match<FakeLogRecord>(r => r.Level == LogLevel.Warning && r.Exception == null);
    }

    [Fact]
    public async Task Guard_DoesNotSwallowNonTransientErrors()
    {
        var logger = new FakeLogger<TransientResilienceTests>();
        var act = () => TransientJobGuard.RunAsync(logger, "Job",
            _ => throw new InvalidOperationException("bug"), CancellationToken.None).AsTask();
        await act.Should().ThrowAsync<InvalidOperationException>();
        logger.Collector.Count.Should().Be(0);
    }

    [Fact]
    public async Task Guard_DoesNotSwallowErrorsDuringShutdown()
    {
        using var cts = new CancellationTokenSource();
        await cts.CancelAsync();
        var act = () => TransientJobGuard.RunAsync(new FakeLogger<TransientResilienceTests>(), "Job",
            _ => throw new IOException(), cts.Token).AsTask();
        await act.Should().ThrowAsync<IOException>();
    }
}
