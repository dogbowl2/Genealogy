using Windows.Globalization;
using Windows.Graphics.Imaging;
using Windows.Media.Ocr;

namespace JpgToSearchablePdf;

/// <summary>Text recognition with the OCR engine built into Windows. It runs locally; nothing leaves the machine.</summary>
public sealed class WindowsTextRecognizer : ITextRecognizer
{
    private readonly OcrEngine _engine;

    private WindowsTextRecognizer(OcrEngine engine) => _engine = engine;

    /// <param name="languageTag">A BCP-47 tag such as "en-US", or null to use the languages of the Windows user profile.</param>
    public static Result<WindowsTextRecognizer> Create(string? languageTag)
    {
        string installed = string.Join(", ", OcrEngine.AvailableRecognizerLanguages.Select(l => l.LanguageTag));

        OcrEngine? engine;
        if (languageTag is null)
        {
            engine = OcrEngine.TryCreateFromUserProfileLanguages();
            if (engine is null)
                return Result<WindowsTextRecognizer>.Fail(
                    $"Windows has no OCR language installed for your profile languages. Installed OCR languages: {installed}.");
        }
        else
        {
            if (!Language.IsWellFormed(languageTag))
                return Result<WindowsTextRecognizer>.Fail($"'{languageTag}' is not a valid language tag.");
            engine = OcrEngine.TryCreateFromLanguage(new Language(languageTag));
            if (engine is null)
                return Result<WindowsTextRecognizer>.Fail(
                    $"Windows has no OCR language installed for '{languageTag}'. Installed OCR languages: {installed}.");
        }

        return Result<WindowsTextRecognizer>.Ok(new WindowsTextRecognizer(engine));
    }

    public string LanguageTag => _engine.RecognizerLanguage.LanguageTag;

    public async Task<RecognizedPage> RecognizeAsync(byte[] jpegBytes, CancellationToken cancellationToken)
    {
        using var memory = new MemoryStream(jpegBytes, writable: false);
        using var stream = memory.AsRandomAccessStream();
        var decoder = await BitmapDecoder.CreateAsync(stream).AsTask(cancellationToken);

        // The engine refuses images larger than its limit on either side; shrink those and report the size analysed,
        // so the caller can scale the word boxes back onto the page.
        var transform = new BitmapTransform();
        uint limit = OcrEngine.MaxImageDimension;
        uint width = decoder.PixelWidth, height = decoder.PixelHeight;
        if (width > limit || height > limit)
        {
            double scale = (double)limit / Math.Max(width, height);
            transform.ScaledWidth = Math.Max(1u, (uint)Math.Floor(width * scale));
            transform.ScaledHeight = Math.Max(1u, (uint)Math.Floor(height * scale));
            transform.InterpolationMode = BitmapInterpolationMode.Fant;
        }

        using var bitmap = await decoder.GetSoftwareBitmapAsync(
            BitmapPixelFormat.Bgra8,
            BitmapAlphaMode.Premultiplied,
            transform,
            ExifOrientationMode.RespectExifOrientation,
            ColorManagementMode.DoNotColorManage).AsTask(cancellationToken);

        var result = await _engine.RecognizeAsync(bitmap).AsTask(cancellationToken);

        var lines = new List<RecognizedLine>(result.Lines.Count);
        foreach (var line in result.Lines)
        {
            var words = new List<RecognizedWord>(line.Words.Count);
            foreach (var word in line.Words)
            {
                var box = word.BoundingRect;
                words.Add(new RecognizedWord(word.Text, box.X, box.Y, box.Width, box.Height));
            }
            lines.Add(new RecognizedLine(words));
        }

        return new RecognizedPage(bitmap.PixelWidth, bitmap.PixelHeight, lines);
    }
}
