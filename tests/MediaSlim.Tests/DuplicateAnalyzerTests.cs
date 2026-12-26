using MediaSlim.Core;
using MediaSlim.Data;
using MediaSlim.Worker.Features;
using Xunit;

namespace MediaSlim.Tests;

public class DuplicateAnalyzerTests
{
    private static CatalogFileRecord AddImage(FingerprintStore store, string root, string name, string md5, long size,
        ulong phash, int width = 1000, int height = 800, string? lineage = null, bool needsReconciliation = false,
        bool lowInfo = false, string featureState = FeatureStates.Ok)
    {
        var row = new CatalogFileRecord
        {
            FullPath = Path.Combine(root, name), ContentMd5 = md5, Size = size, MtimeTicks = 1,
            MediaType = MediaMode.Image, State = CatalogStates.Active, FeatureState = featureState,
            FeatureOrigin = FeatureOrigins.Computed, LineageId = lineage, NeedsReconciliation = needsReconciliation,
            Role = CatalogRoles.Source,
        };
        store.InsertCatalog(row);
        if (featureState == FeatureStates.Ok)
        {
            store.SaveImageFingerprint(new ImageFingerprintRecord
            {
                FileId = row.Id, PHash = phash, Width = width, Height = height, LowInformation = lowInfo,
                AlgoVersion = FingerprintStore.PhashAlgorithmVersion,
            });
        }
        return row;
    }

    private static CatalogFileRecord AddVideo(FingerprintStore store, string root, string name, string md5, long size,
        long durationMs, ulong[] frameHashes, int width = 1280, int height = 720, string? lineage = null,
        string featureState = FeatureStates.Ok)
    {
        var row = new CatalogFileRecord
        {
            FullPath = Path.Combine(root, name), ContentMd5 = md5, Size = size, MtimeTicks = 1,
            MediaType = MediaMode.Video, State = CatalogStates.Active, FeatureState = featureState,
            FeatureOrigin = FeatureOrigins.Computed, LineageId = lineage, Role = CatalogRoles.Source,
        };
        store.InsertCatalog(row);
        if (featureState == FeatureStates.Ok)
        {
            store.SaveVideoFingerprint(new VideoFingerprintRecord
            {
                FileId = row.Id, DurationMs = durationMs, KeyframeCount = frameHashes.Length, Width = width,
                Height = height, AlgoVersion = FingerprintStore.KeyframeAlgorithmVersion,
            });
            store.ReplaceKeyframes(row.Id, frameHashes.Select((h, i) => new VideoKeyframeRecord
            {
                FileId = row.Id, Seq = i, TimestampMs = i * 1000L, PHash = h, SceneScore = .5, LowInformation = false,
            }));
        }
        return row;
    }

    [Fact]
    public void Missing_database_reports_error_without_creating_it()
    {
        var root = TestSupport.NewTempRoot("dupanalysis");
        Assert.Throws<FileNotFoundException>(() => DuplicateAnalyzer.Analyze(root));
        Assert.False(File.Exists(Path.Combine(root, "file-fp.db")));
    }

    [Fact]
    public void Exact_groups_use_md5_plus_size_and_exclude_unreconciled_rows()
    {
        var root = TestSupport.NewTempRoot("dupanalysis");
        using var store = new FingerprintStore(Path.Combine(root, "file-fp.db"));
        store.Initialize(root);
        AddImage(store, root, "1.jpg", "same-md5", 500, 1);
        AddImage(store, root, "2.jpg", "same-md5", 500, 2);
        AddImage(store, root, "pending.jpg", "same-md5", 500, 3, needsReconciliation: true);
        AddImage(store, root, "other-size.jpg", "same-md5", 600, 4);
        // Same-lineage source/output-only pairs must not be reported as duplicates.
        AddImage(store, root, "lineage-a.jpg", "lin-md5", 700, 5, lineage: "lin-1");
        AddImage(store, root, "lineage-b.jpg", "lin-md5", 700, 6, lineage: "lin-1");
        var report = DuplicateAnalyzer.Analyze(root);
        Assert.Single(report.ExactGroups);
        var group = report.ExactGroups[0];
        Assert.Equal("same-md5", group.ContentMd5);
        Assert.Equal(2, group.Count);
        Assert.Equal(500, group.ReclaimableBytes);
        Assert.Equal(2, group.Files.Count);
        Assert.DoesNotContain(group.Files, f => f.FullPath.EndsWith("pending.jpg"));
        Assert.Equal(1, report.NeedsReconciliation);
        Assert.Single(report.Files, f => f.NeedsReconciliation);
        Assert.Equal("candidate", new ImageSimilarPair().Confidence);
    }

