using System.Globalization;
using System.Text.Json;
using System.Text.Json.Nodes;
using MediaSlim.Core;
using MediaSlim.Data;
using MediaSlim.Worker.Features;
using MediaSlim.Worker.Scanning;
using MediaSlim.Worker.Tools;
using MediaSlim.Worker.Util;

namespace MediaSlim.Worker.Jobs;

/// <summary>
/// The conversion state machine. One scheduler owns a task (job-level file lock); it may
/// process up to <see cref="JobRecord.Concurrency"/> files concurrently. Every file still
/// goes through F0..F8 in order and only F8 (after re-verification) ever deletes a source.
/// </summary>
public sealed class JobRunner
{
    private readonly AppPaths _paths;
    private readonly JobStore _store;
    private readonly Toolchain _tools;
    private readonly FfprobeService? _ffprobe;
    private readonly ExifToolService? _exiftool;
    private readonly FingerprintService _features;

    public JobRunner(AppPaths paths, JobStore store, Toolchain tools)
    {
        _paths = paths;
        _store = store;
        _tools = tools;
        _ffprobe = tools.Ffprobe is null ? null : new FfprobeService(tools.Ffprobe);
        _exiftool = tools.Exiftool is null ? null : new ExifToolService(tools.Exiftool);
        _features = new FingerprintService(paths, tools, store);
    }

    public JobRecord CreateJob(string root, MediaMode mode, CleanupMode cleanupMode, QualityPresetSnapshot preset,
        int concurrency = 1, string? jobId = null)
    {
        if (!Directory.Exists(root)) throw new DirectoryNotFoundException($"root directory does not exist: {root}");
        if (preset.Mode != mode) throw new ArgumentException("preset mode must match job mode", nameof(preset));
        var fullRoot = Path.GetFullPath(root);
        var job = new JobRecord
        {
            Id = string.IsNullOrWhiteSpace(jobId) ? Guid.NewGuid().ToString("N") : jobId,
            RootPath = fullRoot,
            Mode = mode,
            CleanupMode = cleanupMode,
            Preset = preset with { Mode = mode },
            QualityPolicyVersion = QualityPolicy.Version,
            QualityPolicySnapshotJson = MediaSlimJson.ToJson(QualityPolicy.CreateSnapshot()),
            Status = JobStatus.Draft,
            CreatedAtUtcTicks = DateTime.UtcNow.Ticks,
            Concurrency = Math.Clamp(concurrency, 1, 16),
        };
        _store.CreateJob(job);
        WorkerLog.Info(_paths, $"job {job.Id} created: root={fullRoot} mode={mode} cleanup={cleanupMode} baseline={preset.Baseline} adaptive={preset.Adaptive}");
        return job;
    }

    public async Task<JobRecord> CreateAndPrepareAsync(string root, MediaMode mode, CleanupMode cleanupMode,
        QualityPresetSnapshot preset, int concurrency = 1, CancellationToken ct = default)
    {
        var job = CreateJob(root, mode, cleanupMode, preset, concurrency);
        await ScanAndAnalyzeAsync(job.Id, ct).ConfigureAwait(false);
        await PreflightAsync(job.Id, ct).ConfigureAwait(false);
        return _store.GetJob(job.Id)!;
    }

    // ---------------------------------------------------------------- scanning / analysis

    public async Task ScanAndAnalyzeAsync(string jobId, CancellationToken ct = default)
    {
        var job = _store.GetJob(jobId) ?? throw new InvalidOperationException($"job not found: {jobId}");
        if (job.Status != JobStatus.Draft)
            throw new InvalidOperationException($"scan requires a draft job; current status is {job.Status}");
        if (_store.GetFileItems(jobId).Count > 0)
            throw new InvalidOperationException("job already has scanned files");

        job.Status = JobStatus.Scanning;
        _store.UpdateJob(job);
        var scanner = new MediaScanner(job.RootPath, job.Preset, _tools);
        ScanResult scan;
        try
        {
            scan = await scanner.ScanConversionAsync(job.Mode, ct).ConfigureAwait(false);
        }
        catch (OperationCanceledException)
        {
            job.Status = JobStatus.Draft;
            _store.UpdateJob(job);
            throw;
        }

        job.Status = JobStatus.Analyzing;
        _store.UpdateJob(job);
        var records = new List<FileRecord>();
        foreach (var e in scan.Entries)
        {
            ct.ThrowIfCancellationRequested();
            OutputPaths paths;
            if (e.IsSidecar)
                paths = new OutputPaths(e.FullPath, e.FullPath, null, e.FullPath, false);
            else
                paths = PathPolicy.GetOutputPaths(e.FullPath, job.Mode);
            var extra = new Dictionary<string, object?>
            {
                ["suspicious"] = e.Suspicious,
                ["sidecar"] = e.IsSidecar,
            };
            records.Add(new FileRecord
            {
                JobId = jobId,
                RelativePath = e.RelativePath,
                OriginalPath = e.FullPath,
                FinalOutputPath = paths.FinalOutputPath,
                BackupPath = paths.BackupPath,
                CleanupTargetPath = paths.CleanupTargetPath,
                DetectedKind = e.Kind,
                SourceSize = e.SizeBytes,
                SourceMtimeUtcTicks = e.MtimeUtcTicks,
                SourceQualityJson = e.SourceQuality is null ? null : MediaSlimJson.ToJson(e.SourceQuality),
                EffectiveParamsJson = e.EffectiveParams is null ? null : MediaSlimJson.ToJson(e.EffectiveParams),
                State = e.IsCandidate ? FileState.Queued : FileState.Skipped,
                ErrorCode = e.IsCandidate ? null : e.SkipCode,
                ErrorMessage = e.IsCandidate ? null : e.SkipMessage,
                ExtraJson = MediaSlimJson.ToJson(extra),
                UpdatedAtUtcTicks = DateTime.UtcNow.Ticks,
            });
        }
        _store.AddFileItems(records);
        WorkerLog.Info(_paths,
            $"job {jobId} scanned {scan.Entries.Count} entries, candidates={records.Count(r => r.State == FileState.Queued)}, skipped={records.Count(r => r.State == FileState.Skipped)}, otherMode={scan.OtherModeFiles}");
    }

    // ---------------------------------------------------------------- preflight

