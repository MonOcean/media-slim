using System.Globalization;
using System.Collections.Concurrent;
using MediaSlim.Core;
using Microsoft.Data.Sqlite;

namespace MediaSlim.Data;

/// <summary>
/// The local task database (SQLite, WAL allowed). It stores job state, per-file state,
/// metadata checks, encoder attempts and the commit/cleanup journal used for recovery.
/// </summary>
public sealed class JobStore : IDisposable
{
    // One connection per thread: concurrent file workers share a JobStore but never
    // interleave commands on the same SqliteConnection. SQLite WAL + busy_timeout serialize writes.
    private readonly SqliteConnectionStringBuilder _connectionString;
    private readonly bool _readOnly;
    private readonly ThreadLocal<SqliteConnection> _threadConnection;
    private readonly ConcurrentBag<SqliteConnection> _allConnections = new();
    private bool _disposed;

    private const string JobColumns =
        "id,root_path,mode,cleanup_mode,preset_json,quality_policy_version,quality_policy_snapshot_json," +
        "status,created_at_utc_ticks,started_at_utc_ticks,finished_at_utc_ticks,pause_requested,cancel_requested," +
        "preflight_json,error_message,report_dir,concurrency";

    private const string FileColumns =
        "id,job_id,relative_path,original_path,final_output_path,backup_path,cleanup_target_path,detected_kind," +
        "source_size,source_mtime_utc_ticks,source_digest,metadata_baseline_json,source_quality_json," +
        "effective_params_json,state,output_size,output_digest,verify_result_json,lineage_id,error_code," +
        "error_message,released_bytes,extra_json,updated_at_utc_ticks";

    public string DatabasePath { get; }

    public JobStore(string databasePath) : this(databasePath, false)
    {
    }

    /// <summary>Read-only access is used by the GUI for polling; it never creates or migrates the database.</summary>
    public JobStore(string databasePath, bool readOnly)
    {
        DatabasePath = databasePath;
        var full = Path.GetFullPath(databasePath);
        _readOnly = readOnly;
        if (!readOnly) Directory.CreateDirectory(Path.GetDirectoryName(full)!);
        _connectionString = new SqliteConnectionStringBuilder
        {
            DataSource = full,
            Mode = readOnly ? SqliteOpenMode.ReadOnly : SqliteOpenMode.ReadWriteCreate,
            ForeignKeys = true,
            DefaultTimeout = 5,
            Pooling = false,
        };
        _threadConnection = new ThreadLocal<SqliteConnection>(CreateConnection);
        // Open the calling thread's connection immediately so schema setup below works.
        var _ = Connection;
        if (readOnly)
        {
            Execute("PRAGMA busy_timeout=5000; PRAGMA query_only=ON;");
            return;
        }
        Execute("PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; PRAGMA busy_timeout=5000; PRAGMA foreign_keys=ON;");
        EnsureSchema();
    }

    private SqliteConnection CreateConnection()
    {
        if (_disposed) throw new ObjectDisposedException(nameof(JobStore));
        var connection = new SqliteConnection(_connectionString.ToString());
        connection.Open();
        _allConnections.Add(connection);
        using var cmd = connection.CreateCommand();
        cmd.CommandText = _readOnly
            ? "PRAGMA busy_timeout=5000; PRAGMA query_only=ON;"
            : "PRAGMA busy_timeout=5000; PRAGMA foreign_keys=ON; PRAGMA synchronous=FULL;";
        cmd.ExecuteNonQuery();
        return connection;
    }

    public SqliteConnection Connection => _threadConnection.Value ?? throw new ObjectDisposedException(nameof(JobStore));

