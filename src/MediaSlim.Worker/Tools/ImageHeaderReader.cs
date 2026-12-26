using System.Buffers.Binary;
using System.Text;
using MediaSlim.Core;

namespace MediaSlim.Worker.Tools;

/// <summary>
/// Reads only image headers (no full decode) for JPEG/PNG/BMP/TIFF/WebP: dimensions,
/// bit depth, alpha, HDR (more than 8 bits) and animation signals.
/// </summary>
public static class ImageHeaderReader
{
    public static bool TryReadHeader(string path, out ImageHeader header)
    {
        header = new ImageHeader(0, 0, 8, false, false, false);
        try
        {
            byte[] bytes;
            using (var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
            {
                var length = (int)Math.Min(fs.Length, 4 * 1024 * 1024);
                bytes = new byte[length];
                var read = 0;
                while (read < length)
                {
                    var n = fs.Read(bytes, read, length - read);
                    if (n == 0) break;
                    read += n;
                }
                if (read < length) Array.Resize(ref bytes, read);
            }
            if (bytes.Length < 12) return false;

            if (bytes[0] == 0xFF && bytes[1] == 0xD8) return TryJpeg(bytes, out header);
            if (bytes.AsSpan(0, 8).SequenceEqual(new byte[] { 0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A }))
                return TryPng(bytes, out header);
            if (bytes[0] == (byte)'B' && bytes[1] == (byte)'M') return TryBmp(bytes, out header);
            if ((bytes[0] == (byte)'I' && bytes[1] == (byte)'I' && bytes[2] == 42 && bytes[3] == 0) ||
                (bytes[0] == (byte)'M' && bytes[1] == (byte)'M' && bytes[2] == 0 && bytes[3] == 42))
                return TryTiff(bytes, out header);
            if (bytes[0] == (byte)'R' && bytes[1] == (byte)'I' && bytes[2] == (byte)'F' && bytes[3] == (byte)'F' &&
                bytes[8] == (byte)'W' && bytes[9] == (byte)'E' && bytes[10] == (byte)'B' && bytes[11] == (byte)'P')
                return TryWebp(bytes, out header);
        }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
        catch (ArgumentException) { }
        catch (IndexOutOfRangeException) { }
        return false;
    }

    private static bool TryJpeg(byte[] b, out ImageHeader header)
    {
        header = default!;
        var pos = 2;
        while (pos + 5 < b.Length)
        {
            if (b[pos] != 0xFF) { pos++; continue; }
            var marker = b[pos + 1];
            if (marker == 0xFF) { pos++; continue; }
            if (marker == 0xD8 || marker == 0x01 || (marker >= 0xD0 && marker <= 0xD7)) { pos += 2; continue; }
            if (marker == 0xDA) break;
            if (pos + 3 >= b.Length) break;
            var len = (b[pos + 2] << 8) | b[pos + 3];
            if (len < 2) break;
            if (IsSof(marker))
            {
                if (pos + 8 >= b.Length) break;
                var precision = b[pos + 4];
                var height = (b[pos + 5] << 8) | b[pos + 6];
                var width = (b[pos + 7] << 8) | b[pos + 8];
                if (width <= 0 || height <= 0) return false;
                header = new ImageHeader(width, height, precision, false, precision > 8, false);
                return true;
            }
            pos += 2 + len;
        }
        return false;
    }

    private static bool IsSof(byte m) => m is 0xC0 or 0xC1 or 0xC2 or 0xC3 or 0xC5 or 0xC6 or 0xC7 or 0xC9 or 0xCA or 0xCB or 0xCD or 0xCE or 0xCF;

    private static bool TryPng(byte[] b, out ImageHeader header)
    {
        header = default!;
        if (b.Length < 33) return false;
        var width = BinaryPrimitives.ReadInt32BigEndian(b.AsSpan(16, 4));
        var height = BinaryPrimitives.ReadInt32BigEndian(b.AsSpan(20, 4));
        var bitDepth = b[24];
        var colorType = b[25];
        if (width <= 0 || height <= 0) return false;
        var hasAlpha = colorType is 4 or 6;
        var animated = false;
        var pos = 8;
        while (pos + 12 <= b.Length)
        {
            var len = BinaryPrimitives.ReadInt32BigEndian(b.AsSpan(pos, 4));
            var type = Encoding.ASCII.GetString(b, pos + 4, 4);
            if (type == "tRNS") hasAlpha = true;
            else if (type == "acTL") animated = true;
            else if (type == "IDAT") break;
            if (len < 0) break;
            pos += 12 + len;
        }
        header = new ImageHeader(width, height, bitDepth, hasAlpha, bitDepth > 8, animated);
        return true;
    }

    private static bool TryBmp(byte[] b, out ImageHeader header)
    {
        header = default!;
        if (b.Length < 30) return false;
        var width = BinaryPrimitives.ReadInt32LittleEndian(b.AsSpan(18, 4));
        var height = BinaryPrimitives.ReadInt32LittleEndian(b.AsSpan(22, 4));
        var bpp = BinaryPrimitives.ReadUInt16LittleEndian(b.AsSpan(28, 2));
        if (width == 0 || height == 0) return false;
        height = Math.Abs(height);
        // BMP stores bits per pixel; 32bpp is 8 bits per channel. Treat 32bpp as
        // potentially transparent and 16bpp as lower precision but not HDR.
        header = new ImageHeader(Math.Abs(width), height, bpp == 32 || bpp == 24 ? 8 : 8, bpp == 32, false, false);
        return true;
    }

    private static bool TryTiff(byte[] b, out ImageHeader header)
    {
        header = default!;
        var little = b[0] == (byte)'I';
        var ifdOffset = little ? BinaryPrimitives.ReadUInt32LittleEndian(b.AsSpan(4, 4)) : BinaryPrimitives.ReadUInt32BigEndian(b.AsSpan(4, 4));
        if (ifdOffset > b.Length - 2) return false;
        var o = (int)ifdOffset;
        var count = little ? BinaryPrimitives.ReadUInt16LittleEndian(b.AsSpan(o, 2)) : BinaryPrimitives.ReadUInt16BigEndian(b.AsSpan(o, 2));
        o += 2;
        if (o + count * 12 + 4 > b.Length) return false;
        int width = 0, height = 0, bits = 0, samples = 0, extra = 0;
        for (var i = 0; i < count; i++)
        {
            var e = o + i * 12;
            var tag = little ? BinaryPrimitives.ReadUInt16LittleEndian(b.AsSpan(e, 2)) : BinaryPrimitives.ReadUInt16BigEndian(b.AsSpan(e, 2));
            var type = little ? BinaryPrimitives.ReadUInt16LittleEndian(b.AsSpan(e + 2, 2)) : BinaryPrimitives.ReadUInt16BigEndian(b.AsSpan(e + 2, 2));
            var n = little ? BinaryPrimitives.ReadUInt32LittleEndian(b.AsSpan(e + 4, 4)) : BinaryPrimitives.ReadUInt32BigEndian(b.AsSpan(e + 4, 4));
            if (tag is not (256 or 257 or 258 or 277 or 338)) continue;
            if (tag == 338) { extra = (int)Math.Min(n, 16); continue; }
            var value = type switch
            {
                3 => little ? BinaryPrimitives.ReadUInt16LittleEndian(b.AsSpan(e + 8, 2)) : BinaryPrimitives.ReadUInt16BigEndian(b.AsSpan(e + 8, 2)),
                4 => (int)(little ? BinaryPrimitives.ReadUInt32LittleEndian(b.AsSpan(e + 8, 4)) : BinaryPrimitives.ReadUInt32BigEndian(b.AsSpan(e + 8, 4))),
                _ => 0,
            };
            switch (tag)
            {
                case 256: width = value; break;
                case 257: height = value; break;
                case 258: bits = value; break;
                case 277: samples = value; break;
            }
        }
        if (width <= 0 || height <= 0) return false;
        if (bits <= 0) bits = 8;
        var next = o + count * 12;
        var nextOffset = little ? BinaryPrimitives.ReadUInt32LittleEndian(b.AsSpan(next, 4)) : BinaryPrimitives.ReadUInt32BigEndian(b.AsSpan(next, 4));
        var hasAlpha = extra > 0 || samples == 2 || samples == 4;
        header = new ImageHeader(width, height, bits, hasAlpha, bits > 8, nextOffset != 0);
        return true;
    }

    private static bool TryWebp(byte[] b, out ImageHeader header)
    {
        header = default!;
        var pos = 12;
        int width = 0, height = 0;
        var alpha = false;
        var animated = false;
        var got = false;
        while (pos + 8 <= b.Length)
        {
            var fourcc = Encoding.ASCII.GetString(b, pos, 4);
            var size = BinaryPrimitives.ReadUInt32LittleEndian(b.AsSpan(pos + 4, 4));
            var data = pos + 8;
            if (size > int.MaxValue || data + (int)Math.Min(size, 64) > b.Length) break;
            if (fourcc == "VP8X" && size >= 10)
            {
                var flags = b[data];
                alpha = (flags & 0x10) != 0;
                animated = (flags & 0x02) != 0;
                width = 1 + (b[data + 4] | (b[data + 5] << 8) | (b[data + 6] << 16));
                height = 1 + (b[data + 7] | (b[data + 8] << 8) | (b[data + 9] << 16));
                got = true;
                break;
            }
            if (fourcc == "VP8 " && size >= 10)
            {
                if (data + 10 <= b.Length && b[data + 3] == 0x9D && b[data + 4] == 0x01 && b[data + 5] == 0x2A)
                {
                    width = BinaryPrimitives.ReadUInt16LittleEndian(b.AsSpan(data + 6, 2)) & 0x3FFF;
                    height = BinaryPrimitives.ReadUInt16LittleEndian(b.AsSpan(data + 8, 2)) & 0x3FFF;
                    got = true;
                }
            }
            if (fourcc == "VP8L" && size >= 5)
            {
                var bits = BinaryPrimitives.ReadUInt32LittleEndian(b.AsSpan(data + 1, 4));
                width = (int)(bits & 0x3FFF) + 1;
                height = (int)((bits >> 14) & 0x3FFF) + 1;
                alpha = (bits & (1u << 28)) != 0;
                got = true;
            }
            if (fourcc == "ANIM") animated = true;
            pos = data + (int)size + ((int)size & 1);
        }
        if (!got || width <= 0 || height <= 0) return false;
        header = new ImageHeader(width, height, 8, alpha, false, animated);
        return true;
    }
}