    public async Task<PreflightResult> PreflightAsync(string jobId, CancellationToken ct = default)
    {
        var job = _store.GetJob(jobId) ?? throw new InvalidOperationException($"job not found: {jobId}");
        if (job.Status is not (JobStatus.Analyzing or JobStatus.Draft or JobStatus.Preflighting or JobStatus.Ready))
            throw new InvalidOperationException($"preflight is not allowed in status {job.Status}");
        job.Status = JobStatus.Preflighting;
        _store.UpdateJob(job);

        var reasons = new List<string>();
        var warnings = new List<string>();
        List<string> missingTools;
        try
        {
            missingTools = (await _tools.ValidateAsync(job.Mode).ConfigureAwait(false)).ToList();
        }
        catch (OperationCanceledException)
        {
            job.Status = JobStatus.Draft;
            _store.UpdateJob(job);
            throw;
        }
        catch (Exception ex)
        {
            // Tool self-tests use system temp; an unexpected failure there must not leave the
            // job stuck in PREFLIGHTING. Report it as a preflight reason and keep diagnosing.
            missingTools = [$"工具能力自检异常：{ex.GetType().Name}: {ex.Message}"];
            WorkerLog.Error(_paths, $"job {jobId} tool validation threw: {ex}");
        }
        reasons.AddRange(missingTools);

        // Non-destructive write/delete probe of the selected root.
        var (probeSucceeded, probeMessage) = await ProbeRootAsync(job.RootPath, ct).ConfigureAwait(false);
        if (!probeSucceeded)
        {
            reasons.Add(probeMessage);
            WorkerLog.Warn(_paths, $"job {jobId} root probe failed: {probeMessage}");
        }
        else
        {
            warnings.Add("根目录写/删探针只证明根目录当前有效权限，不保证每个子目录和文件；运行中的写删失败仍由 F5/F8 处理。");
        }

        // Pre-existing conflicts are skipped before any work starts.
        var items = _store.GetFileItems(jobId);
        var conflicts = 0;
        foreach (var item in items.Where(i => i.State == FileState.Queued))
        {
            var conflict = CheckConflict(item);
            if (conflict is null) continue;
            item.State = FileState.Skipped;
            item.ErrorCode = conflict.Value.Code;
            item.ErrorMessage = conflict.Value.Message;
            Save(item);
            conflicts++;
        }

        items = _store.GetFileItems(jobId);
        var candidates = items.Where(i => i.State == FileState.Queued).ToList();
        var readOnlyCandidates = candidates.Count(c => IsReadOnlyFile(c.OriginalPath));
        if (readOnlyCandidates > 0)
            warnings.Add($"有 {readOnlyCandidates} 个候选源文件带“只读”属性：F8 删除会失败并记为 CLEANUP_FAILED（原件仍保留）。" +
                         "请先清除这些文件的只读属性，或改用“仅转换，保留源文件”策略。");
        var estimateItems = new List<SpaceEstimateItem>();
        foreach (var c in candidates)
        {
            var effective = c.EffectiveQuality?.Effective ?? job.Preset.Baseline;
            estimateItems.Add(new SpaceEstimateItem(c.SourceSize, effective, job.Mode));
        }
        var estimate = SpaceEstimator.Estimate(estimateItems, job.CleanupMode);
        var free = TryGetFreeSpace(job.RootPath);
        var shortfall = 0L;
        if (free is null)
            warnings.Add($"无法读取所选卷的可用空间，未能执行空间检查（预计峰值约 {FormatBytes(estimate.PeakBytes)}）。");
        else if (estimate.PeakBytes > free.Value)
        {
            shortfall = estimate.PeakBytes - free.Value;
            reasons.Add($"可用空间不足：按当前清理策略预计需要 {FormatBytes(estimate.PeakBytes)}，可用 {FormatBytes(free.Value)}，" +
                        $"差额约 {FormatBytes(shortfall)}；请释放空间或更改清理策略（不会自动切换策略）。");
        }

        if (!job.Preset.Adaptive)
            warnings.Add("质量自适应已关闭：低质量原档不会获得更高画质下限，只使用基线参数。");
        if (candidates.Count == 0)
            warnings.Add("没有可转换候选；任务仍可开始，结果将是全部跳过或保留。");
        warnings.Add("空间、数量和释放空间均为按有效质量参数估算，不是实际转换结果。");

        var tierSummary = candidates
            .Where(c => c.SourceQuality is not null && c.EffectiveQuality is not null)
            .GroupBy(c => c.SourceQuality!.Tier)
            .Select(g => new TierSummary(
                QualityPolicy.TierName(g.Key),
                g.Count(),
                g.Min(c => c.EffectiveQuality!.Effective),
                g.Max(c => c.EffectiveQuality!.Effective)))
            .OrderBy(t => t.Tier == "normal" ? 0 : t.Tier == "low" ? 1 : 2)
            .ToList();
        var skippedByReason = items.Where(i => i.State == FileState.Skipped && i.ErrorCode is not null)
            .GroupBy(i => i.ErrorCode!).ToDictionary(g => g.Key, g => g.Count());
        var cleanupCount = job.CleanupMode == CleanupMode.KeepSource ? 0 : candidates.Count;
        var cleanupBytes = job.CleanupMode == CleanupMode.KeepSource ? 0 : candidates.Sum(c => c.SourceSize);
        var versions = await _tools.DescribeVersionsAsync().ConfigureAwait(false);

        var result = new PreflightResult
        {
            Passed = reasons.Count == 0,
            Reasons = reasons,
            Warnings = warnings,
            MissingTools = missingTools,
            ProbeSucceeded = probeSucceeded,
            ProbeMessage = probeMessage,
            AvailableFreeBytes = free,
            PeakRequiredBytes = estimate.PeakBytes,
            SpaceShortfallBytes = shortfall,
            SourceBytes = estimate.SourceBytes,
            EstimatedOutputBytes = estimate.EstimatedOutputBytes,
            CandidateCount = candidates.Count,
            SkippedCount = items.Count(i => i.State == FileState.Skipped),
            EstimatedCleanupCount = cleanupCount,
            EstimatedCleanupBytes = cleanupBytes,
            EstimatedRetainedCount = items.Count - cleanupCount,
            CleanupMode = PathPolicy.CleanupModeName(job.CleanupMode),
            CleanupDescription = PathPolicy.CleanupModeDescription(job.CleanupMode),
            StartButtonText = PathPolicy.StartButtonText(job.CleanupMode),
            Adaptive = job.Preset.Adaptive,
            Baseline = job.Preset.Baseline,
            BaselineLabel = job.Mode == MediaMode.Image ? "WebP quality" : "HEVC CRF",
            Concurrency = job.Concurrency,
            TierSummary = tierSummary,
            SkippedByReason = skippedByReason,
            ToolVersions = versions,
            SpaceExplanation = estimate.Explanation,
            ConflictsSkipped = conflicts,
        };
        job = _store.GetJob(jobId)!;
        job.PreflightJson = MediaSlimJson.ToJson(result);
        job.Status = result.Passed ? JobStatus.Ready : JobStatus.Draft;
        job.ErrorMessage = result.Passed ? null : string.Join("；", reasons);
        _store.UpdateJob(job);
        WorkerLog.Info(_paths,
            $"job {jobId} preflight {(result.Passed ? "passed" : "failed")}: candidates={result.CandidateCount}, peak={result.PeakRequiredBytes}, free={result.AvailableFreeBytes}, missingTools={missingTools.Count}, probe={probeSucceeded}");
        return result;
    }

