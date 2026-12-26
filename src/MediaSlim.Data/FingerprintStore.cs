using System.Globalization;
using System.Text;
using MediaSlim.Core;
using Microsoft.Data.Sqlite;

namespace MediaSlim.Data;

/// <summary>
/// Per-directory feature database (file-fp.db). On SMB it uses a rollback journal
/// (journal_mode=DELETE), never WAL, and is written by a single writer with short
/// transactions. Duplicate analysis opens it read-only through the same class.
/// </summary>
public sealed class FingerprintStore : IDisposable
{
    public const string AppId = "mediaslim";
    public const string SchemaVersion = "1";
    public const string PhashAlgorithmVersion = "mediaslim-phash-dct-v1";
    public const string KeyframeAlgorithmVersion = "mediaslim-keyframe-v1";

    private readonly SqliteConnection _connection;
    public string DatabasePath { get; }
    public bool IsReadOnly { get; }

    private const string CatalogColumns =
        "id,full_path,content_md5,size,mtime_ticks,media_type,role,lineage_id,state,feature_state,feature_origin," +
        "feature_source_db,needs_reconciliation,created_at_ticks,updated_at_ticks";

    public FingerprintStore(string databasePath, bool readOnly = false)
    {
        DatabasePath = databasePath;
        IsReadOnly = readOnly;
        if (readOnly && !File.Exists(databasePath))
            throw new FileNotFoundException("fingerprint database does not exist", databasePath);
        var builder = new SqliteConnectionStringBuilder
        {
            DataSource = databasePath,
            Mode = readOnly ? SqliteOpenMode.ReadOnly : SqliteOpenMode.ReadWriteCreate,
            Pooling = false,
            ForeignKeys = true,
            DefaultTimeout = 5,
        };
        _connection = new SqliteConnection(builder.ToString());
        _connection.Open();
        if (!readOnly)
        {
            Execute("PRAGMA journal_mode=DELETE; PRAGMA synchronous=FULL; PRAGMA busy_timeout=5000; PRAGMA foreign_keys=ON;");
        }
        else
        {
            Execute("PRAGMA busy_timeout=5000; PRAGMA query_only=ON;");
        }
    }

    public SqliteConnection Connection => _connection;

    public bool IsInitialized()
    {
        try
        {
            var meta = ReadMeta();
            return meta.TryGetValue("app_id", out var app) && app == AppId;
        }
        catch (SqliteException)
        {
            return false;
        }
    }

    private void Execute(string sql, params (string Name, object? Value)[] args)
    {
        using var cmd = Command(sql, args);
        cmd.ExecuteNonQuery();
    }

    private SqliteCommand Command(string sql, params (string Name, object? Value)[] args)
    {
        var cmd = _connection.CreateCommand();
        cmd.CommandText = sql;
        foreach (var (name, value) in args) cmd.Parameters.AddWithValue(name, value ?? DBNull.Value);
        return cmd;
    }

