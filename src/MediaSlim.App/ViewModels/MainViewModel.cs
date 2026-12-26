using System.Collections.ObjectModel;
using System.Globalization;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Windows.Input;
using System.Windows.Threading;
using MediaSlim.App.Infrastructure;
using MediaSlim.App.Services;
using MediaSlim.Core;
using MediaSlim.Data;
using MediaSlim.Worker;
using MediaSlim.Worker.Features;
using MediaSlim.Worker.Jobs;

namespace MediaSlim.App.ViewModels;

public sealed class FileRow
{
    public string RelativePath { get; init; } = "";
    public string State { get; init; } = "";
    public string Reason { get; init; } = "";
    public string Tier { get; init; } = "";
    public string Effective { get; init; } = "";
    public string Size { get; init; } = "";
    public string Lineage { get; init; } = "";
}

public sealed class JobRow
{
    public string Id { get; init; } = "";
    public string RootPath { get; init; } = "";
    public string Mode { get; init; } = "";
    public string Cleanup { get; init; } = "";
    public string Status { get; init; } = "";
    public string Created { get; init; } = "";
    public string Result { get; init; } = "";
}

public sealed class MainViewModel : ObservableObject
{
    private readonly AppPaths _paths;
    private readonly JobStore _store;
    private readonly WorkerClient _worker;
    private readonly DispatcherTimer _timer;

    private bool _imageMode = true;
    private CleanupMode _cleanup = CleanupMode.AfterConversion;
    private string _presetName = "recommended";
    private int _baseline = QualityPolicy.DefaultImageQuality;
    private int _concurrency = 2;
    private int _parallelJobs = 2;
    private bool _adaptive = true;
    private bool _extract = true;
    private bool _settingFromPreset;
    private string _rootPath = "";
    private bool _isPrepared;
    private string? _preparedJobId;
    private string? _currentJobId;
    private string _preflightSummary = "选择目录、模式和清理策略后点击“扫描并预检”。开始前会再次显示清理策略与预计影响。";
    private string _startButtonText = "开始转换并清理";
    private string _adaptiveWarning = "";
    private string _runningHeadline = "尚未开始任务";
    private string _stageText = "—";
    private string _currentFileText = "—";
    private string _countsLine = "";
    private double _progressPercent;
    private bool _canPause;
    private bool _canResume;
    private bool _canCancel;
    private bool _phaseRunning;
    private string _resultBanner = "尚无结果。运行任务后将在这里显示最终提示和失败原因。";
    private string _resultSummary = "";
    private string _footerStatus = "就绪";
    private string _toolStatus = "点击“检查工具版本”查看 ffmpeg / ffprobe / cwebp / ExifTool 的路径与版本。";
    private string _duplicatesRoot = "";
    private string _duplicateScope = "both";
    private string _featureSummary = "未建立指纹库。重复分析本身不建库，也不会修改或删除媒体文件。";
    private string _duplicateSummary = "";
    private string _duplicatesExportPath = "";
    private int _selectedTabIndex;
    private JobRow? _selectedHistoryJob;
    private string _historySummary = "";
    private bool _exitPrepared;
    private readonly List<string> _batchJobIds = [];

    public MainViewModel()
    {
        _paths = AppPaths.Resolve();
        _worker = new WorkerClient(_paths);
        if (!File.Exists(_paths.JobsDbPath))
        {
            using var init = new JobStore(_paths.JobsDbPath);
        }
        _store = new JobStore(_paths.JobsDbPath, readOnly: true);
        _timer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(850) };
        _timer.Tick += (_, _) => RefreshCurrentSnapshot();

        PresetOptions = ["recommended", "high", "smaller", "custom"];
        ScopeOptions = ["both", "image", "video"];