    /// <summary>
    /// Root write/delete capability probe. It reports the exact stage and path so "cannot
    /// write" can be distinguished from create-denied vs create-OK-but-delete-denied,
    /// transient AV/sync/SMB sharing violations (bounded retry) and verification leftovers.
    /// </summary>
    private async Task<(bool Succeeded, string Message)> ProbeRootAsync(string root, CancellationToken ct)
    {
        var probePath = Path.Combine(root, $".mediaslim.probe.{Guid.NewGuid():N}.tmp");
        var stage = "创建";
        Exception? failure = null;
        try
        {
            await using (var fs = new FileStream(probePath, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                stage = "写入";
                await fs.WriteAsync(new byte[] { 0x4D, 0x53 }, ct).ConfigureAwait(false);
                await fs.FlushAsync(ct).ConfigureAwait(false);
            }

            stage = "删除/验证";
            const int attempts = 4;
            for (var attempt = 0; attempt < attempts; attempt++)
            {
                try
                {
                    if (File.Exists(probePath)) File.Delete(probePath);
                    if (!File.Exists(probePath))
                    {
                        failure = null;
                        break;
                    }
                    failure = new IOException("probe file still exists after delete");
                }
                catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
                {
                    failure = ex;
                }

                if (attempt < attempts - 1)
                {
                    ct.ThrowIfCancellationRequested();
                    await Task.Delay(TimeSpan.FromMilliseconds(150 * (1 << attempt)), ct).ConfigureAwait(false);
                }
            }
        }
        catch (OperationCanceledException)
        {
            TryDeleteProbeFile(probePath);
            throw;
        }
        catch (Exception ex)
        {
            failure = ex;
        }

        if (failure is null && !File.Exists(probePath))
            return (true, "根目录写/删探针通过（创建 → 写入 → 删除 → 复核）");
        if (failure is null)
            failure = new IOException("probe file still exists on verification");

        TryDeleteProbeFile(probePath); // best effort; may fail for delete-denied or locked files
        var leftover = File.Exists(probePath) ? $"；探针文件仍存在，请手动检查/删除：{probePath}" : "";
        var code = failure.HResult & 0xFFFF;
        var detail = $"{failure.GetType().Name} (HRESULT 0x{failure.HResult:X8}, Win32 {code}): {failure.Message}";
        var hint = stage.StartsWith("删除", StringComparison.Ordinal)
            ? "创建/写入可以成功但删除失败：通常是 SMB/NTFS 缺少“删除”或“修改”权限，或刚创建的文件被 Defender/搜索索引/OneDrive/同步软件短暂占用；请给当前用户授予该源目录的“修改”权限并重试"
            : "当前用户需要对该源目录有“创建文件/写入”权限（不需要管理员权限）；请确认目录不是只读、不是受保护的系统目录/Program Files，且未被 Windows Defender 受控文件夹访问或安全软件拦截";
        return (false,
            $"根目录写/删探针失败（{stage}阶段，{probePath}）：{detail}。{hint}。" +
            $"如果该目录是 SMB/UNC，请确认 Windows 用户有共享/NTFS 的“修改”权限；也可查看 logs/worker-*.log 与 Windows 安全中心的“受控文件夹访问”记录。{leftover}");
    }

    private static void TryDeleteProbeFile(string probePath)
    {
        for (var i = 0; i < 3; i++)
        {
            try
            {
                if (File.Exists(probePath)) File.Delete(probePath);
                if (!File.Exists(probePath)) return;
            }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { }
            catch { return; }
            try { Thread.Sleep(80); } catch { }
        }
    }

    private static (string Code, string Message)? CheckConflict(FileRecord item)
    {
        if (item.BackupPath is not null)
        {
            if (File.Exists(item.BackupPath))
                return (ErrorCodes.OrigExists, "同名视频的 .orig 备份已存在；不覆盖、不自动加序号，跳过并保留源文件");
            return null;
        }
        if (File.Exists(item.FinalOutputPath) && !PathPolicy.PathsEqual(item.FinalOutputPath, item.OriginalPath))
            return (ErrorCodes.TargetExists, "目标输出文件已存在；不覆盖、不自动加序号，跳过并保留源文件");
        return null;
    }

    private static long? TryGetFreeSpace(string path)
    {
        try
        {
            var root = Path.GetPathRoot(path);
            if (!string.IsNullOrEmpty(root))
            {
                var di = new DriveInfo(root);
                if (di.IsReady) return di.AvailableFreeSpace;
            }
        }
        catch { }
        try
        {
            var di = new DriveInfo(path);
            if (di.IsReady) return di.AvailableFreeSpace;
        }
        catch { }
        return null;
    }

    private static bool IsReadOnlyFile(string path)
    {
        try
        {
            return File.Exists(path) && (File.GetAttributes(path) & FileAttributes.ReadOnly) != 0;
        }
        catch
        {
            return false;
        }
    }

    // ---------------------------------------------------------------- run loop

    public async Task<RunOutcome> RunAsync(string jobId, CancellationToken ct = default)
    {
        var job = _store.GetJob(jobId) ?? throw new InvalidOperationException($"job not found: {jobId}");
        if (JobStateRules.IsTerminalJobStatus(job.Status))
            return BuildOutcome(job);
        if (job.Status == JobStatus.Draft)
            throw new InvalidOperationException("job is a draft: preflight must pass before running");

        // Only one scheduler process may own a task. Individual files inside it may run
        // concurrently; a second run-job / resume on the same job fails fast instead of
        // racing F5/F6/F8 for the same items.
        ExclusiveFileLock jobLock;
        try
        {
            jobLock = ExclusiveFileLock.Acquire(_paths.LocksDir, "job:" + jobId, TimeSpan.FromMilliseconds(300));
        }
        catch (TimeoutException ex)
        {
            throw new InvalidOperationException($"该任务已有另一个 worker 正在运行，不能重复启动：{jobId}", ex);
        }
        using var jobLockScope = jobLock;
        job = _store.GetJob(jobId)!;
        if (JobStateRules.IsTerminalJobStatus(job.Status)) return BuildOutcome(job);
        if (job.Status == JobStatus.Draft)
            throw new InvalidOperationException("job is a draft: preflight must pass before running");

        var recovery = new RecoveryService(_store, _paths);
        var report = recovery.RecoverJob(jobId);
        if (report.AnyAction)
        {
            WorkerLog.Info(_paths, $"job {jobId} recovery: {report.Summary}");
            try { _features.SyncAllDerived(_store.GetJob(jobId)!); }
            catch (Exception ex) { WorkerLog.Warn(_paths, $"feature sync after recovery failed: {ex.Message}"); }
        }
        job = _store.GetJob(jobId)!;
        if (job.CancelRequested)
        {
            FinalizeCancelled(jobId);
            return BuildOutcome(_store.GetJob(jobId)!);
        }

        if (job.Status == JobStatus.Ready)
        {
            job.Status = JobStatus.Running;
            job.StartedAtUtcTicks ??= DateTime.UtcNow.Ticks;
            job.FinishedAtUtcTicks = null;
            _store.UpdateJob(job);
        }
        else if (job.Status is JobStatus.Running or JobStatus.Cleaning)
        {
            job.StartedAtUtcTicks ??= DateTime.UtcNow.Ticks;
            _store.UpdateJob(job);
        }
        else if (job.Status is JobStatus.Preflighting or JobStatus.Scanning or JobStatus.Analyzing)
        {
            throw new InvalidOperationException($"job status {job.Status} is not runnable");
        }

        var maxWorkers = Math.Clamp(job.Concurrency, 1, 16);
        var activeConversions = new Dictionary<long, Task>();
        var activeCleanups = new Dictionary<long, Task>();
        try
        {
            while (true)
            {
                if (ct.IsCancellationRequested) _store.SetCancelRequested(jobId, true);
                job = _store.GetJob(jobId)!;
                RetireCompleted(activeConversions);
                RetireCompleted(activeCleanups);
                if (job.CancelRequested || job.PauseRequested) break;

                var items = _store.GetFileItems(jobId);

                // No active task owns these states (a task ended unexpectedly). Safe to requeue.
                var orphans = items.Where(i => i.State is FileState.Encoding or FileState.Verifying &&
                                                !activeConversions.ContainsKey(i.Id)).ToList();
                if (orphans.Count > 0)
                {
                    foreach (var orphan in orphans)
                    {
                        orphan.State = FileState.Queued;
                        orphan.ErrorCode = null;
                        Save(orphan);
                    }
                    continue;
                }

                var conversionDrained = activeConversions.Count == 0 &&
                    items.All(i => i.State is not (FileState.Queued or FileState.Encoding or FileState.Verifying or FileState.Committing));

                if (job.CleanupMode == CleanupMode.KeepSource)
                {
                    var wrongPending = items.Where(i => i.State == FileState.CleanupPending).ToList();
                    if (wrongPending.Count > 0)
                    {
                        foreach (var w in wrongPending) { w.State = FileState.Committed; Save(w); }
                        continue;
                    }
                }
                else
                {
                    var cleanupAllowed = job.CleanupMode == CleanupMode.OnCommit || conversionDrained;
                    var pendingCleanup = items
                        .Where(i => i.State == FileState.CleanupPending && !activeCleanups.ContainsKey(i.Id))
                        .OrderBy(i => i.Id).ToList();
                    if (cleanupAllowed && pendingCleanup.Count > 0)
                    {
                        if (conversionDrained && job.Status != JobStatus.Cleaning)
                        {
                            job.Status = JobStatus.Cleaning;
                            _store.UpdateJob(job);
                        }
                        foreach (var pending in pendingCleanup)
                        {
                            if (activeCleanups.Count >= maxWorkers) break;
                            activeCleanups[pending.Id] = Task.Run(() => CleanupSafeAsync(job, pending));
                        }
                    }
                }

                if (activeConversions.Count < maxWorkers)
                {
                    var queued = items
                        .Where(i => i.State == FileState.Queued &&
                                    !activeConversions.ContainsKey(i.Id) && !activeCleanups.ContainsKey(i.Id))
                        .OrderBy(i => i.Id).ToList();
                    if (queued.Count > 0 && job.Status != JobStatus.Running)
                    {
                        job.Status = JobStatus.Running;
                        _store.UpdateJob(job);
                    }
                    foreach (var next in queued)
                    {
                        if (activeConversions.Count >= maxWorkers) break;
                        activeConversions[next.Id] = Task.Run(() => ProcessQueuedFileSafeAsync(job, next));
                    }
                }

                if (activeConversions.Count > 0 || activeCleanups.Count > 0)
                {
                    // Wake on completion, or soon enough to observe pause/cancel flags.
                    var running = activeConversions.Values.Concat(activeCleanups.Values).Cast<Task>().ToList();
                    await Task.WhenAny(Task.WhenAny(running), Task.Delay(75)).ConfigureAwait(false);
                    continue;
                }

                // No active tasks and no new task launched: every queue is drained or stuck in
                // an unresolved state, which the terminal check below will report.
                break;
            }

            // Pause/cancel/exception may break the scheduling loop while file tasks are in flight.
            // Always wait for them to reach their safe boundary before persisting the final state.
            var unfinished = activeConversions.Values.Concat(activeCleanups.Values).Cast<Task>().ToArray();
            if (unfinished.Length > 0) await Task.WhenAll(unfinished).ConfigureAwait(false);
        }
        finally
        {
            var leftovers = activeConversions.Values.Concat(activeCleanups.Values).Cast<Task>().ToArray();
            if (leftovers.Length > 0)
            {
                try { await Task.WhenAll(leftovers).ConfigureAwait(false); } catch { }
            }
        }

        job = _store.GetJob(jobId)!;
        if (job.CancelRequested)
        {
            FinalizeCancelled(jobId);
            return BuildOutcome(_store.GetJob(jobId)!);
        }
        if (job.PauseRequested)
        {
            WorkerLog.Info(_paths, $"job {jobId} paused at a safe boundary");
            return BuildOutcome(job, paused: true);
        }

        var finalItems = _store.GetFileItems(jobId);
        var drained = finalItems.All(i => i.State is not (FileState.Queued or FileState.Encoding or FileState.Verifying or
            FileState.Committing or FileState.CleanupPending or FileState.Cleaning));
        var terminal = JobStateRules.DetermineTerminal(finalItems.Select(i => i.State).ToList(), false, drained);
        if (terminal is null)
        {
            // Something still needs attention (never silently declare success).
            return BuildOutcome(job, needsAttention: true);
        }
        job.Status = terminal.Value;
        job.FinishedAtUtcTicks = DateTime.UtcNow.Ticks;
        job.ReportDir = _paths.ReportDirFor(jobId);
        _store.UpdateJob(job);
        await ReportWriter.WriteAsync(_paths, _store, job).ConfigureAwait(false);
        WorkerLog.Info(_paths, $"job {jobId} finished: {job.Status}; converted={finalItems.Count(i => JobStateRules.IsConvertedSuccess(i.State))} cleaned={finalItems.Count(i => i.State == FileState.Cleaned)} failed={finalItems.Count(i => i.State == FileState.Failed)}");
        return BuildOutcome(_store.GetJob(jobId)!);
    }

    private static void RetireCompleted(Dictionary<long, Task> active)
    {
        foreach (var pair in active.Where(kv => kv.Value.IsCompleted).ToList())
        {
            active.Remove(pair.Key);
            try { pair.Value.GetAwaiter().GetResult(); } catch { /* the safe wrappers already logged */ }
        }
    }

    /// <summary>Task.Run entry for a claimed conversion file. Never lets an exception leak unobserved.</summary>
    private async Task ProcessQueuedFileSafeAsync(JobRecord job, FileRecord item)
    {
        try
        {
            // Cancellation uses the persisted job flags at the scheduler boundary; an in-flight
            // file always reaches its safe boundary instead of being aborted mid-rename.
            await ProcessQueuedFileAsync(job, item, CancellationToken.None).ConfigureAwait(false);
        }
        catch (Exception ex)
        {
            WorkerLog.Error(_paths, $"job {job.Id} file {item.RelativePath} unexpected error: {ex}");
            try
            {
                var current = _store.GetFileItem(item.Id);
                if (current is not null && current.State is FileState.Queued or FileState.Encoding or FileState.Verifying)
                {
                    current.State = FileState.Failed;
                    current.ErrorCode = ErrorCodes.EncodeFailed;
                    current.ErrorMessage = $"unexpected worker error; source retained: {Truncate(ex.Message, 500)}";
                    Save(current);
                }
            }
            catch (Exception inner)
            {
                WorkerLog.Error(_paths, $"job {job.Id} could not persist failure for {item.RelativePath}: {inner.Message}");
            }
        }
    }

    /// <summary>Task.Run entry for a cleanup queue item. Never lets an exception leak unobserved.</summary>
    private async Task CleanupSafeAsync(JobRecord job, FileRecord item)
    {
        try
        {
            await CleanupAsync(job, item, CancellationToken.None).ConfigureAwait(false);
        }
        catch (Exception ex)
        {
            WorkerLog.Error(_paths, $"job {job.Id} cleanup {item.RelativePath} unexpected error: {ex}");
            try
            {
                var current = _store.GetFileItem(item.Id);
                if (current is not null && current.State == FileState.CleanupPending)
                {
                    current.State = FileState.CleanupFailed;
                    current.ErrorCode = ErrorCodes.CleanupFailed;
                    current.ErrorMessage = $"unexpected cleanup error; source retained: {Truncate(ex.Message, 400)}";
                    Save(current);
                }
                // If state was already Cleaning, its persisted journal lets recovery decide
                // forward/rollback; the terminal check below will not silently declare success.
            }
            catch (Exception inner)
            {
                WorkerLog.Error(_paths, $"job {job.Id} could not persist cleanup failure for {item.RelativePath}: {inner.Message}");
            }
        }
    }

    private RunOutcome BuildOutcome(JobRecord job, bool paused = false, bool needsAttention = false)
    {
        var counts = _store.GetCounts(job.Id);
        return new RunOutcome
        {
            Status = job.Status,
            Paused = paused,
            Cancelled = job.Status == JobStatus.Cancelled,
            NeedsAttention = needsAttention,
            Converted = counts.Converted,
            Cleaned = counts.Cleaned,
            Failed = counts.Failed,
            Skipped = counts.Skipped,
            ReleasedBytes = counts.ReleasedBytes,
            ReportJsonPath = job.ReportDir is null ? null : Path.Combine(job.ReportDir, "manifest.json"),
        };
    }

    // ---------------------------------------------------------------- single file F0..F7

    private async Task ProcessQueuedFileAsync(JobRecord job, FileRecord item, CancellationToken ct)
    {
        // F0 — re-verify source snapshot and conflicts.
        if (!File.Exists(item.OriginalPath))
        {
            MarkFailed(item, ErrorCodes.SourceMissing, "源文件已丢失；原件不在，未处理");
            return;
        }
        var info = new FileInfo(item.OriginalPath);
        if (info.Length != item.SourceSize || info.LastWriteTimeUtc.Ticks != item.SourceMtimeUtcTicks)
        {
            MarkFailed(item, ErrorCodes.SourceChanged, "源文件大小或修改时间与扫描快照不一致；原件保留，未转换");
            return;
        }
        var conflict = CheckConflict(item);
        if (conflict is not null)
        {
            MarkSkipped(item, conflict.Value.Code, conflict.Value.Message);
            return;
        }
        if (item.SourceQuality is null || item.EffectiveQuality is null)
        {
            MarkFailed(item, ErrorCodes.Unsupported, "缺少源质量档位或有效参数快照；无法安全转换");
            return;
        }
        if (_tools.Ffmpeg is null || _tools.Ffprobe is null || _tools.Cwebp is null || _tools.Exiftool is null || _ffprobe is null || _exiftool is null)
        {
            MarkFailed(item, ErrorCodes.ToolMissing, "所需外部工具缺失；预检未通过，原件保留");
            return;
        }

        item.State = FileState.Encoding;
        item.ErrorCode = null;
        item.ErrorMessage = null;
        Save(item);

        // F1 — metadata baseline and whole-file digest.
        string requiredFieldsJson;
        try
        {
            var digest = FileDigest.ComputeMd5(item.OriginalPath);
            item.SourceDigest = digest;
            if (job.Mode == MediaMode.Image)
            {
                var json = await _exiftool.ReadImageMetadataJsonAsync(item.OriginalPath, ct).ConfigureAwait(false);
                item.MetadataBaselineJson = json;
                requiredFieldsJson = MediaSlimJson.ToJson(ImageMetadataComparer.RequiredFieldKeys(json));
            }
            else
            {
                var probe = await _ffprobe.ProbeVideoAsync(item.OriginalPath, ct).ConfigureAwait(false);
                item.MetadataBaselineJson = MediaSlimJson.ToJson(probe);
                requiredFieldsJson = MediaSlimJson.ToJson(VideoRequiredFields(probe));
            }
            Save(item);
        }
        catch (OperationCanceledException) { throw; }
        catch (Exception ex)
        {
            MarkFailed(item, ErrorCodes.MetadataReadFailed, $"无法读取源文件元数据或摘要；原件保留: {Truncate(ex.Message, 400)}");
            return;
        }

        if (job.Mode == MediaMode.Image)
        {
            var unsupported = ImageMetadataComparer.FindFieldsUnsupportedByWebp(item.MetadataBaselineJson!);
            if (unsupported.Count > 0)
            {
                MarkSkipped(item, ErrorCodes.MetadataUnsupported,
                    $"WebP 容器无法保留这些元数据字段，已在编码前跳过；原件保留: {string.Join(", ", unsupported.Take(12))}");
                return;
            }
        }

        // F1b — optional source feature extraction. Failure never blocks conversion.
        if (job.Preset.ExtractSourceFeatures)
        {
            try
            {
                var feature = await _features.ExtractSourceForConversionAsync(job.RootPath, item, ct).ConfigureAwait(false);
                if (!feature.Ok)
                    SetExtra(item, "featureError", feature.Error ?? "feature extraction failed");
            }
            catch (OperationCanceledException) { throw; }
            catch (Exception ex)
            {
                SetExtra(item, "featureError", $"FEATURE_FAILED: {Truncate(ex.Message, 400)}");
            }
        }

        // F2 — create a unique temporary output in the same directory.
        var tempPath = PathPolicy.CreateTempPath(item.OriginalPath);
        try
        {
            await using var fs = new FileStream(tempPath, FileMode.CreateNew, FileAccess.Write, FileShare.None);
            await fs.WriteAsync(new byte[] { 0 }, ct).ConfigureAwait(false);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            MarkFailed(item, ErrorCodes.EncodeFailed, $"无法在源目录创建临时输出；原件保留: {Truncate(ex.Message, 300)}");
            return;
        }
        // Persist the temp path so crash recovery can delete an orphan after Encoding/Verifying.
        SetExtra(item, "tempPath", tempPath);
        Save(item);

        // F3 — encode into the temporary file only.
        var effective = item.EffectiveQuality!;
        var attemptStarted = DateTime.UtcNow.Ticks;
        ToolCommand command;
        IReadOnlyList<string> args;
        string encoder;
        int actualQuality;
        ProcessResult result;
        try
        {
            if (job.Mode == MediaMode.Image)
            {
                command = _tools.Cwebp;
                args = ImageEncoder.BuildArgs(item.OriginalPath, tempPath, effective.Effective, job.Preset.ImageMethod);
                encoder = "cwebp";
                actualQuality = effective.Effective;
                result = await ProcessRunner.RunAsync(command, args, TimeSpan.FromMinutes(15), ct).ConfigureAwait(false);
            }
            else
            {
                var sourceProbe = MediaSlimJson.FromJson<VideoProbe>(item.MetadataBaselineJson)
                                  ?? throw new InvalidOperationException("video baseline probe missing");
                var plan = VideoEncoder.Build(item.OriginalPath, tempPath, sourceProbe, effective.Effective, job.Preset.VideoPreset);
                command = _tools.Ffmpeg;
                args = plan.Args;
                encoder = plan.Encoder;
                actualQuality = effective.Effective;
                result = await ProcessRunner.RunAsync(command, args, TimeSpan.FromHours(6), ct).ConfigureAwait(false);
            }
        }
        catch (OperationCanceledException) { throw; }
        catch (Exception ex)
        {
            TryDelete(tempPath);
            MarkFailed(item, ErrorCodes.EncodeFailed, $"编码器启动失败；原件保留: {Truncate(ex.Message, 400)}");
            return;
        }

        var tempInfo = new FileInfo(tempPath);
        var tempSize = tempInfo.Exists ? tempInfo.Length : 0;
        _store.AddAttempt(new AttemptRecord
        {
            FileItemId = item.Id,
            StartedAtUtcTicks = attemptStarted,
            FinishedAtUtcTicks = DateTime.UtcNow.Ticks,
            ExitCode = result.ExitCode,
            Encoder = encoder,
            ActualArgsJson = MediaSlimJson.ToJson(args),
            StderrTail = result.Tail(4000),
            ActualQuality = actualQuality,
            OutputSize = tempSize,
        });
        if (!result.Success || !tempInfo.Exists || tempSize <= 0)
        {
            TryDelete(tempPath);
            MarkFailed(item, ErrorCodes.EncodeFailed, $"编码失败；原件保留，临时输出已清理: {Truncate(result.StdErr.Trim(), 500)}");
            return;
        }

        // F4 — verification of the temporary output only.
        item.State = FileState.Verifying;
        Save(item);
        var tempMd5 = FileDigest.ComputeMd5(tempPath);
        try
        {
            var decode = await DecodeVerifier.VerifyAsync(_tools.Ffmpeg, tempPath, ct).ConfigureAwait(false);
            if (!decode.Ok)
            {
                TryDelete(tempPath);
                MarkFailed(item, ErrorCodes.DecodeFailed, $"输出解码校验失败；原件保留，临时输出已清理: {decode.Error}");
                return;
            }

            MetadataComparisonResult comparison;
            var technicalErrors = new List<string>();
            MetadataCheckRecord check;
            if (job.Mode == MediaMode.Image)
            {
                var outputJson = await _exiftool.ReadImageMetadataJsonAsync(tempPath, ct).ConfigureAwait(false);
                comparison = ImageMetadataComparer.Compare(item.MetadataBaselineJson!, outputJson);
                check = new MetadataCheckRecord
                {
                    FileItemId = item.Id,
                    RequiredFieldsJson = requiredFieldsJson,
                    MissingFieldsJson = MediaSlimJson.ToJson(comparison.MissingFields),
                    ChangedFieldsJson = MediaSlimJson.ToJson(comparison.ChangedFields),
                    Passed = comparison.Passed,
                    SourceDigest = item.SourceDigest,
                    OutputDigest = tempMd5,
                    CheckedAtUtcTicks = DateTime.UtcNow.Ticks,
                };
                _store.SaveMetadataCheck(check);
                if (!comparison.Passed)
                {
                    TryDelete(tempPath);
                    MarkMetadataFailed(item, comparison.MissingFields, comparison.ChangedFields);
                    return;
                }
                if (!ImageHeaderReader.TryReadHeader(item.OriginalPath, out var srcHeader) ||
                    !ImageHeaderReader.TryReadHeader(tempPath, out var outHeader))
                    technicalErrors.Add("无法读取源或输出的图像头");
                else
                {
                    if (outHeader.Width != srcHeader.Width || outHeader.Height != srcHeader.Height)
                        technicalErrors.Add($"图像尺寸改变: {srcHeader.Width}x{srcHeader.Height} -> {outHeader.Width}x{outHeader.Height}（禁止缩放）");
                    if (srcHeader.HasAlpha && !outHeader.HasAlpha)
                        technicalErrors.Add("透明通道丢失");
                    if (outHeader.IsHdr) technicalErrors.Add("输出意外变成 HDR/高位深");
                }
            }
            else
            {
                var sourceProbe = MediaSlimJson.FromJson<VideoProbe>(item.MetadataBaselineJson)
                                  ?? throw new InvalidOperationException("video baseline probe could not be deserialized");
                var outputProbe = await _ffprobe.ProbeVideoAsync(tempPath, ct).ConfigureAwait(false);
                comparison = VideoMetadataComparer.Compare(sourceProbe, outputProbe);
                check = new MetadataCheckRecord
                {
                    FileItemId = item.Id,
                    RequiredFieldsJson = requiredFieldsJson,
                    MissingFieldsJson = MediaSlimJson.ToJson(comparison.MissingFields),
                    ChangedFieldsJson = MediaSlimJson.ToJson(comparison.ChangedFields),
                    Passed = comparison.Passed,
                    SourceDigest = item.SourceDigest,
                    OutputDigest = tempMd5,
                    CheckedAtUtcTicks = DateTime.UtcNow.Ticks,
                };
                _store.SaveMetadataCheck(check);
                var ov = outputProbe.PrimaryVideo;
                if (ov is null) technicalErrors.Add("输出没有视频流");
                else
                {
                    if (!ov.CodecName.Equals("hevc", StringComparison.OrdinalIgnoreCase))
                        technicalErrors.Add($"输出编码不是 HEVC: {ov.CodecName}");
                    if (!ov.CodecTag.Equals("hvc1", StringComparison.OrdinalIgnoreCase))
                        technicalErrors.Add($"HEVC 标记不是 hvc1: {ov.CodecTag}");
                    if (!outputProbe.FormatName.Contains("mp4", StringComparison.OrdinalIgnoreCase))
                        technicalErrors.Add($"输出容器不是 MP4: {outputProbe.FormatName}");
                    if (ov.IsHdr != sourceProbe.PrimaryVideo!.IsHdr)
                        technicalErrors.Add("HDR/SDR 属性与源不一致");
                    if (ov.IsHdr && ov.BitDepth < 10)
                        technicalErrors.Add("HDR 输出不是 10-bit");
                    if (!sourceProbe.PrimaryVideo.IsHdr && ov.BitDepth > 8)
                        technicalErrors.Add("SDR 输出了高位深");
                    if (!Mp4Inspector.IsFastStart(tempPath))
                        technicalErrors.Add("MP4 faststart 检查失败（moov 不在 mdat 之前）");
                }
                if (!comparison.Passed)
                {
                    TryDelete(tempPath);
                    MarkMetadataFailed(item, comparison.MissingFields, comparison.ChangedFields);
                    return;
                }
            }
            if (technicalErrors.Count > 0)
            {
                TryDelete(tempPath);
                MarkFailed(item, ErrorCodes.VerifyFailed, $"输出技术校验失败；原件保留，未提交: {string.Join("; ", technicalErrors)}");
                return;
            }

            // Verify that the actual encoder argument equals this file's effective quality/CRF.
            var paramFlag = job.Mode == MediaMode.Image ? "-q" : "-crf";
            var actualParam = TryExtractParam(args, paramFlag);
            if (actualParam is null || actualParam.Value != effective.Effective)
            {
                TryDelete(tempPath);
                MarkFailed(item, ErrorCodes.ActualParamsMismatch,
                    $"本次编码实际参数 {actualParam?.ToString() ?? "missing"} 不等于有效参数 {effective.Effective}；原件保留，未提交");
                return;
            }

            var saving = QualityPolicy.SavingRatio(item.SourceSize, tempSize);
            var threshold = QualityPolicy.LowGainThreshold(job.Mode);
            item.OutputSize = tempSize;
            item.OutputDigest = tempMd5;
            item.VerifyResultJson = MediaSlimJson.ToJson(new
            {
                passed = true,
                decoded = true,
                metadata = comparison.Passed,
                actualParam,
                effectiveParam = effective.Effective,
                baseline = effective.Baseline,
                tier = effective.Tier,
                adaptive = effective.AdaptiveEnabled,
                sourceSize = item.SourceSize,
                outputSize = tempSize,
                savingRatio = saving,
                lowGainThreshold = threshold,
                technicalErrors = Array.Empty<string>(),
            });
            if (!QualityPolicy.MeetsLowGainThreshold(job.Mode, item.SourceSize, tempSize))
            {
                TryDelete(tempPath);
                item.State = FileState.Skipped;
                item.ErrorCode = ErrorCodes.LowGain;
                item.ErrorMessage =
                    $"低收益：实际节省 {saving:P1} 低于门槛 {threshold:P0}，未提交、未删除临时之外的内容；原件保留（有效参数保持 {effective.Effective}）";
                item.OutputSize = null;
                item.OutputDigest = null;
                Save(item);
                return;
            }
            Save(item);
        }
        catch (OperationCanceledException) { throw; }
        catch (Exception ex)
        {
            TryDelete(tempPath);
            MarkFailed(item, ErrorCodes.VerifyFailed, $"输出校验异常；原件保留，临时输出已清理: {Truncate(ex.Message, 400)}");
            return;
        }

        // F5 — durable intent, re-check source, then rename. The target is never overwritten.
        var outputPaths = PathPolicy.GetOutputPaths(item.OriginalPath, job.Mode);
        if (!PathPolicy.PathsEqual(outputPaths.FinalOutputPath, item.FinalOutputPath) ||
            !PathPolicy.PathsEqual(outputPaths.CleanupTargetPath, item.CleanupTargetPath) ||
            !string.Equals(outputPaths.BackupPath ?? "", item.BackupPath ?? "", StringComparison.OrdinalIgnoreCase))
        {
            TryDelete(tempPath);
            MarkFailed(item, ErrorCodes.VerifyFailed, "路径角色与命名规则不一致；原件保留，未提交");
            return;
        }
        var journal = new JournalRecord
        {
            FileItemId = item.Id,
            JobId = job.Id,
            State = JournalRecord.F5Intent,
            OriginalPath = item.OriginalPath,
            BackupPath = item.BackupPath,
            TempPath = tempPath,
            FinalOutputPath = item.FinalOutputPath,
            CleanupTargetPath = item.CleanupTargetPath,
            ExpectedSourceSize = item.SourceSize,
            ExpectedSourceMtimeUtcTicks = item.SourceMtimeUtcTicks,
            ExpectedSourceDigest = item.SourceDigest!,
            ExpectedOutputSize = item.OutputSize!.Value,
            ExpectedOutputDigest = item.OutputDigest!,
            EffectiveParam = effective.Effective,
            UpdatedAtUtcTicks = DateTime.UtcNow.Ticks,
        };
        _store.UpsertJournal(journal);
        if (!FileDigest.MatchesSnapshot(item.OriginalPath, item.SourceSize, item.SourceMtimeUtcTicks, item.SourceDigest!))
        {
            _store.DeleteJournal(item.Id);
            TryDelete(tempPath);
            MarkFailed(item, ErrorCodes.SourceChanged, "提交前复验发现源文件已改变；不替换、不清理，原件保留");
            return;
        }

        var movedToBackup = false;
        var movedTemp = false;
        try
        {
            if (item.BackupPath is not null)
            {
                if (File.Exists(item.BackupPath)) throw new IOException("backup already exists (ORIG_EXISTS)");
                if (File.Exists(item.OriginalPath)) File.Move(item.OriginalPath, item.BackupPath, overwrite: false);
                movedToBackup = true;
                File.Move(tempPath, item.OriginalPath, overwrite: false);
                movedTemp = true;
            }
            else
            {
                if (File.Exists(item.FinalOutputPath)) throw new IOException("target already exists (TARGET_EXISTS)");
                File.Move(tempPath, item.FinalOutputPath, overwrite: false);
                movedTemp = true;
            }
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            var rolledBack = RollbackF5(item, tempPath, tempSize, tempMd5, movedToBackup, movedTemp);
            if (rolledBack)
            {
                _store.DeleteJournal(item.Id);
                MarkFailed(item, ErrorCodes.CommitFailed, $"文件替换失败，已回滚到 F5 前；原件保留: {Truncate(ex.Message, 300)}");
            }
            else
            {
                MarkFailed(item, ErrorCodes.CommitUnknown, "文件替换失败且无法确认回滚；原件状态不确定，未清理，请人工检查");
            }
            return;
        }

        // F5 completed. Persist the post-rename state before F6.
        journal.State = JournalRecord.F5Renamed;
        journal.UpdatedAtUtcTicks = DateTime.UtcNow.Ticks;
        _store.UpsertJournal(journal);
        SetExtra(item, "tempPath", null);
        item.State = FileState.Committing;
        Save(item);

        // Best-effort file-system mtime inheritance (not a hard gate).
        var mtimeRestored = false;
        try
        {
            File.SetLastWriteTimeUtc(item.FinalOutputPath, new DateTime(item.SourceMtimeUtcTicks, DateTimeKind.Utc));
            mtimeRestored = File.GetLastWriteTimeUtc(item.FinalOutputPath).Ticks == item.SourceMtimeUtcTicks;
        }
        catch { }
        SetExtra(item, "mtimeRestored", mtimeRestored);

        // F6 — the only success commit point. Persists COMMITTED, lineage and metadata check
        // record in one task-database transaction and removes the in-flight journal.
        item.LineageId = Guid.NewGuid().ToString("N");
        item.State = FileState.Committed;
        item.ErrorCode = null;
        item.ErrorMessage = null;
        item.ReleasedBytes = null;
        try
        {
            _store.CommitSuccess(item, _store.GetMetadataCheck(item.Id));
        }
        catch (Exception ex)
        {
            // The COMMITTING state and journal remain; recovery will decide forward/rollback.
            WorkerLog.Error(_paths, $"job {job.Id} F6 commit failed for {item.RelativePath}: {ex}");
            return;
        }

        // Lineage propagation into the feature database is derived data and idempotent.
        try { _features.SyncAfterCommit(job, item); }
        catch (Exception ex) { WorkerLog.Warn(_paths, $"feature lineage sync after F6 failed for {item.RelativePath}: {ex.Message}"); }

        // F7 — schedule cleanup only after the F6 transaction returned success.
        if (job.CleanupMode != CleanupMode.KeepSource)
        {
            item.State = FileState.CleanupPending;
            Save(item);
        }
    }

    private static bool RollbackF5(FileRecord item, string tempPath, long tempSize, string tempMd5,
        bool movedToBackup, bool movedTemp)
    {
        try
        {
            if (movedTemp)
            {
                var outputAt = item.BackupPath is not null ? item.OriginalPath : item.FinalOutputPath;
                if (!File.Exists(outputAt) || !FileDigest.MatchesFile(outputAt, tempSize, tempMd5)) return false;
                File.Delete(outputAt);
            }
            if (movedToBackup)
            {
                if (item.BackupPath is null || !File.Exists(item.BackupPath)) return false;
                if (File.Exists(item.OriginalPath)) return false;
                File.Move(item.BackupPath, item.OriginalPath, overwrite: false);
            }
            if (File.Exists(tempPath)) File.Delete(tempPath);
            return true;
        }
        catch
        {
            return false;
        }
    }

    // ---------------------------------------------------------------- F8 cleanup

    private async Task CleanupAsync(JobRecord job, FileRecord item, CancellationToken ct)
    {
        job = _store.GetJob(job.Id)!;
        if (job.PauseRequested || job.CancelRequested) return;
        if (job.CleanupMode == CleanupMode.KeepSource || item.State != FileState.CleanupPending) return;

        // F8 pre-delete re-verification. Never rely on the current file at originalPath alone.
        var expectedPaths = PathPolicy.GetOutputPaths(item.OriginalPath, job.Mode);
        var metadataCheck = _store.GetMetadataCheck(item.Id);
        var lineageOk = !string.IsNullOrWhiteSpace(item.LineageId);
        var verifyOk = lineageOk && metadataCheck is { Passed: true } &&
                       item.OutputSize is > 0 && !string.IsNullOrWhiteSpace(item.OutputDigest) &&
                       FileDigest.MatchesFile(item.FinalOutputPath, item.OutputSize.Value, item.OutputDigest!) &&
                       File.Exists(item.CleanupTargetPath) &&
                       PathPolicy.PathsEqual(item.CleanupTargetPath, expectedPaths.CleanupTargetPath) &&
                       !PathPolicy.PathsEqual(item.CleanupTargetPath, item.FinalOutputPath) &&
                       FileDigest.MatchesFile(item.CleanupTargetPath, item.SourceSize, item.SourceDigest ?? "");
        if (!verifyOk)
        {
            item.State = FileState.CleanupFailed;
            item.ErrorCode = ErrorCodes.CleanupVerificationFailed;
            item.ErrorMessage = "F8 复核失败：输出、元数据或源快照不匹配；不删除，原件保留，输出仍在";
            Save(item);
            return;
        }

        var intent = new JournalRecord
        {
            FileItemId = item.Id,
            JobId = job.Id,
            State = JournalRecord.CleaningIntent,
            OriginalPath = item.OriginalPath,
            BackupPath = item.BackupPath,
            TempPath = item.FinalOutputPath, // no temp exists at this point; placeholder only
            FinalOutputPath = item.FinalOutputPath,
            CleanupTargetPath = item.CleanupTargetPath,
            ExpectedSourceSize = item.SourceSize,
            ExpectedSourceMtimeUtcTicks = item.SourceMtimeUtcTicks,
            ExpectedSourceDigest = item.SourceDigest!,
            ExpectedOutputSize = item.OutputSize!.Value,
            ExpectedOutputDigest = item.OutputDigest!,
            EffectiveParam = item.EffectiveQuality!.Effective,
            UpdatedAtUtcTicks = DateTime.UtcNow.Ticks,
        };
        _store.UpsertJournal(intent);
        item.State = FileState.Cleaning;
        Save(item);

        try
        {
            File.Delete(item.CleanupTargetPath);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            item.State = FileState.CleanupFailed;
            item.ErrorCode = ErrorCodes.CleanupFailed;
            var readOnlyHint = IsReadOnlyFile(item.CleanupTargetPath) ? "（目标带只读属性，需先清除）" : "";
            item.ErrorMessage = $"删除源文件失败{readOnlyHint}；原件保留，输出仍在: {Truncate(ex.Message, 300)}";
            Save(item);
            _store.DeleteJournal(item.Id);
            return;
        }
        if (File.Exists(item.CleanupTargetPath))
        {
            item.State = FileState.CleanupFailed;
            item.ErrorCode = ErrorCodes.CleanupFailed;
            item.ErrorMessage = "删除源文件后目标仍然存在；原件保留，输出仍在";
            Save(item);
            _store.DeleteJournal(item.Id);
            return;
        }

        item.State = FileState.Cleaned;
        item.ReleasedBytes = item.SourceSize;
        item.ErrorCode = null;
        item.ErrorMessage = null;
        Save(item);
        _store.DeleteJournal(item.Id);
        try { _features.SyncAfterCleanup(job, item); }
        catch (Exception ex) { WorkerLog.Warn(_paths, $"feature cleanup state sync failed for {item.RelativePath}: {ex.Message}"); }
        await Task.CompletedTask;
    }

    private void FinalizeCancelled(string jobId)
    {
        var job = _store.GetJob(jobId)!;
        var items = _store.GetFileItems(jobId);
        foreach (var item in items)
        {
            if (item.State == FileState.Queued)
            {
                item.State = FileState.Cancelled;
                item.ErrorCode = ErrorCodes.Canceled;
                item.ErrorMessage = "取消时尚未开始；未处理，原件保留";
                Save(item);
            }
            // CANCELLED conversion success (Committed/KEEP_SOURCE) and pending cleanup remain
            // as their actual safe states. Pending cleanup is not executed after cancel.
        }
        job.Status = JobStatus.Cancelled;
        job.FinishedAtUtcTicks = DateTime.UtcNow.Ticks;
        job.ReportDir = _paths.ReportDirFor(jobId);
        _store.UpdateJob(job);
        try { ReportWriter.WriteAsync(_paths, _store, job).GetAwaiter().GetResult(); }
        catch (Exception ex) { WorkerLog.Warn(_paths, $"report for cancelled job {jobId} failed: {ex.Message}"); }
    }

    // ---------------------------------------------------------------- helpers

    private void Save(FileRecord item)
    {
        item.UpdatedAtUtcTicks = DateTime.UtcNow.Ticks;
        _store.UpdateFileItem(item);
    }

    private void MarkFailed(FileRecord item, string code, string message)
    {
        item.State = FileState.Failed;
        item.ErrorCode = code;
        item.ErrorMessage = message;
        Save(item);
    }

    private void MarkSkipped(FileRecord item, string code, string message)
    {
        item.State = FileState.Skipped;
        item.ErrorCode = code;
        item.ErrorMessage = message;
        Save(item);
    }

    private void MarkMetadataFailed(FileRecord item, IReadOnlyList<string> missing, IReadOnlyList<string> changed)
    {
        MarkFailed(item, ErrorCodes.MetadataMismatch,
            $"元数据校验失败；不提交、不清理，原件保留。缺失字段: [{string.Join(", ", missing.Take(12))}]" +
            $"{(missing.Count > 12 ? $" 等 {missing.Count} 个" : "")}；被改写字段: [{string.Join(", ", changed.Take(8))}]" +
            $"{(changed.Count > 8 ? $" 等 {changed.Count} 个" : "")}");
    }

    private static int? TryExtractParam(IReadOnlyList<string> args, string flag)
    {
        for (var i = 1; i < args.Count; i++)
            if (args[i] == flag && i + 1 < args.Count && int.TryParse(args[i + 1], NumberStyles.Integer, CultureInfo.InvariantCulture, out var v))
                return v;
        return null;
    }

    private static string VideoRequiredFields(VideoProbe probe) => MediaSlimJson.ToJson(new[]
    {
        "video.stream", "video.displayWidth", "video.displayHeight", "video.rotation", "video.frameRate",
        "video.colorPrimaries", "video.colorTransfer", "video.colorSpace", "video.colorRange",
        "video.masteringDisplayMetadata", "video.contentLightLevel", "audio.streams", "subtitle.streams",
        "chapters", "format.tags",
    });

    private static void TryDelete(string path)
    {
        try { if (File.Exists(path)) File.Delete(path); } catch { }
    }

    private static string Truncate(string s, int max) => s.Length <= max ? s : s[..max];

    private static void SetExtra(FileRecord item, string key, object? value)
    {
        JsonObject obj;
        try { obj = JsonNode.Parse(string.IsNullOrWhiteSpace(item.ExtraJson) ? "{}" : item.ExtraJson) as JsonObject ?? new JsonObject(); }
        catch { obj = new JsonObject(); }
        obj[key] = value is null ? null : JsonSerializer.SerializeToNode(value, MediaSlimJson.Options);
        item.ExtraJson = obj.ToJsonString();
    }

    private static string FormatBytes(long bytes) => bytes switch
    {
        < 1024 => $"{bytes} B",
        < 1024 * 1024 => $"{bytes / 1024.0:0.0} KiB",
        < 1024L * 1024 * 1024 => $"{bytes / 1048576.0:0.0} MiB",
        _ => $"{bytes / 1073741824.0:0.00} GiB",
    };

    // ---------------------------------------------------------------- retry cleanup

    /// <summary>
    /// Only an uncancelled PARTIAL task may retry cleanup. Only CLEANUP_FAILED items are
    /// re-queued; no re-encode happens. F8 re-verifies every precondition.
    /// </summary>
    public async Task<RunOutcome> RetryCleanupAsync(string jobId, CancellationToken ct = default)
    {
        var job = _store.GetJob(jobId) ?? throw new InvalidOperationException($"job not found: {jobId}");
        if (job.Status != JobStatus.Partial || job.CleanupMode == CleanupMode.KeepSource)
            throw new InvalidOperationException("cleanup retry is only allowed for an uncancelled PARTIAL task that uses a cleanup policy");
        var failed = _store.GetFileItems(jobId, FileState.CleanupFailed);
        if (failed.Count == 0) return BuildOutcome(job);
        foreach (var f in failed)
        {
            f.State = FileState.CleanupPending;
            f.ErrorCode = null;
            f.ErrorMessage = null;
            Save(f);
        }
        job.Status = JobStatus.Cleaning;
        job.FinishedAtUtcTicks = null;
        job.ErrorMessage = null;
        _store.UpdateJob(job);
        return await RunAsync(jobId, ct).ConfigureAwait(false);
    }
}
