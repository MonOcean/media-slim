using System.Globalization;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using MediaSlim.Core;
using MediaSlim.Data;
using MediaSlim.Worker;
using MediaSlim.Worker.Features;
using MediaSlim.Worker.Jobs;
using MediaSlim.Worker.Scanning;
using MediaSlim.Worker.Tools;

Console.OutputEncoding = new UTF8Encoding(false);

var exit = await Cli.RunAsync(args);
return exit;

internal sealed class CliArgs
{
    public List<string> Positional { get; } = [];
    public Dictionary<string, List<string>> Options { get; } = new(StringComparer.OrdinalIgnoreCase);

    private static readonly HashSet<string> Flags = new(StringComparer.OrdinalIgnoreCase)
    {
        "json", "help", "quiet", "list",
    };

    public static CliArgs Parse(string[] args)
    {
        var result = new CliArgs();
        for (var i = 0; i < args.Length; i++)
        {
            var a = args[i];
            if (a is "-h" or "--help") { result.Options["help"] = ["true"]; continue; }
            if (!a.StartsWith("--", StringComparison.Ordinal))
            {
                result.Positional.Add(a);
                continue;
            }
            var name = a[2..];
            string? value = null;
            var eq = name.IndexOf('=');
            if (eq >= 0) { value = name[(eq + 1)..]; name = name[..eq]; }
            if (value is null && !Flags.Contains(name) && i + 1 < args.Length && !args[i + 1].StartsWith("--", StringComparison.Ordinal))
            {
                value = args[++i];
            }
            value ??= "true";
            if (!result.Options.TryGetValue(name, out var list)) result.Options[name] = list = [];
            list.Add(value);
        }
        return result;
    }

    public bool Flag(string name) => Options.ContainsKey(name);
    public string? One(string name) => Options.TryGetValue(name, out var list) ? list[^1] : null;
    public string? One(params string[] names)
    {
        foreach (var n in names) { var v = One(n); if (v is not null) return v; }
        return null;
    }
    public int? Int(string name) => int.TryParse(One(name), NumberStyles.Integer, CultureInfo.InvariantCulture, out var v) ? v : null;
    public double? Double(string name) => double.TryParse(One(name), NumberStyles.Float, CultureInfo.InvariantCulture, out var v) ? v : null;
    public bool Bool(string name, bool defaultValue)
    {
        var s = One(name);
        if (s is null) return defaultValue;
        return s.ToLowerInvariant() switch { "true" or "1" or "yes" or "on" => true, "false" or "0" or "no" or "off" => false, _ => defaultValue };
    }
}

internal static class Cli
{
    private const string Usage = """
        MediaSlim worker / CLI

        用法:
          tools [--self-test] [--json]
          scan <root> --mode image|video [--preset recommended|high|smaller] [--baseline N] [--adaptive true|false] [--json]
          prepare <root> --mode image|video [--cleanup after|oncommit|keep] [选项] [--json]
          run-job <jobId> [--json]
          run-jobs <jobId>... [--parallel N] [--json]   多个任务并行（各自 F0–F8 安全链路不变）
          convert <root> --mode image|video [--cleanup after|oncommit|keep] [选项] [--json]
          resume <jobId> | pause <jobId> | cancel <jobId> | retry-cleanup <jobId>
          jobs [--json] | status <jobId> [--json] | show <jobId> [--json] | items <jobId> [--json]
          recover [jobId]
          report <jobId> [--out <dir>]
          extract <root> --mode image|video|both [--json]
          duplicates <root> [--threshold 8] [--duration-tolerance 0.1] [--out <path>] [--json]

        选项:
          --baseline N / --quality N (图片) / --crf N (视频)   覆盖基线参数
          --adaptive true|false     源质量自适应（默认开启）
          --extract true|false      转换时顺带提取源文件特征（默认开启）
          --preset recommended|high|smaller
          --cleanup after|oncommit|keep   after=转换结束后统一清理(默认), keep=只转换并保留源文件
          --concurrency N           单任务内并发处理文件数（1–16，CLI/UI 默认 2）
          --parallel N              run-jobs 同时运行的任务数（1–16，默认 2）
          --data-dir <dir>           本地任务库/日志/报告目录（默认 %LOCALAPPDATA%\MediaSlim）
          --json                    机器可读输出

        退出码: 0 已完成；1 部分完成/失败；2 用法错误；3 已取消或预检被阻止；4 预检失败；5 运行错误
        """;