        BrowseRootCommand = new RelayCommand(BrowseRoot);
        BrowseDuplicatesRootCommand = new RelayCommand(BrowseDuplicatesRoot);
        PrepareCommand = new AsyncRelayCommand(PrepareAsync);
        StartCommand = new AsyncRelayCommand(StartAsync);
        PauseCommand = new AsyncRelayCommand(PauseAsync);
        ResumeCommand = new AsyncRelayCommand(ResumeAsync);
        CancelCommand = new AsyncRelayCommand(CancelAsync);
        RefreshJobsCommand = new RelayCommand(RefreshJobs);
        ViewSelectedJobCommand = new RelayCommand(ViewSelectedJob, () => SelectedHistoryJob is not null);
        ResumeSelectedJobCommand = new AsyncRelayCommand(ResumeSelectedJobAsync);
        RetryCleanupSelectedCommand = new AsyncRelayCommand(RetryCleanupSelectedAsync);
        RunPendingJobsCommand = new AsyncRelayCommand(RunPendingJobsAsync);
        OpenReportCommand = new RelayCommand(OpenReportDirectory);
        OpenLogsCommand = new RelayCommand(OpenLogsDirectory);
        CheckToolsCommand = new AsyncRelayCommand(CheckToolsAsync);
        ResetDefaultsCommand = new RelayCommand(ResetDefaults);
        InterpretDuplicatesCommand = new AsyncRelayCommand(AnalyzeDuplicatesAsync);
        ExtractFeaturesCommand = new AsyncRelayCommand(ExtractFeaturesAsync);
        ExportDuplicatesCommand = new AsyncRelayCommand(ExportDuplicatesAsync);
        ExitCommand = new RelayCommand(() => ExitRequested?.Invoke());
    }

    public event Action<string>? NotificationRequested;
    public event Action? ExitRequested;

    public string DataDirectory => _paths.DataDir;

    /// <summary>Non-null when the default data directory could not be used and a fallback is active.</summary>
    public string? DataDirectoryNotice => _paths.FallbackNotice;

    public ObservableCollection<JobRow> Jobs { get; } = [];
    public ObservableCollection<FileRow> ResultFiles { get; } = [];
    public ObservableCollection<string> ExactRows { get; } = [];
    public ObservableCollection<string> ImageSimilarRows { get; } = [];
    public ObservableCollection<string> VideoSimilarRows { get; } = [];
    public ObservableCollection<string> PresetOptions { get; }
    public ObservableCollection<string> ScopeOptions { get; }

    public ICommand BrowseRootCommand { get; }
    public ICommand BrowseDuplicatesRootCommand { get; }
    public ICommand PrepareCommand { get; }
    public ICommand StartCommand { get; }
    public ICommand PauseCommand { get; }
    public ICommand ResumeCommand { get; }
    public ICommand CancelCommand { get; }
    public ICommand RefreshJobsCommand { get; }
    public ICommand ViewSelectedJobCommand { get; }
    public ICommand ResumeSelectedJobCommand { get; }
    public ICommand RetryCleanupSelectedCommand { get; }
    public ICommand RunPendingJobsCommand { get; }
    public ICommand OpenReportCommand { get; }
    public ICommand OpenLogsCommand { get; }
    public ICommand CheckToolsCommand { get; }
    public ICommand ResetDefaultsCommand { get; }
    public ICommand InterpretDuplicatesCommand { get; }
    public ICommand ExtractFeaturesCommand { get; }
    public ICommand ExportDuplicatesCommand { get; }
    public ICommand ExitCommand { get; }

    // ------------------------------------------------------------------ new task form

    public string RootPath
    {
        get => _rootPath;
        set
        {
            if (SetProperty(ref _rootPath, value))
            {
                InvalidatePreparation();
                OnPropertyChanged(nameof(CanPrepare));
            }
        }
    }

    public bool CanPrepare => !string.IsNullOrWhiteSpace(RootPath) && Directory.Exists(RootPath);

    public bool ImageMode
    {
        get => _imageMode;
        set { if (value) SetMode(true); }
    }

    public bool VideoMode
    {
        get => !_imageMode;
        set { if (value) SetMode(false); }
    }

    private void SetMode(bool image)
    {
        if (_imageMode == image) return;
        _imageMode = image;
        OnPropertyChanged(nameof(ImageMode));
        OnPropertyChanged(nameof(VideoMode));
        _presetName = "recommended";
        OnPropertyChanged(nameof(PresetName));
        _settingFromPreset = true;
        Baseline = DefaultBaseline("recommended");
        _settingFromPreset = false;
        OnPropertyChanged(nameof(BaselineLabel));
        InvalidatePreparation();
    }

    public bool CleanupAfter
    {
        get => _cleanup == CleanupMode.AfterConversion;
        set { if (value) SetCleanup(CleanupMode.AfterConversion); }
    }

    public bool CleanupOnCommit
    {
        get => _cleanup == CleanupMode.OnCommit;
        set { if (value) SetCleanup(CleanupMode.OnCommit); }
    }

    public bool CleanupKeep
    {
        get => _cleanup == CleanupMode.KeepSource;
        set { if (value) SetCleanup(CleanupMode.KeepSource); }
    }

    private void SetCleanup(CleanupMode mode)
    {
        if (_cleanup == mode) return;
        _cleanup = mode;
        OnPropertyChanged(nameof(CleanupAfter));
        OnPropertyChanged(nameof(CleanupOnCommit));
        OnPropertyChanged(nameof(CleanupKeep));
        StartButtonText = PathPolicy.StartButtonText(mode);
        OnPropertyChanged(nameof(CleanupDescription));
        InvalidatePreparation();
    }

    public string CleanupDescription => PathPolicy.CleanupModeDescription(_cleanup);

    public string PresetName
    {
        get => _presetName;
        set
        {
            if (string.IsNullOrEmpty(value) || _presetName == value) return;
            _presetName = value;
            OnPropertyChanged();
            if (value != "custom")
            {
                _settingFromPreset = true;
                Baseline = DefaultBaseline(value);
                _settingFromPreset = false;
            }
            InvalidatePreparation();
        }
    }

    public int Baseline
    {
        get => _baseline;
        set
        {
            var clamped = Math.Clamp(value, 0, _imageMode ? 100 : 51);
            if (_baseline == clamped) return;
            _baseline = clamped;
            OnPropertyChanged();
            if (!_settingFromPreset && _presetName != "custom")
            {
                _presetName = "custom";
                OnPropertyChanged(nameof(PresetName));
            }
            InvalidatePreparation();
        }
    }

    public string BaselineLabel => _imageMode ? "WebP quality（0–100，越高画质越高）" : "HEVC CRF（0–51，越低画质越高）";

    /// <summary>Files processed concurrently inside one task (1–16).</summary>
    public int Concurrency
    {
        get => _concurrency;
        set
        {
            if (SetProperty(ref _concurrency, Math.Clamp(value, 1, 16))) InvalidatePreparation();
        }
    }

    /// <summary>How many independent jobs run at once when using the batch parallel action.</summary>
    public int ParallelJobs
    {
        get => _parallelJobs;
        set => SetProperty(ref _parallelJobs, Math.Clamp(value, 1, 16));
    }

    public bool Adaptive
    {
        get => _adaptive;
        set
        {
            if (!SetProperty(ref _adaptive, value)) return;
            AdaptiveWarning = value ? "" : "质量自适应已关闭：低质量原档不会获得更高画质下限。";
            InvalidatePreparation();
        }
    }

    public string AdaptiveWarning
    {
        get => _adaptiveWarning;
        private set => SetProperty(ref _adaptiveWarning, value);
    }

    public bool Extract
    {
        get => _extract;
        set
        {
            if (SetProperty(ref _extract, value)) InvalidatePreparation();
        }
    }

    public string StartButtonText
    {
        get => _startButtonText;
        private set => SetProperty(ref _startButtonText, value);
    }

    public string PreflightSummary
    {
        get => _preflightSummary;
        private set => SetProperty(ref _preflightSummary, value);
    }

    public bool IsPrepared
    {
        get => _isPrepared;
        private set
        {
            if (SetProperty(ref _isPrepared, value)) OnPropertyChanged(nameof(CanStart));
        }
    }

    public string? PreparedJobId
    {
        get => _preparedJobId;
        private set => SetProperty(ref _preparedJobId, value);
    }

    public bool CanStart => IsPrepared && PreparedJobId is not null;

    private int DefaultBaseline(string preset) => (_imageMode, preset) switch
    {
        (true, "high") => 88,
        (true, "smaller") => 75,
        (true, _) => 82,
        (false, "high") => 21,
        (false, "smaller") => 27,
        (false, _) => 24,
    };

    private void InvalidatePreparation()
    {
        if (!_isPrepared && _preparedJobId is null) return;
        _preparedJobId = null;
        _isPrepared = false;
        OnPropertyChanged(nameof(PreparedJobId));
        OnPropertyChanged(nameof(IsPrepared));
        OnPropertyChanged(nameof(CanStart));
        PreflightSummary = "参数已修改：请重新点击“扫描并预检”。新的预检结果只对当前参数有效；已有任务的参数快照不受设置变更影响。";
    }

    private void BrowseRoot()
    {
        var dialog = new Microsoft.Win32.OpenFolderDialog { Title = "选择要递归扫描的源目录" };
        if (!string.IsNullOrWhiteSpace(RootPath) && Directory.Exists(RootPath)) dialog.InitialDirectory = RootPath;
        if (dialog.ShowDialog() == true) RootPath = dialog.FolderName;
    }

    private void BrowseDuplicatesRoot()
    {
        var dialog = new Microsoft.Win32.OpenFolderDialog { Title = "选择特征提取 / 重复分析目录" };
        if (!string.IsNullOrWhiteSpace(DuplicatesRoot) && Directory.Exists(DuplicatesRoot))
            dialog.InitialDirectory = DuplicatesRoot;
        if (dialog.ShowDialog() == true) DuplicatesRoot = dialog.FolderName;
    }

    // ------------------------------------------------------------------ worker orchestration

    private async Task PrepareAsync()
    {
        if (!CanPrepare)
        {
            FooterStatus = "请先选择存在的源目录。";
            return;
        }
        FooterStatus = "正在扫描、深度分析和预检…（不修改媒体文件）";
        IsPrepared = false;
        try
        {
            var args = new List<string>
            {
                "prepare", RootPath, "--mode", _imageMode ? "image" : "video", "--cleanup", CleanupCode,
                "--preset", _presetName, "--baseline", _baseline.ToString(CultureInfo.InvariantCulture),
                "--adaptive", _adaptive ? "true" : "false", "--extract", _extract ? "true" : "false",
                "--concurrency", _concurrency.ToString(CultureInfo.InvariantCulture), "--json",
            };
            var r = await _worker.RunAsync(args);
            if (string.IsNullOrWhiteSpace(r.StdOut))
            {
                FooterStatus = $"预检失败（exit {r.ExitCode}）：{r.StdErr.Trim()}";
                return;
            }
            using var doc = JsonDocument.Parse(r.StdOut);
            var root = doc.RootElement;
            var jobId = root.GetProperty("jobId").GetString();
            var preflight = root.GetProperty("preflight").Deserialize<PreflightResult>(MediaSlimJson.Options);
            if (preflight is null || string.IsNullOrWhiteSpace(jobId))
            {
                FooterStatus = "无法解析预检结果。";
                return;
            }
            PreparedJobId = jobId;
            IsPrepared = preflight.Passed && r.ExitCode == 0;
            PreflightSummary = FormatPreflight(preflight);
            FooterStatus = preflight.Passed
                ? $"预检通过，任务 {jobId} 已就绪。确认后点击“{StartButtonText}”。"
                : $"预检未通过：{string.Join("；", preflight.Reasons)}";
            RefreshJobs();
        }
        catch (Exception ex)
        {
            FooterStatus = "预检失败：" + ex.Message;
        }
    }

    private string CleanupCode => _cleanup switch
    {
        CleanupMode.OnCommit => "oncommit",
        CleanupMode.KeepSource => "keep",
        _ => "after",
    };

    private async Task StartAsync()
    {
        if (!CanStart || PreparedJobId is null) return;
        var jobId = PreparedJobId;
        _preparedJobId = null;
        OnPropertyChanged(nameof(PreparedJobId));
        IsPrepared = false;
        await RunPhaseAsync("run-job", jobId);
    }

    private async Task RunPhaseAsync(string verb, string jobId)
    {
        if (_phaseRunning) return;
        _phaseRunning = true;
        CurrentJobId = jobId;
        SelectedTabIndex = 1;
        FooterStatus = "worker 正在执行；窗口可最小化到托盘，任务继续。";
        RefreshCurrentSnapshot();
        StartTimer();
        try
        {
            var r = await _worker.RunAsync([verb, jobId, "--json"]);
            var job = _store.GetJob(jobId);
            if (job is not null && JobStateRules.IsTerminalJobStatus(job.Status))
            {
                LoadResults(jobId);
                FooterStatus = $"任务已结束：{JobStateRules.JobStatusLabel(job.Status)}。";
                SelectedTabIndex = 2;
                NotificationRequested?.Invoke(_resultBanner);
            }
            else if (job is not null && job.PauseRequested)
            {
                FooterStatus = "已在安全边界暂停；点击“继续”从持久化队列恢复。";
            }
            else if (r.ExitCode != 0)
            {
                FooterStatus = $"worker 返回 {r.ExitCode}：{r.StdErr.Trim()}";
            }
            RefreshJobs();
        }
        catch (Exception ex)
        {
            FooterStatus = "worker 执行失败：" + ex.Message;
        }
        finally
        {
            _phaseRunning = false;
            StopTimer();
            RefreshCurrentSnapshot();
            var job = _store.GetJob(jobId);
            if (job is not null && JobStateRules.IsTerminalJobStatus(job.Status)) LoadResults(jobId);
        }
    }

    private async Task PauseAsync()
    {
        if (CurrentJobId is null || !CanPause) return;
        await QuickWorkerAsync(["pause", CurrentJobId]);
    }

    private async Task ResumeAsync()
    {
        if (CurrentJobId is null || !CanResume) return;
        await RunPhaseAsync("resume", CurrentJobId);
    }

    private async Task CancelAsync()
    {
        if (CurrentJobId is null || !CanCancel) return;
        var jobId = CurrentJobId;
        await QuickWorkerAsync(["cancel", jobId]);
        var job = _store.GetJob(jobId);
        if (!_phaseRunning && job is not null && job.PauseRequested && !JobStateRules.IsTerminalJobStatus(job.Status))
            await RunPhaseAsync("resume", jobId);
    }

    private async Task QuickWorkerAsync(IReadOnlyList<string> args)
    {
        try
        {
            var r = await _worker.RunAsync(args);
            FooterStatus = r.ExitCode == 0 ? r.StdOut.Trim() : $"命令失败（exit {r.ExitCode}）：{r.StdErr.Trim()}";
            RefreshCurrentSnapshot();
        }
        catch (Exception ex)
        {
            FooterStatus = "无法调用 worker：" + ex.Message;
        }
    }

    private async Task ResumeSelectedJobAsync()
    {
        if (SelectedHistoryJob is null) return;
        var job = _store.GetJob(SelectedHistoryJob.Id);
        if (job is null || JobStateRules.IsTerminalJobStatus(job.Status))
        {
            FooterStatus = "所选任务已经是终态，不能 resume；未取消的 PARTIAL 任务可用“重试清理”。";
            return;
        }
        await RunPhaseAsync("resume", job.Id);
    }

    private async Task RetryCleanupSelectedAsync()
    {
        if (SelectedHistoryJob is null) return;
        var job = _store.GetJob(SelectedHistoryJob.Id);
        if (job is null || job.Status != JobStatus.Partial || job.CleanupMode == CleanupMode.KeepSource)
        {
            FooterStatus = "只有未取消的 PARTIAL 任务（且有清理策略）可以重试清理；不会重新编码。";
            return;
        }
        await RunPhaseAsync("retry-cleanup", job.Id);
    }

    // ------------------------------------------------------------------ progress / results

    public string? CurrentJobId
    {
        get => _currentJobId;
        private set => SetProperty(ref _currentJobId, value);
    }

    public string RunningHeadline
    {
        get => _runningHeadline;
        private set => SetProperty(ref _runningHeadline, value);
    }

    public string StageText
    {
        get => _stageText;
        private set => SetProperty(ref _stageText, value);
    }

    public string CurrentFileText
    {
        get => _currentFileText;
        private set => SetProperty(ref _currentFileText, value);
    }

    public string CountsLine
    {
        get => _countsLine;
        private set => SetProperty(ref _countsLine, value);
    }

    public double ProgressPercent
    {
        get => _progressPercent;
        private set => SetProperty(ref _progressPercent, value);
    }

    public bool CanPause
    {
        get => _canPause;
        private set => SetProperty(ref _canPause, value);
    }

    public bool CanResume
    {
        get => _canResume;
        private set => SetProperty(ref _canResume, value);
    }

    public bool CanCancel
    {
        get => _canCancel;
        private set => SetProperty(ref _canCancel, value);
    }

    public string ResultBanner
    {
        get => _resultBanner;
        private set => SetProperty(ref _resultBanner, value);
    }

    public string ResultSummary
    {
        get => _resultSummary;
        private set => SetProperty(ref _resultSummary, value);
    }

    public string FooterStatus
    {
        get => _footerStatus;
        private set => SetProperty(ref _footerStatus, value);
    }

    public string ToolStatus
    {
        get => _toolStatus;
        private set => SetProperty(ref _toolStatus, value);
    }

    public string HistorySummary
    {
        get => _historySummary;
        private set => SetProperty(ref _historySummary, value);
    }

    public JobRow? SelectedHistoryJob
    {
        get => _selectedHistoryJob;
        set => SetProperty(ref _selectedHistoryJob, value);
    }

    public int SelectedTabIndex
    {
        get => _selectedTabIndex;
        set => SetProperty(ref _selectedTabIndex, value);
    }

    // ------------------------------------------------------------------ duplicates

    public string DuplicatesRoot
    {
        get => _duplicatesRoot;
        set => SetProperty(ref _duplicatesRoot, value);
    }

    public string DuplicateScope
    {
        get => _duplicateScope;
        set => SetProperty(ref _duplicateScope, value);
    }

    public string FeatureSummary
    {
        get => _featureSummary;
        private set => SetProperty(ref _featureSummary, value);
    }

    public string DuplicateSummary
    {
        get => _duplicateSummary;
        private set => SetProperty(ref _duplicateSummary, value);
    }

    public string DuplicatesExportPath
    {
        get => _duplicatesExportPath;
        private set => SetProperty(ref _duplicatesExportPath, value);
    }

    public async Task InitializeAsync()
    {
        RefreshJobs();
        await CheckToolsAsync();
    }

    private void StartTimer() => _timer.Start();
    private void StopTimer() => _timer.Stop();

    private void RefreshCurrentSnapshot()
    {
        if (CurrentJobId is null) return;
        try
        {
            var job = _store.GetJob(CurrentJobId);
            if (job is null) return;
            var items = _store.GetFileItems(CurrentJobId);
            var counts = _store.GetCounts(CurrentJobId);
            var active = job.Status is JobStatus.Running or JobStatus.Cleaning;
            var terminal = JobStateRules.IsTerminalJobStatus(job.Status) || job.Status == JobStatus.Draft;

            RunningHeadline = $"{JobStateRules.JobStatusLabel(job.Status)} · {job.Id}";
            StageText = job.Status switch
            {
                JobStatus.Scanning => "扫描",
                JobStatus.Analyzing => "深度分析（源质量档位 / 有效参数）",
                JobStatus.Preflighting => "预检",
                JobStatus.Ready => "待开始",
                JobStatus.Running => "转换 → 校验 → 提交（清理队列独立）",
                JobStatus.Cleaning => "清理（F8 复核后删除源文件）",
                JobStatus.Completed or JobStatus.Partial or JobStatus.Failed => "报告已生成",
                JobStatus.Cancelled => "已取消",
                _ => "—",
            };
            var current = items.FirstOrDefault(i => i.State is FileState.Encoding or FileState.Verifying or FileState.Committing or FileState.Cleaning);
            CurrentFileText = current is not null
                ? $"{current.RelativePath} · {JobStateRules.FileStateLabel(current.State)}"
                : active ? "等待下一个文件…" : "—";
            var settled = items.Count(i => i.State is FileState.Committed or FileState.Cleaned or FileState.Failed
                or FileState.Skipped or FileState.CleanupFailed or FileState.Cancelled);
            ProgressPercent = items.Count == 0 ? 0 : Math.Round(settled * 100.0 / items.Count, 1);
            CountsLine =
                $"转换成功 {counts.Converted} · 已清理 {counts.Cleaned} · 失败 {counts.Failed} · 跳过 {counts.Skipped} · " +
                $"清理失败 {counts.CleanupFailed} · 清理队列 {counts.PendingCleanup} · 实际释放 {FormatBytes(counts.ReleasedBytes)}";
            CanPause = _phaseRunning && active && !job.PauseRequested;
            CanResume = !_phaseRunning && active && job.PauseRequested;
            CanCancel = _phaseRunning && !terminal || (!_phaseRunning && active && job.PauseRequested);
        }
        catch
        {
            // Polling must never crash the UI; a later tick will retry.
        }
    }

    private void LoadResults(string jobId)
    {
        var job = _store.GetJob(jobId);
        if (job is null) return;
        var items = _store.GetFileItems(jobId);
        var counts = _store.GetCounts(jobId);
        ResultFiles.Clear();
        var metadataPassed = 0;
        var metadataFailed = 0;
        foreach (var item in items)
        {
            var check = _store.GetMetadataCheck(item.Id);
            if (check is not null) { if (check.Passed) metadataPassed++; else metadataFailed++; }
            var tier = item.SourceQuality is null ? "" : QualityPolicy.TierName(item.SourceQuality.Tier);
            var effective = item.EffectiveQuality is null ? "" : $"{item.EffectiveQuality.Effective}（基线 {item.EffectiveQuality.Baseline}{(item.EffectiveQuality.AdaptiveEnabled ? "，自适应" : "，自适应关闭")}）";
            ResultFiles.Add(new FileRow
            {
                RelativePath = item.RelativePath,
                State = JobStateRules.FileStateLabel(item.State),
                Reason = string.Join(" ", new[] { item.ErrorCode, item.ErrorMessage }.Where(s => !string.IsNullOrWhiteSpace(s))),
                Tier = tier,
                Effective = effective,
                Size = $"{FormatBytes(item.SourceSize)} → {(item.OutputSize is null ? "—" : FormatBytes(item.OutputSize.Value))} · 已释放 {FormatBytes(item.ReleasedBytes ?? 0)}",
                Lineage = item.LineageId ?? "",
            });
        }
        var convertedOutput = items.Where(i => JobStateRules.IsConvertedSuccess(i.State)).Sum(i => i.OutputSize ?? 0);
        var origRetained = items.Count(i => i.BackupPath is not null && File.Exists(i.BackupPath));
        var tiers = items.Where(i => i.SourceQuality is not null).GroupBy(i => i.SourceQuality!.Tier)
            .Select(g => $"{QualityPolicy.TierName(g.Key)}={g.Count()}").ToList();
        var sb = new StringBuilder();
        sb.AppendLine($"任务：{job.Id}");
        sb.AppendLine($"根目录：{job.RootPath}");
        sb.AppendLine($"模式：{job.Mode} · 清理策略：{PathPolicy.CleanupModeName(job.CleanupMode)} · 终态：{JobStateRules.JobStatusLabel(job.Status)}");
        sb.AppendLine($"转换成功 {counts.Converted} 个（源 {FormatBytes(counts.ConvertedSourceBytes)} → 输出 {FormatBytes(convertedOutput)}）· 已清理 {counts.Cleaned} 个");
        sb.AppendLine($"实际释放空间 {FormatBytes(counts.ReleasedBytes)} · 待清理（预计可释放，尚未释放）{counts.PendingCleanup} 个 / {FormatBytes(counts.PendingCleanupBytes)}");
        sb.AppendLine($"失败 {counts.Failed} 个（原件保留）· 清理失败 {counts.CleanupFailed} 个（原件保留，输出仍在）· 跳过 {counts.Skipped} 个 · 取消 {counts.Cancelled} 个");
        sb.AppendLine($"元数据校验通过 {metadataPassed} 个 / 失败 {metadataFailed} 个 · 仍保留的 .orig 备份 {origRetained} 个");
        sb.AppendLine($"源质量档位：{(tiers.Count == 0 ? "—" : string.Join("，", tiers))}；每文件有效 quality/CRF 与命中原因见下表。");
        sb.AppendLine($"质量策略：{job.QualityPolicyVersion} · 基线 {job.Preset.Baseline} · 质量自适应 {(job.Preset.Adaptive ? "开" : "关")} · 提取源特征 {(job.Preset.ExtractSourceFeatures ? "开" : "关")}");
        sb.AppendLine("任务报告：manifest.json / manifest.csv（点击“打开报告目录”）。");
        ResultSummary = sb.ToString();
        ResultBanner = BuildBanner(job, counts);
        CurrentJobId = jobId;
    }

    private static string BuildBanner(JobRecord job, JobCounts counts)
    {
        var failures = counts.Failed + counts.CleanupFailed;
        return job.Status switch
        {
            JobStatus.Completed when counts.Converted == 0 =>
                $"已完成 · 全部跳过/保留，未转换任何文件（跳过 {counts.Skipped} 个）。",
            JobStatus.Completed =>
                $"已完成 · 转换成功 {counts.Converted} 个 · 已清理 {counts.Cleaned} 个 · 实际释放 {FormatBytes(counts.ReleasedBytes)}。" +
                (counts.Skipped > 0 ? $" 跳过 {counts.Skipped} 个（原因见下表）。" : ""),
            JobStatus.Partial =>
                $"部分完成 · 失败原件保留：{failures} 个（转换失败 {counts.Failed}，清理失败 {counts.CleanupFailed}）。已成功清理 {counts.Cleaned} 个，实际释放 {FormatBytes(counts.ReleasedBytes)}。",
            JobStatus.Failed =>
                $"失败 · 失败原件保留：{counts.Failed} 个（清理失败 {counts.CleanupFailed} 个）。未产生可清理的成功转换，实际释放 {FormatBytes(counts.ReleasedBytes)}。",
            JobStatus.Cancelled =>
                $"已取消 · 取消时未开始的转换不再处理，不执行未开始的清理；已删除的源文件不可恢复。待清理 {counts.PendingCleanup} 个的源文件仍保留，实际释放 {FormatBytes(counts.ReleasedBytes)}。",
            _ => "任务尚未结束。",
        };
    }

    private void RefreshJobs()
    {
        try
        {
            var rows = new List<JobRow>();
            foreach (var j in _store.ListJobs())
            {
                var c = _store.GetCounts(j.Id);
                rows.Add(new JobRow
                {
                    Id = j.Id, RootPath = j.RootPath, Mode = j.Mode == MediaMode.Image ? "图片" : "视频",
                    Cleanup = PathPolicy.CleanupModeName(j.CleanupMode), Status = JobStateRules.JobStatusLabel(j.Status),
                    Created = new DateTime(j.CreatedAtUtcTicks, DateTimeKind.Utc).ToLocalTime().ToString("yyyy-MM-dd HH:mm"),
                    Result = $"成功 {c.Converted} · 清理 {c.Cleaned} · 失败 {c.Failed} · 跳过 {c.Skipped} · 释放 {FormatBytes(c.ReleasedBytes)}",
                });
            }
            Jobs.Clear();
            foreach (var row in rows) Jobs.Add(row);
            HistorySummary = rows.Count == 0 ? "没有历史任务。" : $"共 {rows.Count} 个历史任务。打开已有任务不会改变其参数快照。";
        }
        catch (Exception ex)
        {
            HistorySummary = "读取任务历史失败：" + ex.Message;
        }
    }

    private void ViewSelectedJob()
    {
        if (SelectedHistoryJob is null) return;
        var job = _store.GetJob(SelectedHistoryJob.Id);
        if (job is null) return;
        CurrentJobId = job.Id;
        _phaseRunning = false;
        LoadResults(job.Id);
        RefreshCurrentSnapshot();
        SelectedTabIndex = 2;
        FooterStatus = $"已打开任务 {job.Id} 的结果（只读）。";
    }

    private void OpenReportDirectory()
    {
        if (CurrentJobId is null) { FooterStatus = "尚无任务结果可打开。"; return; }
        var job = _store.GetJob(CurrentJobId);
        if (job?.ReportDir is null || !Directory.Exists(job.ReportDir))
        {
            FooterStatus = "该任务尚未生成报告（任务需运行到终态）。可点击“重新生成报告”或等待任务结束。";
            return;
        }
        OpenPath(job.ReportDir);
    }

    private void OpenLogsDirectory()
    {
        Directory.CreateDirectory(_paths.LogsDir);
        OpenPath(_paths.LogsDir);
    }

    private void OpenPath(string path)
    {
        try
        {
            System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo { FileName = path, UseShellExecute = true });
        }
        catch (Exception ex)
        {
            FooterStatus = "无法打开目录：" + ex.Message;
        }
    }

    private async Task CheckToolsAsync()
    {
        var dataDirLine = $"\n\n数据目录：{_paths.DataDir}" + (_paths.IsFallback ? "（备用目录）" : "");
        try
        {
            var r = await _worker.RunAsync(["tools", "--self-test"]);
            ToolStatus = (r.StdOut + (string.IsNullOrWhiteSpace(r.StdErr) ? "" : "\n" + r.StdErr)).Trim() + dataDirLine;
        }
        catch (Exception ex)
        {
            ToolStatus = "无法运行 worker / 工具检查：" + ex.Message + dataDirLine;
        }
    }

    private void ResetDefaults()
    {
        _settingFromPreset = true;
        PresetName = "recommended";
        Baseline = _imageMode ? QualityPolicy.DefaultImageQuality : QualityPolicy.DefaultVideoCrf;
        _settingFromPreset = false;
        Adaptive = true;
        Extract = true;
        _concurrency = 2;
        OnPropertyChanged(nameof(Concurrency));
        _parallelJobs = 2;
        OnPropertyChanged(nameof(ParallelJobs));
        _cleanup = CleanupMode.AfterConversion;
        OnPropertyChanged(nameof(CleanupAfter));
        OnPropertyChanged(nameof(CleanupOnCommit));
        OnPropertyChanged(nameof(CleanupKeep));
        StartButtonText = PathPolicy.StartButtonText(_cleanup);
        OnPropertyChanged(nameof(CleanupDescription));
        InvalidatePreparation();
        FooterStatus = "已恢复推荐默认值（只影响之后新建的任务；不会修改已有任务的参数快照）。";
    }

    /// <summary>
    /// Multi-task parallelism from the GUI: run every READY task and every paused task through
    /// the worker's run-jobs command. Each job keeps its own F0-F8 state machine and job lock;
    /// the worker caps how many jobs run at once and each job uses its own file concurrency.
    /// </summary>
    private async Task RunPendingJobsAsync()
    {
        var candidates = _store.ListJobs()
            .Where(j => j.Status == JobStatus.Ready ||
                        ((j.Status is JobStatus.Running or JobStatus.Cleaning) && j.PauseRequested))
            .OrderBy(j => j.CreatedAtUtcTicks)
            .ToList();
        if (candidates.Count == 0)
        {
            FooterStatus = "没有待开始或已暂停的任务。可先对多个目录点击“扫描并预检”（不要点开始），它们会保持“待开始”并在历史中保留，然后回到这里并行运行。";
            return;
        }
        var ids = candidates.Select(j => j.Id).ToList();
        var parallel = Math.Clamp(_parallelJobs, 1, 16);
        _batchJobIds.Clear();
        _batchJobIds.AddRange(ids);
        FooterStatus = $"正在并行运行 {ids.Count} 个任务（最多 {parallel} 个同时）；每个任务的 F0–F8 安全规则与清理复核不变…";
        try
        {
            var args = new List<string> { "run-jobs" };
            args.AddRange(ids);
            args.Add("--parallel");
            args.Add(parallel.ToString(CultureInfo.InvariantCulture));
            args.Add("--json");
            var r = await _worker.RunAsync(args);
            if (string.IsNullOrWhiteSpace(r.StdOut))
            {
                FooterStatus = $"并行批次未返回结果（exit {r.ExitCode}）：{r.StdErr.Trim()}";
                return;
            }
            using var doc = JsonDocument.Parse(r.StdOut);
            if (doc.RootElement.ValueKind != JsonValueKind.Array)
            {
                FooterStatus = "无法解析并行批次结果。";
                return;
            }
            int completed = 0, partial = 0, failed = 0, errors = 0, cancelled = 0;
            var lines = new List<string>();
            foreach (var e in doc.RootElement.EnumerateArray())
            {
                var id = e.TryGetProperty("jobId", out var idProp) ? idProp.GetString() ?? "?" : "?";
                if (e.TryGetProperty("error", out var err) && err.ValueKind == JsonValueKind.String)
                {
                    errors++;
                    lines.Add($"{id}: {err.GetString()}");
                    continue;
                }
                if (!e.TryGetProperty("outcome", out var o) || o.ValueKind != JsonValueKind.Object) { errors++; continue; }
                var status = o.TryGetProperty("status", out var sp) ? sp.GetString() : null;
                switch (status)
                {
                    case "COMPLETED": completed++; break;
                    case "PARTIAL": partial++; break;
                    case "FAILED": failed++; break;
                    case "CANCELLED": cancelled++; break;
                    default: errors++; break;
                }
                lines.Add($"{id}: {status}");
            }
            FooterStatus = $"并行批次结束：{completed} 完成，{partial} 部分完成，{failed} 失败，{cancelled} 取消，{errors} 错误。" +
                           (lines.Count > 0 ? " " + string.Join("；", lines.Take(6)) : "") +
                           " 详情请刷新历史后选中任务查看结果。";
            SelectedTabIndex = 4;
        }
        catch (Exception ex)
        {
            FooterStatus = "并行运行失败：" + ex.Message;
        }
        finally
        {
            _batchJobIds.Clear();
            RefreshJobs();
        }
    }

    // ------------------------------------------------------------------ feature / duplicate UI

    private bool ValidateDuplicatesRoot(out string root)
    {
        root = DuplicatesRoot.Trim();
        if (string.IsNullOrWhiteSpace(root) || !Directory.Exists(root))
        {
            FooterStatus = "请选择存在的特征提取 / 重复分析目录。";
            return false;
        }
        return true;
    }

    private async Task ExtractFeaturesAsync()
    {
        if (!ValidateDuplicatesRoot(out var root)) return;
        FooterStatus = "正在提取特征（只写 file-fp.db，不修改媒体文件）…";
        try
        {
            var r = await _worker.RunAsync(["extract", root, "--mode", DuplicateScope, "--json"]);
            if (r.ExitCode != 0 && string.IsNullOrWhiteSpace(r.StdOut))
            {
                FooterStatus = $"特征提取失败：{r.StdErr.Trim()}";
                FeatureSummary = "特征提取失败，详见状态栏。";
                return;
            }
            var s = MediaSlimJson.FromJson<FeatureExtractionSummary>(r.StdOut);
            if (s is null) { FooterStatus = "无法解析特征提取结果。"; return; }
            var cov = s.Coverage;
            FeatureSummary =
                $"特征库：{s.DatabasePath}\n范围：{s.Scope} · 扫描 {s.FilesScanned} 个 · 新增 {s.Added} · 变更 {s.Changed} · 未变 {s.Unchanged}\n" +
                $"计算 {s.Computed} · 复用 {s.Reused}（父子库复制 {s.ReusedFromDonor}）· 对账 {s.Reconciled} · 失败 {s.Failed} · 不支持 {s.Unsupported} · 缺失 {s.Missing}\n" +
                $"index_state={s.IndexState} · last_complete_at={s.LastCompleteAt} · last_scan_at={s.LastScanAt}\n" +
                (cov is null ? "" : $"活跃 {cov.ActiveRows} · 已提取 {cov.ActiveOk} · 待对账 {cov.NeedsReconciliation} · 缺失特征 {cov.ActiveRows - cov.ActiveOk}\n") +
                (s.DonorDatabases.Count > 0 ? $"复用的父/子库：{string.Join("；", s.DonorDatabases)}（写入时会记录 feature_source_db）" : "未使用父/子库复用。");
            FooterStatus = $"特征提取完成：index_state={s.IndexState}。重复分析始终只读，不会自动提取缺失特征。";
        }
        catch (Exception ex)
        {
            FooterStatus = "特征提取失败：" + ex.Message;
        }
    }

    private async Task AnalyzeDuplicatesAsync()
    {
        if (!ValidateDuplicatesRoot(out var root)) return;
        FooterStatus = "正在只读分析当前目录的 file-fp.db（不修改媒体，不自动建库）…";
        try
        {
            var r = await _worker.RunAsync(["duplicates", root, "--json"]);
            if (r.ExitCode != 0)
            {
                FooterStatus = $"重复分析未运行：{r.StdErr.Trim()}";
                DuplicateSummary = "未建立指纹库或分析失败：请先运行特征提取。重复分析本身不建库、不补算缺失特征。";
                ExactRows.Clear(); ImageSimilarRows.Clear(); VideoSimilarRows.Clear();
                return;
            }
            var report = MediaSlimJson.FromJson<DuplicateReport>(r.StdOut);
            if (report is null) { FooterStatus = "无法解析重复分析结果。"; return; }
            DuplicateSummary =
                $"范围：{report.RootPath}\n指纹库：{report.DatabasePath}\n" +
                $"index_state={report.IndexState} · 已提取 {report.ExtractedOk}/{report.ActiveRows} · 缺失特征 {report.MissingFeatures} · 待对账 {report.NeedsReconciliation}\n" +
                $"最近完整：{report.LastCompleteAt} · 最近扫描：{report.LastScanAt} · 算法版本：{report.PhashAlgorithmVersion} / {report.KeyframeAlgorithmVersion}\n" +
                $"完全重复 {report.ExactGroups.Count} 组 · 图片相似候选 {report.ImageSimilar.Count} 对 · 视频相似候选 {report.VideoSimilar.Count} 对\n" +
                $"阈值：图片 pHash Hamming ≤ {report.Thresholds.HammingThreshold}，宽高比差 ≤ {report.Thresholds.MaxAspectRatioDifference:P0}，最小分辨率 {report.Thresholds.MinImageResolution}px；" +
                $"视频时长差 ≤ {report.Thresholds.VideoDurationTolerance:P0}，至少 {report.Thresholds.MinVideoFrameMatches} 张代表帧匹配。\n" +
                "以上相似结果均为“候选”，不是已确认重复；缺失特征/待对账行不参与配对。只读报告，本版本不提供删除重复项的入口。";
            ExactRows.Clear(); ImageSimilarRows.Clear(); VideoSimilarRows.Clear();
            foreach (var g in report.ExactGroups.Take(80))
            {
                var lines = string.Join("\n    ", g.Files.Select(f => $"{f.FullPath}  ({f.Size:N0} 字节 · {f.ContentMd5})"));
                ExactRows.Add($"【{g.Count} 个 · 合计可回收约 {FormatBytes(g.ReclaimableBytes)}】\n    {lines}");
            }
            if (report.ExactGroups.Count > 80) ExactRows.Add($"…还有 {report.ExactGroups.Count - 80} 组（导出报告查看全部）");
            foreach (var p in report.ImageSimilar.Take(120))
                ImageSimilarRows.Add($"距离 {p.HammingDistance} · 宽高比差 {p.AspectRatioDifference:P1} · {p.AlgorithmVersion}（candidate）\n    {p.A.FullPath}\n    ↔ {p.B.FullPath}");
            if (report.ImageSimilar.Count > 120) ImageSimilarRows.Add($"…还有 {report.ImageSimilar.Count - 120} 对（导出报告查看全部）");
            foreach (var p in report.VideoSimilar.Take(120))
                VideoSimilarRows.Add($"匹配 {p.MatchedKeyframes}/{p.ComparedFrames} 帧 · 时长差 {p.DurationDifferenceRatio:P1} · {p.AlgorithmVersion}（candidate）\n    {p.A.FullPath}\n    ↔ {p.B.FullPath}");
            if (report.VideoSimilar.Count > 120) VideoSimilarRows.Add($"…还有 {report.VideoSimilar.Count - 120} 对（导出报告查看全部）");
            FooterStatus = "重复分析完成（只读）。可导出 JSON/CSV；本版本不删除任何重复项。";
        }
        catch (Exception ex)
        {
            FooterStatus = "重复分析失败：" + ex.Message;
        }
    }

    private async Task ExportDuplicatesAsync()
    {
        if (!ValidateDuplicatesRoot(out var root)) return;
        try
        {
            var dir = Path.Combine(_paths.ReportsDir, "duplicates-" + DateTime.Now.ToString("yyyyMMdd-HHmmss"));
            var r = await _worker.RunAsync(["duplicates", root, "--out", dir]);
            if (r.ExitCode != 0)
            {
                FooterStatus = $"导出失败：{r.StdErr.Trim()}";
                return;
            }
            DuplicatesExportPath = dir;
            FooterStatus = $"重复分析报告已导出到 {dir}（duplicate-report.json / duplicate-report.csv）。未删除任何文件。";
        }
        catch (Exception ex)
        {
            FooterStatus = "导出失败：" + ex.Message;
        }
    }

    // ------------------------------------------------------------------ exit

    /// <summary>Called by the window before closing: persist a safe pause request for any active job.</summary>
    public async Task PauseCurrentForExitAsync()
    {
        if (_exitPrepared) return;
        _exitPrepared = true;
        try
        {
            var ids = new HashSet<string>(StringComparer.Ordinal);
            if (CurrentJobId is not null) ids.Add(CurrentJobId);
            foreach (var batchId in _batchJobIds) ids.Add(batchId);
            if (ids.Count == 0) return;
            var pauseRequested = false;
            foreach (var id in ids)
            {
                var job = _store.GetJob(id);
                if (job is null || JobStateRules.IsTerminalJobStatus(job.Status)) continue;
                await _worker.RunAsync(["pause", id]);
                pauseRequested = true;
            }
            if (pauseRequested)
                FooterStatus = "已请求安全暂停：worker 会在各自文件的安全边界停下并保留未完成任务，可在历史中 resume。";
        }
        catch
        {
            // Closing the window must not crash if the worker is unavailable.
        }
    }

    // ------------------------------------------------------------------ formatting

    private static string FormatPreflight(PreflightResult p)
    {
        var sb = new StringBuilder();
        sb.AppendLine($"清理策略：{p.CleanupMode}");
        sb.AppendLine(p.CleanupDescription);
        sb.AppendLine();
        sb.AppendLine($"候选 {p.CandidateCount} 个 · 跳过/说明 {p.SkippedCount} 条 · 预计清理 {p.EstimatedCleanupCount} 个 · 预计保留 {p.EstimatedRetainedCount} 个");
        if (p.EstimatedCleanupCount > 0)
            sb.AppendLine($"待清理预计可释放：{FormatBytes(p.EstimatedCleanupBytes)}（估算；清理成功后才计入实际释放）");
        sb.AppendLine($"预计空间峰值：{FormatBytes(p.PeakRequiredBytes)} · 可用：{(p.AvailableFreeBytes is null ? "未知" : FormatBytes(p.AvailableFreeBytes.Value))} · 差额：{FormatBytes(p.SpaceShortfallBytes)}（估算）");
        sb.AppendLine($"基线：{p.Baseline}（{p.BaselineLabel}）· 质量自适应：{(p.Adaptive ? "开启" : "关闭")} · 开始按钮：{p.StartButtonText}");
        sb.AppendLine($"单任务文件并发：{p.Concurrency}（可在 1–16 间调整；多个任务可在“历史与设置”页并行运行）");
        foreach (var t in p.TierSummary)
            sb.AppendLine($"  {t.Tier}：{t.Count} 个，有效参数 {t.MinEffective}..{t.MaxEffective}");
        if (p.SkippedByReason.Count > 0)
            sb.AppendLine("跳过/说明原因：" + string.Join("；", p.SkippedByReason.Select(kv => $"{kv.Key}={kv.Value}")));
        if (p.Reasons.Count > 0)
        {
            sb.AppendLine();
            sb.AppendLine("预检阻断（不能开始）：");
            foreach (var r in p.Reasons) sb.AppendLine("  ✗ " + r);
        }
        if (p.Warnings.Count > 0)
        {
            sb.AppendLine();
            foreach (var w in p.Warnings) sb.AppendLine("  · " + w);
        }
        sb.AppendLine();
        sb.AppendLine(p.Passed
            ? "预检通过。点击下方开始按钮后才开始处理；扫描、深度分析、预检均只读。"
            : "预检未通过：未开始任何处理，状态回到 DRAFT；修正后重新预检。");
        return sb.ToString();
    }

    public static string FormatBytes(long bytes) => bytes switch
    {
        < 1024 => $"{bytes} B",
        < 1024 * 1024 => $"{bytes / 1024.0:0.0} KiB",
        < 1024L * 1024 * 1024 => $"{bytes / 1048576.0:0.0} MiB",
        _ => $"{bytes / 1073741824.0:0.00} GiB",
    };
}
