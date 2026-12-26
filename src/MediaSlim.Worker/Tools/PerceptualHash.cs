using System.Numerics;

namespace MediaSlim.Worker.Tools;

/// <summary>Pure managed 64-bit DCT perceptual hash. Input is a 32x32 8-bit grayscale frame.</summary>
public static class PerceptualHash
{
    public const int Size = 32;
    private static readonly double[,] CosTable = BuildCosTable();

    private static double[,] BuildCosTable()
    {
        var table = new double[Size, Size];
        for (var u = 0; u < Size; u++)
        {
            var alpha = u == 0 ? Math.Sqrt(1.0 / Size) : Math.Sqrt(2.0 / Size);
            for (var x = 0; x < Size; x++)
                table[u, x] = alpha * Math.Cos((2 * x + 1) * u * Math.PI / (2.0 * Size));
        }
        return table;
    }

    public static bool IsLowInformation(byte[] gray)
    {
        if (gray.Length == 0) return true;
        long sum = 0, sum2 = 0;
        int min = 255, max = 0;
        foreach (var p in gray) { sum += p; sum2 += (long)p * p; if (p < min) min = p; if (p > max) max = p; }
        var mean = sum / (double)gray.Length;
        var variance = sum2 / (double)gray.Length - mean * mean;
        var std = Math.Sqrt(Math.Max(0, variance));
        return std < 4.0 || max - min < 16;
    }

    public static ulong Compute(byte[] gray)
    {
        if (gray.Length != Size * Size)
            throw new ArgumentException($"expected {Size}x{Size}=1024 grayscale bytes, got {gray.Length}", nameof(gray));

        // Separable 2D DCT: rows then columns, keep the 8x8 low-frequency block.
        var tmp = new double[Size, Size];
        for (var y = 0; y < Size; y++)
            for (var u = 0; u < 8; u++)
            {
                var acc = 0.0;
                for (var x = 0; x < Size; x++) acc += gray[y * Size + x] * CosTable[u, x];
                tmp[y, u] = acc;
            }
        var coeff = new double[64];
        for (var v = 0; v < 8; v++)
            for (var u = 0; u < 8; u++)
            {
                var acc = 0.0;
                for (var y = 0; y < Size; y++) acc += tmp[y, u] * CosTable[v, y];
                coeff[v * 8 + u] = acc;
            }
        var sorted = (double[])coeff.Clone();
        Array.Sort(sorted);
        var median = sorted.Length % 2 == 0 ? (sorted[31] + sorted[32]) / 2.0 : sorted[32];
        ulong hash = 0;
        for (var i = 0; i < 64; i++)
            if (coeff[i] > median) hash |= 1UL << i;
        return hash;
    }

    public static int Hamming(ulong a, ulong b) => BitOperations.PopCount(a ^ b);

    public static string Hex(ulong hash) => hash.ToString("x16");
}
