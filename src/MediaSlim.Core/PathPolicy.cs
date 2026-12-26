using System.Text.RegularExpressions;

namespace MediaSlim.Core;

/// <summary>
/// Naming and cleanup-target rules. Media paths are compared with Windows semantics
/// (case-insensitive) on every platform so the rules can be unit-tested off Windows.
/// </summary>
public static partial class PathPolicy
{
    private static readonly HashSet<string> ExcludedDirectoryNames = new(StringComparer.OrdinalIgnoreCase)
    {
        "@eaDir",
        "#recycle",
        "$RECYCLE.BIN",
        "System Volume Information",
    };

    private static readonly HashSet<string> FingerprintDatabaseNames = new(StringComparer.OrdinalIgnoreCase)
    {
        "file-fp.db",
        "file-fp.db-journal",
        "file-fp.db-wal",
        "file-fp.db-shm",
    };

    private static readonly HashSet<string> SidecarExtensions = new(StringComparer.OrdinalIgnoreCase)
    {
        ".xmp",
        ".aae",
    };

    [GeneratedRegex(@"^\.mediaslim\..+\.tmp$", RegexOptions.IgnoreCase | RegexOptions.CultureInvariant)]
    private static partial Regex TempFileRegex();

    public static bool IsExcludedDirectoryName(string name)
    {
        if (string.IsNullOrEmpty(name)) return false;
        return ExcludedDirectoryNames.Contains(name)
               || name.StartsWith(".Trash-", StringComparison.OrdinalIgnoreCase);
    }

    public static bool IsTempFileName(string name) =>
        !string.IsNullOrEmpty(name) && TempFileRegex().IsMatch(name);

    public static bool IsFingerprintDatabaseFileName(string name) =>
        !string.IsNullOrEmpty(name) && FingerprintDatabaseNames.Contains(name);

    public static bool IsSidecarFileName(string name) =>
        !string.IsNullOrEmpty(name) && SidecarExtensions.Contains(Path.GetExtension(name));

    public static bool IsApplicationFileName(string name) =>
        IsTempFileName(name) || IsFingerprintDatabaseFileName(name);

    /// <summary>Normalizes a path for comparison only; never use the result for file IO.</summary>
    public static string ComparisonKey(string path)
    {
        if (string.IsNullOrWhiteSpace(path)) return "";
        var p = path.Replace('\\', '/');
        while (p.Contains("//", StringComparison.Ordinal)) p = p.Replace("//", "/", StringComparison.Ordinal);
        // Keep "//" prefix semantics for UNC paths.
        if (path.StartsWith(@"\\", StringComparison.Ordinal) && !p.StartsWith("//", StringComparison.Ordinal))
            p = "/" + p;
        if (p.Length > 1)
        {
            var isDriveRoot = p.Length == 3 && char.IsLetter(p[0]) && p[1] == ':' && p[2] == '/';
            if (!isDriveRoot) p = p.TrimEnd('/');
        }
        return p;
    }

    public static bool PathsEqual(string? a, string? b) =>
        string.Equals(ComparisonKey(a ?? ""), ComparisonKey(b ?? ""), StringComparison.OrdinalIgnoreCase);

    /// <summary>True when path is the root itself or a descendant, respecting separator boundaries.</summary>
    public static bool IsWithinOrEqual(string root, string path)
    {
        var r = ComparisonKey(root);
        var p = ComparisonKey(path);
        if (r.Length == 0 || p.Length == 0) return false;
        if (string.Equals(r, p, StringComparison.OrdinalIgnoreCase)) return true;
        var prefix = r.EndsWith('/') ? r : r + "/";
        return p.StartsWith(prefix, StringComparison.OrdinalIgnoreCase);
    }

    public static (string Directory, string Name) SplitParent(string path)
    {
        var normalized = path.Replace('\\', '/');
        var idx = normalized.LastIndexOf('/');
        return idx < 0
            ? ("", normalized)
            : (normalized[..idx] is "" ? "/" : normalized[..idx], normalized[(idx + 1)..]);
    }

    public static string DirectoryOf(string path)
    {
        var normalized = path.Replace('\\', '/');
        var idx = normalized.LastIndexOf('/');
        return idx <= 0 ? (idx == 0 ? "/" : "") : normalized[..idx];
    }

    public static string GetFinalOutputPath(string originalPath, MediaMode mode)
    {
        var extension = mode == MediaMode.Image ? ".webp" : ".mp4";
        var directory = DirectoryOf(originalPath);
        var stem = StemOf(originalPath);
        return string.IsNullOrEmpty(directory) ? stem + extension : directory.TrimEnd('/') + "/" + stem + extension;
    }

    /// <summary>
    /// Same-name videos (a.MP4 -> a.mp4) need the source renamed to a.orig.mp4 first.
    /// Different-container videos (a.mov -> a.mp4) do not use a backup.
    /// </summary>
    public static string? GetBackupPath(string originalPath, MediaMode mode)
    {
        if (mode != MediaMode.Video) return null;
        var finalPath = GetFinalOutputPath(originalPath, mode);
        if (!PathsEqual(originalPath, finalPath)) return null;
        var directory = DirectoryOf(originalPath);
        var stem = StemOf(originalPath);
        var backupName = stem + ".orig.mp4";
        return string.IsNullOrEmpty(directory) ? backupName : directory.TrimEnd('/') + "/" + backupName;
    }

