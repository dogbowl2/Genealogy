namespace JpgToSearchablePdf;

/// <summary>
/// Orders names the way a person reads a numbered sequence: runs of digits compare by numeric value,
/// so "page2" sorts before "page10" and "002" equals "2" until the ordinal tie-break.
/// Everything else compares case-insensitively. The order is total and deterministic.
/// </summary>
public sealed class NaturalFileNameComparer : IComparer<string>
{
    public static NaturalFileNameComparer Instance { get; } = new();

    public int Compare(string? x, string? y)
    {
        if (ReferenceEquals(x, y)) return 0;
        if (x is null) return -1;
        if (y is null) return 1;

        int i = 0, j = 0;
        while (i < x.Length && j < y.Length)
        {
            if (char.IsAsciiDigit(x[i]) && char.IsAsciiDigit(y[j]))
            {
                int startX = i, startY = j;
                while (i < x.Length && char.IsAsciiDigit(x[i])) i++;
                while (j < y.Length && char.IsAsciiDigit(y[j])) j++;

                // Without leading zeros, a longer digit run is a larger number; equal lengths compare digit by digit.
                var a = x.AsSpan(startX, i - startX).TrimStart('0');
                var b = y.AsSpan(startY, j - startY).TrimStart('0');
                if (a.Length != b.Length) return a.Length.CompareTo(b.Length);
                int byDigits = a.SequenceCompareTo(b);
                if (byDigits != 0) return byDigits;
            }
            else
            {
                int byChar = char.ToUpperInvariant(x[i]).CompareTo(char.ToUpperInvariant(y[j]));
                if (byChar != 0) return byChar;
                i++;
                j++;
            }
        }

        int byRemainder = (x.Length - i).CompareTo(y.Length - j);
        return byRemainder != 0 ? byRemainder : string.CompareOrdinal(x, y);
    }
}
