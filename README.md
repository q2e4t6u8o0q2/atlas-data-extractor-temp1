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

It also reads the company links from the same report (no extra download, about 2 seconds): group companies with % held, JVs, overseas units, forex, regional revenue, exports, share of inputs from India, MSME share, trading-house and dealer concentration. Each link has its page and a quote copied from that page. The links appear in a second card with tick boxes; untick any you do not want. **Yes** saves the ticked ones to `data\links.json`. The card also shows how many of the report's own listed subsidiaries were found, and a warning if something (for example the forex table) was not found.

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
- `data\links.json`: saved company links, each with its page and quote.
- `data\review\`: every figure found, with its checks and approvals.
- `library\originals\`: the downloaded annual reports (PDF).

The **Save to a file first** CSV goes to your browser's Downloads folder.

If you started the tool from inside the Claude desktop app, Windows keeps the folder somewhere else:
`%LOCALAPPDATA%\Packages\Claude_pzs8sxrjxfjjc\LocalCache\Local\AtlasDataExtractor\app\`.

## Getting the data into Atlas

By default the extractor saves to its own folder, not to Atlas. Atlas only lists companies that are in its own `data\companies.json`, so a company you extract won't show in Atlas until you import it.

### Save to the Atlas server too

Add a `server` entry to `app\settings.json` and **Yes** also sends the company to the Atlas server over SSH (the figures, approvals, report record, links and the report's pages/PDF/tables), then merges it there with `server_merge.py`: it adds what is new, keeps everything else on the server, and keeps a `.bak` of each file it changes. Sending twice changes nothing. If the copy fails, the page says so and has a **Send to server again** button; the save on this PC is kept either way.

```json
{"server": {"host": "<server address>", "user": "<ssh user>", "key": "C:/Users/<you>/.ssh/<key file>", "dir": "atlas"}}
```

`dir` is the Atlas folder on the server, relative to the home folder. The key must work without a password (Windows' own `ssh`/`scp` are used). Or set `ATLAS_SERVER` (user@host), `ATLAS_SERVER_KEY`, `ATLAS_SERVER_DIR`. Without it, nothing is sent.

### Save straight into Atlas (recommended on a PC that runs Atlas)

Tell the extractor where Atlas's data folder is, and **Yes** writes companies, figures, links and the downloaded reports there directly. Either:

- create `app\settings.json` next to `add_company.py`:

  ```json
  {"data_dir": "D:/IMP/Claude/Atlas/code/atlas-kanishk/data"}
  ```

- or set the environment variable `ATLAS_DATA` before starting it (the same variable Atlas reads; it wins over the file).

Reports go to the `library` folder next to that data folder (Atlas's layout); set `library_dir` / `ATLAS_LIBRARY` to put them elsewhere. Restart the extractor after changing either. Then you don't need the import script below.

### With the import script (recommended)

1. If you extracted on another PC, copy its `app\data` folder (at least `companies.json` and `financials.csv`) to this PC, for example to `D:\IMP\Claude\Atlas\import`.
2. Double-click `D:\IMP\Claude\Scripts\Import extractor data.cmd`.
3. Paste the path of that folder, or of either file in it, and press Enter. You can also drag the folder onto the .cmd file.
4. The script:
   - adds only the companies and figure rows Atlas doesn't have yet (running it twice adds nothing),
   - turns ALL-CAPS names into normal case ("TITAGARH RAIL SYSTEMS" becomes "Titagarh Rail Systems"),
   - keeps a `.bak` copy of each Atlas file before changing it,
   - downloads share prices for the new companies from Yahoo Finance (needs internet and the `yfinance` package).
5. When it says "Done", refresh the Atlas page. No restart needed.
6. To share the companies with the team, commit and push `data\companies.json` and `data\financials.csv` in the Atlas repo. Price files are not in git, so each PC fetches its own (step 4 does this).

The script writes to the Atlas copy set in the `ATLAS_DATA` line at the top of `D:\IMP\Claude\Scripts\import-extractor-data.py`. Change that line if you run Atlas from a different folder. To pick the folders from a command line instead:

```powershell
python D:\IMP\Claude\Scripts\import-extractor-data.py "<extractor data folder>" "<atlas data folder>"
```

Add `--no-prices` to skip the price download.

### By hand

1. Open the extractor's `companies.json`. Copy the new company's block (name, `symbol`, `aliases`) into the `"companies"` list of Atlas's `data\companies.json`. Keep a comma between blocks.
2. Open the extractor's `financials.csv`. Copy that company's rows (not the header line) and paste them at the bottom of Atlas's `data\financials.csv`. The columns match.
3. Fetch prices from the Atlas folder, using the symbol from step 1:

   ```powershell
   python -c "import fetch_prices as f; print(f.fetch('AETHER.NS'))"
   ```

4. Refresh the Atlas page.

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
