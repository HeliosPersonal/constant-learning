using ConstantLearning.Platform.Persistence;
using ConstantLearning.Features.Content.Import;
using ConstantLearning.Features.Content.Course;
using ConstantLearning.Features.Content.Search.Forms;
using ConstantLearning.Features.Content.References;
using Microsoft.EntityFrameworkCore;

namespace ConstantLearning.HostedServices;

public class DatabaseInitializationService(
    IServiceProvider serviceProvider,
    IHostApplicationLifetime lifetime,
    ILogger<DatabaseInitializationService> logger)
    : IHostedService
{
    private Task? _referenceImport;

    public async Task StartAsync(CancellationToken cancellationToken)
    {
        using var scope = serviceProvider.CreateScope();
        var context = scope.ServiceProvider.GetRequiredService<AppDbContext>();
        var importService = scope.ServiceProvider.GetRequiredService<DictionaryImportService>();

        try
        {
            logger.LogInformation("Applying database migrations");
            await context.Database.MigrateAsync(cancellationToken);

            await importService.ImportPackagedAsync(cancellationToken);
            await scope.ServiceProvider.GetRequiredService<SearchFormsMaintenance>().InitializeAsync(cancellationToken);
            // Незмінні версії готові до перших одночасних відкриттів тренера.
            await scope.ServiceProvider.GetRequiredService<IPublishedCourseReader>().ReadAsync(cancellationToken);

            logger.LogInformation("Database initialization completed");
        }
        catch (Exception ex)
        {
            logger.LogError(ex, "Database initialization failed");
            throw;
        }

        // Довідкові знімки великі (≈8 000 рядків, окрема транзакція на рядок), тож їх імпорт не блокує старт:
        // інакше startup probe вбиває pod, поки застосунок ще не почав слухати порт. Імпорт ідемпотентний,
        // а незавершений прохід продовжується після наступного старту.
        _referenceImport = Task.Run(() => ImportReferenceSnapshotsAsync(lifetime.ApplicationStopping));
    }

    private async Task ImportReferenceSnapshotsAsync(CancellationToken cancellationToken)
    {
        try
        {
            using var scope = serviceProvider.CreateScope();
            var importer = scope.ServiceProvider.GetRequiredService<ReferenceSnapshotImporter>();
            var references = await importer.ImportPackagedAsync(cancellationToken);
            logger.LogInformation("Reference snapshots: imported {Imported}, unchanged {Unchanged}, need editor review {ManualRecords}",
                references.Imported, references.Unchanged, references.ManualRecords);
            var configuredReferences = await importer
                .ImportConfiguredDumpAsync(scope.ServiceProvider.GetRequiredService<IConfiguration>(), cancellationToken);
            logger.LogInformation("Local dump: imported {Imported}, unchanged {Unchanged}, need editor review {ManualRecords}",
                configuredReferences.Imported, configuredReferences.Unchanged, configuredReferences.ManualRecords);
            foreach (var issue in references.Issues.Concat(configuredReferences.Issues))
                logger.LogWarning("Reference record needs editor review: {Lemma}, reason {Reason}", issue.Lemma, issue.Reason);
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
        {
            logger.LogInformation("Reference snapshot import interrupted by application shutdown");
        }
        catch (Exception ex)
        {
            logger.LogError(ex, "Reference snapshot import failed");
        }
    }

    public async Task StopAsync(CancellationToken cancellationToken)
    {
        if (_referenceImport is null) return;
        try
        {
            await _referenceImport.WaitAsync(cancellationToken);
        }
        catch (OperationCanceledException)
        {
            // Зупинка має тривати далі; фонову задачу вже скасовано через ApplicationStopping.
        }
    }
}
