using System.Globalization;
using System.Text;
using MediaSlim.Core;
using MediaSlim.Data;
using MediaSlim.Worker.Tools;

namespace MediaSlim.Worker.Features;

/// <summary>
/// Read-only duplicate analysis over the existing file-fp.db of one selected root. It never
/// creates a database, never extracts missing features and never writes to any media file.
/// </summary>
public static class DuplicateAnalyzer
{
    public static DuplicateReport Analyze(string root, DuplicateOptions? options = null)
    {
        options ??= new DuplicateOptions();
        root = Path.GetFullPath(root);
        var dbPath = FingerprintService.DbPathForRoot(root);
        if (!File.Exists(dbPath))
            throw new FileNotFoundException("未建立指纹库：请先运行特征提取（重复分析不会隐式建库）。", dbPath);
        using var store = new FingerprintStore(dbPath, readOnly: true);
        if (!store.IsInitialized())
            throw new InvalidOperationException("file-fp.db 不是 MediaSlim 特征库，拒绝读取或覆盖。");
        var meta = store.ReadMeta();
        var coverage = store.GetCoverage();
        var rows = store.GetActiveRows();
        var report = new DuplicateReport
        {
            RootPath = root,
            DatabasePath = dbPath,
            GeneratedAt = DateTime.UtcNow.ToString("O"),
            IndexState = meta.GetValueOrDefault("index_state", ""),
            LastCompleteAt = meta.GetValueOrDefault("last_complete_at", ""),
            LastScanAt = meta.GetValueOrDefault("last_scan_at", ""),
            ActiveRows = coverage.ActiveRows,
            ExtractedOk = coverage.ActiveOk,
            MissingFeatures = coverage.ActiveRows - coverage.ActiveOk,
            NeedsReconciliation = coverage.NeedsReconciliation,
            PhashAlgorithmVersion = meta.GetValueOrDefault("phash_algo_version", ""),
            KeyframeAlgorithmVersion = meta.GetValueOrDefault("keyframe_algo_version", ""),
            Thresholds = options,
        };

        var files = new Dictionary<long, DuplicateFileInfo>();
        foreach (var row in rows)
        {
            var info = new DuplicateFileInfo
            {
                FileId = row.Id, FullPath = row.FullPath, ContentMd5 = row.ContentMd5, Size = row.Size,
                MtimeUtc = new DateTime(row.MtimeTicks, DateTimeKind.Utc).ToString("O"),
                MediaType = row.MediaType == MediaMode.Video ? "video" : "image", State = row.State,
                FeatureState = row.FeatureState, FeatureOrigin = row.FeatureOrigin,
                FeatureSourceDb = row.FeatureSourceDb, Role = row.Role, LineageId = row.LineageId,
                NeedsReconciliation = row.NeedsReconciliation,
                ConvertedCleanupState = row.State,
            };
            if (row.MediaType == MediaMode.Image)
            {
                var fp = store.GetImageFingerprint(row.Id);
                if (fp is not null)
                {
                    info.PHash = PerceptualHash.Hex(fp.PHash);
                    info.Width = fp.Width;
                    info.Height = fp.Height;
                }
            }
            else
            {
                var fp = store.GetVideoFingerprint(row.Id);
                if (fp is not null)
                {
                    info.Width = fp.Width; info.Height = fp.Height; info.DurationMs = fp.DurationMs;
                    info.KeyframeCount = fp.KeyframeCount;
                }
            }
            files[row.Id] = info;
        }
        report.Files = rows.Select(r => files[r.Id]).ToList();

        var eligible = rows.Where(r => !r.NeedsReconciliation).ToList();

        if (options.IncludeExactDuplicates)
        {
            var groups = eligible
                .GroupBy(r => (r.ContentMd5, r.Size))
                .Where(g => g.Count() >= 2)
                .Select(g =>
                {
                    var members = g.ToList();
                    // Exclude a group whose only possible pairs are same-lineage source/output.
                    var lineages = members.Where(m => m.LineageId is not null).Select(m => m.LineageId!).Distinct().Count();
                    var hasUngrouped = members.Count(m => m.LineageId is null) >= 2;
                    var hasMixed = lineages >= 2 || (lineages >= 1 && members.Any(m => m.LineageId is null));
                    return (Members: members, Valid: hasUngrouped || hasMixed);
                })
                .Where(x => x.Valid)
                .OrderByDescending(x => (x.Members.Count - 1) * x.Members[0].Size)
                .ThenBy(x => x.Members[0].ContentMd5, StringComparer.Ordinal)
                .ToList();
            var index = 0;
            foreach (var (members, _) in groups)
            {
                report.ExactGroups.Add(new ExactDuplicateGroup
                {
                    ContentMd5 = members[0].ContentMd5,
                    Size = members[0].Size,
                    Count = members.Count,
                    ReclaimableBytes = (members.Count - 1) * members[0].Size,
                    Files = members.Select(m => files[m.Id]).ToList(),
                });
                index++;
            }
        }

        if (options.IncludeImageSimilar)
        {
            var candidates = new List<(CatalogFileRecord Row, ImageFingerprintRecord Fp)>();
            foreach (var row in eligible.Where(r => r.MediaType == MediaMode.Image && r.FeatureState == FeatureStates.Ok))
            {
                var fp = store.GetImageFingerprint(row.Id);
                if (fp is null || fp.AlgoVersion != report.PhashAlgorithmVersion) continue;
                if (fp.Width <= 0 || fp.Height <= 0) continue;
                if (Math.Min(fp.Width, fp.Height) < options.MinImageResolution)
                {
                    report.ExcludedLowInformation++;
                    continue;
                }
                if (fp.LowInformation)
                {
                    report.ExcludedLowInformation++;
                    continue;
                }
                candidates.Add((row, fp));
            }
            candidates.Sort((a, b) => a.Row.Id.CompareTo(b.Row.Id));
            for (var i = 0; i < candidates.Count; i++)
            {
                var a = candidates[i];
                var arA = (double)a.Fp.Width / a.Fp.Height;
                for (var j = i + 1; j < candidates.Count; j++)
                {
                    var b = candidates[j];
                    var arB = (double)b.Fp.Width / b.Fp.Height;
                    var arDiff = Math.Abs(arA - arB) / Math.Max(arA, arB);
                    if (arDiff > options.MaxAspectRatioDifference) continue;
                    if (SameLineage(a.Row, b.Row))
                    {
                        report.ExcludedSameLineagePairs++;
                        continue;
                    }
                    var distance = PerceptualHash.Hamming(a.Fp.PHash, b.Fp.PHash);
                    if (distance > options.HammingThreshold) continue;
                    report.ImageSimilar.Add(new ImageSimilarPair
                    {
                        A = files[a.Row.Id], B = files[b.Row.Id], HammingDistance = distance,
                        AspectRatioDifference = Math.Round(arDiff, 5),
                        AlgorithmVersion = report.PhashAlgorithmVersion,
                        Confidence = "candidate",
                    });
                }
            }
            report.ImageSimilar.Sort((x, y) => x.HammingDistance != y.HammingDistance
                ? x.HammingDistance.CompareTo(y.HammingDistance)
                : x.A.FileId.CompareTo(y.A.FileId));
        }

        if (options.IncludeVideoSimilar)
        {
            var candidates = new List<(CatalogFileRecord Row, VideoFingerprintRecord Fp, List<VideoKeyframeRecord> Frames)>();
            foreach (var row in eligible.Where(r => r.MediaType == MediaMode.Video && r.FeatureState == FeatureStates.Ok))
            {
                var fp = store.GetVideoFingerprint(row.Id);
                if (fp is null || fp.AlgoVersion != report.KeyframeAlgorithmVersion || fp.DurationMs <= 0) continue;
                var frames = store.GetKeyframes(row.Id).Where(k => !k.LowInformation).ToList();
                if (frames.Count == 0) continue;
                candidates.Add((row, fp, frames));
            }
            candidates.Sort((a, b) => a.Row.Id.CompareTo(b.Row.Id));
            for (var i = 0; i < candidates.Count; i++)
            {
                var a = candidates[i];
                var arA = a.Fp.Width > 0 && a.Fp.Height > 0 ? (double)a.Fp.Width / a.Fp.Height : 0;
                for (var j = i + 1; j < candidates.Count; j++)
                {
                    var b = candidates[j];
                    var durationDiff = Math.Abs(a.Fp.DurationMs - b.Fp.DurationMs) /
                                       (double)Math.Max(a.Fp.DurationMs, b.Fp.DurationMs);
                    if (durationDiff > options.VideoDurationTolerance) continue;
                    if (arA > 0 && b.Fp.Width > 0 && b.Fp.Height > 0)
                    {
                        var arB = (double)b.Fp.Width / b.Fp.Height;
                        if (Math.Abs(arA - arB) / Math.Max(arA, arB) > options.MaxAspectRatioDifference) continue;
                    }
                    if (SameLineage(a.Row, b.Row))
                    {
                        report.ExcludedSameLineagePairs++;
                        continue;
                    }
                    var matched = GreedyFrameMatches(a.Frames, b.Frames, options.HammingThreshold);
                    if (matched < options.MinVideoFrameMatches) continue;
                    report.VideoSimilar.Add(new VideoSimilarPair
                    {
                        A = files[a.Row.Id], B = files[b.Row.Id], MatchedKeyframes = matched,
                        ComparedFrames = Math.Max(a.Frames.Count, b.Frames.Count),
                        DurationDifferenceRatio = Math.Round(durationDiff, 5),
                        AlgorithmVersion = report.KeyframeAlgorithmVersion,
                        Confidence = "candidate",
                    });
                }
            }
            report.VideoSimilar.Sort((x, y) => x.MatchedKeyframes != y.MatchedKeyframes
                ? y.MatchedKeyframes.CompareTo(x.MatchedKeyframes)
                : x.A.FileId.CompareTo(y.A.FileId));
        }

        return report;
    }

