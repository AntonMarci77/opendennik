# OpenDenník

**Free, open-source double-entry accounting software for small Slovak companies (s. r. o.). It runs on your own computer.**

[Slovenská verzia](README.md) | [Guide in Slovak: closing 2026 in a small company that is not a VAT payer](docs/uzavretie-roka-2026.md)

![Corporate income tax for 2026 in the sample company](docs/img/dan-z-prijmov.png)

## What it does

- journal, general ledger, open items, cash book, the Slovak chart of accounts
- issued invoices as PDF with a payment QR code, received invoices, camt.053 bank statements with payment matching
- journal import from CSV, opening balances from a trial balance of another program
- fixed assets with accounting and tax depreciation, loans and leases, vehicles, travel expenses
- Slovak VAT: return, control statement and EC sales list as XML for the Financial Administration, OSS
- corporate income tax return for 2026 on the new form (MF/014309/2026-721), XML and PDF
- financial statements for micro (Úč MÚJ) and small entities (Úč POD) as XML and PDF, notes, year-end closing
- received e-invoices in Peppol format (UBL XML), Slovak and English interface

![Journal in the sample company](docs/img/uctovny-dennik.png)

![Micro entity financial statements](docs/img/uctovna-zavierka.png)

## Who it is for

A small Slovak limited company that keeps double-entry books on a calendar year, and the accountant who looks after it. It assumes you know what debit and credit are.

It is not for sole traders and single-entry books, associations and other nonprofits, companies with a fiscal year other than the calendar year, IFRS or consolidation, and it does not calculate payroll (a payroll summary can be posted).

What it does not do yet:

- It files nothing by itself. You load the XML into eDane or the portal of the Financial Administration and send it.
- In the income tax return it does not fill in tables C, G, H, J, parts IV to VII, the annexes or the assignment of a share of tax. Complete them in eDane.
- The XML schema for the 2026 return comes from the form server of the Financial Administration. On 26 December 2026 it was not yet in the list for software developers, so always check the XML in eDane before filing.
- It has income tax rates only from 2026.

## Installation

**Windows:** Code - Download ZIP, unpack, double-click `start.bat`. If Python is missing, the script offers to install it. The first start downloads the libraries, then the browser opens `http://localhost:8765`.

**Linux and macOS** (Python 3.11 or newer): `sh start.sh`.

Choose English in the top right corner.

## Data and backup

Everything is in one folder on your computer: `%LOCALAPPDATA%\OpenDennik\data`, on Linux and macOS `~/.opendennik/data`. The program listens only on your own computer, has no cloud account and sends nothing about you. It makes a backup once a day; set the backup folder to another disk in Settings - Office (Nastavenia - Kancelária). Do not keep the data folder in OneDrive or Dropbox.

It goes online only for a particular task: looking up a company by its number, ECB rates, the list of VAT payers' bank accounts, and, if you switch them on, an e-invoicing provider, Odoo, e-mail or document reading. Reading documents with AI is **off** and works only with your own key or a model on your own computer.

## Notice

The program is free and provided **as is, without any warranty**. It is not accounting or tax advice and no support is promised. Whoever files the statements and returns is responsible for them. Check the results before filing and ask an accountant or a tax adviser when in doubt.

## Licence

[GNU AGPL 3.0 or later](LICENSE). Parts by others are listed in [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md). Bugs and ideas: [CONTRIBUTING.md](CONTRIBUTING.md). Security problems privately: [SECURITY.md](SECURITY.md).
