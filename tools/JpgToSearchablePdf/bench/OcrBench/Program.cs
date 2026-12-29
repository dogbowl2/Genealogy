using System.Diagnostics;
using System.Globalization;
using System.Text;
using System.Text.RegularExpressions;
using JpgToSearchablePdf;
using OcrBench;

// "OcrBench --probe" reports which on-device AI features Windows offers this program.
if (args is ["--probe"])
{
    Report("Text recognition", () => Microsoft.Windows.AI.Imaging.TextRecognizer.GetReadyState());
    Report("Image description", () => Microsoft.Windows.AI.Imaging.ImageDescriptionGenerator.GetReadyState());
    Report("Image scaler", () => Microsoft.Windows.AI.Imaging.ImageScaler.GetReadyState());
    Report("Language model", () => Microsoft.Windows.AI.Text.LanguageModel.GetReadyState());
    return 0;

    static void Report(string feature, Func<Microsoft.Windows.AI.AIFeatureReadyState> state)
    {
        try { Console.WriteLine($"{feature}: {state()}"); }
        catch (Exception ex) { Console.WriteLine($"{feature}: {ex.GetType().Name} 0x{ex.HResult:X8}"); }
    }
}

// Usage: OcrBench <folder of NN-name.jpg with NN-name.txt beside each> <folder for each engine's raw output>
if (args.Length != 2 || !Directory.Exists(args[0]))
{
    Console.Error.WriteLine("Usage: OcrBench <pages folder> <output folder>");
    return 2;
}

string pagesFolder = args[0], outputFolder = args[1];
Directory.CreateDirectory(outputFolder);

var engines = new List<(string Name, ITextRecognizer Engine)>();

var classic = WindowsTextRecognizer.Create("en-US");
if (classic.IsSuccess) engines.Add(("classic", classic.Value));
else Console.Error.WriteLine($"classic: {classic.Error}");

var ai = await WindowsAiTextRecognizer.CreateAsync();
if (ai.IsSuccess) engines.Add(("ai", ai.Value));
else Console.Error.WriteLine($"ai: {ai.Error}");

if (engines.Count == 0) return 1;

var pages = Directory.EnumerateFiles(pagesFolder, "*.jpg")
    .OrderBy(path => Path.GetFileName(path), NaturalFileNameComparer.Instance)
    .ToList();
var invariant = CultureInfo.InvariantCulture;

// One untimed pass per engine, so model loading is not charged to the first page.
foreach (var (_, engine) in engines)
    await engine.RecognizeAsync(await File.ReadAllBytesAsync(pages[0]), CancellationToken.None);

Console.WriteLine("page | engine | char errors % | words found % | ms");
Console.WriteLine("---|---|---|---|---");
var totals = engines.ToDictionary(e => e.Name, _ => (Errors: 0, Chars: 0, Found: 0, Words: 0, Ms: 0.0));

foreach (string path in pages)
{
    string name = Path.GetFileNameWithoutExtension(path);
    string truth = Normalize(await File.ReadAllTextAsync(Path.ChangeExtension(path, ".txt")));
    byte[] jpeg = await File.ReadAllBytesAsync(path);

    foreach (var (engineName, engine) in engines)
    {
        var clock = Stopwatch.StartNew();
        var page = await engine.RecognizeAsync(jpeg, CancellationToken.None);
        clock.Stop();

        string raw = string.Join('\n', page.Lines.Select(line => string.Join(' ', line.Words.Select(word => word.Text))));
        await File.WriteAllTextAsync(Path.Combine(outputFolder, $"{name}.{engineName}.txt"), raw, new UTF8Encoding(false));
        string read = Normalize(raw);

        // Character errors: edits needed to turn the engine's text into the true text, as a share of the true length.
        // Sensitive to reading order. Words found: share of the true words present anywhere in the output; ignores order.
        int errors = EditDistance(truth, read);
        var (found, words) = WordsFound(truth, read);
        var t = totals[engineName];
        totals[engineName] = (t.Errors + errors, t.Chars + truth.Length, t.Found + found, t.Words + words, t.Ms + clock.Elapsed.TotalMilliseconds);

        Console.WriteLine(string.Create(invariant,
            $"{name} | {engineName} | {100.0 * errors / truth.Length:F1} | {100.0 * found / words:F1} | {clock.Elapsed.TotalMilliseconds:F0}"));
    }
}

foreach (var (engineName, t) in totals)
    Console.WriteLine(string.Create(invariant,
        $"ALL | {engineName} | {100.0 * t.Errors / t.Chars:F1} | {100.0 * t.Found / t.Words:F1} | {t.Ms / pages.Count:F0} avg"));

return 0;

// Typographic quotes and dashes count as their plain forms, and runs of white space as one space:
// neither difference matters to someone searching the document.
static string Normalize(string text)
{
    text = text.Replace('‘', '\'').Replace('’', '\'').Replace('“', '"').Replace('”', '"')
               .Replace('–', '-').Replace('—', '-');
    return Regex.Replace(text, @"\s+", " ").Trim();
}

static int EditDistance(string a, string b)
{
    var previous = new int[b.Length + 1];
    var current = new int[b.Length + 1];
    for (int j = 0; j <= b.Length; j++) previous[j] = j;
    for (int i = 1; i <= a.Length; i++)
    {
        current[0] = i;
        for (int j = 1; j <= b.Length; j++)
        {
            int substitute = previous[j - 1] + (a[i - 1] == b[j - 1] ? 0 : 1);
            current[j] = Math.Min(substitute, Math.Min(previous[j] + 1, current[j - 1] + 1));
        }
        (previous, current) = (current, previous);
    }
    return previous[b.Length];
}

static (int Found, int Total) WordsFound(string truth, string read)
{
    var available = read.Split(' ', StringSplitOptions.RemoveEmptyEntries)
        .GroupBy(word => word).ToDictionary(group => group.Key, group => group.Count());
    string[] wanted = truth.Split(' ', StringSplitOptions.RemoveEmptyEntries);
    int found = 0;
    foreach (string word in wanted)
    {
        if (available.TryGetValue(word, out int left) && left > 0)
        {
            available[word] = left - 1;
            found++;
        }
    }
    return (found, wanted.Length);
}