    private static bool SameLineage(CatalogFileRecord a, CatalogFileRecord b) =>
        a.LineageId is not null && b.LineageId is not null &&
        string.Equals(a.LineageId, b.LineageId, StringComparison.Ordinal);

    private static int GreedyFrameMatches(List<VideoKeyframeRecord> a, List<VideoKeyframeRecord> b, int threshold)
    {
        var pairs = new List<(int Distance, int A, int B)>();
        for (var i = 0; i < a.Count; i++)
            for (var j = 0; j < b.Count; j++)
            {
                var d = PerceptualHash.Hamming(a[i].PHash, b[j].PHash);
                if (d <= threshold) pairs.Add((d, i, j));
            }
        pairs.Sort((x, y) => x.Distance.CompareTo(y.Distance));
        var usedA = new HashSet<int>();
        var usedB = new HashSet<int>();
        var matched = 0;
        foreach (var (_, i, j) in pairs)
        {
            if (usedA.Contains(i) || usedB.Contains(j)) continue;
            usedA.Add(i); usedB.Add(j); matched++;
        }
        return matched;
    }
}

public static class DuplicateReportExporter
{
    public static void WriteJson(DuplicateReport report, string path)
    {
        var dir = Path.GetDirectoryName(Path.GetFullPath(path));
        if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
        File.WriteAllText(path, MediaSlimJson.ToJson(report, indented: true), new UTF8Encoding(false));
    }