    private void EnsureSchema()
    {
        Execute("""
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    root_path TEXT NOT NULL,
                    mode INTEGER NOT NULL,
                    cleanup_mode INTEGER NOT NULL,
                    preset_json TEXT NOT NULL,
                    quality_policy_version TEXT NOT NULL,
                    quality_policy_snapshot_json TEXT NOT NULL,
                    status INTEGER NOT NULL,
                    created_at_utc_ticks INTEGER NOT NULL,
                    started_at_utc_ticks INTEGER NULL,
                    finished_at_utc_ticks INTEGER NULL,
                    pause_requested INTEGER NOT NULL DEFAULT 0,
                    cancel_requested INTEGER NOT NULL DEFAULT 0,
                    preflight_json TEXT NULL,
                    error_message TEXT NULL,
                    report_dir TEXT NULL,
                    concurrency INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS file_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                    relative_path TEXT NOT NULL,
                    original_path TEXT NOT NULL,
                    final_output_path TEXT NOT NULL,
                    backup_path TEXT NULL,
                    cleanup_target_path TEXT NOT NULL,
                    detected_kind INTEGER NOT NULL,
                    source_size INTEGER NOT NULL,
                    source_mtime_utc_ticks INTEGER NOT NULL,
                    source_digest TEXT NULL,
                    metadata_baseline_json TEXT NULL,
                    source_quality_json TEXT NULL,
                    effective_params_json TEXT NULL,
                    state INTEGER NOT NULL,
                    output_size INTEGER NULL,
                    output_digest TEXT NULL,
                    verify_result_json TEXT NULL,
                    lineage_id TEXT NULL,
                    error_code TEXT NULL,
                    error_message TEXT NULL,
                    released_bytes INTEGER NULL,
                    extra_json TEXT NULL,
                    updated_at_utc_ticks INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS ix_file_items_job_state ON file_items(job_id, state);
                CREATE INDEX IF NOT EXISTS ix_file_items_job_path ON file_items(job_id, original_path);
                CREATE TABLE IF NOT EXISTS metadata_checks (
                    file_item_id INTEGER PRIMARY KEY REFERENCES file_items(id) ON DELETE CASCADE,
                    required_fields_json TEXT NOT NULL,
                    missing_fields_json TEXT NOT NULL,
                    changed_fields_json TEXT NOT NULL,
                    passed INTEGER NOT NULL,
                    source_digest TEXT NULL,
                    output_digest TEXT NULL,
                    checked_at_utc_ticks INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS attempts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_item_id INTEGER NOT NULL REFERENCES file_items(id) ON DELETE CASCADE,
                    started_at_utc_ticks INTEGER NOT NULL,
                    finished_at_utc_ticks INTEGER NULL,
                    exit_code INTEGER NULL,
                    encoder TEXT NOT NULL,
                    actual_args_json TEXT NOT NULL,
                    stderr_tail TEXT NOT NULL,
                    actual_quality INTEGER NULL,
                    output_size INTEGER NULL
                );
                CREATE INDEX IF NOT EXISTS ix_attempts_file ON attempts(file_item_id);
                CREATE TABLE IF NOT EXISTS commit_journal (
                    file_item_id INTEGER PRIMARY KEY REFERENCES file_items(id) ON DELETE CASCADE,
                    job_id TEXT NOT NULL,
                    state TEXT NOT NULL,
                    original_path TEXT NOT NULL,
                    backup_path TEXT NULL,
                    temp_path TEXT NOT NULL,
                    final_output_path TEXT NOT NULL,
                    cleanup_target_path TEXT NOT NULL,
                    expected_source_size INTEGER NOT NULL,
                    expected_source_mtime_utc_ticks INTEGER NOT NULL,
                    expected_source_digest TEXT NOT NULL,
                    expected_output_size INTEGER NOT NULL,
                    expected_output_digest TEXT NOT NULL,
                    effective_param INTEGER NOT NULL,
                    updated_at_utc_ticks INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS ix_journal_job ON commit_journal(job_id);
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                INSERT OR IGNORE INTO meta(key,value) VALUES('schema_version','1');
                INSERT OR IGNORE INTO meta(key,value) VALUES('app_id','mediaslim');
                """);
    }

    public void Execute(string sql, params (string Name, object? Value)[] args)
    {
        using var cmd = Command(sql, args);
        cmd.ExecuteNonQuery();
    }

    private SqliteCommand Command(string sql, params (string Name, object? Value)[] args)
    {
        var cmd = Connection.CreateCommand();
        cmd.CommandText = sql;
        foreach (var (name, value) in args)
            cmd.Parameters.AddWithValue(name, value ?? DBNull.Value);
        return cmd;
    }

    public JobRecord CreateJob(JobRecord job)
    {
        if (string.IsNullOrWhiteSpace(job.Id)) job.Id = Guid.NewGuid().ToString("N");
        Execute("""
                INSERT INTO jobs(id,root_path,mode,cleanup_mode,preset_json,quality_policy_version,
                  quality_policy_snapshot_json,status,created_at_utc_ticks,started_at_utc_ticks,
                  finished_at_utc_ticks,pause_requested,cancel_requested,preflight_json,error_message,report_dir,concurrency)
                VALUES(@id,@root,@mode,@cleanup,@preset,@qpv,@qps,@status,@created,@started,@finished,
                  @pause,@cancel,@preflight,@error,@report,@concurrency);
                """,
            ("@id", job.Id), ("@root", job.RootPath), ("@mode", (int)job.Mode), ("@cleanup", (int)job.CleanupMode),
            ("@preset", MediaSlimJson.ToJson(job.Preset)), ("@qpv", job.QualityPolicyVersion),
            ("@qps", job.QualityPolicySnapshotJson), ("@status", (int)job.Status),
            ("@created", job.CreatedAtUtcTicks), ("@started", job.StartedAtUtcTicks),
            ("@finished", job.FinishedAtUtcTicks), ("@pause", job.PauseRequested ? 1 : 0),
            ("@cancel", job.CancelRequested ? 1 : 0), ("@preflight", job.PreflightJson),
            ("@error", job.ErrorMessage), ("@report", job.ReportDir), ("@concurrency", job.Concurrency));
        return job;
    }