    [Fact]
    public void Image_similarity_uses_hamming_aspect_resolution_low_information_and_lineage_filters()
    {
        var root = TestSupport.NewTempRoot("dupanalysis");
        using var store = new FingerprintStore(Path.Combine(root, "file-fp.db"));
        store.Initialize(root);
        const ulong baseline = 0xAAAAAAAAAAAAAAAA;
        var a = AddImage(store, root, "a.jpg", "md5-a", 100, baseline);
        var b = AddImage(store, root, "b.jpg", "md5-b", 101, baseline ^ 0x3); // distance 2
        AddImage(store, root, "distant.jpg", "md5-c", 102, ~baseline);       // distance 64

        AddImage(store, root, "lin-a.jpg", "md5-d", 103, baseline, lineage: "same-lineage");
        AddImage(store, root, "lin-b.jpg", "md5-e", 104, baseline ^ 0x1, lineage: "same-lineage");
        AddImage(store, root, "flat.jpg", "md5-f", 105, baseline ^ 0x1, lowInfo: true);
        AddImage(store, root, "tiny.jpg", "md5-g", 106, baseline ^ 0x1, width: 32, height: 32);
        AddImage(store, root, "wide.jpg", "md5-h", 107, baseline ^ 0x1, width: 1600, height: 800);
        AddImage(store, root, "pending.jpg", "md5-i", 108, baseline ^ 0x1, needsReconciliation: true);

        var report = DuplicateAnalyzer.Analyze(root, new DuplicateOptions { HammingThreshold = 8 });
        Assert.Contains(report.ImageSimilar, p =>
            p.A.FullPath.EndsWith("a.jpg") && p.B.FullPath.EndsWith("b.jpg") && p.HammingDistance == 2);
        Assert.DoesNotContain(report.ImageSimilar, p => p.A.FullPath.EndsWith("a.jpg") && p.B.FullPath.EndsWith("distant.jpg"));
        Assert.DoesNotContain(report.ImageSimilar, p =>
            (p.A.FullPath.EndsWith("lin-a.jpg") && p.B.FullPath.EndsWith("lin-b.jpg")) ||
            (p.A.FullPath.EndsWith("lin-b.jpg") && p.B.FullPath.EndsWith("lin-a.jpg")));
        Assert.DoesNotContain(report.ImageSimilar, p => p.A.FullPath.EndsWith("flat.jpg") || p.B.FullPath.EndsWith("flat.jpg"));
        Assert.DoesNotContain(report.ImageSimilar, p => p.A.FullPath.EndsWith("tiny.jpg") || p.B.FullPath.EndsWith("tiny.jpg"));
        Assert.DoesNotContain(report.ImageSimilar, p => p.A.FullPath.EndsWith("wide.jpg") || p.B.FullPath.EndsWith("wide.jpg"));
        Assert.DoesNotContain(report.ImageSimilar, p => p.A.FullPath.EndsWith("pending.jpg") || p.B.FullPath.EndsWith("pending.jpg"));
        Assert.True(report.ExcludedSameLineagePairs >= 1);
        Assert.True(report.ExcludedLowInformation >= 2);
        Assert.Equal(8, report.Thresholds.HammingThreshold);
        Assert.All(report.ImageSimilar, p => Assert.Equal("mediaslim-phash-dct-v1", p.AlgorithmVersion));
        Assert.All(report.ImageSimilar, p => Assert.Equal("candidate", p.Confidence));
        Assert.Contains(report.ImageSimilar, p => p.A.FileId == a.Id && p.B.FileId == b.Id);
        Assert.DoesNotContain(report.ImageSimilar, p => p.A.FullPath.EndsWith("flat.jpg"));
    }

