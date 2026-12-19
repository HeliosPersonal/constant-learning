using Infisical.Sdk;
using Infisical.Sdk.Model;

namespace ConstantLearning.Configuration;

public static class InfisicalConfigurationExtensions
{
    public static void AddEnvVariablesAndConfigureSecrets(this IHostApplicationBuilder builder)
    {
        builder.Configuration.AddEnvironmentVariables();
        ConfigureSecrets(builder.Configuration, builder.Environment.EnvironmentName, LoadSecrets);
    }

    private const int LoadAttempts = 4;

    internal static void ConfigureSecrets(IConfigurationManager configuration, string environment,
        Func<string, string, string, string, string, string, IEnumerable<KeyValuePair<string, string?>>> load,
        Action<TimeSpan>? sleep = null, Action<string>? report = null)
    {
        sleep ??= Thread.Sleep;
        report ??= message => Console.Error.WriteLine(message);
        string[] names = ["INFISICAL_CLIENT_ID", "INFISICAL_CLIENT_SECRET", "INFISICAL_PROJECT_ID"];
        var credentials = names.Select(name => configuration[name]).ToArray();
        var required = configuration.GetValue<bool>("INFISICAL_REQUIRED");
        if (credentials.All(string.IsNullOrWhiteSpace) && !required) return;
        if (credentials.Any(string.IsNullOrWhiteSpace))
            throw new InvalidOperationException("INFISICAL_CLIENT_ID, INFISICAL_CLIENT_SECRET and INFISICAL_PROJECT_ID are required.");

        var slug = configuration["INFISICAL_ENVIRONMENT"] ?? environment switch
        {
            "Production" => "production",
            "Staging" => "staging",
            _ => "dev"
        };
        Dictionary<string, string?> secrets;
        try
        {
            secrets = LoadWithRetry(() => load(configuration["INFISICAL_SITE_URL"] ?? "https://eu.infisical.com",
                        credentials[0]!, credentials[1]!, credentials[2]!, slug,
                        configuration["INFISICAL_SECRET_PATH"] ?? "/app"), sleep, report)
                .ToDictionary(pair => pair.Key.Replace("__", ":"), pair => pair.Value, StringComparer.OrdinalIgnoreCase);
        }
        catch (Exception error)
        {
            // SDK може додати credentials або відповідь сервера до винятку.
            throw new InvalidOperationException($"Failed to load the Infisical configuration ({SafeFailure(error)}); check the machine identity, project, environment and path.");
        }

        if (required)
        {
            string[] keys = ["ConnectionStrings:Constant_Learning", "Telegram:BotToken", "Telegram:SecretToken",
                "Telegram:WebhookUrl", "Telegram:MiniAppUrl"];
            if (keys.Any(key => !secrets.TryGetValue(key, out var value) || string.IsNullOrWhiteSpace(value)))
                throw new InvalidOperationException("The required database or Telegram configuration is missing in Infisical.");

            var host = configuration["DEPLOY_PUBLIC_HOST"];
            if (!string.IsNullOrWhiteSpace(host)
                && (secrets["Telegram:WebhookUrl"] != $"https://{host}/api/telegram/webhook"
                    || secrets["Telegram:MiniAppUrl"] != $"https://{host}/"))
                throw new InvalidOperationException("The Telegram URLs in Infisical must match the deployment PUBLIC_HOST.");
        }
        configuration.AddInMemoryCollection(secrets);
    }

    // Infisical може бути недоступний на старті (мережа, DNS, 5xx): кілька спроб із наростаючою паузою (1, 2, 4 с)
    // замість миттєвого падіння і CrashLoopBackOff. Помилки конфігурації (HTTP 4xx, крім 408/429) не повторюємо.
    private static List<KeyValuePair<string, string?>> LoadWithRetry(
        Func<IEnumerable<KeyValuePair<string, string?>>> load, Action<TimeSpan> sleep, Action<string> report)
    {
        for (var attempt = 1; ; attempt++)
        {
            try
            {
                return load().ToList();
            }
            catch (Exception error) when (attempt < LoadAttempts && IsTransientFailure(error))
            {
                var delay = TimeSpan.FromSeconds(1 << (attempt - 1));
                report($"Infisical is unavailable ({SafeFailure(error)}), attempt {attempt}/{LoadAttempts}, retrying in {delay.TotalSeconds:0} s");
                sleep(delay);
            }
        }
    }

    internal static bool IsTransientFailure(Exception error)
    {
        if (HttpStatus(error) is { } status) return status is 408 or 429 or >= 500;
        for (Exception? cause = error; cause is not null; cause = cause.InnerException)
            if (cause is HttpRequestException or System.Net.Sockets.SocketException or IOException
                or TimeoutException or TaskCanceledException)
                return true;
        return false;
    }

    private static IEnumerable<KeyValuePair<string, string?>> LoadSecrets(string host, string clientId,
        string clientSecret, string projectId, string environment, string path)
    {
        var client = new InfisicalClient(new InfisicalSdkSettingsBuilder().WithHostUri(host).Build());
        try
        {
            client.Auth().UniversalAuth().LoginAsync(clientId, clientSecret).GetAwaiter().GetResult();
        }
        catch (Exception error)
        {
            error.Data["InfisicalStage"] = "Universal Auth";
            throw;
        }
        try
        {
            var secrets = client.Secrets().ListAsync(new ListSecretsOptions
            {
                ProjectId = projectId, EnvironmentSlug = environment, SecretPath = path,
                Recursive = true, ExpandSecretReferences = true
            }).GetAwaiter().GetResult();
            return secrets.Select(secret => new KeyValuePair<string, string?>(secret.SecretKey, secret.SecretValue));
        }
        catch (Exception error)
        {
            error.Data["InfisicalStage"] = "List secrets";
            throw;
        }
    }

    private static string SafeFailure(Exception error)
    {
        var stage = error.Data["InfisicalStage"] as string;
        if (stage is not ("Universal Auth" or "List secrets")) stage = "Configuration";
        // Дозволені лише відомі назви статусів, без повідомлення або тіла відповіді SDK.
        if (HttpStatus(error) is { } code) return $"{stage}; HTTP {code}";
        var root = error.GetBaseException();
        return $"{stage}; {root.GetType().Name}";
    }

    private static int? HttpStatus(Exception error)
    {
        for (Exception? cause = error; cause is not null; cause = cause.InnerException)
        {
            if (cause is HttpRequestException { StatusCode: { } code })
                return (int)code;
            if (cause is HttpRequestException)
                foreach (var status in Enum.GetValues<System.Net.HttpStatusCode>())
                    if (cause.Message.StartsWith($"Unexpected response: {status} ", StringComparison.Ordinal))
                        return (int)status;
        }
        return null;
    }
}