    public void UpdateJob(JobRecord job)
    {
        Execute("""
                UPDATE jobs SET root_path=@root, mode=@mode, cleanup_mode=@cleanup, preset_json=@preset,
                  quality_policy_version=@qpv, quality_policy_snapshot_json=@qps, status=@status,
                  created_at_utc_ticks=@created, started_at_utc_ticks=@started, finished_at_utc_ticks=@finished,
                  pause_requested=@pause, cancel_requested=@cancel, preflight_json=@preflight,
                  error_message=@error, report_dir=@report, concurrency=@concurrency
                WHERE id=@id;
                """,
            ("@id", job.Id), ("@root", job.RootPath), ("@mode", (int)job.Mode), ("@cleanup", (int)job.CleanupMode),
            ("@preset", MediaSlimJson.ToJson(job.Preset)), ("@qpv", job.QualityPolicyVersion),
            ("@qps", job.QualityPolicySnapshotJson), ("@status", (int)job.Status),
            ("@created", job.CreatedAtUtcTicks), ("@started", job.StartedAtUtcTicks),
            ("@finished", job.FinishedAtUtcTicks), ("@pause", job.PauseRequested ? 1 : 0),
            ("@cancel", job.CancelRequested ? 1 : 0), ("@preflight", job.PreflightJson),
            ("@error", job.ErrorMessage), ("@report", job.ReportDir), ("@concurrency", job.Concurrency));
    }

    public JobRecord? GetJob(string id)
    {
        using var cmd = Command($"SELECT {JobColumns} FROM jobs WHERE id=@id", ("@id", id));
        using var r = cmd.ExecuteReader();
        return r.Read() ? ReadJob(r) : null;
    }

    public List<JobRecord> ListJobs(int limit = 200)
    {
        var list = new List<JobRecord>();
        using var cmd = Command($"SELECT {JobColumns} FROM jobs ORDER BY created_at_utc_ticks DESC LIMIT @limit", ("@limit", limit));
        using var r = cmd.ExecuteReader();
        while (r.Read()) list.Add(ReadJob(r));
        return list;
    }

    private static JobRecord ReadJob(SqliteDataReader r) => new()
    {
        Id = r.GetString(r.GetOrdinal("id")),
        RootPath = r.GetString(r.GetOrdinal("root_path")),
        Mode = (MediaMode)r.GetInt32(r.GetOrdinal("mode")),
        CleanupMode = (CleanupMode)r.GetInt32(r.GetOrdinal("cleanup_mode")),
        Preset = MediaSlimJson.FromJson<QualityPresetSnapshot>(r.GetString(r.GetOrdinal("preset_json"))) ?? new QualityPresetSnapshot(),
        QualityPolicyVersion = r.GetString(r.GetOrdinal("quality_policy_version")),
        QualityPolicySnapshotJson = r.GetString(r.GetOrdinal("quality_policy_snapshot_json")),
        Status = (JobStatus)r.GetInt32(r.GetOrdinal("status")),
        CreatedAtUtcTicks = r.GetInt64(r.GetOrdinal("created_at_utc_ticks")),
        StartedAtUtcTicks = r.IsDBNull(r.GetOrdinal("started_at_utc_ticks")) ? null : r.GetInt64(r.GetOrdinal("started_at_utc_ticks")),
        FinishedAtUtcTicks = r.IsDBNull(r.GetOrdinal("finished_at_utc_ticks")) ? null : r.GetInt64(r.GetOrdinal("finished_at_utc_ticks")),
        PauseRequested = r.GetInt64(r.GetOrdinal("pause_requested")) != 0,
        CancelRequested = r.GetInt64(r.GetOrdinal("cancel_requested")) != 0,
        PreflightJson = r.IsDBNull(r.GetOrdinal("preflight_json")) ? null : r.GetString(r.GetOrdinal("preflight_json")),
        ErrorMessage = r.IsDBNull(r.GetOrdinal("error_message")) ? null : r.GetString(r.GetOrdinal("error_message")),
        ReportDir = r.IsDBNull(r.GetOrdinal("report_dir")) ? null : r.GetString(r.GetOrdinal("report_dir")),
        Concurrency = r.GetInt32(r.GetOrdinal("concurrency")),
    };

    public void SetPauseRequested(string jobId, bool requested) =>
        Execute("UPDATE jobs SET pause_requested=@v WHERE id=@id", ("@v", requested ? 1 : 0), ("@id", jobId));

    public void SetCancelRequested(string jobId, bool requested) =>
        Execute("UPDATE jobs SET cancel_requested=@v WHERE id=@id", ("@v", requested ? 1 : 0), ("@id", jobId));

