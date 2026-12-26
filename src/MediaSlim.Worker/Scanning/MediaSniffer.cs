using MediaSlim.Core;

namespace MediaSlim.Worker.Scanning;

/// <summary>Content-first media classification using only the first bytes of the file.</summary>
public static class MediaSniffer
{
    private static readonly Dictionary<string, MediaKind> Extensions = new(StringComparer.OrdinalIgnoreCase)
    {
        [".jpg"] = MediaKind.Jpeg, [".jpeg"] = MediaKind.Jpeg, [".jpe"] = MediaKind.Jpeg, [".jfif"] = MediaKind.Jpeg,
        [".png"] = MediaKind.Png, [".tif"] = MediaKind.Tiff, [".tiff"] = MediaKind.Tiff,
        [".bmp"] = MediaKind.Bmp, [".dib"] = MediaKind.Bmp,
        [".webp"] = MediaKind.WebP, [".gif"] = MediaKind.Gif,
        [".heic"] = MediaKind.Heic, [".heif"] = MediaKind.Heic, [".hif"] = MediaKind.Heic,
        [".avif"] = MediaKind.Avif,
        [".cr2"] = MediaKind.Raw, [".cr3"] = MediaKind.Raw, [".nef"] = MediaKind.Raw, [".arw"] = MediaKind.Raw,
        [".dng"] = MediaKind.Raw, [".raf"] = MediaKind.Raw, [".rw2"] = MediaKind.Raw, [".orf"] = MediaKind.Raw,
        [".x3f"] = MediaKind.Raw, [".pef"] = MediaKind.Raw,
        [".jxl"] = MediaKind.OtherImage, [".jp2"] = MediaKind.OtherImage, [".j2k"] = MediaKind.OtherImage,
        [".psd"] = MediaKind.OtherImage, [".ico"] = MediaKind.OtherImage, [".tga"] = MediaKind.OtherImage,
        [".exr"] = MediaKind.OtherImage, [".hdr"] = MediaKind.OtherImage, [".svg"] = MediaKind.OtherImage,
        [".mp4"] = MediaKind.Mp4, [".m4v"] = MediaKind.Mp4, [".mov"] = MediaKind.Mov, [".qt"] = MediaKind.Mov,
        [".mkv"] = MediaKind.Mkv, [".mka"] = MediaKind.Mkv, [".avi"] = MediaKind.Avi, [".webm"] = MediaKind.WebM,
        [".flv"] = MediaKind.Flv, [".ts"] = MediaKind.MpegTs, [".m2ts"] = MediaKind.MpegTs, [".mts"] = MediaKind.MpegTs,
        [".wmv"] = MediaKind.Wmv, [".asf"] = MediaKind.Wmv,
        [".mpg"] = MediaKind.OtherVideo, [".mpeg"] = MediaKind.OtherVideo, [".vob"] = MediaKind.OtherVideo,
        [".3gp"] = MediaKind.OtherVideo, [".ogv"] = MediaKind.OtherVideo,
        [".xmp"] = MediaKind.Sidecar, [".aae"] = MediaKind.Sidecar,
    };

    public static MediaKind KindFromExtension(string fileName)
    {
        var ext = Path.GetExtension(fileName);
        return Extensions.TryGetValue(ext, out var kind) ? kind : MediaKind.Unknown;
    }

    public static bool IsImage(MediaKind kind) => kind is MediaKind.Jpeg or MediaKind.Png or MediaKind.Tiff or MediaKind.Bmp
        or MediaKind.WebP or MediaKind.Gif or MediaKind.Heic or MediaKind.Avif or MediaKind.Raw or MediaKind.OtherImage;

    public static bool IsVideo(MediaKind kind) => kind is MediaKind.Mp4 or MediaKind.Mov or MediaKind.Mkv or MediaKind.Avi
        or MediaKind.WebM or MediaKind.Flv or MediaKind.MpegTs or MediaKind.Wmv or MediaKind.OtherVideo;

    public static bool SameCategory(MediaKind a, MediaKind b) =>
        (IsImage(a) && IsImage(b)) || (IsVideo(a) && IsVideo(b)) || a == b;