    public void Initialize(string rootPath)
    {
        if (IsReadOnly) throw new InvalidOperationException("cannot initialize a read-only fingerprint database");
        if (IsInitialized()) return;
        Execute("""
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS catalog_file (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    full_path TEXT NOT NULL,
                    content_md5 TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    mtime_ticks INTEGER NOT NULL,
                    media_type TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'source',
                    lineage_id TEXT NULL,
                    state TEXT NOT NULL DEFAULT 'active',
                    feature_state TEXT NOT NULL DEFAULT 'pending',
                    feature_origin TEXT NOT NULL DEFAULT 'computed',
                    feature_source_db TEXT NULL,
                    needs_reconciliation INTEGER NOT NULL DEFAULT 0,
                    created_at_ticks INTEGER NOT NULL,
                    updated_at_ticks INTEGER NOT NULL,
                    UNIQUE(full_path, content_md5)
                );
                CREATE INDEX IF NOT EXISTS ix_catalog_md5 ON catalog_file(content_md5);
                CREATE INDEX IF NOT EXISTS ix_catalog_state ON catalog_file(state);
                CREATE INDEX IF NOT EXISTS ix_catalog_media_type ON catalog_file(media_type);
                CREATE INDEX IF NOT EXISTS ix_catalog_lineage ON catalog_file(lineage_id);
                CREATE TABLE IF NOT EXISTS image_fingerprint (
                    file_id INTEGER PRIMARY KEY REFERENCES catalog_file(id) ON DELETE CASCADE,
                    phash BLOB NOT NULL,
                    width INTEGER NOT NULL,
                    height INTEGER NOT NULL,
                    aspect_ratio REAL NOT NULL,
                    low_information INTEGER NOT NULL DEFAULT 0,
                    algo_version TEXT NOT NULL,
                    computed_at_ticks INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS video_fingerprint (
                    file_id INTEGER PRIMARY KEY REFERENCES catalog_file(id) ON DELETE CASCADE,
                    duration_ms INTEGER NOT NULL,
                    keyframe_count INTEGER NOT NULL,
                    width INTEGER NOT NULL,
                    height INTEGER NOT NULL,
                    aspect_ratio REAL NOT NULL,
                    algo_version TEXT NOT NULL,
                    computed_at_ticks INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS video_keyframe (
                    file_id INTEGER NOT NULL REFERENCES catalog_file(id) ON DELETE CASCADE,
                    seq INTEGER NOT NULL,
                    timestamp_ms INTEGER NOT NULL,
                    phash BLOB NOT NULL,
                    scene_score REAL NOT NULL,
                    low_information INTEGER NOT NULL DEFAULT 0,
                    thumb BLOB NULL,
                    PRIMARY KEY(file_id, seq)
                );
                CREATE TABLE IF NOT EXISTS feature_run (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    mode TEXT NOT NULL,
                    algorithm_version TEXT NOT NULL,
                    started_at_ticks INTEGER NOT NULL,
                    finished_at_ticks INTEGER NULL,
                    status TEXT NOT NULL,
                    counts_json TEXT NOT NULL DEFAULT '{}',
                    error TEXT NULL
                );
                """);
        var now = DateTime.UtcNow.Ticks;
        SetMetaIfMissing("app_id", AppId);
        SetMetaIfMissing("schema_version", SchemaVersion);
        SetMetaIfMissing("root_path_at_creation", rootPath);
        SetMetaIfMissing("created_at", now.ToString(CultureInfo.InvariantCulture));
        SetMetaIfMissing("phash_algo_version", PhashAlgorithmVersion);
        SetMetaIfMissing("keyframe_algo_version", KeyframeAlgorithmVersion);
        SetMetaIfMissing("last_scan_at", "");
        SetMetaIfMissing("last_complete_at", "");
        SetMetaIfMissing("index_state", "empty");
    }

    public Dictionary<string, string> ReadMeta()
    {
        var result = new Dictionary<string, string>(StringComparer.Ordinal);
        using var cmd = Command("SELECT key,value FROM meta");
        using var r = cmd.ExecuteReader();
        while (r.Read()) result[r.GetString(0)] = r.GetString(1);
        return result;
    }

    public string? GetMeta(string key) => ReadMeta().GetValueOrDefault(key);