    public void UpdateStatus(string jobId, JobStatus status, bool? touchStarted = null, bool? touchFinished = null)
    {
        Execute("""
                UPDATE jobs SET status=@s,
                  started_at_utc_ticks = CASE WHEN @start=1 THEN COALESCE(started_at_utc_ticks,@now) ELSE started_at_utc_ticks END,
                  finished_at_utc_ticks = CASE WHEN @finish=1 THEN @now WHEN @finish=0 THEN NULL ELSE finished_at_utc_ticks END
                WHERE id=@id;
                """,
            ("@s", (int)status), ("@id", jobId), ("@now", DateTime.UtcNow.Ticks),
            ("@start", touchStarted == true ? 1 : 0), ("@finish", touchFinished == true ? 1 : 0));
    }

    public void UpdateFileItemFields(long id, FileState state, string? errorCode = null, string? errorMessage = null,
        string? sourceDigest = null, string? metadataBaselineJson = null, string? sourceQualityJson = null,
        string? effectiveParamsJson = null, long? outputSize = null, string? outputDigest = null,
        string? verifyResultJson = null, string? lineageId = null, long? releasedBytes = null,
        string? extraJson = null)
    {
        Execute("""
                UPDATE file_items SET state=@state,
                  error_code=COALESCE(@ec,error_code), error_message=COALESCE(@em,error_message),
                  source_digest=COALESCE(@sd,source_digest), metadata_baseline_json=COALESCE(@mb,metadata_baseline_json),
                  source_quality_json=COALESCE(@sq,source_quality_json), effective_params_json=COALESCE(@ep,effective_params_json),
                  output_size=COALESCE(@os,output_size), output_digest=COALESCE(@od,output_digest),
                  verify_result_json=COALESCE(@vr,verify_result_json), lineage_id=COALESCE(@li,lineage_id),
                  released_bytes=COALESCE(@rb,released_bytes), extra_json=COALESCE(@ex,extra_json),
                  updated_at_utc_ticks=@now
                WHERE id=@id;
                """,
            ("@state", (int)state), ("@ec", errorCode), ("@em", errorMessage), ("@sd", sourceDigest),
            ("@mb", metadataBaselineJson), ("@sq", sourceQualityJson), ("@ep", effectiveParamsJson),
            ("@os", outputSize), ("@od", outputDigest), ("@vr", verifyResultJson), ("@li", lineageId),
            ("@rb", releasedBytes), ("@ex", extraJson), ("@now", DateTime.UtcNow.Ticks), ("@id", id));
    }

    public long AddFileItem(FileRecord f)
    {
        using var cmd = Command("""
            INSERT INTO file_items(job_id,relative_path,original_path,final_output_path,backup_path,cleanup_target_path,
              detected_kind,source_size,source_mtime_utc_ticks,source_digest,metadata_baseline_json,source_quality_json,
              effective_params_json,state,output_size,output_digest,verify_result_json,lineage_id,error_code,error_message,
              released_bytes,extra_json,updated_at_utc_ticks)
            VALUES(@job,@rel,@orig,@final,@backup,@cleanup,@kind,@size,@mtime,@sd,@mb,@sq,@ep,@state,@os,@od,@vr,@li,@ec,@em,@rb,@ex,@updated);
            SELECT last_insert_rowid();
            """, FileArgs(f));
        var id = (long)(cmd.ExecuteScalar() ?? 0L);
        f.Id = id;
        return id;
    }

    public void AddFileItems(IEnumerable<FileRecord> items)
    {
        using var tx = Connection.BeginTransaction();
        foreach (var item in items)
        {
            using var cmd = Command("""
                INSERT INTO file_items(job_id,relative_path,original_path,final_output_path,backup_path,cleanup_target_path,
                  detected_kind,source_size,source_mtime_utc_ticks,source_digest,metadata_baseline_json,source_quality_json,
                  effective_params_json,state,output_size,output_digest,verify_result_json,lineage_id,error_code,error_message,
                  released_bytes,extra_json,updated_at_utc_ticks)
                VALUES(@job,@rel,@orig,@final,@backup,@cleanup,@kind,@size,@mtime,@sd,@mb,@sq,@ep,@state,@os,@od,@vr,@li,@ec,@em,@rb,@ex,@updated);
                SELECT last_insert_rowid();
                """, FileArgs(item));
            cmd.Transaction = tx;
            item.Id = (long)(cmd.ExecuteScalar() ?? 0L);
        }
        tx.Commit();
    }

    private static (string, object?)[] FileArgs(FileRecord f) =>
    [
        ("@job", f.JobId), ("@rel", f.RelativePath), ("@orig", f.OriginalPath), ("@final", f.FinalOutputPath),
        ("@backup", f.BackupPath), ("@cleanup", f.CleanupTargetPath), ("@kind", (int)f.DetectedKind),
        ("@size", f.SourceSize), ("@mtime", f.SourceMtimeUtcTicks), ("@sd", f.SourceDigest),
        ("@mb", f.MetadataBaselineJson), ("@sq", f.SourceQualityJson), ("@ep", f.EffectiveParamsJson),
        ("@state", (int)f.State), ("@os", f.OutputSize), ("@od", f.OutputDigest),
        ("@vr", f.VerifyResultJson), ("@li", f.LineageId), ("@ec", f.ErrorCode), ("@em", f.ErrorMessage),
        ("@rb", f.ReleasedBytes), ("@ex", f.ExtraJson),
        ("@updated", f.UpdatedAtUtcTicks == 0 ? DateTime.UtcNow.Ticks : f.UpdatedAtUtcTicks),
    ];

