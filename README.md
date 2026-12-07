# Atlas Data Extractor (temp1)

Type the name of a company listed on NSE. The tool then:

1. Finds the company's latest annual report on NSE and downloads it.
2. Reads the financial statement pages: revenue, profit, borrowings, cash flow and so on, both standalone and consolidated.
3. Checks every figure. A figure passes only if:
   - it is printed on the cited page,
   - the statement adds up,
   - it sits under the right standalone or consolidated heading,
   - it matches last year's stored figure.
4. Shows you what it found. Each page number is a link that opens the report at that page.

You then choose one of these:

- **Save to a file first:** downloads a CSV with every figure, its unit, page and a link to the page. Open it in Excel and check it. Nothing else changes.
- **Yes:** saves the figures that passed every check into `app\data\financials.csv` and adds the company to `app\data\companies.json`. Figures that failed a check are listed with the reason, never saved.
- **No:** nothing is saved.

Everything stays on your PC. The tool only opens at http://127.0.0.1:8090 on the same PC; it refuses other computers. It uses no AI and no API keys.

Windows only. Covers companies listed on NSE (India).

## Install (no Python or git needed)

Quickest: paste this into PowerShell. It downloads the release, extracts it and runs Install.bat.

```powershell
$z="$env:TEMP\ade.zip"; Invoke-WebRequest https://github.com/q2e4t6u8o0q2/atlas-data-extractor-temp1/releases/latest/download/AtlasDataExtractor-win64.zip -OutFile $z; Expand-Archive $z "$env:TEMP\ade" -Force; & "$env:TEMP\ade\AtlasDataExtractor\Install.bat"
```

Or by hand:

1. Download `AtlasDataExtractor-win64.zip` from the [Releases](../../releases/latest) page.
2. Right-click the zip, choose **Extract All**, and open the extracted folder.
3. Double-click **Install.bat**. It does two things:
   - copies the program to `%LOCALAPPDATA%\AtlasDataExtractor`,
   - puts an **Atlas Data Extractor** shortcut on your Desktop.
4. Double-click the Desktop shortcut. A black window opens (keep it open), then the tool opens in your browser.

If Windows shows "Windows protected your PC", click **More info**, then **Run anyway**. It appears because the .bat file isn't signed.

To skip installing, double-click **Atlas Data Extractor.bat** inside the extracted folder.

To update, extract a newer zip and run Install.bat again. The data you already saved is kept.

## Where your data is

Inside `%LOCALAPPDATA%\AtlasDataExtractor\app\`:

- `data\financials.csv`: saved figures, one row per company, year and scope.
- `data\companies.json`: companies added.
- `data\review\`: every figure found, with its checks and approvals.
- `library\originals\`: the downloaded annual reports (PDF).

The **Save to a file first** CSV goes to your browser's Downloads folder.

## Run from source

You need git and Python 3.12 on Windows. Most people should use the install above instead.

```powershell
git clone https://github.com/q2e4t6u8o0q2/atlas-data-extractor-temp1
cd atlas-data-extractor-temp1
& ".\Atlas Data Extractor.bat"
```

The first run makes a `.venv` and installs `requirements.txt`. Options: `--port 8091` and `--no-browser`.

## Build the release zip

```
powershell -ExecutionPolicy Bypass -File build_release.ps1 -Python C:\path\to\python3.12.exe
```

This makes `dist\AtlasDataExtractor-win64.zip`. It contains this folder, the official Python 3.12 embeddable build from python.org, and the packages.

## Limits

- **NSE blocks some networks.** Cloud servers and connections from outside India are often refused. A home connection in India works.
- **Only the latest annual report** on NSE is read. Its previous-year column gives a second year.
- **Some reports print in unusual layouts.** Figures the checks can't confirm are shown as failed, with the reason, so you can look them up yourself.
- **Prices, ratios and scores are not part of this tool.** They are part of Atlas.
