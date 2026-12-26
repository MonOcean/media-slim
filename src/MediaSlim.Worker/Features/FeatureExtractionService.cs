using System.Globalization;
using System.Text.Json;
using MediaSlim.Core;
using MediaSlim.Data;
using MediaSlim.Worker.Scanning;
using MediaSlim.Worker.Tools;
using MediaSlim.Worker.Util;
using Microsoft.Data.Sqlite;

namespace MediaSlim.Worker.Features;

/// <summary>
/// Independent feature extraction: builds/updates &lt;root&gt;/file-fp.db, handles incremental
/// snapshot changes, parent/child database reuse, lineage reconciliation and index state.
/// It never modifies, converts or deletes media files.
/// </summary>
public sealed class FeatureExtractionService
{
    private readonly AppPaths _paths;
    private readonly FingerprintService _fingerprints;
    private readonly JobStore _tasks;
    private readonly Toolchain _tools;

    public FeatureExtractionService(AppPaths paths, Toolchain tools, JobStore tasks)
    {
        _paths = paths;
        _tools = tools;
        _tasks = tasks;
        _fingerprints = new FingerprintService(paths, tools, tasks);
    }

    private sealed record DonorDb(string DbPath, string Root, int Distance, string LastCompleteAt);

    private sealed record DonorRow(
        string DbPath, long FileId, string FullPath, long Size, long MtimeTicks, string ContentMd5,
        MediaMode MediaType, string? FeatureSourceDb, string? LineageId, string Role);

    private static bool ScopeAllows(FeatureScope scope, MediaMode type) => scope switch
    {
        FeatureScope.Images => type == MediaMode.Image,
        FeatureScope.Videos => type == MediaMode.Video,
        _ => true,
    };

    public static string ScopeCode(FeatureScope scope) => scope switch
    {
        FeatureScope.Images => "images",
        FeatureScope.Videos => "videos",
        _ => "both",
    };