    public FileRecord? GetFileItem(long id)
    {
        using var cmd = Command($"SELECT {FileColumns} FROM file_items WHERE id=@id", ("@id", id));
        using var r = cmd.ExecuteReader();
        return r.Read() ? ReadFile(r) : null;
    }

    public List<FileRecord> GetFileItems(string jobId, FileState? state = null)
    {
        var list = new List<FileRecord>();
        var sql = $"SELECT {FileColumns} FROM file_items WHERE job_id=@job";
        if (state is not null) sql += " AND state=@state";
        sql += " ORDER BY id";
        using var cmd = state is null
            ? Command(sql, ("@job", jobId))
            : Command(sql, ("@job", jobId), ("@state", (int)state.Value));
        using var r = cmd.ExecuteReader();
        while (r.Read()) list.Add(ReadFile(r));
        return list;
    }

    private static FileRecord ReadFile(SqliteDataReader r)
    {
        string? S(string c) => r.IsDBNull(r.GetOrdinal(c)) ? null : r.GetString(r.GetOrdinal(c));
        long? L(string c) => r.IsDBNull(r.GetOrdinal(c)) ? null : r.GetInt64(r.GetOrdinal(c));
        return new FileRecord
        {
            Id = r.GetInt64(r.GetOrdinal("id")),
            JobId = r.GetString(r.GetOrdinal("job_id")),
            RelativePath = r.GetString(r.GetOrdinal("relative_path")),
            OriginalPath = r.GetString(r.GetOrdinal("original_path")),
            FinalOutputPath = r.GetString(r.GetOrdinal("final_output_path")),
            BackupPath = S("backup_path"),
            CleanupTargetPath = r.GetString(r.GetOrdinal("cleanup_target_path")),
            DetectedKind = (MediaKind)r.GetInt32(r.GetOrdinal("detected_kind")),
            SourceSize = r.GetInt64(r.GetOrdinal("source_size")),
            SourceMtimeUtcTicks = r.GetInt64(r.GetOrdinal("source_mtime_utc_ticks")),
            SourceDigest = S("source_digest"),
            MetadataBaselineJson = S("metadata_baseline_json"),
            SourceQualityJson = S("source_quality_json"),
            EffectiveParamsJson = S("effective_params_json"),
            State = (FileState)r.GetInt32(r.GetOrdinal("state")),
            OutputSize = L("output_size"),
            OutputDigest = S("output_digest"),
            VerifyResultJson = S("verify_result_json"),
            LineageId = S("lineage_id"),
            ErrorCode = S("error_code"),
            ErrorMessage = S("error_message"),
            ReleasedBytes = L("released_bytes"),
            ExtraJson = S("extra_json"),
            UpdatedAtUtcTicks = r.GetInt64(r.GetOrdinal("updated_at_utc_ticks")),
        };
    }

    public void UpdateFileItem(FileRecord f)
    {
        Execute("""
                UPDATE file_items SET job_id=@job, relative_path=@rel, original_path=@orig, final_output_path=@final,
                  backup_path=@backup, cleanup_target_path=@cleanup, detected_kind=@kind, source_size=@size,
                  source_mtime_utc_ticks=@mtime, source_digest=@sd, metadata_baseline_json=@mb,
                  source_quality_json=@sq, effective_params_json=@ep, state=@state, output_size=@os,
                  output_digest=@od, verify_result_json=@vr, lineage_id=@li, error_code=@ec, error_message=@em,
                  released_bytes=@rb, extra_json=@ex, updated_at_utc_ticks=@updated
                WHERE id=@id;
                """, [("@id", f.Id), .. FileArgs(f)]);
    }

    public void SaveMetadataCheck(MetadataCheckRecord c)
    {
        Execute("""
                INSERT INTO metadata_checks(file_item_id,required_fields_json,missing_fields_json,changed_fields_json,passed,
                  source_digest,output_digest,checked_at_utc_ticks)
                VALUES(@id,@req,@missing,@changed,@passed,@sd,@od,@now)
                ON CONFLICT(file_item_id) DO UPDATE SET required_fields_json=excluded.required_fields_json,
                  missing_fields_json=excluded.missing_fields_json, changed_fields_json=excluded.changed_fields_json,
                  passed=excluded.passed, source_digest=excluded.source_digest, output_digest=excluded.output_digest,
                  checked_at_utc_ticks=excluded.checked_at_utc_ticks;
                """,
            ("@id", c.FileItemId), ("@req", c.RequiredFieldsJson), ("@missing", c.MissingFieldsJson),
            ("@changed", c.ChangedFieldsJson), ("@passed", c.Passed ? 1 : 0), ("@sd", c.SourceDigest),
            ("@od", c.OutputDigest), ("@now", c.CheckedAtUtcTicks));
    }

