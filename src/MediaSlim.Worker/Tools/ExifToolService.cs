namespace MediaSlim.Worker.Tools;

/// <summary>Reads ExifTool JSON (groups kept, duplicate tags kept, numeric values enabled).</summary>
public sealed class ExifToolService
{
    private readonly ToolCommand _exiftool;

    public ExifToolService(ToolCommand exiftool) => _exiftool = exiftool;

    public async Task<string> ReadImageMetadataJsonAsync(string path, CancellationToken ct = default)
    {
        var r = await ProcessRunner.RunAsync(_exiftool,
            ["-j", "-G1", "-a", "-n", "--", path], TimeSpan.FromMinutes(2), ct);
        if (r.ExitCode != 0)
            throw new ToolExecutionException($"ExifTool failed: {r.Tail(800).Trim()}");
        if (string.IsNullOrWhiteSpace(r.StdOut))
            throw new ToolExecutionException("ExifTool returned no JSON");
        return r.StdOut;
    }
}