    public async Task<FeatureExtractionSummary> ExtractAsync(string root, FeatureScope scope,
        IProgress<string>? progress = null, CancellationToken ct = default)
    {
        root = Path.GetFullPath(root);
        if (!Directory.Exists(root)) throw new DirectoryNotFoundException(root);
        var summary = new FeatureExtractionSummary
        {
            RootPath = root, DatabasePath = FingerprintService.DbPathForRoot(root), Scope = ScopeCode(scope),
        };
        using var lease = _fingerprints.OpenForWriteLease(root, TimeSpan.FromSeconds(30));
        var store = lease.Store;
        var nowTicks = DateTime.UtcNow.Ticks;
        var runId = store.StartRun(ScopeCode(scope), nowTicks);
        summary.RunId = runId;
        store.SetMeta("index_state", "stale");
        store.SetMeta("index_scope", ScopeCode(scope));
        var nowIso = DateTime.UtcNow.ToString("O");
        store.SetMeta("last_scan_at", nowIso);
        summary.LastScanAt = nowIso;
        var failedRun = false;
        try
        {
            EnsureAlgorithmVersions(store);
            var donors = LoadDonors(root, summary);
            var donorRows = donors.SelectMany(d => ReadDonorRows(d, root)).ToList();

            var inventory = FileInventory.Enumerate(root);
            var inventoryPaths = inventory.Files.Select(f => f.FullPath).ToHashSet(StringComparer.OrdinalIgnoreCase);
            var files = new List<(InventoryFile File, MediaMode Type)>();
            foreach (var f in inventory.Files)
            {
                if (f.SizeBytes == 0) continue;
                MediaMode type;
                if (MediaSniffer.IsImage(f.SniffedKind)) type = MediaMode.Image;
                else if (MediaSniffer.IsVideo(f.SniffedKind)) type = MediaMode.Video;
                else continue;
                if (!ScopeAllows(scope, type)) continue;
                files.Add((f, type));
            }
            summary.FilesScanned = files.Count;

            foreach (var (file, type) in files)
            {
                ct.ThrowIfCancellationRequested();
                progress?.Report(file.FullPath);
                var existing = store.GetActiveAtPath(file.FullPath);
                if (existing is not null && existing.Size == file.SizeBytes &&
                    existing.MtimeTicks == file.MtimeUtcTicks && existing.MediaType == type &&
                    IsCovered(store, existing, type))
                {
                    summary.Unchanged++;
                    continue;
                }

                string md5;
                DonorRow? donor = null;
                // Cache hint: an admitted donor snapshot with identical path/size/mtime can be
                // copied without re-reading the whole file.
                donor = FindDonor(donorRows, file.FullPath, type, file.SizeBytes, file.MtimeUtcTicks, null);
                if (donor is not null)
                {
                    if (await CopyReusedAsync(store, donor, file, type, existing, summary, ct).ConfigureAwait(false))
                    {
                        summary.Reused++;
                        summary.ReusedFromDonor++;
                        continue;
                    }
                    donor = null;
                }

                if (!FileDigest.TryComputeMd5(file.FullPath, out md5))
                {
                    summary.Failed++;
                    continue;
                }

                if (existing is not null && existing.ContentMd5.Equals(md5, StringComparison.OrdinalIgnoreCase) &&
                    existing.MediaType == type)
                {
                    // Content is the same snapshot; refresh size/mtime only.
                    store.Change("UPDATE catalog_file SET size=@s, mtime_ticks=@mt, updated_at_ticks=@now WHERE id=@id",
                        ("@s", file.SizeBytes), ("@mt", file.MtimeUtcTicks), ("@now", DateTime.UtcNow.Ticks), ("@id", existing.Id));
                    existing.Size = file.SizeBytes;
                    existing.MtimeTicks = file.MtimeUtcTicks;
                    if (IsCovered(store, existing, type))
                    {
                        summary.Unchanged++;
                        continue;
                    }
                }

                donor = FindDonor(donorRows, file.FullPath, type, 0, 0, md5);
                if (donor is not null && existing is not null && existing.ContentMd5 == md5)
                {
                    if (await CopyReusedAsync(store, donor, file, type, existing, summary, ct).ConfigureAwait(false))
                    {
                        summary.Reused++;
                        summary.ReusedFromDonor++;
                        continue;
                    }
                    donor = null;
                }

                var isNewPath = existing is null;
                var isChanged = existing is not null && existing.ContentMd5 != md5;
                var row = EnsureActiveRow(store, file, md5, type, existing);
                if (isNewPath) summary.Added++;
                if (isChanged) summary.Changed++;

                if (donor is not null)
                {
                    if (await CopyFeaturesIntoExistingAsync(store, donor, row, type, file, summary, ct).ConfigureAwait(false))
                    {
                        summary.Reused++;
                        summary.ReusedFromDonor++;
                        continue;
                    }
                    donor = null;
                }

                if (IsKnownUnsupportedForFeatures(file.SniffedKind))
                {
                    store.SetFeatureState(row.Id, FeatureStates.Unsupported);
                    summary.Unsupported++;
                    continue;
                }
                try
                {
                    await ComputeFeatureAsync(store, row, file.FullPath, type, ct).ConfigureAwait(false);
                    summary.Computed++;
                }
                catch (OperationCanceledException) { throw; }
                catch
                {
                    store.SetFeatureState(row.Id, FeatureStates.Failed);
                    summary.Failed++;
                }
            }

            // Mark active rows whose files disappeared. Only rows of the extracted scope types
            // are considered, so an image-only run never marks video rows missing.
            foreach (var row in store.GetActiveRows())
            {
                if (!ScopeAllows(scope, row.MediaType)) continue;
                if (inventoryPaths.Contains(row.FullPath)) continue;
                store.SetCatalogState(row.Id, CatalogStates.Missing);
                summary.Missing++;
            }

            summary.Reconciled = ReconcileLineage(store);
            var coverageBefore = store.GetCoverage();

            var active = store.GetActiveRows();
            var now = DateTime.UtcNow.ToString("O");
            string state;
            if (active.Count == 0) state = "empty";
            else if (active.All(r => r.FeatureState is FeatureStates.Ok or FeatureStates.Unsupported)) state = "complete";
            else state = "partial";
            store.SetMeta("index_state", state);
            store.SetMeta("last_scan_at", now);
            if (state == "complete") store.SetMeta("last_complete_at", now);
            store.SetMeta("index_scope", ScopeCode(scope));
            summary.IndexState = state;
            summary.LastCompleteAt = store.GetMeta("last_complete_at") ?? "";
            summary.LastScanAt = now;
            summary.Coverage = store.GetCoverage();
            store.FinishRun(runId, DateTime.UtcNow.Ticks, "completed", CountsJson(summary));
            return summary;
        }
        catch (OperationCanceledException)
        {
            failedRun = true;
            store.FinishRun(runId, DateTime.UtcNow.Ticks, "cancelled", CountsJson(summary), "cancelled");
            store.SetMeta("index_state", "stale");
            throw;
        }
        catch (Exception ex)
        {
            failedRun = true;
            store.FinishRun(runId, DateTime.UtcNow.Ticks, "failed", CountsJson(summary), ex.Message);
            store.SetMeta("index_state", "stale");
            summary.Error = ex.Message;
            throw;
        }
        finally
        {
            if (failedRun) summary.Coverage = SafeCoverage(store);
        }
    }