    public MetadataCheckRecord? GetMetadataCheck(long fileItemId)
    {
        using var cmd = Command("SELECT * FROM metadata_checks WHERE file_item_id=@id", ("@id", fileItemId));
        using var r = cmd.ExecuteReader();
        if (!r.Read()) return null;
        return new MetadataCheckRecord
        {
            FileItemId = r.GetInt64(r.GetOrdinal("file_item_id")),
            RequiredFieldsJson = r.GetString(r.GetOrdinal("required_fields_json")),
            MissingFieldsJson = r.GetString(r.GetOrdinal("missing_fields_json")),
            ChangedFieldsJson = r.GetString(r.GetOrdinal("changed_fields_json")),
            Passed = r.GetInt64(r.GetOrdinal("passed")) != 0,
            SourceDigest = r.IsDBNull(r.GetOrdinal("source_digest")) ? null : r.GetString(r.GetOrdinal("source_digest")),
            OutputDigest = r.IsDBNull(r.GetOrdinal("output_digest")) ? null : r.GetString(r.GetOrdinal("output_digest")),
            CheckedAtUtcTicks = r.GetInt64(r.GetOrdinal("checked_at_utc_ticks")),
        };
    }

    public long AddAttempt(AttemptRecord a)
    {
        using var cmd = Command("""
                INSERT INTO attempts(file_item_id,started_at_utc_ticks,finished_at_utc_ticks,exit_code,encoder,
                  actual_args_json,stderr_tail,actual_quality,output_size)
                VALUES(@fid,@start,@finish,@exit,@enc,@args,@stderr,@q,@os);
                SELECT last_insert_rowid();
                """,
            ("@fid", a.FileItemId), ("@start", a.StartedAtUtcTicks), ("@finish", a.FinishedAtUtcTicks),
            ("@exit", a.ExitCode), ("@enc", a.Encoder), ("@args", a.ActualArgsJson), ("@stderr", a.StderrTail),
            ("@q", a.ActualQuality), ("@os", a.OutputSize));
        a.Id = (long)(cmd.ExecuteScalar() ?? 0L);
        return a.Id;
    }

    public List<AttemptRecord> GetAttempts(long fileItemId)
    {
        var list = new List<AttemptRecord>();
        using var cmd = Command("SELECT * FROM attempts WHERE file_item_id=@id ORDER BY id", ("@id", fileItemId));
        using var r = cmd.ExecuteReader();
        while (r.Read())
        {
            list.Add(new AttemptRecord
            {
                Id = r.GetInt64(r.GetOrdinal("id")),
                FileItemId = r.GetInt64(r.GetOrdinal("file_item_id")),
                StartedAtUtcTicks = r.GetInt64(r.GetOrdinal("started_at_utc_ticks")),
                FinishedAtUtcTicks = r.IsDBNull(r.GetOrdinal("finished_at_utc_ticks")) ? null : r.GetInt64(r.GetOrdinal("finished_at_utc_ticks")),
                ExitCode = r.IsDBNull(r.GetOrdinal("exit_code")) ? null : r.GetInt32(r.GetOrdinal("exit_code")),
                Encoder = r.GetString(r.GetOrdinal("encoder")),
                ActualArgsJson = r.GetString(r.GetOrdinal("actual_args_json")),
                StderrTail = r.GetString(r.GetOrdinal("stderr_tail")),
                ActualQuality = r.IsDBNull(r.GetOrdinal("actual_quality")) ? null : r.GetInt32(r.GetOrdinal("actual_quality")),
                OutputSize = r.IsDBNull(r.GetOrdinal("output_size")) ? null : r.GetInt64(r.GetOrdinal("output_size")),
            });
        }
        return list;
    }