    public static async Task<int> RunAsync(string[] rawArgs)
    {
        var cli = CliArgs.Parse(rawArgs);
        if (rawArgs.Length == 0 || cli.Flag("help"))
        {
            Console.WriteLine(Usage);
            return 0;
        }
        var command = cli.Positional[0].ToLowerInvariant();
        var rest = cli.Positional.Skip(1).ToList();
        try
        {
            var paths = AppPaths.Resolve(cli.One("data-dir"));
            if (paths.FallbackNotice is not null)
                Console.Error.WriteLine("警告：" + paths.FallbackNotice.Replace("\n", " "));
            using var store = new JobStore(paths.JobsDbPath);
            var tools = Toolchain.Discover();
            var runner = new JobRunner(paths, store, tools);
            switch (command)
            {
                case "version":
                    Console.WriteLine("MediaSlim 0.2.2 (quality-policy-v1)");
                    return 0;
                case "tools":
                    return await ToolsAsync(tools, cli.Flag("json"), cli.Flag("self-test"));
                case "scan":
                    return await ScanAsync(cli, rest, store);
                case "prepare":
                    return await PrepareAsync(runner, store, cli, rest);
                case "convert":
                    return await ConvertAsync(runner, store, cli, rest);
                case "run-job":
                    return await RunJobAsync(runner, store, paths, cli, rest);
                case "run-jobs":
                    return await RunJobsAsync(paths, tools, cli, rest);
                case "resume":
                    return await ResumeAsync(runner, store, cli, rest);
                case "pause":
                    RequireId(rest, "pause");
                    store.SetPauseRequested(rest[0], true);
                    Console.WriteLine($"已请求暂停 {rest[0]}：worker 会在当前文件的安全边界暂停，不会提交半成品。");
                    return 0;
                case "cancel":
                    RequireId(rest, "cancel");
                    store.SetCancelRequested(rest[0], true);
                    Console.WriteLine($"已请求取消 {rest[0]}：不再开始新文件/新清理；在途文件到安全边界记录实际结果。");
                    return 0;
                case "retry-cleanup":
                    RequireId(rest, "retry-cleanup");
                    var retry = await runner.RetryCleanupAsync(rest[0]);
                    return PrintOutcome(retry, cli.Flag("json"));
                case "jobs":
                    return Jobs(store, cli.Flag("json"));
                case "status":
                    RequireId(rest, "status");
                    return Status(store, rest[0], cli.Flag("json"));
                case "show":
                    RequireId(rest, "show");
                    return Show(store, rest[0], cli.Flag("json"));
                case "items":
                    RequireId(rest, "items");
                    return Items(store, rest[0], cli.Flag("json"));
                case "recover":
                    return Recover(store, paths, rest.FirstOrDefault());
                case "report":
                    RequireId(rest, "report");
                    return await ReportAsync(paths, store, rest[0], cli.One("out"));
                case "extract":
                    return await ExtractAsync(paths, store, tools, cli, rest);
                case "duplicates":
                    return Duplicates(cli, rest);
                default:
                    Console.Error.WriteLine($"未知命令: {command}");
                    Console.WriteLine(Usage);
                    return 2;
            }
        }
        catch (UsageException ex)
        {
            Console.Error.WriteLine(ex.Message);
            Console.Error.WriteLine(Usage);
            return 2;
        }
        catch (OperationCanceledException)
        {
            Console.Error.WriteLine("已取消。");
            return 3;
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"错误: {ex.Message}");
            if (Environment.GetEnvironmentVariable("MEDIASLIM_DEBUG") == "1")
                Console.Error.WriteLine(ex);
            return 5;
        }
    }

    private static void RequireId(List<string> rest, string command)
    {
        if (rest.Count == 0) throw new UsageException($"{command} 需要 jobId。");
    }

    private static async Task<int> ToolsAsync(Toolchain tools, bool json, bool selfTest)
    {
        var versions = await tools.DescribeVersionsAsync();
        var failures = new List<string>();
        if (selfTest && tools.IsComplete)
        {
            failures.AddRange(await tools.ValidateAsync(MediaMode.Image));
            failures.AddRange(await tools.ValidateAsync(MediaMode.Video));
            failures = failures.Distinct().ToList();
        }
        if (json)
        {
            Console.WriteLine(MediaSlimJson.ToJson(new
            {
                detected = new { ffmpeg = tools.Ffmpeg?.ToString(), ffprobe = tools.Ffprobe?.ToString(), cwebp = tools.Cwebp?.ToString(), exiftool = tools.Exiftool?.ToString() },
                versions, selfTest = selfTest ? new { passed = failures.Count == 0, failures } : null,
            }, indented: true));
            return tools.IsComplete && failures.Count == 0 ? 0 : 4;
        }
        Console.WriteLine($"ffmpeg:   {tools.Ffmpeg?.FileName ?? "未找到"}  | {versions.GetValueOrDefault("ffmpeg", "")}");
        Console.WriteLine($"ffprobe:  {tools.Ffprobe?.FileName ?? "未找到"}  | {versions.GetValueOrDefault("ffprobe", "")}");
        Console.WriteLine($"cwebp:    {tools.Cwebp?.FileName ?? "未找到"}  | {versions.GetValueOrDefault("cwebp", "")}");
        Console.WriteLine($"exiftool: {tools.Exiftool?.FileName ?? "未找到"}  | {versions.GetValueOrDefault("exiftool", "")}");
        if (selfTest)
        {
            if (failures.Count == 0) Console.WriteLine("能力自检通过：cwebp 保留 EXIF/XMP，ffmpeg 10-bit HDR HEVC 编码/解码正常。");
            else foreach (var failure in failures) Console.WriteLine("能力自检失败: " + failure);
        }
        Console.WriteLine(tools.IsComplete ? "工具齐全。" : "有工具缺失；可设置 MEDIASLIM_TOOL_DIR 或具体 MEDIASLIM_* 环境变量。");
        return tools.IsComplete && failures.Count == 0 ? 0 : 4;
    }

    private static (QualityPresetSnapshot Preset, MediaMode Mode, CleanupMode Cleanup) ReadJobOptions(CliArgs cli, List<string> rest)
    {
        if (rest.Count == 0) throw new UsageException("需要一个根目录。");
        var mode = ParseMode(cli.One("mode") ?? "");
        var presetName = cli.One("preset") ?? "recommended";
        var adaptive = cli.Bool("adaptive", true);
        var extract = cli.Bool("extract", true);
        QualityPresetSnapshot preset;
        if (presetName is "recommended" or "high" or "smaller")
            preset = QualityPresetSnapshot.FromPreset(mode, presetName, adaptive, extract);
        else if (presetName == "custom")
            preset = QualityPresetSnapshot.FromPreset(mode, "recommended", adaptive, extract) with { PresetName = "custom" };
        else throw new UsageException($"未知预设: {presetName}");
        var baseline = cli.Int("baseline") ?? (mode == MediaMode.Image ? cli.Int("quality") : cli.Int("crf"));
        if (baseline is not null)
        {
            var max = mode == MediaMode.Image ? 100 : 51;
            if (baseline < 0 || baseline > max) throw new UsageException($"baseline 超出范围 0..{max}。");
            preset = preset with { Baseline = baseline.Value, PresetName = "custom" };
        }
        var cleanup = ParseCleanup(cli.One("cleanup") ?? "after");
        return (preset, mode, cleanup);
    }

    private static MediaMode ParseMode(string value) => value.ToLowerInvariant() switch
    {
        "image" or "images" or "img" => MediaMode.Image,
        "video" or "videos" => MediaMode.Video,
        _ => throw new UsageException("--mode 必须是 image 或 video。"),
    };

    private static CleanupMode ParseCleanup(string value) => value.ToLowerInvariant() switch
    {
        "after" or "after-conversion" or "after_conversion" or "afterconversion" => CleanupMode.AfterConversion,
        "oncommit" or "on-commit" or "on_commit" or "immediate" => CleanupMode.OnCommit,
        "keep" or "keepsource" or "keep-source" => CleanupMode.KeepSource,
        _ => throw new UsageException("--cleanup 必须是 after、oncommit 或 keep。"),
    };

    private static async Task<int> ScanAsync(CliArgs cli, List<string> rest, JobStore store)
    {
        if (rest.Count == 0) throw new UsageException("scan 需要根目录。");
        var (preset, mode, _) = ReadJobOptions(cli, rest);
        var tools = Toolchain.Discover();
        var root = Path.GetFullPath(rest[0]);
        var scanner = new MediaScanner(root, preset, tools);
        var result = await scanner.ScanConversionAsync(mode);
        if (cli.Flag("json"))
        {
            Console.WriteLine(MediaSlimJson.ToJson(new
            {
                root, mode, candidates = result.Entries.Count(e => e.IsCandidate),
                skipped = result.Entries.Count(e => !e.IsCandidate),
                otherModeFiles = result.OtherModeFiles, otherModeBytes = result.OtherModeBytes,
                skippedCounts = result.SkippedCounts, issues = result.Issues,
                files = result.Entries.Select(e => new
                {
                    relativePath = e.RelativePath, kind = e.Kind.ToString(), e.SizeBytes, e.IsCandidate,
                    skipCode = e.SkipCode, skipMessage = e.SkipMessage, suspicious = e.Suspicious,
                    tier = e.SourceQuality is null ? null : QualityPolicy.TierName(e.SourceQuality.Tier),
                    signals = e.SourceQuality?.Signals, effectiveParam = e.EffectiveParams?.Effective,
                    effectiveReason = e.EffectiveParams?.Reason, qualityExplanation = e.SourceQuality?.Explanation,
                }),
            }, indented: true));
        }
        else
        {
            Console.WriteLine($"根目录: {root} | 模式: {mode}");
            Console.WriteLine($"候选: {result.Entries.Count(e => e.IsCandidate)} 个 | 跳过/说明: {result.Entries.Count(e => !e.IsCandidate)} 条 | 另一类不处理: {result.OtherModeFiles} 个");
            foreach (var g in result.Entries.GroupBy(e => e.IsCandidate ? "CANDIDATE" : e.SkipCode ?? "SKIP"))
                Console.WriteLine($"  {g.Key}: {g.Count()}");
            foreach (var e in result.Entries.Where(e => e.IsCandidate).Take(30))
                Console.WriteLine($"  候选 {e.RelativePath} [{e.Kind}] tier={QualityPolicy.TierName(e.SourceQuality!.Tier)} effective={e.EffectiveParams!.Effective}  {e.EffectiveParams.Reason}");
            foreach (var e in result.Entries.Where(e => !e.IsCandidate).Take(20))
                Console.WriteLine($"  跳过 {e.RelativePath}: {e.SkipCode} — {e.SkipMessage}");
        }
        return 0;
    }

    private static JobRecord CreateAndScan(JobRunner runner, CliArgs cli, List<string> rest)
    {
        var (preset, mode, cleanup) = ReadJobOptions(cli, rest);
        var concurrency = ReadConcurrency(cli);
        var job = runner.CreateJob(rest[0], mode, cleanup, preset, concurrency);
        return job;
    }

    private static int ReadConcurrency(CliArgs cli)
    {
        var concurrency = cli.Int("concurrency") ?? cli.Int("workers") ?? 2;
        if (concurrency is < 1 or > 16) throw new UsageException("--concurrency 必须是 1..16。");
        return concurrency;
    }

    private static async Task<int> PrepareAsync(JobRunner runner, JobStore store, CliArgs cli, List<string> rest)
    {
        var job = CreateAndScan(runner, cli, rest);
        await runner.ScanAndAnalyzeAsync(job.Id);
        var preflight = await runner.PreflightAsync(job.Id);
        job = store.GetJob(job.Id)!;
        if (cli.Flag("json"))
        {
            Console.WriteLine(MediaSlimJson.ToJson(new
            {
                jobId = job.Id, status = job.Status, preflight,
                concurrency = job.Concurrency,
                items = store.GetFileItems(job.Id).Select(i => new
                {
                    i.Id, i.RelativePath, state = JobStateRules.FileStateLabel(i.State), i.ErrorCode, i.ErrorMessage,
                    i.FinalOutputPath, i.BackupPath, i.CleanupTargetPath,
                }),
            }, indented: true));
        }
        else
        {
            Console.WriteLine($"任务 {job.Id}: {JobStateRules.JobStatusLabel(job.Status)}");
            PrintPreflight(preflight);
        }
        return preflight.Passed ? 0 : 4;
    }

    private static async Task<int> ConvertAsync(JobRunner runner, JobStore store, CliArgs cli, List<string> rest)
    {
        var job = CreateAndScan(runner, cli, rest);
        await runner.ScanAndAnalyzeAsync(job.Id);
        var preflight = await runner.PreflightAsync(job.Id);
        if (!preflight.Passed)
        {
            if (cli.Flag("json")) Console.WriteLine(MediaSlimJson.ToJson(preflight, indented: true));
            else PrintPreflight(preflight);
            Console.Error.WriteLine("预检未通过，任务未开始（状态回到 DRAFT）。");
            return 4;
        }
        Console.WriteLine($"任务 {job.Id} 已就绪。开始按钮：{preflight.StartButtonText}");
        PrintPreflight(preflight);
        return await ExecuteJobAsync(runner, store, job.Id, cli.Flag("json"));
    }

    private static async Task<int> RunJobAsync(JobRunner runner, JobStore store, AppPaths paths, CliArgs cli, List<string> rest)
    {
        RequireId(rest, "run-job");
        return await ExecuteJobAsync(runner, store, rest[0], cli.Flag("json"));
    }

    private static async Task<int> ResumeAsync(JobRunner runner, JobStore store, CliArgs cli, List<string> rest)
    {
        RequireId(rest, "resume");
        var job = store.GetJob(rest[0]) ?? throw new UsageException($"job not found: {rest[0]}");
        store.SetPauseRequested(job.Id, false);
        if (JobStateRules.IsTerminalJobStatus(job.Status))
        {
            Console.WriteLine($"任务已处于终态 {JobStateRules.JobStatusLabel(job.Status)}，无法恢复。只有未 cancelled 的 PARTIAL 任务可用 retry-cleanup。");
            return job.Status is JobStatus.Completed or JobStatus.Partial ? 0 : 1;
        }
        return await ExecuteJobAsync(runner, store, job.Id, cli.Flag("json"));
    }

    private static async Task<int> ExecuteJobAsync(JobRunner runner, JobStore store, string jobId, bool json)
    {
        var cancelRegistration = true;
        ConsoleCancelEventHandler handler = (_, e) =>
        {
            e.Cancel = true;
            try { store.SetCancelRequested(jobId, true); Console.Error.WriteLine("\n已请求取消：等待当前文件到安全边界…"); }
            catch { }
        };
        Console.CancelKeyPress += handler;
        try
        {
            var outcome = await runner.RunAsync(jobId);
            return PrintOutcome(outcome, json);
        }
        finally
        {
            if (cancelRegistration) Console.CancelKeyPress -= handler;
        }
    }

    /// <summary>
    /// Multi-task parallelism: each job gets its own JobStore/JobRunner and an independent
    /// job-file lock; a semaphore limits how many jobs run at once. Files inside a job can
    /// additionally run concurrently via that job's concurrency setting.
    /// </summary>
    private static async Task<int> RunJobsAsync(AppPaths paths, Toolchain tools, CliArgs cli, List<string> rest)
    {
        if (rest.Count == 0) throw new UsageException("run-jobs 需要至少一个 jobId。");
        var ids = rest.Distinct(StringComparer.Ordinal).ToList();
        var parallel = cli.Int("parallel") ?? cli.Int("jobs") ?? 2;
        if (parallel is < 1 or > 16) throw new UsageException("--parallel 必须是 1..16。");

        using (var prep = new JobStore(paths.JobsDbPath))
        {
            foreach (var id in ids)
            {
                if (prep.GetJob(id) is null) throw new UsageException($"job not found: {id}");
                // Asking run-jobs to run a job is an explicit resume: clear a previous
                // PauseRequested flag, just like the single-job resume command does.
                prep.SetPauseRequested(id, false);
            }
        }

        ConsoleCancelEventHandler handler = (_, e) =>
        {
            e.Cancel = true;
            try
            {
                using var cancelStore = new JobStore(paths.JobsDbPath);
                foreach (var id in ids) cancelStore.SetCancelRequested(id, true);
                Console.Error.WriteLine("\n已请求取消全部运行中的任务：等待各自文件到安全边界…");
            }
            catch { }
        };
        Console.CancelKeyPress += handler;
        using var gate = new SemaphoreSlim(parallel, parallel);
        try
        {
            var tasks = ids.Select(async id =>
            {
                await gate.WaitAsync().ConfigureAwait(false);
                try
                {
                    using var store = new JobStore(paths.JobsDbPath);
                    var runner = new JobRunner(paths, store, tools);
                    try
                    {
                        var outcome = await runner.RunAsync(id).ConfigureAwait(false);
                        return new BatchOutcome(id, outcome, null);
                    }
                    catch (Exception ex)
                    {
                        return new BatchOutcome(id, null, ex.Message);
                    }
                }
                finally
                {
                    gate.Release();
                }
            }).ToList();
            var results = await Task.WhenAll(tasks).ConfigureAwait(false);
            if (cli.Flag("json"))
            {
                Console.WriteLine(MediaSlimJson.ToJson(results, indented: true));
            }
            else
            {
                foreach (var result in results)
                {
                    if (result.Error is not null)
                    {
                        Console.WriteLine($"{result.JobId}: 错误 — {result.Error}");
                        continue;
                    }
                    var o = result.Outcome!;
                    Console.WriteLine($"{result.JobId}: {JobStateRules.JobStatusLabel(o.Status)} | 成功 {o.Converted} 清理 {o.Cleaned} 失败 {o.Failed} 跳过 {o.Skipped} 释放 {FormatBytes(o.ReleasedBytes)}");
                }
            }
            if (results.Any(r => r.Error is not null)) return 5;
            if (results.Any(r => r.Outcome!.Status is JobStatus.Partial or JobStatus.Failed)) return 1;
            if (results.Any(r => r.Outcome!.Status == JobStatus.Cancelled)) return 3;
            return 0;
        }
        finally
        {
            Console.CancelKeyPress -= handler;
        }
    }

    private static int PrintOutcome(RunOutcome outcome, bool json)
    {
        if (json)
        {
            Console.WriteLine(MediaSlimJson.ToJson(outcome, indented: true));
        }
        else
        {
            Console.WriteLine($"任务终态: {JobStateRules.JobStatusLabel(outcome.Status)}");
            if (outcome.Paused) Console.WriteLine("已安全暂停：可用 resume <jobId> 继续。");
            if (outcome.NeedsAttention) Console.WriteLine("仍有待处理项，请查看报告；未静默宣告成功。");
            Console.WriteLine($"转换成功 {outcome.Converted} | 已清理 {outcome.Cleaned} | 失败 {outcome.Failed} | 跳过 {outcome.Skipped} | 实际释放 {FormatBytes(outcome.ReleasedBytes)}");
            if (outcome.Failed > 0) Console.WriteLine($"失败原件保留：{outcome.Failed} 个（详见报告）");
            if (outcome.ReportJsonPath is not null) Console.WriteLine($"报告: {outcome.ReportJsonPath}");
        }
        return outcome.Status switch
        {
            JobStatus.Completed => 0,
            JobStatus.Cancelled => 3,
            JobStatus.Partial or JobStatus.Failed => 1,
            _ => outcome.Paused ? 0 : 5,
        };
    }

    private static int Jobs(JobStore store, bool json)
    {
        var jobs = store.ListJobs();
        if (json)
        {
            Console.WriteLine(MediaSlimJson.ToJson(jobs.Select(j => new
            {
                j.Id, j.RootPath, mode = j.Mode, cleanupMode = j.CleanupMode, j.Status,
                createdAt = FromTicks(j.CreatedAtUtcTicks), finishedAt = j.FinishedAtUtcTicks is null ? (string?)null : FromTicks(j.FinishedAtUtcTicks.Value),
                counts = store.GetCounts(j.Id), j.PauseRequested, j.CancelRequested,
            }), indented: true));
        }
        else
        {
            if (jobs.Count == 0) Console.WriteLine("没有历史任务。");
            foreach (var j in jobs)
            {
                var c = store.GetCounts(j.Id);
                Console.WriteLine($"{j.Id}  {JobStateRules.JobStatusLabel(j.Status),-8}  {j.Mode,-5} {PathPolicy.CleanupModeName(j.CleanupMode),-10}  " +
                                  $"成功 {c.Converted} 清理 {c.Cleaned} 失败 {c.Failed} 跳过 {c.Skipped} 释放 {FormatBytes(c.ReleasedBytes)}  {j.RootPath}");
            }
        }
        return 0;
    }

    private static int Status(JobStore store, string jobId, bool json)
    {
        var job = store.GetJob(jobId) ?? throw new UsageException($"job not found: {jobId}");
        var items = store.GetFileItems(jobId);
        var counts = store.GetCounts(jobId);
        var current = items.FirstOrDefault(i => i.State is FileState.Encoding or FileState.Verifying or FileState.Committing or FileState.Cleaning or FileState.Cleaned);
        var byState = items.GroupBy(i => i.State).ToDictionary(g => g.Key.ToString(), g => g.Count());
        if (json)
        {
            Console.WriteLine(MediaSlimJson.ToJson(new
            {
                job.Id, job.RootPath, mode = job.Mode, cleanupMode = job.CleanupMode, job.Status,
                statusLabel = JobStateRules.JobStatusLabel(job.Status), counts,
                stateCounts = byState, job.PauseRequested, job.CancelRequested,
                currentFile = current?.RelativePath,
                currentState = current is null ? null : JobStateRules.FileStateLabel(current.State),
                job.Preset, job.QualityPolicyVersion, preflight = ParseJsonNode(job.PreflightJson),
                createdAt = FromTicks(job.CreatedAtUtcTicks),
                startedAt = job.StartedAtUtcTicks is null ? (string?)null : FromTicks(job.StartedAtUtcTicks.Value),
                finishedAt = job.FinishedAtUtcTicks is null ? (string?)null : FromTicks(job.FinishedAtUtcTicks.Value),
            }, indented: true));
        }
        else
        {
            Console.WriteLine($"任务: {job.Id}");
            Console.WriteLine($"状态: {JobStateRules.JobStatusLabel(job.Status)}  (paused={job.PauseRequested}, cancelled={job.CancelRequested})");
            Console.WriteLine($"根目录: {job.RootPath} | 模式: {job.Mode} | 清理策略: {PathPolicy.CleanupModeName(job.CleanupMode)}");
            Console.WriteLine($"转换成功: {counts.Converted} | 已清理: {counts.Cleaned} | 失败: {counts.Failed} | 清理失败: {counts.CleanupFailed} | 跳过: {counts.Skipped} | 取消: {counts.Cancelled}");
            Console.WriteLine($"实际释放: {FormatBytes(counts.ReleasedBytes)} | 待清理预计: {FormatBytes(counts.PendingCleanupBytes)}（{counts.PendingCleanup} 个）");
            if (current is not null) Console.WriteLine($"当前/最近文件: {current.RelativePath} [{JobStateRules.FileStateLabel(current.State)}]");
            if (!string.IsNullOrEmpty(job.ErrorMessage)) Console.WriteLine($"错误: {job.ErrorMessage}");
            foreach (var (state, n) in byState) Console.WriteLine($"  {state}: {n}");
        }
        return 0;
    }

    private static int Show(JobStore store, string jobId, bool json)
    {
        var job = store.GetJob(jobId) ?? throw new UsageException($"job not found: {jobId}");
        var items = store.GetFileItems(jobId);
        if (json)
        {
            Console.WriteLine(MediaSlimJson.ToJson(new
            {
                job,
                counts = store.GetCounts(jobId),
                files = items.Select(i => new
                {
                    i.Id, i.RelativePath, i.OriginalPath, i.FinalOutputPath, i.BackupPath, i.CleanupTargetPath,
                    detectedKind = i.DetectedKind.ToString(), state = i.State, stateLabel = JobStateRules.FileStateLabel(i.State),
                    i.ErrorCode, i.ErrorMessage, i.SourceSize, sourceMtimeUtc = FromTicks(i.SourceMtimeUtcTicks),
                    i.SourceDigest, i.OutputSize, i.OutputDigest, i.ReleasedBytes, i.LineageId,
                    sourceQuality = ParseJsonNode(i.SourceQualityJson), effectiveQuality = ParseJsonNode(i.EffectiveParamsJson),
                    verifyResult = ParseJsonNode(i.VerifyResultJson), extra = ParseJsonNode(i.ExtraJson),
                    metadataCheck = store.GetMetadataCheck(i.Id), i.UpdatedAtUtcTicks,
                }),
            }, indented: true));
            return 0;
        }
        Console.WriteLine($"任务 {job.Id} · {JobStateRules.JobStatusLabel(job.Status)}");
        foreach (var i in items)
            Console.WriteLine($"  [{JobStateRules.FileStateLabel(i.State),-14}] {i.RelativePath}  tier={i.SourceQuality?.Tier} eff={i.EffectiveQuality?.Effective} {i.ErrorCode}");
        return 0;
    }

    private static int Items(JobStore store, string jobId, bool json)
    {
        if (store.GetJob(jobId) is null) throw new UsageException($"job not found: {jobId}");
        var items = store.GetFileItems(jobId);
        if (json)
        {
            Console.WriteLine(MediaSlimJson.ToJson(items.Select(i => new
            {
                i.Id, i.RelativePath, state = i.State, stateLabel = JobStateRules.FileStateLabel(i.State),
                i.ErrorCode, i.ErrorMessage, i.SourceSize, i.OutputSize, i.ReleasedBytes,
                tier = i.SourceQuality?.Tier, effective = i.EffectiveQuality?.Effective, i.FinalOutputPath,
            }), indented: true));
        }
        else
        {
            foreach (var i in items)
                Console.WriteLine($"{i.Id}\t{i.State}\t{i.ErrorCode}\t{i.RelativePath}\t{i.ErrorMessage}");
        }
        return 0;
    }

    private static int Recover(JobStore store, AppPaths paths, string? jobId)
    {
        var service = new RecoveryService(store, paths);
        var ids = jobId is not null ? [jobId] : store.ListJobs().Where(j =>
            !JobStateRules.IsTerminalJobStatus(j.Status) || store.GetJournals(j.Id).Count > 0).Select(j => j.Id).ToList();
        if (jobId is not null && store.GetJob(jobId) is null) throw new UsageException($"job not found: {jobId}");
        foreach (var id in ids)
        {
            var r = service.RecoverJob(id);
            Console.WriteLine($"{id}: {r.Summary}");
            // Recovery alone never starts a new F8. A target that still exists stays CLEANUP_PENDING.
        }
        return 0;
    }

    private static async Task<int> ReportAsync(AppPaths paths, JobStore store, string jobId, string? outDir)
    {
        var job = store.GetJob(jobId) ?? throw new UsageException($"job not found: {jobId}");
        job.ReportDir = paths.ReportDirFor(jobId);
        await ReportWriter.WriteAsync(paths, store, job);
        var json = Path.Combine(job.ReportDir, "manifest.json");
        var csv = Path.Combine(job.ReportDir, "manifest.csv");
        if (!string.IsNullOrWhiteSpace(outDir))
        {
            Directory.CreateDirectory(outDir);
            File.Copy(json, Path.Combine(outDir, "manifest.json"), overwrite: true);
            File.Copy(csv, Path.Combine(outDir, "manifest.csv"), overwrite: true);
            Console.WriteLine($"已导出报告到 {Path.GetFullPath(outDir)}");
        }
        else
        {
            Console.WriteLine(json);
            Console.WriteLine(csv);
        }
        return 0;
    }

    private static async Task<int> ExtractAsync(AppPaths paths, JobStore store, Toolchain tools, CliArgs cli, List<string> rest)
    {
        if (rest.Count == 0) throw new UsageException("extract 需要根目录。");
        var root = Path.GetFullPath(rest[0]);
        var mode = (cli.One("mode") ?? "both").ToLowerInvariant();
        FeatureScope scope = mode switch
        {
            "image" or "images" => FeatureScope.Images,
            "video" or "videos" => FeatureScope.Videos,
            "both" or "all" => FeatureScope.Both,
            _ => throw new UsageException("--mode 必须是 image、video 或 both。"),
        };
        var service = new FeatureExtractionService(paths, tools, store);
        using var cts = new CancellationTokenSource();
        ConsoleCancelEventHandler handler = (_, e) =>
        {
            e.Cancel = true;
            cts.Cancel();
            Console.Error.WriteLine("\n正在取消特征提取（已完成的增量结果保留）…");
        };
        Console.CancelKeyPress += handler;
        try
        {
            var summary = await service.ExtractAsync(root, scope, progress: cli.Flag("quiet") ? null : new Progress<string>(p => { }), ct: cts.Token);
            if (cli.Flag("json"))
                Console.WriteLine(MediaSlimJson.ToJson(summary, indented: true));
            else
            {
                Console.WriteLine($"特征库: {summary.DatabasePath}");
                Console.WriteLine($"范围: {summary.Scope} | 扫描 {summary.FilesScanned} | 新增 {summary.Added} | 变更 {summary.Changed} | 未变 {summary.Unchanged}");
                Console.WriteLine($"计算 {summary.Computed} | 复用缓存 {summary.Reused}（父子库复制 {summary.ReusedFromDonor}）| 对账 {summary.Reconciled}");
                Console.WriteLine($"失败 {summary.Failed} | 不支持 {summary.Unsupported} | 缺失 {summary.Missing}");
                Console.WriteLine($"index_state={summary.IndexState} | last_complete_at={summary.LastCompleteAt} | last_scan_at={summary.LastScanAt}");
                if (summary.DonorDatabases.Count > 0) Console.WriteLine("父/子供体库: " + string.Join("; ", summary.DonorDatabases));
            }
            return 0;
        }
        finally
        {
            Console.CancelKeyPress -= handler;
        }
    }

    private static int Duplicates(CliArgs cli, List<string> rest)
    {
        if (rest.Count == 0) throw new UsageException("duplicates 需要根目录。");
        var root = Path.GetFullPath(rest[0]);
        var options = new DuplicateOptions
        {
            HammingThreshold = cli.Int("threshold") ?? 8,
            VideoDurationTolerance = cli.Double("duration-tolerance") ?? 0.10,
            MaxAspectRatioDifference = cli.Double("aspect-tolerance") ?? 0.05,
            MinImageResolution = cli.Int("min-resolution") ?? 64,
            MinVideoFrameMatches = cli.Int("min-frames") ?? 3,
        };
        var report = DuplicateAnalyzer.Analyze(root, options);
        var outPath = cli.One("out");
        if (!string.IsNullOrWhiteSpace(outPath))
        {
            var outFull = Path.GetFullPath(outPath);
            if (outFull.EndsWith(".json", StringComparison.OrdinalIgnoreCase))
                DuplicateReportExporter.WriteJson(report, outFull);
            else if (outFull.EndsWith(".csv", StringComparison.OrdinalIgnoreCase))
                DuplicateReportExporter.WriteCsv(report, outFull);
            else
            {
                DuplicateReportExporter.WriteJson(report, Path.Combine(outFull, "duplicate-report.json"));
                DuplicateReportExporter.WriteCsv(report, Path.Combine(outFull, "duplicate-report.csv"));
            }
        }
        if (cli.Flag("json"))
        {
            Console.WriteLine(MediaSlimJson.ToJson(report, indented: true));
        }
        else
        {
            Console.WriteLine($"根目录: {report.RootPath}");
            Console.WriteLine($"索引状态: {report.IndexState} | 活跃 {report.ActiveRows} | 已提取 {report.ExtractedOk} | 缺失特征 {report.MissingFeatures} | 待对账 {report.NeedsReconciliation}");
            Console.WriteLine($"完全重复组: {report.ExactGroups.Count} | 图片相似候选对: {report.ImageSimilar.Count} | 视频相似候选对: {report.VideoSimilar.Count}");
            foreach (var g in report.ExactGroups.Take(10))
            {
                Console.WriteLine($"  完全重复 md5={g.ContentMd5} size={g.Size} 可回收约 {FormatBytes(g.ReclaimableBytes)}");
                foreach (var f in g.Files) Console.WriteLine($"    {f.FullPath}");
            }
            foreach (var p in report.ImageSimilar.Take(10))
                Console.WriteLine($"  图片相似候选 distance={p.HammingDistance} {p.A.FullPath} <-> {p.B.FullPath}");
            foreach (var p in report.VideoSimilar.Take(10))
                Console.WriteLine($"  视频相似候选 matched={p.MatchedKeyframes}/{p.ComparedFrames} {p.A.FullPath} <-> {p.B.FullPath}");
            Console.WriteLine("重复分析只读：不修改媒体、不自动删除重复项。");
        }
        return 0;
    }

    private static void PrintPreflight(PreflightResult r)
    {
        Console.WriteLine($"清理策略: {r.CleanupMode} | 开始按钮: {r.StartButtonText}");
        Console.WriteLine(r.CleanupDescription);
        Console.WriteLine($"候选 {r.CandidateCount} 个 | 跳过/说明 {r.SkippedCount} 条 | 预计清理 {r.EstimatedCleanupCount} 个" +
                          (r.EstimatedCleanupCount > 0 ? $"（预计释放 {FormatBytes(r.EstimatedCleanupBytes)}）" : "") +
                          $" | 预计保留 {r.EstimatedRetainedCount} 个");
        Console.WriteLine($"预计空间峰值 {FormatBytes(r.PeakRequiredBytes)}；可用 {(r.AvailableFreeBytes is null ? "未知" : FormatBytes(r.AvailableFreeBytes.Value))}；差额 {FormatBytes(r.SpaceShortfallBytes)}（估算）");
        if (r.TierSummary.Count > 0)
        {
        Console.WriteLine($"基线 {r.Baseline}（{r.BaselineLabel}）| 质量自适应 {(r.Adaptive ? "开启" : "关闭")}");
        Console.WriteLine($"单任务文件并发：{r.Concurrency}");
            foreach (var t in r.TierSummary)
                Console.WriteLine($"  {t.Tier}: {t.Count} 个，有效参数 {t.MinEffective}..{t.MaxEffective}");
        }
        if (r.SkippedByReason.Count > 0)
            Console.WriteLine("跳过原因: " + string.Join("; ", r.SkippedByReason.Select(kv => $"{kv.Key}={kv.Value}")));
        if (r.Reasons.Count > 0)
        {
            Console.WriteLine("预检未通过:");
            foreach (var x in r.Reasons) Console.WriteLine("  - " + x);
        }
        foreach (var w in r.Warnings) Console.WriteLine("  提示: " + w);
        Console.WriteLine(r.Passed ? "预检通过。" : "预检失败：未开始，状态回到 DRAFT。");
    }

    private static JsonNode? ParseJsonNode(string? json)
    {
        if (string.IsNullOrWhiteSpace(json)) return null;
        try { return JsonNode.Parse(json); } catch { return null; }
    }

    private static string FromTicks(long ticks) => new DateTime(ticks, DateTimeKind.Utc).ToString("O");
    private static string FormatBytes(long bytes) => bytes switch
    {
        < 1024 => $"{bytes} B",
        < 1024 * 1024 => $"{bytes / 1024.0:0.0} KiB",
        < 1024L * 1024 * 1024 => $"{bytes / 1048576.0:0.0} MiB",
        _ => $"{bytes / 1073741824.0:0.00} GiB",
    };
}

internal sealed class UsageException : Exception
{
    public UsageException(string message) : base(message) { }
}

internal sealed record BatchOutcome(string JobId, RunOutcome? Outcome, string? Error);
