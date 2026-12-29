namespace JpgToSearchablePdf;

/// <summary>A recognised word and its bounding box, in pixels of the upright image, origin at the top left.</summary>
public sealed record RecognizedWord(string Text, double X, double Y, double Width, double Height);

public sealed record RecognizedLine(IReadOnlyList<RecognizedWord> Words);

/// <summary>The text found on one image.</summary>
/// <param name="PixelWidth">Width of the upright image the word boxes refer to.</param>
/// <param name="PixelHeight">Height of the upright image the word boxes refer to.</param>
public sealed record RecognizedPage(int PixelWidth, int PixelHeight, IReadOnlyList<RecognizedLine> Lines)
{
    public int WordCount => Lines.Sum(line => line.Words.Count);
}

/// <summary>Reads the text on a JPEG image. The image is analysed upright, with its EXIF orientation applied.</summary>
public interface ITextRecognizer
{
    Task<RecognizedPage> RecognizeAsync(byte[] jpegBytes, CancellationToken cancellationToken);
}