    public void UpsertJournal(JournalRecord j)
    {
        Execute("""
                INSERT INTO commit_journal(file_item_id,job_id,state,original_path,backup_path,temp_path,final_output_path,
                  cleanup_target_path,expected_source_size,expected_source_mtime_utc_ticks,expected_source_digest,
                  expected_output_size,expected_output_digest,effective_param,updated_at_utc_ticks)
                VALUES(@id,@job,@state,@orig,@backup,@temp,@final,@cleanup,@ss,@sm,@sd,@os,@od,@ep,@now)
                ON CONFLICT(file_item_id) DO UPDATE SET job_id=excluded.job_id,state=excluded.state,
                  original_path=excluded.original_path,backup_path=excluded.backup_path,temp_path=excluded.temp_path,
                  final_output_path=excluded.final_output_path,cleanup_target_path=excluded.cleanup_target_path,
                  expected_source_size=excluded.expected_source_size,
                  expected_source_mtime_utc_ticks=excluded.expected_source_mtime_utc_ticks,
                  expected_source_digest=excluded.expected_source_digest,expected_output_size=excluded.expected_output_size,
                  expected_output_digest=excluded.expected_output_digest,effective_param=excluded.effective_param,
                  updated_at_utc_ticks=excluded.updated_at_utc_ticks;
                """,
            ("@id", j.FileItemId), ("@job", j.JobId), ("@state", j.State), ("@orig", j.OriginalPath),
            ("@backup", j.BackupPath), ("@temp", j.TempPath), ("@final", j.FinalOutputPath),
            ("@cleanup", j.CleanupTargetPath), ("@ss", j.ExpectedSourceSize),
            ("@sm", j.ExpectedSourceMtimeUtcTicks), ("@sd", j.ExpectedSourceDigest),
            ("@os", j.ExpectedOutputSize), ("@od", j.ExpectedOutputDigest), ("@ep", j.EffectiveParam),
            ("@now", DateTime.UtcNow.Ticks));
    }

    public JournalRecord? GetJournal(long fileItemId)
    {
        using var cmd = Command("SELECT * FROM commit_journal WHERE file_item_id=@id", ("@id", fileItemId));
        using var r = cmd.ExecuteReader();
        return r.Read() ? ReadJournal(r) : null;
    }

    public List<JournalRecord> GetJournals(string? jobId = null)
    {
        var list = new List<JournalRecord>();
        using var cmd = jobId is null
            ? Command("SELECT * FROM commit_journal ORDER BY updated_at_utc_ticks")
            : Command("SELECT * FROM commit_journal WHERE job_id=@job ORDER BY updated_at_utc_ticks", ("@job", jobId));
        using var r = cmd.ExecuteReader();
        while (r.Read()) list.Add(ReadJournal(r));
        return list;
    }

    private static JournalRecord ReadJournal(SqliteDataReader r) => new()
    {
        FileItemId = r.GetInt64(r.GetOrdinal("file_item_id")),
        JobId = r.GetString(r.GetOrdinal("job_id")),
        State = r.GetString(r.GetOrdinal("state")),
        OriginalPath = r.GetString(r.GetOrdinal("original_path")),
        BackupPath = r.IsDBNull(r.GetOrdinal("backup_path")) ? null : r.GetString(r.GetOrdinal("backup_path")),
        TempPath = r.GetString(r.GetOrdinal("temp_path")),
        FinalOutputPath = r.GetString(r.GetOrdinal("final_output_path")),
        CleanupTargetPath = r.GetString(r.GetOrdinal("cleanup_target_path")),
        ExpectedSourceSize = r.GetInt64(r.GetOrdinal("expected_source_size")),
        ExpectedSourceMtimeUtcTicks = r.GetInt64(r.GetOrdinal("expected_source_mtime_utc_ticks")),
        ExpectedSourceDigest = r.GetString(r.GetOrdinal("expected_source_digest")),
        ExpectedOutputSize = r.GetInt64(r.GetOrdinal("expected_output_size")),
        ExpectedOutputDigest = r.GetString(r.GetOrdinal("expected_output_digest")),
        EffectiveParam = r.GetInt32(r.GetOrdinal("effective_param")),
        UpdatedAtUtcTicks = r.GetInt64(r.GetOrdinal("updated_at_utc_ticks")),
    };

    public void DeleteJournal(long fileItemId) =>
        Execute("DELETE FROM commit_journal WHERE file_item_id=@id", ("@id", fileItemId));

    /// <summary>F6: persist COMMITTED and the metadata check, then remove the in-flight journal in one transaction.</summary>
    public void CommitSuccess(FileRecord item, MetadataCheckRecord? check)
    {
        using var tx = Connection.BeginTransaction();
        item.UpdatedAtUtcTicks = DateTime.UtcNow.Ticks;
        using (var cmd = Command("""
                    UPDATE file_items SET state=@state, source_digest=@sd, metadata_baseline_json=@mb,
                      source_quality_json=@sq, effective_params_json=@ep, output_size=@os, output_digest=@od,
                      verify_result_json=@vr, lineage_id=@li, error_code=NULL, error_message=NULL,
                      extra_json=@ex, updated_at_utc_ticks=@updated
                    WHERE id=@id;
                    """,
                   ("@state", (int)item.State), ("@sd", item.SourceDigest), ("@mb", item.MetadataBaselineJson),
                   ("@sq", item.SourceQualityJson), ("@ep", item.EffectiveParamsJson), ("@os", item.OutputSize),
                   ("@od", item.OutputDigest), ("@vr", item.VerifyResultJson), ("@li", item.LineageId),
                   ("@ex", item.ExtraJson), ("@updated", item.UpdatedAtUtcTicks), ("@id", item.Id)))
        {
            cmd.Transaction = tx;
            cmd.ExecuteNonQuery();
        }
        if (check is not null)
        {
            using var cmd = Command("""
                    INSERT INTO metadata_checks(file_item_id,required_fields_json,missing_fields_json,changed_fields_json,passed,
                      source_digest,output_digest,checked_at_utc_ticks) VALUES(@id,@req,@missing,@changed,@passed,@sd,@od,@now)
                    ON CONFLICT(file_item_id) DO UPDATE SET required_fields_json=excluded.required_fields_json,
                      missing_fields_json=excluded.missing_fields_json, changed_fields_json=excluded.changed_fields_json,
                      passed=excluded.passed, source_digest=excluded.source_digest, output_digest=excluded.output_digest,
                      checked_at_utc_ticks=excluded.checked_at_utc_ticks;
                    """,
                ("@id", check.FileItemId), ("@req", check.RequiredFieldsJson), ("@missing", check.MissingFieldsJson),
                ("@changed", check.ChangedFieldsJson), ("@passed", check.Passed ? 1 : 0),
                ("@sd", check.SourceDigest), ("@od", check.OutputDigest), ("@now", check.CheckedAtUtcTicks));
            cmd.Transaction = tx;
            cmd.ExecuteNonQuery();
        }
        using (var del = Command("DELETE FROM commit_journal WHERE file_item_id=@id", ("@id", item.Id)))
        {
            del.Transaction = tx;
            del.ExecuteNonQuery();
        }
        tx.Commit();
    }