    [Fact]
    public void Image_similarity_threshold_is_configurable()
    {
        var root = TestSupport.NewTempRoot("dupanalysis");
        using var store = new FingerprintStore(Path.Combine(root, "file-fp.db"));
        store.Initialize(root);
        AddImage(store, root, "a.jpg", "m1", 1, 0xFFFFFFFF00000000);
        AddImage(store, root, "b.jpg", "m2", 1, 0xFFFFFFFF00000000 ^ 0x1FF); // distance 9
        Assert.Empty(DuplicateAnalyzer.Analyze(root, new DuplicateOptions { HammingThreshold = 8 }).ImageSimilar);
        Assert.Single(DuplicateAnalyzer.Analyze(root, new DuplicateOptions { HammingThreshold = 10 }).ImageSimilar);
    }

    [Fact]
    public void Video_similarity_requires_duration_and_three_matching_representative_frames()
    {
        var root = TestSupport.NewTempRoot("dupanalysis");
        using var store = new FingerprintStore(Path.Combine(root, "file-fp.db"));
        store.Initialize(root);
        var frames = new ulong[] { 0x1111000011110000, 0x2222000022220000, 0x3333000033330000, 0x4444000044440000, 0x5555000055550000 };
        var a = AddVideo(store, root, "a.mp4", "v-md5-a", 5000, 10_000, frames);
        var b = AddVideo(store, root, "b.mp4", "v-md5-b", 5001, 10_500,
            frames.Select(f => f ^ 0x3).ToArray());
        AddVideo(store, root, "lineage-copy.mp4", "v-md5-c", 5002, 10_000, frames, lineage: null);
        var lin = AddVideo(store, root, "lin-a.mp4", "v-md5-d", 5003, 10_000, frames, lineage: "video-lineage");
        var lin2 = AddVideo(store, root, "lin-b.mp4", "v-md5-e", 5004, 10_000, frames, lineage: "video-lineage");
        AddVideo(store, root, "long.mp4", "v-md5-f", 5005, 13_000, frames);
        AddVideo(store, root, "few-frames.mp4", "v-md5-g", 5006, 10_000, frames.Take(2).ToArray());
        var report = DuplicateAnalyzer.Analyze(root);
        Assert.Contains(report.VideoSimilar, p =>
            (p.A.FileId == a.Id && p.B.FileId == b.Id) && p.MatchedKeyframes == 5 && p.ComparedFrames == 5);
        Assert.DoesNotContain(report.VideoSimilar, p => p.A.FileId == lin.Id && p.B.FileId == lin2.Id);
        Assert.DoesNotContain(report.VideoSimilar, p => p.A.FullPath.EndsWith("long.mp4") || p.B.FullPath.EndsWith("long.mp4"));
        Assert.DoesNotContain(report.VideoSimilar, p => p.A.FullPath.EndsWith("few-frames.mp4") || p.B.FullPath.EndsWith("few-frames.mp4"));
        Assert.All(report.VideoSimilar, p => Assert.True(p.MatchedKeyframes >= 3));
        Assert.True(report.ExcludedSameLineagePairs >= 1);
    }

    [Fact]
    public void Exporters_write_json_and_csv_for_all_three_result_kinds()
    {
        var root = TestSupport.NewTempRoot("dupanalysis");
        using var store = new FingerprintStore(Path.Combine(root, "file-fp.db"));
        store.Initialize(root);
        AddImage(store, root, "dup1.jpg", "dup", 100, 1);
        AddImage(store, root, "dup2.jpg", "dup", 100, 2);
        AddImage(store, root, "sim1.jpg", "s1", 101, 0xAAAAAAAAAAAAAAAA);
        AddImage(store, root, "sim2.jpg", "s2", 102, 0xAAAAAAAAAAAAAAAA ^ 0x1);
        var report = DuplicateAnalyzer.Analyze(root);
        var json = Path.Combine(root, "out", "duplicates.json");
        var csv = Path.Combine(root, "out", "duplicates.csv");
        DuplicateReportExporter.WriteJson(report, json);
        DuplicateReportExporter.WriteCsv(report, csv);
        var text = File.ReadAllText(json);
        Assert.Contains("\"exactGroups\"", text);
        Assert.Contains("\"imageSimilar\"", text);
        Assert.Contains("sim1.jpg", text);
        var lines = File.ReadAllLines(csv);
        Assert.Contains("exact", lines[1]);
        Assert.Contains("image_similar_candidate", string.Join("\n", lines));
    }
}
