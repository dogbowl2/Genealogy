using JpgToSearchablePdf;
using Microsoft.Graphics.Imaging;
using Microsoft.Windows.AI;
using Microsoft.Windows.AI.Imaging;
using Windows.Graphics.Imaging;
using RecognizedLine = JpgToSearchablePdf.RecognizedLine;
using RecognizedWord = JpgToSearchablePdf.RecognizedWord;

namespace OcrBench;

/// <summary>
/// Text recognition with the on-device AI model of Copilot+ PCs (Windows App SDK, Microsoft.Windows.AI.Imaging).
/// It runs locally on the neural processor; nothing leaves the machine.
/// </summary>
public sealed class WindowsAiTextRecognizer : ITextRecognizer, IDisposable
{
    private readonly TextRecognizer _recognizer;

    private WindowsAiTextRecognizer(TextRecognizer recognizer) => _recognizer = recognizer;

    public static async Task<Result<WindowsAiTextRecognizer>> CreateAsync()
    {
        try
        {
            var state = TextRecognizer.GetReadyState();
            if (state != AIFeatureReadyState.Ready)
                return Result<WindowsAiTextRecognizer>.Fail($"The Windows AI text recogniser is not ready on this machine (state: {state}).");

            return Result<WindowsAiTextRecognizer>.Ok(new WindowsAiTextRecognizer(await TextRecognizer.CreateAsync()));
        }
        catch (Exception ex) when (ex is not OperationCanceledException)
        {
            return Result<WindowsAiTextRecognizer>.Fail($"The Windows AI text recogniser could not start: {ex.GetType().Name} 0x{ex.HResult:X8} {ex.Message}");
        }
    }

    public async Task<RecognizedPage> RecognizeAsync(byte[] jpegBytes, CancellationToken cancellationToken)
    {
        using var memory = new MemoryStream(jpegBytes, writable: false);
        using var stream = memory.AsRandomAccessStream();
        var decoder = await BitmapDecoder.CreateAsync(stream).AsTask(cancellationToken);
        using var bitmap = await decoder.GetSoftwareBitmapAsync(
            BitmapPixelFormat.Bgra8,
            BitmapAlphaMode.Premultiplied,
            new BitmapTransform(),
            ExifOrientationMode.RespectExifOrientation,
            ColorManagementMode.DoNotColorManage).AsTask(cancellationToken);

        using var buffer = ImageBuffer.CreateForSoftwareBitmap(bitmap);
        var result = await Task.Run(() => _recognizer.RecognizeTextFromImage(buffer), cancellationToken);

        var lines = new List<RecognizedLine>();
        foreach (var line in result.Lines ?? [])
        {
            var words = new List<RecognizedWord>();
            foreach (var word in line.Words ?? [])
            {
                // The model reports four corners, which may be tilted; the PDF text layer wants an upright box round them.
                var box = word.BoundingBox;
                double left = Math.Min(Math.Min(box.TopLeft.X, box.BottomLeft.X), Math.Min(box.TopRight.X, box.BottomRight.X));
                double right = Math.Max(Math.Max(box.TopLeft.X, box.BottomLeft.X), Math.Max(box.TopRight.X, box.BottomRight.X));
                double top = Math.Min(Math.Min(box.TopLeft.Y, box.TopRight.Y), Math.Min(box.BottomLeft.Y, box.BottomRight.Y));
                double bottom = Math.Max(Math.Max(box.TopLeft.Y, box.TopRight.Y), Math.Max(box.BottomLeft.Y, box.BottomRight.Y));
                words.Add(new RecognizedWord(word.Text, left, top, right - left, bottom - top));
            }
            lines.Add(new RecognizedLine(words));
        }

        return new RecognizedPage(bitmap.PixelWidth, bitmap.PixelHeight, lines);
    }

    public void Dispose() => _recognizer.Dispose();
}
