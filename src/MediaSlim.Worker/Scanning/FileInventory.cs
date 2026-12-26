using MediaSlim.Core;

namespace MediaSlim.Worker.Scanning;

public sealed record InventoryFile(
    string FullPath,
    string RelativePath,
    string FileName,
    long SizeBytes,
    long MtimeUtcTicks,
    MediaKind InitialKind,
    MediaKind SniffedKind,
    bool Suspicious);

public sealed record InventoryResult(
    IReadOnlyList<InventoryFile> Files,
    IReadOnlyDictionary<string, int> SkipCounts,
    IReadOnlyList<string> Issues,
    int DirectoriesScanned);

/// <summary>
/// Recursive read-only inventory. Never follows symlinks/reparse points and skips
/// hidden/system/temp/fingerprint-database files and excluded directory names.
/// </summary>
public static class FileInventory
{
    public static InventoryResult Enumerate(string root)
    {
        var fullRoot = Path.GetFullPath(root);
        var files = new List<InventoryFile>();
        var skipCounts = new Dictionary<string, int>(StringComparer.Ordinal);
        var issues = new List<string>();
        var directories = 0;
        var stack = new Stack<string>();
        stack.Push(fullRoot);

        while (stack.Count > 0)
        {
            var dir = stack.Pop();
            directories++;
            IEnumerable<FileSystemInfo> items;
            try
            {
                items = new DirectoryInfo(dir).EnumerateFileSystemInfos("*", new EnumerationOptions
                {
                    RecurseSubdirectories = false,
                    IgnoreInaccessible = false,
                    AttributesToSkip = 0,
                    ReturnSpecialDirectories = false,
                    MatchCasing = MatchCasing.CaseInsensitive,
                });
                foreach (var item in items)
                {
                    if (item.LinkTarget is not null)
                    {
                        Add(skipCounts, "SYMLINK");
                        continue;
                    }
                    if ((item.Attributes & FileAttributes.ReparsePoint) != 0)
                    {
                        Add(skipCounts, "REPARSE_POINT");
                        continue;
                    }
                    if (item is DirectoryInfo)
                    {
                        if (PathPolicy.IsExcludedDirectoryName(item.Name)) Add(skipCounts, ErrorCodes.ExcludedDirectory);
                        else if (item.Name.StartsWith('.')) Add(skipCounts, "HIDDEN_DIRECTORY");
                        else stack.Push(item.FullName);
                        continue;
                    }
                    if (item is not FileInfo fi) continue;
                    if (PathPolicy.IsTempFileName(fi.Name) || PathPolicy.IsFingerprintDatabaseFileName(fi.Name))
                    {
                        Add(skipCounts, PathPolicy.IsTempFileName(fi.Name) ? ErrorCodes.ApplicationTemp : ErrorCodes.FingerprintDatabase);
                        continue;
                    }
                    if ((fi.Attributes & (FileAttributes.Hidden | FileAttributes.System)) != 0 || fi.Name.StartsWith('.'))
                    {
                        Add(skipCounts, ErrorCodes.HiddenOrSystem);
                        continue;
                    }

                    var initial = MediaSniffer.KindFromExtension(fi.Name);
                    MediaKind sniffed;
                    bool suspicious;
                    try
                    {
                        (sniffed, suspicious) = MediaSniffer.Sniff(fi.FullName, fi.Name);
                    }
                    catch (IOException) { Add(skipCounts, ErrorCodes.SourceUnreadable); continue; }
                    catch (UnauthorizedAccessException) { Add(skipCounts, ErrorCodes.SourceUnreadable); continue; }
                    files.Add(new InventoryFile(
                        fi.FullName,
                        Path.GetRelativePath(fullRoot, fi.FullName),
                        fi.Name,
                        fi.Length,
                        fi.LastWriteTimeUtc.Ticks,
                        initial,
                        sniffed,
                        suspicious));
                }
            }
            catch (UnauthorizedAccessException ex)
            {
                issues.Add($"cannot read directory: {dir}: {ex.Message}");
                Add(skipCounts, "NO_PERMISSION_DIRECTORY");
            }
            catch (IOException ex)
            {
                issues.Add($"directory read failed: {dir}: {ex.Message}");
                Add(skipCounts, "IO_ERROR_DIRECTORY");
            }
        }

        files.Sort((a, b) => string.CompareOrdinal(a.RelativePath, b.RelativePath));
        return new InventoryResult(files, skipCounts, issues, directories);
    }

    private static void Add(Dictionary<string, int> map, string key) =>
        map[key] = map.GetValueOrDefault(key) + 1;
}