    public JobCounts GetCounts(string jobId)
    {
        var items = GetFileItems(jobId);
        return JobStateRules.ComputeCounts(
            items.Select(i => i.State).ToList(),
            releasedBytes: items.Where(i => i.State == FileState.Cleaned).Sum(i => i.ReleasedBytes ?? 0),
            pendingCleanupBytes: items.Where(i => i.State is FileState.CleanupPending or FileState.Cleaning).Sum(i => i.SourceSize),
            convertedSourceBytes: items.Where(i => JobStateRules.IsConvertedSuccess(i.State)).Sum(i => i.SourceSize));
    }

    /// <summary>Task-record lookup used by feature extraction to assign output lineage.</summary>
    public (string LineageId, long FileItemId, string Role)? FindCommittedOutputLineage(string fullPath, string? contentMd5)
    {
        using var cmd = Command("""
                SELECT lineage_id,id FROM file_items
                WHERE lineage_id IS NOT NULL AND final_output_path=@p
                  AND state IN (4,5,6,7,10)
                  AND (@m IS NULL OR output_digest=@m)
                ORDER BY id DESC LIMIT 1
                """, ("@p", fullPath), ("@m", contentMd5));
        using var r = cmd.ExecuteReader();
        if (!r.Read()) return null;
        return (r.GetString(0), r.GetInt64(1), CatalogRoles.Output);
    }

    /// <summary>Task-record lookup used by independent extraction to reconcile source lineage.</summary>
    public (string LineageId, long FileItemId, string Role)? FindCommittedSourceLineage(string fullPath, string contentMd5)
    {
        using var cmd = Command("""
                SELECT lineage_id,id FROM file_items
                WHERE lineage_id IS NOT NULL AND source_digest=@m
                  AND (original_path=@p OR backup_path=@p)
                  AND state IN (4,5,6,7,10)
                ORDER BY id DESC LIMIT 1
                """, ("@p", fullPath), ("@m", contentMd5));
        using var r = cmd.ExecuteReader();
        if (!r.Read()) return null;
        return (r.GetString(0), r.GetInt64(1), CatalogRoles.Source);
    }

    /// <summary>Latest task item that referenced a source snapshot; used only for reconciliation.</summary>
    public (FileState State, string? LineageId, JobStatus JobStatus)? FindLatestSourceItem(string fullPath, string contentMd5)
    {
        using var cmd = Command("""
                SELECT f.state,f.lineage_id,j.status FROM file_items f JOIN jobs j ON j.id=f.job_id
                WHERE f.source_digest=@m AND (f.original_path=@p OR f.backup_path=@p)
                ORDER BY f.id DESC LIMIT 1
                """, ("@p", fullPath), ("@m", contentMd5));
        using var r = cmd.ExecuteReader();
        if (!r.Read()) return null;
        return ((FileState)r.GetInt32(0), r.IsDBNull(1) ? null : r.GetString(1), (JobStatus)r.GetInt32(2));
    }

    public string? GetSetting(string key)
    {
        using var cmd = Command("SELECT value FROM settings WHERE key=@k", ("@k", key));
        return cmd.ExecuteScalar() as string;
    }

    public void SetSetting(string key, string value) =>
        Execute("INSERT INTO settings(key,value) VALUES(@k,@v) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            ("@k", key), ("@v", value));

    public void Dispose()
    {
        if (_disposed) return;
        _disposed = true;
        try { _threadConnection.Dispose(); } catch { }
        foreach (var connection in _allConnections)
        {
            try { connection.Dispose(); } catch { }
        }
    }
}
