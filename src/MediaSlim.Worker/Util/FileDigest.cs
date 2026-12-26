using System.Security.Cryptography;

namespace MediaSlim.Worker.Util;

public static class FileDigest
{
    public static string ComputeMd5(string path)
    {
        using var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete, 1 << 20,
            FileOptions.SequentialScan);
        return Convert.ToHexString(MD5.HashData(fs)).ToLowerInvariant();
    }

    public static bool TryComputeMd5(string path, out string md5)
    {
        md5 = "";
        try { md5 = ComputeMd5(path); return true; }
        catch (IOException) { return false; }
        catch (UnauthorizedAccessException) { return false; }
    }

    public static bool MatchesSnapshot(string path, long size, long mtimeTicks, string md5)
    {
        try
        {
            var fi = new FileInfo(path);
            if (!fi.Exists || fi.Length != size || fi.LastWriteTimeUtc.Ticks != mtimeTicks) return false;
            return string.Equals(ComputeMd5(path), md5, StringComparison.OrdinalIgnoreCase);
        }
        catch { return false; }
    }

    public static bool MatchesSnapshotOnly(string path, long size, long mtimeTicks)
    {
        try
        {
            var fi = new FileInfo(path);
            return fi.Exists && fi.Length == size && fi.LastWriteTimeUtc.Ticks == mtimeTicks;
        }
        catch { return false; }
    }

    public static bool MatchesFile(string path, long size, string md5)
    {
        try
        {
            var fi = new FileInfo(path);
            if (!fi.Exists || fi.Length != size) return false;
            return string.Equals(ComputeMd5(path), md5, StringComparison.OrdinalIgnoreCase);
        }
        catch { return false; }
    }
}
