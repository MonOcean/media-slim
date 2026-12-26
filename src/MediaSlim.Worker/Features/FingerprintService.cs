using MediaSlim.Core;
using MediaSlim.Data;
using MediaSlim.Worker.Jobs;
using MediaSlim.Worker.Scanning;
using MediaSlim.Worker.Tools;
using MediaSlim.Worker.Util;

namespace MediaSlim.Worker.Features;

public sealed class FeatureDbLease : IDisposable
{
    private readonly ExclusiveFileLock _lock;
    public FingerprintStore Store { get; }

    public FeatureDbLease(ExclusiveFileLock @lock, FingerprintStore store)
    {
        _lock = @lock;
        Store = store;
    }

    public void Dispose()
    {
        Store.Dispose();
        _lock.Dispose();
    }
}

/// <summary>
/// Owns per-root file-fp.db access, conversion-side F1b extraction and the idempotent
/// lineage / cleanup-state propagation from the authoritative task database.
/// </summary>
public sealed partial class FingerprintService
{
    private readonly AppPaths _paths;
    private readonly Toolchain _tools;
    private readonly JobStore _tasks;
    private FeatureComputer? _computer;

    private FeatureComputer Computer => _computer ??= new FeatureComputer(_tools);

    public FingerprintService(AppPaths paths, Toolchain tools, JobStore tasks)
    {
        _paths = paths;
        _tools = tools;
        _tasks = tasks;
    }

    public static string DbPathForRoot(string root) => Path.Combine(root, "file-fp.db");

    public FeatureDbLease OpenForWriteLease(string root, TimeSpan lockTimeout)
    {
        var dbPath = DbPathForRoot(root);
        var fullRoot = Path.GetFullPath(root);
        var leaseLock = ExclusiveFileLock.Acquire(_paths.LocksDir, Path.GetFullPath(dbPath), lockTimeout);
        try
        {
            if (File.Exists(dbPath))
            {
                using var probe = new FingerprintStore(dbPath, readOnly: true);
                if (!probe.IsInitialized())
                    throw new InvalidOperationException("existing file-fp.db is not a MediaSlim feature database; refusing to overwrite");
            }
            var store = new FingerprintStore(dbPath);
            store.Initialize(fullRoot);
            return new FeatureDbLease(leaseLock, store);
        }
        catch
        {
            leaseLock.Dispose();
            throw;
        }
    }

    // ---------------------------------------------------------------- F1b

    public async Task<(bool Ok, string? Error)> ExtractSourceForConversionAsync(string rootPath, FileRecord item,
        CancellationToken ct = default)
    {
        FeatureDbLease lease;
        try
        {
            // F1b is optional: under concurrent file workers, wait a little longer for the
            // per-root writer lock instead of immediately recording FEATURE_FAILED.
            lease = OpenForWriteLease(rootPath, TimeSpan.FromSeconds(15));
        }
        catch (Exception ex)
        {
            return (false, "FEATURE_FAILED: " + ex.Message);
        }
        using (lease)
        {
            var store = lease.Store;
            CatalogFileRecord? row = null;
            var isVideo = MediaSniffer.IsVideo(item.DetectedKind);
            var mediaType = isVideo ? MediaMode.Video : MediaMode.Image;
            try
            {
                var digest = item.SourceDigest ?? throw new InvalidOperationException("source digest is missing");
                var existing = store.FindSnapshot(item.OriginalPath, digest);
                row = store.UpsertActiveSnapshot(new CatalogFileRecord
                {
                    FullPath = item.OriginalPath,
                    ContentMd5 = digest,
                    Size = item.SourceSize,
                    MtimeTicks = item.SourceMtimeUtcTicks,
                    MediaType = mediaType,
                    Role = CatalogRoles.Source,
                    State = CatalogStates.Active,
                    FeatureState = FeatureStates.Pending,
                    FeatureOrigin = FeatureOrigins.Computed,
                    CreatedAtTicks = DateTime.UtcNow.Ticks,
                    UpdatedAtTicks = DateTime.UtcNow.Ticks,
                });
                // The source row might later become an output's lineage partner. Mark it
                // pending until F6 writes the lineage; never re-open a row that already has one.
                store.Change("UPDATE catalog_file SET needs_reconciliation=1 WHERE id=@id AND lineage_id IS NULL",
                    ("@id", row.Id));
                if (row.State == CatalogStates.Active && row.FeatureState == FeatureStates.Ok &&
                    HasCurrentFeature(store, row, mediaType))
                {
                    return (true, null);
                }
                if (row.FeatureState == FeatureStates.Unsupported)
                    return (false, "FEATURE_FAILED: this source type is marked unsupported for feature extraction");

                await ComputeAndStoreAsync(store, row, item.OriginalPath, item.MetadataBaselineJson, mediaType, ct)
                    .ConfigureAwait(false);
                return (true, null);
            }
            catch (OperationCanceledException) { throw; }
            catch (Exception ex)
            {
                try { if (row is not null) store.SetFeatureState(row.Id, FeatureStates.Failed); } catch { }
                return (false, "FEATURE_FAILED: " + ex.Message);
            }
        }
    }

    private bool HasCurrentFeature(FingerprintStore store, CatalogFileRecord row, MediaMode mediaType)
    {
        if (mediaType == MediaMode.Image)
        {
            var f = store.GetImageFingerprint(row.Id);
            return f is not null && f.AlgoVersion == FingerprintStore.PhashAlgorithmVersion;
        }
        else
        {
            var f = store.GetVideoFingerprint(row.Id);
            return f is not null && f.AlgoVersion == FingerprintStore.KeyframeAlgorithmVersion && f.KeyframeCount > 0
                   && store.GetKeyframes(row.Id).Count > 0;
        }
    }