    public void SetMeta(string key, string value) =>
        Execute("INSERT INTO meta(key,value) VALUES(@k,@v) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            ("@k", key), ("@v", value));

    private void SetMetaIfMissing(string key, string value) =>
        Execute("INSERT OR IGNORE INTO meta(key,value) VALUES(@k,@v)", ("@k", key), ("@v", value));

    public List<CatalogFileRecord> GetAllCatalogRows()
    {
        var list = new List<CatalogFileRecord>();
        using var cmd = Command($"SELECT {CatalogColumns} FROM catalog_file ORDER BY id");
        using var r = cmd.ExecuteReader();
        while (r.Read()) list.Add(ReadCatalog(r));
        return list;
    }

    public CatalogFileRecord? GetCatalogRow(long id)
    {
        using var cmd = Command($"SELECT {CatalogColumns} FROM catalog_file WHERE id=@id", ("@id", id));
        using var r = cmd.ExecuteReader();
        return r.Read() ? ReadCatalog(r) : null;
    }

    public CatalogFileRecord? GetActiveAtPath(string fullPath)
    {
        using var cmd = Command(
            $"SELECT {CatalogColumns} FROM catalog_file WHERE full_path=@p AND state='active' ORDER BY id DESC LIMIT 1",
            ("@p", fullPath));
        using var r = cmd.ExecuteReader();
        return r.Read() ? ReadCatalog(r) : null;
    }

    public CatalogFileRecord? FindSnapshot(string fullPath, string contentMd5)
    {
        using var cmd = Command(
            $"SELECT {CatalogColumns} FROM catalog_file WHERE full_path=@p AND content_md5=@m LIMIT 1",
            ("@p", fullPath), ("@m", contentMd5));
        using var r = cmd.ExecuteReader();
        return r.Read() ? ReadCatalog(r) : null;
    }

    private static CatalogFileRecord ReadCatalog(SqliteDataReader r)
    {
        string? S(string c) => r.IsDBNull(r.GetOrdinal(c)) ? null : r.GetString(r.GetOrdinal(c));
        return new CatalogFileRecord
        {
            Id = r.GetInt64(r.GetOrdinal("id")),
            FullPath = r.GetString(r.GetOrdinal("full_path")),
            ContentMd5 = r.GetString(r.GetOrdinal("content_md5")),
            Size = r.GetInt64(r.GetOrdinal("size")),
            MtimeTicks = r.GetInt64(r.GetOrdinal("mtime_ticks")),
            MediaType = r.GetString(r.GetOrdinal("media_type")) == "video" ? MediaMode.Video : MediaMode.Image,
            Role = r.GetString(r.GetOrdinal("role")),
            LineageId = S("lineage_id"),
            State = r.GetString(r.GetOrdinal("state")),
            FeatureState = r.GetString(r.GetOrdinal("feature_state")),
            FeatureOrigin = r.GetString(r.GetOrdinal("feature_origin")),
            FeatureSourceDb = S("feature_source_db"),
            NeedsReconciliation = r.GetInt64(r.GetOrdinal("needs_reconciliation")) != 0,
            CreatedAtTicks = r.GetInt64(r.GetOrdinal("created_at_ticks")),
            UpdatedAtTicks = r.GetInt64(r.GetOrdinal("updated_at_ticks")),
        };
    }

    public long InsertCatalog(CatalogFileRecord row)
    {
        using var cmd = Command("""
                INSERT INTO catalog_file(full_path,content_md5,size,mtime_ticks,media_type,role,lineage_id,state,
                  feature_state,feature_origin,feature_source_db,needs_reconciliation,created_at_ticks,updated_at_ticks)
                VALUES(@p,@m,@s,@mt,@t,@r,@l,@st,@fs,@fo,@fsd,@nr,@ca,@ua);
                SELECT last_insert_rowid();
                """,
            ("@p", row.FullPath), ("@m", row.ContentMd5), ("@s", row.Size), ("@mt", row.MtimeTicks),
            ("@t", row.MediaType == MediaMode.Video ? "video" : "image"), ("@r", row.Role), ("@l", row.LineageId),
            ("@st", row.State), ("@fs", row.FeatureState), ("@fo", row.FeatureOrigin),
            ("@fsd", row.FeatureSourceDb), ("@nr", row.NeedsReconciliation ? 1 : 0),
            ("@ca", row.CreatedAtTicks == 0 ? DateTime.UtcNow.Ticks : row.CreatedAtTicks),
            ("@ua", row.UpdatedAtTicks == 0 ? DateTime.UtcNow.Ticks : row.UpdatedAtTicks));
        var id = (long)(cmd.ExecuteScalar() ?? 0L);
        row.Id = id;
        return id;
    }

    public CatalogFileRecord UpsertActiveSnapshot(CatalogFileRecord row)
    {
        var existing = FindSnapshot(row.FullPath, row.ContentMd5);
        if (existing is not null)
        {
            Execute("""
                    UPDATE catalog_file SET size=@s, mtime_ticks=@mt, state=@st, role=@r, lineage_id=COALESCE(@l,lineage_id),
                      updated_at_ticks=@ua WHERE id=@id
                    """,
                ("@s", row.Size), ("@mt", row.MtimeTicks), ("@st", row.State), ("@r", row.Role),
                ("@l", row.LineageId), ("@ua", DateTime.UtcNow.Ticks), ("@id", existing.Id));
            existing.Size = row.Size;
            existing.MtimeTicks = row.MtimeTicks;
            existing.State = row.State;
            existing.Role = row.Role;
            existing.LineageId = row.LineageId ?? existing.LineageId;
            return existing;
        }
        // A different content snapshot at the same path supersedes the old active one.
        foreach (var old in GetActiveRowsAtPath(row.FullPath))
        {
            if (old.ContentMd5 == row.ContentMd5) continue;
            SetCatalogState(old.Id, CatalogStates.Superseded);
        }
        row.Id = InsertCatalog(row);
        return row;
    }

    public List<CatalogFileRecord> GetActiveRowsAtPath(string fullPath)
    {
        var list = new List<CatalogFileRecord>();
        using var cmd = Command(
            $"SELECT {CatalogColumns} FROM catalog_file WHERE full_path=@p AND state='active'", ("@p", fullPath));
        using var r = cmd.ExecuteReader();
        while (r.Read()) list.Add(ReadCatalog(r));
        return list;
    }

    public void SetCatalogState(long id, string state)
    {
        Execute("UPDATE catalog_file SET state=@st, updated_at_ticks=@ua WHERE id=@id",
            ("@st", state), ("@ua", DateTime.UtcNow.Ticks), ("@id", id));
    }

    public void SetFeatureState(long id, string featureState, string? error = null)
    {
        Execute("UPDATE catalog_file SET feature_state=@fs, updated_at_ticks=@ua WHERE id=@id",
            ("@fs", featureState), ("@ua", DateTime.UtcNow.Ticks), ("@id", id));
    }

    public void SaveImageFingerprint(ImageFingerprintRecord f)
    {
        Execute("""
                INSERT INTO image_fingerprint(file_id,phash,width,height,aspect_ratio,low_information,algo_version,computed_at_ticks)
                VALUES(@id,@h,@w,@he,@ar,@li,@av,@now)
                ON CONFLICT(file_id) DO UPDATE SET phash=excluded.phash,width=excluded.width,height=excluded.height,
                  aspect_ratio=excluded.aspect_ratio,low_information=excluded.low_information,
                  algo_version=excluded.algo_version,computed_at_ticks=excluded.computed_at_ticks;
                """,
            ("@id", f.FileId), ("@h", UlongToBytes(f.PHash)), ("@w", f.Width), ("@he", f.Height),
            ("@ar", f.Width <= 0 || f.Height <= 0 ? 0 : (double)f.Width / f.Height), ("@li", f.LowInformation ? 1 : 0),
            ("@av", f.AlgoVersion), ("@now", f.ComputedAtTicks == 0 ? DateTime.UtcNow.Ticks : f.ComputedAtTicks));
    }

    public ImageFingerprintRecord? GetImageFingerprint(long fileId)
    {
        using var cmd = Command("SELECT * FROM image_fingerprint WHERE file_id=@id", ("@id", fileId));
        using var r = cmd.ExecuteReader();
        if (!r.Read()) return null;
        return new ImageFingerprintRecord
        {
            FileId = fileId,
            PHash = BytesToUlong((byte[])r["phash"]),
            Width = r.GetInt32(r.GetOrdinal("width")),
            Height = r.GetInt32(r.GetOrdinal("height")),
            LowInformation = r.GetInt64(r.GetOrdinal("low_information")) != 0,
            AlgoVersion = r.GetString(r.GetOrdinal("algo_version")),
            ComputedAtTicks = r.GetInt64(r.GetOrdinal("computed_at_ticks")),
        };
    }

    public void SaveVideoFingerprint(VideoFingerprintRecord f)
    {
        Execute("""
                INSERT INTO video_fingerprint(file_id,duration_ms,keyframe_count,width,height,aspect_ratio,algo_version,computed_at_ticks)
                VALUES(@id,@dm,@kc,@w,@he,@ar,@av,@now)
                ON CONFLICT(file_id) DO UPDATE SET duration_ms=excluded.duration_ms,keyframe_count=excluded.keyframe_count,
                  width=excluded.width,height=excluded.height,aspect_ratio=excluded.aspect_ratio,
                  algo_version=excluded.algo_version,computed_at_ticks=excluded.computed_at_ticks;
                """,
            ("@id", f.FileId), ("@dm", f.DurationMs), ("@kc", f.KeyframeCount), ("@w", f.Width),
            ("@he", f.Height), ("@ar", f.Width <= 0 || f.Height <= 0 ? 0 : (double)f.Width / f.Height),
            ("@av", f.AlgoVersion), ("@now", f.ComputedAtTicks == 0 ? DateTime.UtcNow.Ticks : f.ComputedAtTicks));
    }

    public VideoFingerprintRecord? GetVideoFingerprint(long fileId)
    {
        using var cmd = Command("SELECT * FROM video_fingerprint WHERE file_id=@id", ("@id", fileId));
        using var r = cmd.ExecuteReader();
        if (!r.Read()) return null;
        return new VideoFingerprintRecord
        {
            FileId = fileId,
            DurationMs = r.GetInt64(r.GetOrdinal("duration_ms")),
            KeyframeCount = r.GetInt32(r.GetOrdinal("keyframe_count")),
            Width = r.GetInt32(r.GetOrdinal("width")),
            Height = r.GetInt32(r.GetOrdinal("height")),
            AlgoVersion = r.GetString(r.GetOrdinal("algo_version")),
            ComputedAtTicks = r.GetInt64(r.GetOrdinal("computed_at_ticks")),
        };
    }

    public void ReplaceKeyframes(long fileId, IEnumerable<VideoKeyframeRecord> frames)
    {
        using var tx = _connection.BeginTransaction();
        using (var del = Command("DELETE FROM video_keyframe WHERE file_id=@id", ("@id", fileId)))
        {
            del.Transaction = tx;
            del.ExecuteNonQuery();
        }
        foreach (var k in frames)
        {
            using var cmd = Command("""
                    INSERT INTO video_keyframe(file_id,seq,timestamp_ms,phash,scene_score,low_information,thumb)
                    VALUES(@id,@seq,@ts,@h,@ss,@li,@th);
                    """,
                ("@id", fileId), ("@seq", k.Seq), ("@ts", k.TimestampMs), ("@h", UlongToBytes(k.PHash)),
                ("@ss", k.SceneScore), ("@li", k.LowInformation ? 1 : 0), ("@th", k.Thumb));
            cmd.Transaction = tx;
            cmd.ExecuteNonQuery();
        }
        tx.Commit();
    }

    public List<VideoKeyframeRecord> GetKeyframes(long fileId)
    {
        var list = new List<VideoKeyframeRecord>();
        using var cmd = Command("SELECT * FROM video_keyframe WHERE file_id=@id ORDER BY seq", ("@id", fileId));
        using var r = cmd.ExecuteReader();
        while (r.Read())
        {
            list.Add(new VideoKeyframeRecord
            {
                FileId = fileId,
                Seq = r.GetInt32(r.GetOrdinal("seq")),
                TimestampMs = r.GetInt64(r.GetOrdinal("timestamp_ms")),
                PHash = BytesToUlong((byte[])r["phash"]),
                SceneScore = r.GetDouble(r.GetOrdinal("scene_score")),
                LowInformation = r.GetInt64(r.GetOrdinal("low_information")) != 0,
                Thumb = r.IsDBNull(r.GetOrdinal("thumb")) ? null : (byte[])r["thumb"],
            });
        }
        return list;
    }

    public long StartRun(string mode, long startedTicks)
    {
        using var cmd = Command("""
                INSERT INTO feature_run(mode,algorithm_version,started_at_ticks,status,counts_json)
                VALUES(@m,@av,@start,'running','{}');
                SELECT last_insert_rowid();
                """, ("@m", mode), ("@av", $"{PhashAlgorithmVersion}/{KeyframeAlgorithmVersion}"), ("@start", startedTicks));
        return (long)(cmd.ExecuteScalar() ?? 0L);
    }

    public void FinishRun(long runId, long finishedTicks, string status, string countsJson, string? error = null)
    {
        Execute("UPDATE feature_run SET finished_at_ticks=@f,status=@s,counts_json=@c,error=@e WHERE id=@id",
            ("@f", finishedTicks), ("@s", status), ("@c", countsJson), ("@e", error), ("@id", runId));
    }

    public FeatureCoverage GetCoverage()
    {
        var meta = ReadMeta();
        using var cmd = Command("""
                SELECT COUNT(*) AS total,
                  COALESCE(SUM(CASE WHEN state='active' THEN 1 ELSE 0 END),0) AS active,
                  COALESCE(SUM(CASE WHEN state='active' AND feature_state='ok' THEN 1 ELSE 0 END),0) AS ok,
                  COALESCE(SUM(CASE WHEN state='active' AND feature_state='pending' THEN 1 ELSE 0 END),0) AS pending,
                  COALESCE(SUM(CASE WHEN state='active' AND feature_state='failed' THEN 1 ELSE 0 END),0) AS failed,
                  COALESCE(SUM(CASE WHEN state='active' AND feature_state='unsupported' THEN 1 ELSE 0 END),0) AS unsupported,
                  COALESCE(SUM(CASE WHEN state='active' AND media_type='image' THEN 1 ELSE 0 END),0) AS images,
                  COALESCE(SUM(CASE WHEN state='active' AND media_type='video' THEN 1 ELSE 0 END),0) AS videos,
                  COALESCE(SUM(CASE WHEN state='active' AND needs_reconciliation=1 THEN 1 ELSE 0 END),0) AS reconcile
                FROM catalog_file;
                """);
        using var r = cmd.ExecuteReader();
        r.Read();
        return new FeatureCoverage
        {
            TotalRows = r.GetInt32(r.GetOrdinal("total")),
            ActiveRows = r.GetInt32(r.GetOrdinal("active")),
            ActiveOk = r.GetInt32(r.GetOrdinal("ok")),
            ActivePending = r.GetInt32(r.GetOrdinal("pending")),
            ActiveFailed = r.GetInt32(r.GetOrdinal("failed")),
            ActiveUnsupported = r.GetInt32(r.GetOrdinal("unsupported")),
            ActiveImages = r.GetInt32(r.GetOrdinal("images")),
            ActiveVideos = r.GetInt32(r.GetOrdinal("videos")),
            NeedsReconciliation = r.GetInt32(r.GetOrdinal("reconcile")),
            IndexState = meta.GetValueOrDefault("index_state", "empty"),
            LastCompleteAt = meta.GetValueOrDefault("last_complete_at", ""),
            LastScanAt = meta.GetValueOrDefault("last_scan_at", ""),
        };
    }

    public List<CatalogFileRecord> GetActiveRows(MediaMode? mode = null)
    {
        var list = new List<CatalogFileRecord>();
        var sql = $"SELECT {CatalogColumns} FROM catalog_file WHERE state='active'";
        if (mode is not null) sql += " AND media_type=@m";
        sql += " ORDER BY id";
        using var cmd = mode is null
            ? Command(sql)
            : Command(sql, ("@m", mode == MediaMode.Video ? "video" : "image"));
        using var r = cmd.ExecuteReader();
        while (r.Read()) list.Add(ReadCatalog(r));
        return list;
    }

    /// <summary>Rows that write tasks may reconcile (lineage supplied later from the task database).</summary>
    public int ReconcileLineage(long id, string lineageId, string role)
    {
        return Change("""
                UPDATE catalog_file SET lineage_id=@l, role=@r, needs_reconciliation=0, updated_at_ticks=@now
                WHERE id=@id AND lineage_id IS NULL
                """, ("@l", lineageId), ("@r", role), ("@now", DateTime.UtcNow.Ticks), ("@id", id));
    }

    public void SetLineageAndRole(long id, string lineageId, string role, bool clearReconciliation = true)
    {
        Execute("""
                UPDATE catalog_file SET lineage_id=@l, role=@r, needs_reconciliation=@nr, updated_at_ticks=@now
                WHERE id=@id
                """, ("@l", lineageId), ("@r", role), ("@nr", clearReconciliation ? 0 : 1),
            ("@now", DateTime.UtcNow.Ticks), ("@id", id));
    }

    public int RebindingSourcePath(long id, string backupPath)
    {
        return Change("UPDATE catalog_file SET full_path=@p, updated_at_ticks=@now WHERE id=@id",
            ("@p", backupPath), ("@now", DateTime.UtcNow.Ticks), ("@id", id));
    }

    public int Change(string sql, params (string Name, object? Value)[] args)
    {
        using var cmd = Command(sql, args);
        return cmd.ExecuteNonQuery();
    }

    private static byte[] UlongToBytes(ulong value)
    {
        var bytes = new byte[8];
        System.Buffers.Binary.BinaryPrimitives.WriteUInt64BigEndian(bytes, value);
        return bytes;
    }

    public static ulong BytesToUlong(byte[] bytes)
    {
        if (bytes.Length != 8) throw new ArgumentException("pHash must be 8 bytes", nameof(bytes));
        return System.Buffers.Binary.BinaryPrimitives.ReadUInt64BigEndian(bytes);
    }

    public static string PHashHex(ulong phash) => phash.ToString("x16", CultureInfo.InvariantCulture);

    public void Dispose()
    {
        try { _connection.Dispose(); } catch { /* best effort */ }
    }
}
