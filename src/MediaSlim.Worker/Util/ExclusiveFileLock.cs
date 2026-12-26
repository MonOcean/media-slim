using System.Security.Cryptography;
using System.Text;

namespace MediaSlim.Worker.Util;

/// <summary>
/// Cross-process single-writer lock for a feature database, stored under the local app
/// data locks directory (never inside the media directory).
/// </summary>
public sealed class ExclusiveFileLock : IDisposable
{
    private FileStream? _stream;

    private ExclusiveFileLock(FileStream stream) => _stream = stream;

    public static ExclusiveFileLock Acquire(string locksDir, string key, TimeSpan timeout)
    {
        Directory.CreateDirectory(locksDir);
        var hash = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(key))).ToLowerInvariant();
        var path = Path.Combine(locksDir, hash + ".lock");
        var deadline = DateTime.UtcNow + timeout;
        while (true)
        {
            try
            {
                var fs = new FileStream(path, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
                return new ExclusiveFileLock(fs);
            }
            catch (IOException)
            {
                if (DateTime.UtcNow >= deadline)
                    throw new TimeoutException("another MediaSlim feature write task is using this file-fp.db");
                Thread.Sleep(150);
            }
        }
    }

    public void Dispose()
    {
        _stream?.Dispose();
        _stream = null;
    }
}