    private static FeatureCoverage? SafeCoverage(FingerprintStore store)
    {
        try { return store.GetCoverage(); } catch { return null; }
    }

    private static string CountsJson(FeatureExtractionSummary s) => JsonSerializer.Serialize(new
    {
        scanned = s.FilesScanned, unchanged = s.Unchanged, computed = s.Computed, reused = s.Reused,
        reusedFromDonor = s.ReusedFromDonor, added = s.Added, changed = s.Changed, missing = s.Missing,
        failed = s.Failed, unsupported = s.Unsupported, reconciled = s.Reconciled,
    }, MediaSlimJson.Options);

    private static void EnsureAlgorithmVersions(FingerprintStore store)
    {
        var meta = store.ReadMeta();
        var needInvalidate = meta.GetValueOrDefault("phash_algo_version") != FingerprintStore.PhashAlgorithmVersion ||
                             meta.GetValueOrDefault("keyframe_algo_version") != FingerprintStore.KeyframeAlgorithmVersion;
        if (!needInvalidate) return;
        store.SetMeta("phash_algo_version", FingerprintStore.PhashAlgorithmVersion);
        store.SetMeta("keyframe_algo_version", FingerprintStore.KeyframeAlgorithmVersion);
        store.Change("UPDATE catalog_file SET feature_state='pending' WHERE state='active'");
    }

    private bool IsCovered(FingerprintStore store, CatalogFileRecord row, MediaMode type)
    {
        if (row.FeatureState == FeatureStates.Unsupported) return true;
        if (row.FeatureState != FeatureStates.Ok) return false;
        if (type == MediaMode.Image)
        {
            var f = store.GetImageFingerprint(row.Id);
            return f is not null && f.AlgoVersion == FingerprintStore.PhashAlgorithmVersion;
        }
        var v = store.GetVideoFingerprint(row.Id);
        return v is not null && v.AlgoVersion == FingerprintStore.KeyframeAlgorithmVersion && v.KeyframeCount > 0 &&
               store.GetKeyframes(row.Id).Count > 0;
    }

    private static bool IsKnownUnsupportedForFeatures(MediaKind kind) =>
        kind is MediaKind.Raw or MediaKind.OtherImage or MediaKind.OtherVideo;

