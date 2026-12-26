using System.Globalization;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using MediaSlim.Core;
using MediaSlim.Data;

namespace MediaSlim.Worker.Jobs;

/// <summary>Writes the machine-readable manifest for a task as JSON and CSV.</summary>
public static class ReportWriter
{
    public static async Task WriteAsync(AppPaths paths, JobStore store, JobRecord job)
    {
        var items = store.GetFileItems(job.Id);
        var counts = store.GetCounts(job.Id);
        var dir = paths.ReportDirFor(job.Id);
        Directory.CreateDirectory(dir);
        var generatedAt = DateTime.UtcNow;

        var preflightNode = ParseNode(job.PreflightJson);
        var policyNode = ParseNode(job.QualityPolicySnapshotJson);
        var skipReasons = new JsonObject();
        foreach (var g in items.Where(i => i.ErrorCode is not null).GroupBy(i => i.ErrorCode!))
            skipReasons[g.Key] = g.Count();

        var files = new JsonArray();
        var csv = new StringBuilder();
        csv.AppendLine(string.Join(",",
            "fileId", "relativePath", "originalPath", "finalOutputPath", "backupPath", "cleanupTargetPath",
            "detectedKind", "state", "errorCode", "errorMessage", "sourceSizeBytes", "sourceMtimeUtc",
            "sourceDigest", "outputSizeBytes", "outputDigest", "releasedBytes", "sourceQualityTier",
            "sourceQualitySignals", "bpp", "bppf", "bitrateSource", "bitrateApproximate", "baselineParam",
            "effectiveParam", "adaptive", "tierBound", "effectiveReason", "qualityPolicyVersion",
            "metadataPassed", "metadataMissingFields", "metadataChangedFields", "lineageId", "encoder",
            "attemptCount", "lastExitCode", "lastActualParam", "inputCreatedAt", "startedAt", "finishedAt",
            "mtimeRestored", "suspicious", "featureError"));

        var metadataPassed = 0;
        var metadataFailed = 0;
        var retainedOrig = 0;
        var tierCounts = new Dictionary<string, int>(StringComparer.Ordinal);
        foreach (var item in items)
        {
            var check = store.GetMetadataCheck(item.Id);
            if (check is not null)
            {
                if (check.Passed) metadataPassed++; else metadataFailed++;
            }
            if (item.BackupPath is not null && File.Exists(item.BackupPath)) retainedOrig++;
            var quality = item.SourceQuality;
            var effective = item.EffectiveQuality;
            var tier = quality is null ? "" : QualityPolicy.TierName(quality.Tier);
            if (tier.Length > 0) tierCounts[tier] = tierCounts.GetValueOrDefault(tier) + 1;
            var attempts = store.GetAttempts(item.Id);
            var lastAttempt = attempts.LastOrDefault();
            var extra = ParseNode(item.ExtraJson);

            var fileName = new JsonObject
            {
                ["id"] = item.Id,
                ["relativePath"] = item.RelativePath,
                ["originalPath"] = item.OriginalPath,
                ["finalOutputPath"] = item.FinalOutputPath,
                ["backupPath"] = item.BackupPath,
                ["cleanupTargetPath"] = item.CleanupTargetPath,
                ["detectedKind"] = item.DetectedKind.ToString(),
                ["state"] = EnumCode(item.State),
                ["stateLabel"] = JobStateRules.FileStateLabel(item.State),
                ["errorCode"] = item.ErrorCode,
                ["errorMessage"] = item.ErrorMessage,
                ["source"] = new JsonObject
                {
                    ["sizeBytes"] = item.SourceSize,
                    ["mtimeUtc"] = new DateTime(item.SourceMtimeUtcTicks, DateTimeKind.Utc).ToString("O"),
                    ["digest"] = item.SourceDigest,
                },
                ["output"] = new JsonObject
                {
                    ["sizeBytes"] = item.OutputSize,
                    ["digest"] = item.OutputDigest,
                },
                ["releasedBytes"] = item.ReleasedBytes,
                ["metadataCheck"] = check is null ? null : new JsonObject
                {
                    ["passed"] = check.Passed,
                    ["missingFields"] = ParseNode(check.MissingFieldsJson),
                    ["changedFields"] = ParseNode(check.ChangedFieldsJson),
                },
                ["sourceQuality"] = quality is null ? null : JsonSerializer.SerializeToNode(quality, MediaSlimJson.Options),
                ["effectiveQuality"] = effective is null ? null : JsonSerializer.SerializeToNode(effective, MediaSlimJson.Options),
                ["verifyResult"] = ParseNode(item.VerifyResultJson),
                ["lineageId"] = item.LineageId,
                ["extra"] = ParseNode(item.ExtraJson),
                ["attempts"] = JsonSerializer.SerializeToNode(attempts, MediaSlimJson.Options),
            };
            files.Add(fileName);

            AddCsv(csv, item.Id, item.RelativePath, item.OriginalPath, item.FinalOutputPath, item.BackupPath,
                item.CleanupTargetPath, item.DetectedKind.ToString(), EnumCode(item.State), item.ErrorCode, item.ErrorMessage,
                item.SourceSize, new DateTime(item.SourceMtimeUtcTicks, DateTimeKind.Utc).ToString("O"), item.SourceDigest,
                item.OutputSize, item.OutputDigest, item.ReleasedBytes, tier,
                quality is null ? "" : string.Join(";", quality.Signals), quality?.Bpp, quality?.Bppf,
                quality?.BitrateSourceLabel, quality?.Approximate, effective?.Baseline, effective?.Effective,
                effective?.AdaptiveEnabled, effective?.TierBound, effective?.Reason, effective?.PolicyVersion,
                check?.Passed, check?.MissingFieldsJson, check?.ChangedFieldsJson, item.LineageId,
                lastAttempt?.Encoder, attempts.Count, lastAttempt?.ExitCode, lastAttempt?.ActualQuality,
                job.CreatedAtUtcTicks > 0 ? new DateTime(job.CreatedAtUtcTicks, DateTimeKind.Utc).ToString("O") : "",
                job.StartedAtUtcTicks is null ? "" : new DateTime(job.StartedAtUtcTicks.Value, DateTimeKind.Utc).ToString("O"),
                item.UpdatedAtUtcTicks > 0 ? new DateTime(item.UpdatedAtUtcTicks, DateTimeKind.Utc).ToString("O") : "",
                extra?["mtimeRestored"]?.GetValue<bool?>(), extra?["suspicious"]?.GetValue<bool?>(),
                extra?["featureError"]?.GetValue<string>());
        }

        var tierSummary = new JsonObject();
        foreach (var (tier, n) in tierCounts) tierSummary[tier] = n;
        var skippedReasonsNode = new JsonObject();
        foreach (var g in items.Where(i => i.State == FileState.Skipped && i.ErrorCode is not null).GroupBy(i => i.ErrorCode!))
            skippedReasonsNode[g.Key] = g.Count();

        var summary = new JsonObject
        {
            ["converted"] = counts.Converted,
            ["cleaned"] = counts.Cleaned,
            ["releasedBytes"] = counts.ReleasedBytes,
            ["pendingCleanup"] = counts.PendingCleanup,
            ["pendingCleanupBytes"] = counts.PendingCleanupBytes,
            ["failed"] = counts.Failed,
            ["skipped"] = counts.Skipped,
            ["cleanupFailed"] = counts.CleanupFailed,
            ["cancelled"] = counts.Cancelled,
            ["convertedSourceBytes"] = counts.ConvertedSourceBytes,
            ["convertedOutputBytes"] = items.Where(i => JobStateRules.IsConvertedSuccess(i.State)).Sum(i => i.OutputSize ?? 0),
            ["metadataPassed"] = metadataPassed,
            ["metadataFailed"] = metadataFailed,
            ["retainedOrigCount"] = retainedOrig,
            ["sourceQualityTiers"] = tierSummary,
            ["skippedReasons"] = skippedReasonsNode,
            ["allErrors"] = skipReasons,
        };

        var manifest = new JsonObject
        {
            ["manifestVersion"] = 1,
            ["app"] = "MediaSlim",
            ["generatedAtUtc"] = generatedAt.ToString("O"),
            ["job"] = new JsonObject
            {
                ["id"] = job.Id,
                ["rootPath"] = job.RootPath,
                ["mode"] = EnumCode(job.Mode),
                ["cleanupMode"] = EnumCode(job.CleanupMode),
                ["cleanupModeLabel"] = PathPolicy.CleanupModeName(job.CleanupMode),
                ["status"] = EnumCode(job.Status),
                ["statusLabel"] = JobStateRules.JobStatusLabel(job.Status),
                ["createdAtUtc"] = new DateTime(job.CreatedAtUtcTicks, DateTimeKind.Utc).ToString("O"),
                ["startedAtUtc"] = job.StartedAtUtcTicks is null ? null : new DateTime(job.StartedAtUtcTicks.Value, DateTimeKind.Utc).ToString("O"),
                ["finishedAtUtc"] = job.FinishedAtUtcTicks is null ? null : new DateTime(job.FinishedAtUtcTicks.Value, DateTimeKind.Utc).ToString("O"),
                ["presetSnapshot"] = JsonSerializer.SerializeToNode(job.Preset, MediaSlimJson.Options),
                ["qualityPolicyVersion"] = job.QualityPolicyVersion,
                ["qualityPolicySnapshot"] = policyNode,
                ["preflight"] = preflightNode,
                ["errorMessage"] = job.ErrorMessage,
            },
            ["summary"] = summary,
            ["tools"] = preflightNode?["toolVersions"]?.DeepClone(),
            ["files"] = files,
        };

        await File.WriteAllTextAsync(Path.Combine(dir, "manifest.json"),
            manifest.ToJsonString(MediaSlimJson.Indented), new UTF8Encoding(false)).ConfigureAwait(false);
        await File.WriteAllTextAsync(Path.Combine(dir, "manifest.csv"), csv.ToString(), new UTF8Encoding(true)).ConfigureAwait(false);
        job.ReportDir = dir;
    }

    private static string EnumCode<T>(T value) where T : struct, Enum =>
        MediaSlimJson.ToJson(value).Trim('"');

    private static JsonNode? ParseNode(string? json)
    {
        if (string.IsNullOrWhiteSpace(json)) return null;
        try { return JsonNode.Parse(json); }
        catch { return null; }
    }

    private static void AddCsv(StringBuilder sb, params object?[] values)
    {
        sb.AppendLine(string.Join(",", values.Select(CsvField)));
    }

    private static string CsvField(object? value)
    {
        var s = value switch
        {
            null => "",
            bool b => b ? "true" : "false",
            double d => d.ToString("R", CultureInfo.InvariantCulture),
            IFormattable f => f.ToString(null, CultureInfo.InvariantCulture),
            _ => value.ToString() ?? "",
        };
        if (s.Contains('"') || s.Contains(',') || s.Contains('\n') || s.Contains('\r'))
            return "\"" + s.Replace("\"", "\"\"") + "\"";
        return s;
    }
}