    private async Task ComputeAndStoreAsync(FingerprintStore store, CatalogFileRecord row, string path,
        string? metadataBaselineJson, MediaMode mediaType, CancellationToken ct)
    {
        var now = DateTime.UtcNow.Ticks;
        store.SetFeatureState(row.Id, FeatureStates.Pending);
        // Clear any stale feature rows from an older algorithm before rewriting.
        store.Change("DELETE FROM image_fingerprint WHERE file_id=@id", ("@id", row.Id));
        store.Change("DELETE FROM video_fingerprint WHERE file_id=@id", ("@id", row.Id));
        store.Change("DELETE FROM video_keyframe WHERE file_id=@id", ("@id", row.Id));
        if (mediaType == MediaMode.Image)
        {
            var comp = await Computer.ComputeImageAsync(path, ct).ConfigureAwait(false);
            store.SaveImageFingerprint(new ImageFingerprintRecord
            {
                FileId = row.Id, PHash = comp.PHash, Width = comp.Width, Height = comp.Height,
                LowInformation = comp.LowInformation, AlgoVersion = FingerprintStore.PhashAlgorithmVersion,
                ComputedAtTicks = now,
            });
        }
        else
        {
            var probe = MediaSlimJson.FromJson<VideoProbe>(metadataBaselineJson)
                        ?? throw new InvalidOperationException("video probe baseline is missing");
            var comp = await Computer.ComputeVideoAsync(path, probe, ct).ConfigureAwait(false);
            store.SaveVideoFingerprint(new VideoFingerprintRecord
            {
                FileId = row.Id, DurationMs = comp.DurationMs, KeyframeCount = comp.Keyframes.Count,
                Width = comp.Width, Height = comp.Height, AlgoVersion = FingerprintStore.KeyframeAlgorithmVersion,
                ComputedAtTicks = now,
            });
            store.ReplaceKeyframes(row.Id, comp.Keyframes.Select(k => new VideoKeyframeRecord
            {
                FileId = row.Id, Seq = k.Seq, TimestampMs = k.TimestampMs, PHash = k.PHash,
                SceneScore = k.SceneScore, LowInformation = k.LowInformation, Thumb = null,
            }));
        }
        store.SetFeatureState(row.Id, FeatureStates.Ok);
    }

    // ---------------------------------------------------------------- lineage propagation

    /// <summary>
    /// F6 side effect (idempotent): write the same lineage_id onto the source row, clear the
    /// pending-reconciliation flag and rebind a same-name video source row to backupPath.
    /// </summary>
    public void SyncAfterCommit(JobRecord job, FileRecord item)
    {
        var dbPath = DbPathForRoot(job.RootPath);
        if (!File.Exists(dbPath)) return;
        using var lease = OpenForWriteLease(job.RootPath, TimeSpan.FromSeconds(15));
        var store = lease.Store;
        var targetPath = item.BackupPath ?? item.OriginalPath;
        var rows = store.GetActiveRowsAtPath(item.OriginalPath)
            .Where(r => r.ContentMd5 == item.SourceDigest).ToList();
        if (rows.Count == 0 && item.BackupPath is not null)
            rows = store.GetActiveRowsAtPath(item.BackupPath)
                .Where(r => r.ContentMd5 == item.SourceDigest).ToList();
        foreach (var row in rows)
        {
            if (!PathPolicy.PathsEqual(row.FullPath, targetPath))
            {
                store.Change("""
                        UPDATE catalog_file SET full_path=@p, lineage_id=@l, role='source',
                          needs_reconciliation=0, updated_at_ticks=@now WHERE id=@id
                        """, ("@p", targetPath), ("@l", item.LineageId), ("@now", DateTime.UtcNow.Ticks), ("@id", row.Id));
            }
            else
            {
                store.Change("""
                        UPDATE catalog_file SET lineage_id=@l, role='source',
                          needs_reconciliation=0, updated_at_ticks=@now WHERE id=@id
                        """, ("@l", item.LineageId), ("@now", DateTime.UtcNow.Ticks), ("@id", row.Id));
            }
        }
    }

    /// <summary>F8 side effect (idempotent): mark the source snapshot cleaned. Never counts bytes.</summary>
    public void SyncAfterCleanup(JobRecord job, FileRecord item)
    {
        var dbPath = DbPathForRoot(job.RootPath);
        if (!File.Exists(dbPath)) return;
        using var lease = OpenForWriteLease(job.RootPath, TimeSpan.FromSeconds(15));
        var store = lease.Store;
        var rows = store.GetActiveRowsAtPath(item.CleanupTargetPath)
            .Where(r => r.ContentMd5 == item.SourceDigest).ToList();
        foreach (var row in rows)
        {
            store.Change("UPDATE catalog_file SET state='cleaned', updated_at_ticks=@now WHERE id=@id",
                ("@now", DateTime.UtcNow.Ticks), ("@id", row.Id));
        }
    }

    /// <summary>Idempotent derived-data repair after journal recovery.</summary>
    public void SyncAllDerived(JobRecord job)
    {
        foreach (var item in _tasks.GetFileItems(job.Id))
        {
            if (!JobStateRules.IsConvertedSuccess(item.State) || string.IsNullOrWhiteSpace(item.LineageId)) continue;
            try { SyncAfterCommit(job, item); } catch { /* derived only */ }
            if (item.State == FileState.Cleaned)
            {
                try { SyncAfterCleanup(job, item); } catch { /* derived only */ }
            }
        }
    }
}