    private CatalogFileRecord EnsureActiveRow(FingerprintStore store, InventoryFile file, string md5,
        MediaMode type, CatalogFileRecord? existing)
    {
        var output = _tasks.FindCommittedOutputLineage(file.FullPath, md5);
        var source = output is null ? _tasks.FindCommittedSourceLineage(file.FullPath, md5) : null;
        var lineage = output?.LineageId ?? source?.LineageId;
        var role = output is not null ? CatalogRoles.Output : CatalogRoles.Source;
        var row = store.UpsertActiveSnapshot(new CatalogFileRecord
        {
            FullPath = file.FullPath,
            ContentMd5 = md5,
            Size = file.SizeBytes,
            MtimeTicks = file.MtimeUtcTicks,
            MediaType = type,
            Role = lineage is not null ? role : (existing?.Role ?? CatalogRoles.Source),
            LineageId = lineage ?? existing?.LineageId,
            State = CatalogStates.Active,
            FeatureState = FeatureStates.Pending,
            FeatureOrigin = FeatureOrigins.Computed,
            NeedsReconciliation = false,
            CreatedAtTicks = existing?.CreatedAtTicks ?? DateTime.UtcNow.Ticks,
            UpdatedAtTicks = DateTime.UtcNow.Ticks,
        });
        // Re-activation path: keep lineage if it was previously recorded; overwrite role only
        // when the task record proves an output snapshot.
        if (lineage is not null)
        {
            store.SetLineageAndRole(row.Id, lineage, role, clearReconciliation: true);
            row.LineageId = lineage;
            row.Role = role;
            row.NeedsReconciliation = false;
        }
        return row;
    }

