# Generates synthetic scanned pages with known text, for scoring OCR engines.
# Each page NN-name.jpg has its exact text beside it in NN-name.txt.
param([Parameter(Mandatory)][string]$OutDir)

Add-Type -AssemblyName System.Drawing
New-Item -ItemType Directory -Force $OutDir | Out-Null

$prose = @(
  'Quarterly service report, revision 4 (final draft)',
  'Prepared for Northwind Traders on 14 March 2025 by J. Okafor.',
  'The quick brown fox jumps over the lazy dog; 1,234 units shipped.',
  'Reference numbers: QX-7741-B, ZR-0058-K and INV/2025/00317.',
  'Net amount $18,450.75 plus 8.25% tax equals $19,972.94 in total.',
  'Tolerances are +/- 0.05 mm at 20 degrees, never above 0.1 mm.',
  'Call (555) 010-4477 or write to accounts@example.org today.',
  'Clause 7(b): "Either party may terminate with 30 days notice."',
  'Illegible lookalikes: O0o, Il1|, S5, B8, Z2, rn m, cl d, vv w.',
  'End of page - please initial here and return both copies.'
)

$table = @(
  @('Item', 'Description', 'Qty', 'Unit price', 'Amount'),
  @('A-1001', 'Widget assembly, grade B', '12', '$18.50', '$222.00'),
  @('A-1002', 'Hinge bracket, left', '40', '$2.15', '$86.00'),
  @('C-2210', 'Sealant, 300 ml tube', '6', '$7.99', '$47.94'),
  @('F-0007', 'Freight and handling', '1', '$31.75', '$31.75'),
  @('', 'Total due within 30 days', '', '', '$387.69')
)
$tableColumns = @(0.0, 1.1, 4.0, 4.7, 6.0)  # column starts, inches from the left margin

function New-Page([int]$dpi, [System.Drawing.Color]$paper) {
  $bmp = New-Object System.Drawing.Bitmap ([int](8.5 * $dpi)), ([int](11 * $dpi))
  $bmp.SetResolution($dpi, $dpi)
  $g = [System.Drawing.Graphics]::FromImage($bmp)
  $g.Clear($paper)
  $g.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::AntiAlias
  $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
  return $bmp, $g
}

function Save-Page($bmp, $g, [string]$name, [string[]]$truth, [int]$quality = 90) {
  $g.Dispose()
  $codec = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object { $_.MimeType -eq 'image/jpeg' }
  $params = New-Object System.Drawing.Imaging.EncoderParameters 1
  $params.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter ([System.Drawing.Imaging.Encoder]::Quality), ([long]$quality)
  $bmp.Save((Join-Path $OutDir "$name.jpg"), $codec, $params)
  $bmp.Dispose()
  [System.IO.File]::WriteAllLines((Join-Path $OutDir "$name.txt"), $truth, (New-Object System.Text.UTF8Encoding $false))
}

function Draw-Prose($g, [int]$dpi, [string]$family, [single]$points, $brush, [System.Drawing.FontStyle]$style = 'Regular') {
  $font = New-Object System.Drawing.Font $family, $points, $style
  $y = 1.0 * $dpi
  foreach ($line in $prose) {
    $g.DrawString($line, $font, $brush, [single](1.0 * $dpi), [single]$y)
    $y += $points / 72.0 * $dpi * 2.0
  }
  $font.Dispose()
}

$white = [System.Drawing.Color]::White
$black = [System.Drawing.Brushes]::Black

# 01 clean: 11 pt serif at 300 dpi - a good flatbed scan
$bmp, $g = New-Page 300 $white
Draw-Prose $g 300 'Times New Roman' 11 $black
Save-Page $bmp $g '01-clean' $prose

# 02 small print: 6 pt at 300 dpi
$bmp, $g = New-Page 300 $white
Draw-Prose $g 300 'Times New Roman' 6 $black
Save-Page $bmp $g '02-small-print' $prose

# 03 low resolution: 10 pt at 100 dpi - a fax or a screenshot
$bmp, $g = New-Page 100 $white
Draw-Prose $g 100 'Arial' 10 $black
Save-Page $bmp $g '03-low-resolution' $prose

# 04 skewed: page fed 4 degrees crooked
$bmp, $g = New-Page 300 $white
$g.TranslateTransform(1275, 1650); $g.RotateTransform(4); $g.TranslateTransform(-1275, -1650)
Draw-Prose $g 300 'Times New Roman' 11 $black
Save-Page $bmp $g '04-skewed' $prose

# 05 noisy: grey paper, speckle, heavy JPEG compression - a poor photocopy
$bmp, $g = New-Page 200 ([System.Drawing.Color]::FromArgb(214, 210, 200))
Draw-Prose $g 200 'Times New Roman' 11 (New-Object System.Drawing.SolidBrush ([System.Drawing.Color]::FromArgb(45, 45, 45)))
$random = New-Object System.Random 20251214   # fixed seed: the same page every run
$g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::None
for ($n = 0; $n -lt 60000; $n++) {
  $shade = $random.Next(40, 200)
  $dot = New-Object System.Drawing.SolidBrush ([System.Drawing.Color]::FromArgb($shade, $shade, $shade))
  $g.FillRectangle($dot, $random.Next($bmp.Width), $random.Next($bmp.Height), $random.Next(1, 3), $random.Next(1, 3))
  $dot.Dispose()
}
Save-Page $bmp $g '05-noisy-photocopy' $prose 25

# 06 table: columns of short values, where reading order matters
$bmp, $g = New-Page 300 $white
$font = New-Object System.Drawing.Font 'Arial', 10
$y = 1.0 * 300
foreach ($row in $table) {
  for ($c = 0; $c -lt $row.Count; $c++) {
    $g.DrawString($row[$c], $font, $black, [single]((1.0 + $tableColumns[$c]) * 300), [single]$y)
  }
  $y += 0.35 * 300
}
$font.Dispose()
Save-Page $bmp $g '06-table' ($table | ForEach-Object { ($_ | Where-Object { $_ -ne '' }) -join ' ' })

# 07 typewriter: monospaced bold
$bmp, $g = New-Page 300 $white
Draw-Prose $g 300 'Courier New' 10 $black 'Bold'
Save-Page $bmp $g '07-typewriter' $prose

# 08 italic
$bmp, $g = New-Page 300 $white
Draw-Prose $g 300 'Georgia' 11 $black 'Italic'
Save-Page $bmp $g '08-italic' $prose

# 09 faint: pale grey text on off-white - a worn thermal receipt
$bmp, $g = New-Page 200 ([System.Drawing.Color]::FromArgb(246, 244, 238))
Draw-Prose $g 200 'Arial' 10 (New-Object System.Drawing.SolidBrush ([System.Drawing.Color]::FromArgb(176, 176, 176)))
Save-Page $bmp $g '09-faint' $prose 60

# 10 sideways: a landscape page scanned a quarter turn round, with no orientation tag
$bmp, $g = New-Page 300 $white
Draw-Prose $g 300 'Times New Roman' 11 $black
$g.Dispose()
$bmp.RotateFlip([System.Drawing.RotateFlipType]::Rotate90FlipNone)
Save-Page $bmp $g '10-sideways' $prose

Get-ChildItem $OutDir -Filter *.jpg | Select-Object Name, Length