    public static void WriteCsv(DuplicateReport report, string path)
    {
        var dir = Path.GetDirectoryName(Path.GetFullPath(path));
        if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
        var sb = new StringBuilder();
        sb.AppendLine("kind,groupId,path,otherPath,size,otherSize,contentMd5,otherMd5,hammingDistance,matchedKeyframes,comparedFrames,durationDifferenceRatio,aspectRatioDifference,reclaimableBytes,algorithmVersion,confidence,state");
        var groupIndex = 0;
        foreach (var g in report.ExactGroups)
        {
            foreach (var f in g.Files)
            {
                Add(sb, "exact", groupIndex, f.FullPath, "", f.Size, "", f.ContentMd5, "", "", "", "", "", "", g.ReclaimableBytes,
                    "content_md5+size", "exact", f.ConvertedCleanupState);
            }
            groupIndex++;
        }
        foreach (var p in report.ImageSimilar)
            Add(sb, "image_similar_candidate", "", p.A.FullPath, p.B.FullPath, p.A.Size, p.B.Size, p.A.ContentMd5, p.B.ContentMd5,
                p.HammingDistance, "", "", "", p.AspectRatioDifference, "", p.AlgorithmVersion, p.Confidence, p.A.ConvertedCleanupState);
        foreach (var p in report.VideoSimilar)
            Add(sb, "video_similar_candidate", "", p.A.FullPath, p.B.FullPath, p.A.Size, p.B.Size, p.A.ContentMd5, p.B.ContentMd5,
                "", p.MatchedKeyframes, p.ComparedFrames, p.DurationDifferenceRatio, "", "", p.AlgorithmVersion, p.Confidence,
                p.A.ConvertedCleanupState);
        File.WriteAllText(path, sb.ToString(), new UTF8Encoding(true));
    }

    private static void Add(StringBuilder sb, params object?[] fields)
    {
        sb.AppendLine(string.Join(",", fields.Select(f =>
        {
            var s = f is IFormattable formattable ? formattable.ToString(null, CultureInfo.InvariantCulture) : f?.ToString() ?? "";
            return s.Contains(',') || s.Contains('"') || s.Contains('\n')
                ? "\"" + s.Replace("\"", "\"\"") + "\"" : s;
        })));
    }
}