    private async Task ComputeFeatureAsync(FingerprintStore store, CatalogFileRecord row, string path,
        MediaMode type, CancellationToken ct)
    {
        var computer = new FeatureComputer(_tools);
        var now = DateTime.UtcNow.Ticks;
        store.Change("DELETE FROM image_fingerprint WHERE file_id=@id", ("@id", row.Id));
        store.Change("DELETE FROM video_fingerprint WHERE file_id=@id", ("@id", row.Id));
        store.Change("DELETE FROM video_keyframe WHERE file_id=@id", ("@id", row.Id));
        if (type == MediaMode.Image)
        {
            var comp = await computer.ComputeImageAsync(path, ct).ConfigureAwait(false);
            store.SaveImageFingerprint(new ImageFingerprintRecord
            {
                FileId = row.Id, PHash = comp.PHash, Width = comp.Width, Height = comp.Height,
                LowInformation = comp.LowInformation, AlgoVersion = FingerprintStore.PhashAlgorithmVersion,
                ComputedAtTicks = now,
            });
        }
        else
        {
            if (_tools.Ffprobe is null) throw new InvalidOperationException("ffprobe is not available");
            var probe = await new FfprobeService(_tools.Ffprobe).ProbeVideoAsync(path, ct).ConfigureAwait(false);
            var comp = await computer.ComputeVideoAsync(path, probe, ct).ConfigureAwait(false);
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

    // ---------------------------------------------------------------- lineage reconciliation

    private int ReconcileLineage(FingerprintStore store)
    {
        var reconciled = 0;
        foreach (var row in store.GetActiveRows())
        {
            try
            {
                if (row.LineageId is null)
                {
                    var output = _tasks.FindCommittedOutputLineage(row.FullPath, row.ContentMd5);
                    if (output is not null)
                    {
                        store.SetLineageAndRole(row.Id, output.Value.LineageId, CatalogRoles.Output, true);
                        reconciled++;
                        continue;
                    }
                    var source = _tasks.FindCommittedSourceLineage(row.FullPath, row.ContentMd5);
                    if (source is not null)
                    {
                        store.SetLineageAndRole(row.Id, source.Value.LineageId, CatalogRoles.Source, true);
                        reconciled++;
                        continue;
                    }
                }
                if (row.NeedsReconciliation)
                {
                    var latest = _tasks.FindLatestSourceItem(row.FullPath, row.ContentMd5);
                    var clear = latest is null ||
                                (JobStateRules.IsTerminalJobStatus(latest.Value.JobStatus) && latest.Value.LineageId is null);
                    if (clear)
                    {
                        store.Change("UPDATE catalog_file SET needs_reconciliation=0, updated_at_ticks=@now WHERE id=@id",
                            ("@now", DateTime.UtcNow.Ticks), ("@id", row.Id));
                        reconciled++;
                    }
                }
            }
            catch
            {
                // Reconciliation is derived data; do not fail an extraction run.
            }
        }
        return reconciled;
    }

    // ---------------------------------------------------------------- parent/child reuse

    private List<DonorDb> LoadDonors(string root, FeatureExtractionSummary summary)
    {
        var targetDb = Path.GetFullPath(FingerprintService.DbPathForRoot(root));
        var result = new List<DonorDb>();
        var rootDepth = Depth(root);
        void Consider(string dir, int distance)
        {
            var cand = Path.Combine(dir, "file-fp.db");
            if (!File.Exists(cand) || PathPolicy.PathsEqual(cand, targetDb)) return;
            try
            {
                using var s = new FingerprintStore(cand, readOnly: true);
                if (!s.IsInitialized()) return;
                var meta = s.ReadMeta();
                if (meta.GetValueOrDefault("phash_algo_version") != FingerprintStore.PhashAlgorithmVersion ||
                    meta.GetValueOrDefault("keyframe_algo_version") != FingerprintStore.KeyframeAlgorithmVersion) return;
                result.Add(new DonorDb(Path.GetFullPath(cand), Path.GetFullPath(dir), Math.Abs(distance),
                    meta.GetValueOrDefault("last_complete_at", "")));
            }
            catch { /* not a usable donor */ }
        }

        var current = Directory.GetParent(root);
        while (current is not null)
        {
            // Distances reflect the directory depth difference from the target root.
            Consider(current.FullName, Math.Abs(Depth(current.FullName) - rootDepth));
            current = current.Parent;
        }
        // Descendants: walk without following symlinks/reparse points or excluded dirs.
        var stack = new Stack<string>();
        stack.Push(root);
        while (stack.Count > 0)
        {
            var dir = stack.Pop();
            if (!PathPolicy.PathsEqual(dir, root)) Consider(dir, Math.Abs(Depth(dir) - rootDepth));
            try
            {
                foreach (var sub in Directory.EnumerateDirectories(dir))
                {
                    var name = Path.GetFileName(sub);
                    if (PathPolicy.IsExcludedDirectoryName(name) || name.StartsWith('.')) continue;
                    var attr = File.GetAttributes(sub);
                    if ((attr & FileAttributes.ReparsePoint) != 0) continue;
                    stack.Push(sub);
                }
            }
            catch { /* unreadable subdir: skip */ }
        }
        var ordered = result
            .OrderBy(d => d.Distance)
            .ThenByDescending(d => d.LastCompleteAt, StringComparer.Ordinal)
            .ThenBy(d => d.DbPath, StringComparer.Ordinal)
            .ToList();
        // Deterministic dedupe (a path can be seen only once, but be defensive).
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var final = ordered.Where(d => seen.Add(d.DbPath)).ToList();
        summary.DonorDatabases = final.Select(d => d.DbPath).ToList();
        return final;
    }

    private static int Depth(string path) =>
        Path.GetFullPath(path).Split(new[] { Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar },
            StringSplitOptions.RemoveEmptyEntries).Length;

    private List<DonorRow> ReadDonorRows(DonorDb donor, string targetRoot)
    {
        var list = new List<DonorRow>();
        try
        {
            using var s = new FingerprintStore(donor.DbPath, readOnly: true);
            foreach (var row in s.GetActiveRows())
            {
                if (row.FeatureState != FeatureStates.Ok || row.NeedsReconciliation) continue;
                if (!PathPolicy.IsWithinOrEqual(targetRoot, row.FullPath)) continue;
                list.Add(new DonorRow(donor.DbPath, row.Id, row.FullPath, row.Size, row.MtimeTicks, row.ContentMd5,
                    row.MediaType, row.FeatureSourceDb, row.LineageId, row.Role));
            }
        }
        catch { /* ignore an unusable donor */ }
        return list;
    }

    private static DonorRow? FindDonor(IEnumerable<DonorRow> rows, string fullPath, MediaMode type,
        long size, long mtime, string? md5)
    {
        foreach (var r in rows)
        {
            if (!PathPolicy.PathsEqual(r.FullPath, fullPath) || r.MediaType != type) continue;
            if (md5 is not null)
            {
                if (r.ContentMd5.Equals(md5, StringComparison.OrdinalIgnoreCase)) return r;
            }
            else if (r.Size == size && r.MtimeTicks == mtime)
            {
                return r;
            }
        }
        return null;
    }

    /// <summary>Creates/reactivates the target snapshot row and copies feature rows via ATTACH + INSERT ... SELECT.</summary>
    private async Task<bool> CopyReusedAsync(FingerprintStore store, DonorRow donor, InventoryFile file, MediaMode type,
        CatalogFileRecord? existing, FeatureExtractionSummary summary, CancellationToken ct)
    {
        var row = EnsureActiveRow(store, file, donor.ContentMd5, type, existing);
        return await CopyFeaturesIntoExistingAsync(store, donor, row, type, file, summary, ct).ConfigureAwait(false);
    }

    private async Task<bool> CopyFeaturesIntoExistingAsync(FingerprintStore store, DonorRow donor, CatalogFileRecord row,
        MediaMode type, InventoryFile file, FeatureExtractionSummary summary, CancellationToken ct)
    {
        ct.ThrowIfCancellationRequested();
        await Task.CompletedTask.ConfigureAwait(false);
        var conn = store.Connection;
        try
        {
            using (var attach = conn.CreateCommand())
            {
                attach.CommandText = "ATTACH DATABASE @p AS donor";
                attach.Parameters.AddWithValue("@p", donor.DbPath);
                attach.ExecuteNonQuery();
            }
            try
            {
                var expectedAlgo = type == MediaMode.Image
                    ? FingerprintStore.PhashAlgorithmVersion : FingerprintStore.KeyframeAlgorithmVersion;
                using (var check = conn.CreateCommand())
                {
                    check.CommandText = type == MediaMode.Image
                        ? "SELECT algo_version FROM donor.image_fingerprint WHERE file_id=@d"
                        : "SELECT algo_version FROM donor.video_fingerprint WHERE file_id=@d AND keyframe_count>0";
                    check.Parameters.AddWithValue("@d", donor.FileId);
                    var actual = check.ExecuteScalar() as string;
                    if (actual != expectedAlgo) { Detach(conn); return false; }
                }
                if (type == MediaMode.Video)
                {
                    using var cnt = conn.CreateCommand();
                    cnt.CommandText = "SELECT COUNT(*) FROM donor.video_keyframe WHERE file_id=@d";
                    cnt.Parameters.AddWithValue("@d", donor.FileId);
                    if (Convert.ToInt64(cnt.ExecuteScalar()) <= 0) { Detach(conn); return false; }
                }

                var lineage = row.LineageId ?? donor.LineageId;
                var role = row.LineageId is not null ? row.Role
                    : donor.LineageId is not null ? donor.Role : row.Role;
                var sourceDb = donor.FeatureSourceDb ?? donor.DbPath;
                using var tx = conn.BeginTransaction();
                using (var del = conn.CreateCommand())
                {
                    del.Transaction = tx;
                    del.CommandText = "DELETE FROM main.image_fingerprint WHERE file_id=@t; DELETE FROM main.video_fingerprint WHERE file_id=@t; DELETE FROM main.video_keyframe WHERE file_id=@t;";
                    del.Parameters.AddWithValue("@t", row.Id);
                    del.ExecuteNonQuery();
                }
                if (type == MediaMode.Image)
                {
                    using var ins = conn.CreateCommand();
                    ins.Transaction = tx;
                    ins.CommandText = """
                        INSERT INTO main.image_fingerprint(file_id,phash,width,height,aspect_ratio,low_information,algo_version,computed_at_ticks)
                        SELECT @t,phash,width,height,aspect_ratio,low_information,algo_version,computed_at_ticks
                        FROM donor.image_fingerprint WHERE file_id=@d
                        """;
                    ins.Parameters.AddWithValue("@t", row.Id);
                    ins.Parameters.AddWithValue("@d", donor.FileId);
                    ins.ExecuteNonQuery();
                }
                else
                {
                    using var insV = conn.CreateCommand();
                    insV.Transaction = tx;
                    insV.CommandText = """
                        INSERT INTO main.video_fingerprint(file_id,duration_ms,keyframe_count,width,height,aspect_ratio,algo_version,computed_at_ticks)
                        SELECT @t,duration_ms,keyframe_count,width,height,aspect_ratio,algo_version,computed_at_ticks
                        FROM donor.video_fingerprint WHERE file_id=@d
                        """;
                    insV.Parameters.AddWithValue("@t", row.Id);
                    insV.Parameters.AddWithValue("@d", donor.FileId);
                    insV.ExecuteNonQuery();
                    using var insK = conn.CreateCommand();
                    insK.Transaction = tx;
                    insK.CommandText = """
                        INSERT INTO main.video_keyframe(file_id,seq,timestamp_ms,phash,scene_score,low_information,thumb)
                        SELECT @t,seq,timestamp_ms,phash,scene_score,low_information,thumb
                        FROM donor.video_keyframe WHERE file_id=@d
                        """;
                    insK.Parameters.AddWithValue("@t", row.Id);
                    insK.Parameters.AddWithValue("@d", donor.FileId);
                    insK.ExecuteNonQuery();
                }
                using (var upd = conn.CreateCommand())
                {
                    upd.Transaction = tx;
                    upd.CommandText = """
                        UPDATE main.catalog_file SET feature_state='ok', feature_origin='reused',
                          feature_source_db=@sdb, role=@role, lineage_id=@lin, needs_reconciliation=0,
                          size=@size, mtime_ticks=@mtime, updated_at_ticks=@now
                        WHERE id=@t
                        """;
                    upd.Parameters.AddWithValue("@sdb", sourceDb);
                    upd.Parameters.AddWithValue("@role", role);
                    upd.Parameters.AddWithValue("@lin", (object?)lineage ?? DBNull.Value);
                    upd.Parameters.AddWithValue("@size", file.SizeBytes);
                    upd.Parameters.AddWithValue("@mtime", file.MtimeUtcTicks);
                    upd.Parameters.AddWithValue("@now", DateTime.UtcNow.Ticks);
                    upd.Parameters.AddWithValue("@t", row.Id);
                    upd.ExecuteNonQuery();
                }
                tx.Commit();
                row.FeatureState = FeatureStates.Ok;
                row.FeatureOrigin = FeatureOrigins.Reused;
                row.FeatureSourceDb = sourceDb;
                row.LineageId = lineage;
                row.Role = role;
                row.NeedsReconciliation = false;
                Detach(conn);
                return true;
            }
            catch
            {
                try { Detach(conn); } catch { }
                return false;
            }
        }
        catch
        {
            try { Detach(conn); } catch { }
            return false;
        }
    }

    private static void Detach(SqliteConnection conn)
    {
        using var detach = conn.CreateCommand();
        detach.CommandText = "DETACH DATABASE donor";
        detach.ExecuteNonQuery();
    }
}
