# Tiger Tax Summary

A private, local tool that converts a Tiger Brokers activity statement CSV into a PDF workpaper for your accountant. 

## Open the tool 

Run `start.sh`. A Terminal window starts the local app and your browser opens automatically. Keep Terminal open while using the app; press Control-C there to stop it.

<img width="1198" height="742" alt="image" src="https://github.com/user-attachments/assets/1b5d0964-cfd4-43fc-9b4e-dde1ab40618e" />

1. Choose or drag in the original Tiger CSV.
2. Click **Review statement**.
3. Review the figures and flagged issues.
4. Download the **PDF summary**, or the **accountant pack** containing the PDF, audit CSV and JSON data.

The launcher uses Python 3 and installs ReportLab into `.venv` if necessary (internet is only needed to install that dependency). Subsequent statement processing stays on your computer. There are no remote fonts, analytics, bank logins or external uploads. The server listens only on `127.0.0.1` and selects an available port. Uploaded files are held in memory; temporary export files are removed after the download response.

## Command-line conversion

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python tax_summary.py Statement_55198855_20250701_20260630.csv
```

Optional: `--output-dir /path/to/folder`. To run the web app manually:

```sh
.venv/bin/python app.py --port 8765
```

## Report contents

- AUD broker-summary income, withholding, awards/rebates and closing balances.
- A separate review page covering source discrepancies and preparation assumptions.
- Original-currency paid dividends, unpaid dividends and credited interest.
- Holdings and detailed stock, FX, cash-transfer and rebate schedules.
- Cash reconciliation by currency and source row references.
- An audit CSV with every parsed DATA, TOTAL and HEADER_DATA field, including daily interest accruals and the cutoff-date exchange rates. CSV row references count logical records, so an embedded newline does not increment the reference.

Use the PDF together with the original broker statement. The JSON preserves source values as strings for precision, and the CSV neutralises formula-like source text when opened in spreadsheet software.

## Important findings in the supplied statement

The tool does not infer missing trades or calculate final taxable capital gains from the cash report. The June QQQ dividend payable in July is shown separately from paid dividends. Daily interest accruals are preserved, including repeated-looking entries, and closing unpaid interest is disclosed separately.

AUD figures reproduce Tiger's base-currency summaries. The cutoff-date exchange table is not used as a substitute for transaction-date tax FX rates. No final taxable-income total, tax payable, foreign tax offset entitlement, cost-base adjustment or CGT discount is calculated. The accountant determines the company's applicable recognition, forex, rebate and investment/trading treatment. Reference: [ATO translation (conversion) rules](https://www.ato.gov.au/businesses-and-organisations/corporate-tax-measures-and-assurance/foreign-exchange-gains-and-losses/translation-conversion-rules).

## Supported inputs and validation

Supports the supplied Tiger sectioned activity-statement layout with AUD base currency and a single Australian financial year. Other brokers and Tiger tax certificates use different formats. Missing headers, mismatched column counts, duplicate cash controls and cross-year statements are rejected rather than silently merged. Complex products require accountant review; no options/futures CGT matching is implemented.

```sh
.venv/bin/python -m unittest discover -s tests -v
```

The tests exercise the supplied statement's reconciliation, paid/accrued separation, duplicate controls, missing columns, date coverage and source references. ReportLab is the only application dependency. PDF visual inspection used PyMuPDF as a development-only dependency.