    public static (MediaKind Kind, bool Suspicious) Sniff(string path, string fileName)
    {
        var initial = KindFromExtension(fileName);
        if (initial == MediaKind.Sidecar) return (initial, false);
        var bytes = ReadHead(path, 512);
        var kind = Detect(bytes, initial);
        var suspicious = initial != MediaKind.Unknown && initial != MediaKind.Sidecar && initial != kind;
        return (kind, suspicious);
    }

    private static byte[] ReadHead(string path, int count)
    {
        using var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete, 4096);
        var len = (int)Math.Min(Math.Max(fs.Length, 0), count);
        var bytes = new byte[len];
        var read = 0;
        while (read < len)
        {
            var n = fs.Read(bytes, read, len - read);
            if (n == 0) break;
            read += n;
        }
        if (read != len) Array.Resize(ref bytes, read);
        return bytes;
    }

    public static MediaKind Detect(byte[] b, MediaKind extensionHint = MediaKind.Unknown)
    {
        if (b.Length == 0) return MediaKind.Unknown;
        if (b.Length >= 3 && b[0] == 0xFF && b[1] == 0xD8 && b[2] == 0xFF) return MediaKind.Jpeg;
        if (b.Length >= 8 && b.AsSpan(0, 8).SequenceEqual(new byte[] { 0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A })) return MediaKind.Png;
        if (b.Length >= 6 && b[0] == 'G' && b[1] == 'I' && b[2] == 'F' && b[3] == '8' && (b[4] == '7' || b[4] == '9') && b[5] == 'a')
            return MediaKind.Gif;
        if (b.Length >= 12 && b[0] == 'R' && b[1] == 'I' && b[2] == 'F' && b[3] == 'F')
        {
            if (b[8] == 'W' && b[9] == 'E' && b[10] == 'B' && b[11] == 'P') return MediaKind.WebP;
            if (b[8] == 'A' && b[9] == 'V' && b[10] == 'I' && b[11] == ' ') return MediaKind.Avi;
        }
        if (b.Length >= 2 && b[0] == 'B' && b[1] == 'M') return MediaKind.Bmp;
        if (b.Length >= 4 && ((b[0] == 'I' && b[1] == 'I' && b[2] == 42 && b[3] == 0) ||
                              (b[0] == 'M' && b[1] == 'M' && b[2] == 0 && b[3] == 42)))
            return MediaSniffer.IsRawExtension(extensionHint) ? MediaKind.Raw : MediaKind.Tiff;
        if (IsRawExtension(extensionHint)) return MediaKind.Raw;
        if (b.Length >= 12 && b[4] == 'f' && b[5] == 't' && b[6] == 'y' && b[7] == 'p')
        {
            var brand = System.Text.Encoding.ASCII.GetString(b, 8, 4).ToLowerInvariant();
            if (brand is "avif" or "avis") return MediaKind.Avif;
            if (brand is "heic" or "heix" or "hevc" or "hevx" or "heim" or "heis" or "mif1" or "msf1") return MediaKind.Heic;
            if (brand is "qt  ") return MediaKind.Mov;
            return MediaKind.Mp4;
        }
        if (b.Length >= 4 && b[0] == 0x1A && b[1] == 0x45 && b[2] == 0xDF && b[3] == 0xA3)
        {
            var head = System.Text.Encoding.ASCII.GetString(b);
            return head.Contains("webm", StringComparison.OrdinalIgnoreCase) ? MediaKind.WebM : MediaKind.Mkv;
        }
        if (b.Length >= 4 && b[0] == 'F' && b[1] == 'L' && b[2] == 'V' && b[3] == 0x01) return MediaKind.Flv;
        if (b.Length >= 8 && b[0] == 0x30 && b[1] == 0x26 && b[2] == 0xB2 && b[3] == 0x75 && b[4] == 0x8E && b[5] == 0x66 && b[6] == 0xCF && b[7] == 0x11)
            return MediaKind.Wmv;
        if (b.Length >= 4 && b[0] == 0x00 && b[1] == 0x00 && b[2] == 0x01 && b[3] == 0xBA) return MediaKind.OtherVideo;
        if (b.Length > 376 && b[0] == 0x47 && b[188] == 0x47 && b[376] == 0x47) return MediaKind.MpegTs;
        return MediaKind.Unknown;
    }

    private static bool IsRawExtension(MediaKind kind) => kind == MediaKind.Raw;
}