    private static string FileNameOf(string path)
    {
        var normalized = path.Replace('\\', '/');
        var idx = normalized.LastIndexOf('/');
        return idx < 0 ? normalized : normalized[(idx + 1)..];
    }

    private static string StemOf(string path)
    {
        var name = FileNameOf(path);
        var idx = name.LastIndexOf('.');
        return idx > 0 ? name[..idx] : name;
    }

    public static OutputPaths GetOutputPaths(string originalPath, MediaMode mode)
    {
        var finalPath = GetFinalOutputPath(originalPath, mode);
        var backup = GetBackupPath(originalPath, mode);
        var sameName = backup is not null;
        var cleanupTarget = sameName ? backup! : originalPath;
        return new OutputPaths(originalPath, finalPath, backup, cleanupTarget, sameName);
    }

    /// <summary>
    /// Creates a temporary output path in the same directory as the original file.
    /// The random component is a UUID so concurrent work never collides.
    /// </summary>
    public static string CreateTempPath(string originalPath, Guid? id = null)
    {
        var directory = DirectoryOf(originalPath);
        var name = $".mediaslim.{id ?? Guid.NewGuid()}.tmp";
        return string.IsNullOrEmpty(directory) ? name : directory.TrimEnd('/') + "/" + name;
    }

    public static string StartButtonText(CleanupMode mode) => mode switch
    {
        CleanupMode.KeepSource => "开始转换（保留源文件）",
        _ => "开始转换并清理",
    };

    public static string CleanupModeName(CleanupMode mode) => mode switch
    {
        CleanupMode.AfterConversion => "转换结束后统一清理",
        CleanupMode.OnCommit => "成功后立即入队清理",
        CleanupMode.KeepSource => "仅转换，保留源文件",
        _ => mode.ToString(),
    };

    public static string CleanupModeDescription(CleanupMode mode) => mode switch
    {
        CleanupMode.AfterConversion =>
            "转换队列清空后才开始清理。成功文件会删除源文件（同名视频删除 .orig 备份）；失败、跳过、低收益和元数据校验不通过的文件保留源文件。已删除的源文件不可恢复。",
        CleanupMode.OnCommit =>
            "每个文件在转换、校验和提交全部成功后立即进入清理队列；源文件删除不可恢复，失败或跳过项保留。任务会等待清理队列清空才结束。",
        CleanupMode.KeepSource =>
            "仅生成压缩输出，不删除任何源文件，实际释放空间为 0。",
        _ => "",
    };
}

public sealed record SpaceEstimateItem(long SourceBytes, int EffectiveQualityOrCrf, MediaMode Mode);

public sealed record SpaceEstimate(long PeakBytes, long EstimatedOutputBytes, long SourceBytes, string Explanation);

public static class SpaceEstimator
{
    /// <summary>
    /// Rough, explicitly-estimated output ratio based on the effective quality parameter.
    /// It is only used for preflight space checks and always presented as an estimate.
    /// </summary>
    public static double EstimatedOutputRatio(MediaMode mode, int effective)
    {
        var ratio = mode == MediaMode.Image
            ? 0.18 + 0.006 * (effective - 40)
            // Lower CRF means higher quality and therefore a larger estimated output.
            : 0.20 + 0.015 * (32 - effective);
        return Math.Clamp(ratio, 0.10, 1.0);
    }

    public static long EstimateOutputBytes(MediaMode mode, long sourceBytes, int effective)
    {
        if (sourceBytes <= 0) return 0;
        return (long)Math.Ceiling(sourceBytes * EstimatedOutputRatio(mode, effective));
    }

    public static SpaceEstimate Estimate(IEnumerable<SpaceEstimateItem> items, CleanupMode cleanupMode)
    {
        var list = items.Where(i => i.SourceBytes > 0).ToList();
        var source = list.Sum(i => i.SourceBytes);
        var outputs = list.Sum(i => EstimateOutputBytes(i.Mode, i.SourceBytes, i.EffectiveQualityOrCrf));
        var afterConversionPeak = source + outputs;
        long peak;
        string explanation;
        switch (cleanupMode)
        {
            case CleanupMode.KeepSource:
                peak = outputs;
                explanation = "keeps source files: estimated sum of all outputs";
                break;
            case CleanupMode.OnCommit:
                var maxSource = list.Count == 0 ? 0 : list.Max(i => i.SourceBytes);
                peak = Math.Min(afterConversionPeak, outputs + maxSource);
                explanation = "immediate cleanup: estimated outputs plus one worst-case in-flight source (capped by the after-conversion peak)";
                break;
            default:
                peak = afterConversionPeak;
                explanation = "after conversion: every source and its output coexist until the conversion queue drains";
                break;
        }
        return new SpaceEstimate(peak, outputs, source, explanation);
    }
}
