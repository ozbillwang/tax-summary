#!/usr/bin/env python3
"""Local Tiger activity statement converter. All calculations use Decimal."""
from __future__ import annotations
import argparse
import csv
import hashlib
import io
import json
import re
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from xml.sax.saxutils import escape

ZERO = Decimal('0')
KNOWN = {'Account Information', 'Account Overview', 'Cash Report', 'Trades',
         'Deposits & Withdrawals', 'Holdings', 'Interest', 'Interest Accruals',
         'Dividends', 'Allowance', 'Financial Instrument Information', 'Base Currency Exchange Rate'}
ATO_URL = 'https://www.ato.gov.au/businesses-and-organisations/corporate-tax-measures-and-assurance/foreign-exchange-gains-and-losses/translation-conversion-rules'


def number(value):
    try:
        result = Decimal(str(value).replace(',', '').strip() or '0')
        if not result.is_finite():
            raise ValueError(f'Non-finite amount: {value!r}')
        return result
    except InvalidOperation as exc:
        raise ValueError(f'Invalid amount: {value!r}') from exc


def money(value):
    return f'{number(value):,.2f}'


def parse_statement(raw: bytes, filename='statement.csv'):
    try:
        rows = list(csv.reader(io.StringIO(raw.decode('utf-8-sig'))))
    except (UnicodeError, csv.Error) as exc:
        raise ValueError('Please upload the original UTF-8 Tiger activity statement CSV.') from exc
    rows = [[c.lstrip('\ufeff').strip() for c in row] for row in rows]
    headers = {}
    records = []
    metadata = {}
    period = None
    for line, row in enumerate(rows, 1):
        if not any(row):
            continue
        if len(row) < 4:
            raise ValueError(f'Unexpected CSV layout at row {line}.')
        section, subtype, _, kind = row[:4]
        if section == 'Activity Statement':
            period = row[4]
        if section == 'Name':
            metadata['name'] = row[4]
        if kind in ('DATA', 'TOTAL', 'HEADER_DATA'):
            if section == 'Cash Report':
                record = {'Item': row[4], 'Amount': row[5], 'Currency': row[2].removeprefix('Currency: ')}
            elif section == 'Base Currency Exchange Rate':
                record = {'Currency': row[4], 'Rate': row[5]}
            elif section == 'Account Overview':
                if len(row) != 11:
                    raise ValueError(f'Unexpected account overview layout at row {line}.')
                record = dict(zip(['Period', 'Cash', 'Stock', 'Funds in Transit', 'Interest Accruals', 'Dividend Accruals', 'Total'], row[4:]))
            else:
                header = headers.get(section)
                if not header:
                    raise ValueError(f'Missing section header for {section} at row {line}.')
                if len(header) != len(row):
                    raise ValueError(f'Column count mismatch in {section} at row {line}.')
                counts = defaultdict(int)
                record = {}
                for key, value in zip(header[4:], row[4:]):
                    counts[key] += 1
                    record[key if counts[key] == 1 else f'{key} ({counts[key]})'] = value
            record.update(_section=section, _type=subtype, _kind=kind, _row=line)
            records.append(record)
        elif section in KNOWN and kind == '' and len(row) > 5 and '<' not in row[4]:
            headers[section] = row
    if not period or 'Account Information' not in headers:
        raise ValueError('This is not a supported Tiger activity statement CSV.')
    match = re.fullmatch(r'(\d{4}-\d{2}-\d{2}) - (\d{4}-\d{2}-\d{2})', period)
    if not match:
        raise ValueError('The statement date range is not recognised.')
    start, end = map(date.fromisoformat, match.groups())
    fy_end = end.year if end.month <= 6 else end.year + 1
    fy_start = date(fy_end - 1, 7, 1)
    if start < fy_start or start > end:
        raise ValueError('The CSV spans multiple Australian financial years. Export one financial year at a time.')
    metadata.update(start=str(start), end=str(end), fy=f'{fy_end-1}-{str(fy_end)[2:]}', fy_start=str(fy_start), fy_end=f'{fy_end}-06-30', filename=Path(filename).name, sha256=hashlib.sha256(raw).hexdigest())
    accounts = [r for r in records if r['_section'] == 'Account Information' and r['_kind'] == 'DATA']
    if len(accounts) != 1:
        raise ValueError('Expected one account in the statement.')
    metadata.update(account=accounts[0].get('Account', ''), base=accounts[0].get('Base Currency', ''))
    if metadata['base'] != 'AUD':
        raise ValueError('This tool requires an AUD base currency statement.')
    cash = defaultdict(dict)
    for r in records:
        if r['_section'] == 'Cash Report':
            key = r['Currency']
            if r['Item'] in cash[key]:
                raise ValueError(f'Duplicate cash report item: {key} / {r["Item"]}')
            cash[key][r['Item']] = r
    if 'Base Currency Summary' not in cash or 'Ending Cash' not in cash['Base Currency Summary']:
        raise ValueError('Missing AUD base cash summary.')
    for group in cash.values():
        for r in group.values():
            number(r['Amount'])
    return {'meta': metadata, 'records': records, 'cash': dict(cash)}


def select(data, section, kind='DATA', subtype=None):
    return [r for r in data['records'] if r['_section'] == section and r['_kind'] == kind and (subtype is None or r['_type'] == subtype)]


def cash_value(data, item, currency='Base Currency Summary'):
    record = data['cash'].get(currency, {}).get(item)
    return number(record['Amount']) if record else ZERO


def dividend_tax(record):
    text = record.get('Fees & Tax', '')
    if not text:
        return ZERO
    match = re.fullmatch(r'Dividend tax:\s*([\d,.-]+)', text)
    if not match:
        raise ValueError(f'Unrecognised dividend tax format at row {record["_row"]}.')
    return number(match[1])


def checks(data):
    issues = []
    m = data['meta']
    if m['start'] != m['fy_start'] or m['end'] != m['fy_end']:
        issues.append(('Coverage', f"The file covers {m['start']} to {m['end']}; the financial year is {m['fy_start']} to {m['fy_end']}. Confirm whether the account opened during the year or obtain the missing period."))
    for c, group in data['cash'].items():
        calculated = sum((number(r['Amount']) for k, r in group.items() if k not in ('Ending Cash', 'Ending Settled Cash')), ZERO)
        if 'Ending Cash' in group and abs(calculated - number(group['Ending Cash']['Amount'])) > Decimal('.02'):
            issues.append(('Cash reconciliation', f'{c}: cash movements differ from closing cash by {money(calculated-number(group["Ending Cash"]["Amount"]))}.'))
    trades = select(data, 'Trades', subtype='Stock')
    for c in data['cash']:
        if c == 'Base Currency Summary':
            continue
        sales = [r for r in trades if r['Currency'] == c and r['Activity Type'].lower() in ('close', 'sell')]
        detail_sales = sum((abs(number(r['Amount'])) for r in sales), ZERO)
        reported = cash_value(data, 'Net Trades (Sales)', c)
        if abs(reported - detail_sales) > Decimal('.02'):
            issues.append(('Sales detail mismatch', f'{c} cash report sales are {money(reported)}; detailed stock disposals total {money(detail_sales)}. Obtain Tiger clarification / missing trade confirmations before calculating taxable gains.'))
        purchases = sum((abs(number(r['Amount'])) for r in trades if r['Currency'] == c and r['Activity Type'].lower() in ('open','buy')), ZERO)
        reported_purchases = abs(cash_value(data, 'Net Trades (Purchase)', c))
        if abs(purchases-reported_purchases) > Decimal('.02'):
            issues.append(('Purchase detail mismatch', f'{c} cash report purchases are {money(reported_purchases)}; detailed stock purchases total {money(purchases)}. Check possible FX classification or missing records with Tiger.'))
    for r in trades:
        if r['Activity Type'].lower() not in ('open','buy','close','sell'):
            issues.append(('Trade classification', f'Unrecognised stock activity {r["Activity Type"]!r} at row {r["_row"]}.'))
    for c in data['cash']:
        if c == 'Base Currency Summary':
            continue
        paid = [r for r in select(data,'Dividends') if r['Currency']==c and r['Phase']=='Paid']
        gross = sum((number(r['Cash Dividends']) for r in paid), ZERO)
        tax = sum((dividend_tax(r) for r in paid), ZERO)
        if abs(gross-cash_value(data,'Dividends',c)) > Decimal('.02'):
            issues.append(('Dividend reconciliation', f'{c}: paid dividend detail does not match the cash report.'))
        if abs(tax-abs(cash_value(data,'Withholding Tax',c))) > Decimal('.02'):
            issues.append(('Withholding reconciliation', f'{c}: dividend withholding differs from cash report withholding; check other withheld taxes.'))
    if any(not r.get('Symbol') for r in select(data,'Dividends')):
        issues.append(('Missing dividend symbols', 'Some dividend entries have no security name in the source. They are retained as "Not supplied"; obtain dividend vouchers to identify the issuer.'))
    unknown = sorted({r['_section'] for r in data['records']} - KNOWN)
    if unknown:
        issues.append(('Additional sections', 'Unclassified data sections retained in the audit export: ' + ', '.join(unknown)))
    issues.append(('AUD conversion', 'AUD figures reproduce Tiger base-currency summaries. The file supplies a cutoff-date FX table, not a complete transaction-date tax FX schedule. No transaction-date AUD income or CGT amounts have been invented.'))
    issues.append(('Tax treatment', 'The accountant should confirm company accounting / tax recognition, unpaid accruals, foreign tax offset eligibility, investment versus trading treatment, rebates and forex gains or losses. No taxable income, tax payable or CGT discount is calculated.'))
    return issues


def write_audit(data, path):
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(['Source row','Section','Asset type','Record type','Field','Source value'])
        for r in data['records']:
            for k,v in r.items():
                if not k.startswith('_'):
                    # Prevent spreadsheet formula execution when opening untrusted text.
                    safe = "'"+v if v.startswith(('=','+','@')) or (v.startswith('-') and not re.fullmatch(r'-[\d,.]+',v)) else v
                    w.writerow([r['_row'],r['_section'],r['_type'],r['_kind'],k,safe])


def build_pdf(data, destination):
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak, KeepTogether
    navy = colors.HexColor('#142F43'); teal = colors.HexColor('#087F8C')
    muted = colors.HexColor('#506473'); light = colors.HexColor('#EFF4F7')
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name='TitleCustom', fontName='Helvetica-Bold', fontSize=27, leading=32, textColor=navy, spaceAfter=10))
    styles.add(ParagraphStyle(name='SectionCustom', fontName='Helvetica-Bold', fontSize=16, leading=21, textColor=navy, spaceAfter=12))
    styles.add(ParagraphStyle(name='BodyCustom', fontSize=9, leading=13, textColor=navy, spaceAfter=8))
    styles.add(ParagraphStyle(name='SmallCustom', fontSize=7.6, leading=10.5, textColor=muted, spaceAfter=6))
    styles.add(ParagraphStyle(name='CellCustom', fontSize=7.5, leading=10, textColor=navy))
    styles.add(ParagraphStyle(name='CellRight', parent=styles['CellCustom'], alignment=TA_RIGHT))
    styles.add(ParagraphStyle(name='HeadCustom', fontName='Helvetica-Bold', fontSize=7.3, leading=10, textColor=colors.white))
    story=[]; width=A4[0]-88
    m=data['meta']
    def p(text,style='BodyCustom'):
        return Paragraph(escape(str(text)).replace('\n','<br/>'),styles[style])
    def add(text,style='BodyCustom'):
        story.append(p(text,style))
    def title(text,subtitle=None):
        add(text,'SectionCustom')
        if subtitle: add(subtitle,'SmallCustom')
    def table(headers, values, widths=None, right=()):
        cells=[[p(h,'HeadCustom') for h in headers]]
        cells += [[p(v,'CellRight' if i in right else 'CellCustom') for i,v in enumerate(row)] for row in values]
        t=Table(cells, colWidths=[width*x for x in widths] if widths else None, repeatRows=1, hAlign='LEFT')
        commands=[('BACKGROUND',(0,0),(-1,0),navy),('VALIGN',(0,0),(-1,-1),'TOP'),('LEFTPADDING',(0,0),(-1,-1),8),('RIGHTPADDING',(0,0),(-1,-1),8),('TOPPADDING',(0,0),(-1,-1),4),('BOTTOMPADDING',(0,0),(-1,-1),4),('ROWBACKGROUNDS',(0,1),(-1,-1),[colors.white,light]),('LINEBELOW',(0,0),(-1,0),1,teal)]
        t.setStyle(TableStyle(commands));story.append(t);story.append(Spacer(1,12))
    def new(): story.append(PageBreak())
    def ref(r):return str(r['_row'])
    def cash_rows(items):
        group=data['cash']['Base Currency Summary']
        return [[label,money(group[item]['Amount']) if item in group else 'Not reported',ref(group[item]) if item in group else '-'] for item,label in items]
    add('TIGER ACCOUNT  /  ACCOUNTANT WORKPAPER','SmallCustom')
    add('Investment tax summary','TitleCustom')
    add(f"Australian financial year {m['fy']}",'SectionCustom')
    add(m.get('name','Account holder'),'SectionCustom')
    add(f"Account {m['account']}  |  Statement: {m['start']} to {m['end']}  |  Base currency: AUD")
    add('Prepared from the supplied Tiger CSV for accountant review. This is a statement-derived workpaper; final tax adjustments remain to be determined.','SmallCustom')
    title('Income and withholding','AUD amounts below are Tiger-reported base-currency values, not independently translated tax amounts. Source rows refer to CSV records, including its header rows.')
    table(['Statement category','AUD','Source row'],cash_rows([('Dividends','Gross dividends credited'),('Interest','Interest credited'),('Withholding Tax','Withholding tax (cash outflow)'),('Allowance','Awards and fee rebates - review separately')]),[.64,.23,.13],(1,))
    title('Closing account position')
    overview=[r for r in select(data,'Account Overview') if r['Period']=='End Of The Period']
    if overview:
        r=overview[0]
        table(['Balance at statement end','AUD','Source row'],[[k,money(r[k]),ref(r)] for k in ['Cash','Stock','Interest Accruals','Dividend Accruals','Funds in Transit','Total']],[.64,.23,.13],(1,))
    add(f"Review status: {len(checks(data))} items listed on the following page. Resolve source discrepancies before completing the tax return.")
    add('Deposits, withdrawals, asset values and unrealised gains are shown as supporting information; they are not combined into a taxable-income total.','SmallCustom')
    new();title('Review items and preparation basis')
    for heading,body in checks(data):
        story.append(KeepTogether([p(heading,'BodyCustom'),p(body,'SmallCustom'),Spacer(1,5)]))
    add('Method and source integrity','SectionCustom')
    add('Amounts are parsed using decimal arithmetic. DATA rows supply detail; TOTAL rows are retained as broker controls and are never added again as transactions. Paid and accrued dividends are separated. Repeated-looking accrual rows are preserved rather than deduplicated. No live prices or external FX rates are used.','SmallCustom')
    add('ATO reference: Translation (conversion) rules. Tax-relevant foreign-currency amounts require the applicable Australian-dollar conversion treatment.','SmallCustom')
    story.append(Paragraph(f'<link href="{ATO_URL}" color="#087F8C">ATO translation (conversion) rules</link>',styles['SmallCustom']))
    add(f"Source: {m['filename']}\nSHA-256: {m['sha256']}\nGenerated: {date.today().isoformat()}",'SmallCustom')
    new();title('Dividend and interest schedules','Amounts in this section stay in their original currency. An unpaid accrual is not included in the paid subtotal.')
    divs=select(data,'Dividends')
    table(['Date / source','Security','Status / payment','CCY','Gross','Tax','Net'],[[r['Date']+' / '+ref(r),r.get('Symbol') or 'Not supplied',r['Phase']+(' / '+r['Payment Date'] if r.get('Payment Date') else ''),r['Currency'],money(r['Cash Dividends']),money(dividend_tax(r)),money(r['Net Cash Value'])] for r in divs],[.16,.20,.23,.08,.11,.10,.12],(4,5,6))
    totals=[]
    for c in sorted({r['Currency'] for r in divs}):
        for status in ['Paid','Accrued / unpaid']:
            rr=[r for r in divs if r['Currency']==c and (r['Phase']=='Paid')==(status=='Paid')]
            if rr:totals.append([c,status,money(sum((number(r['Cash Dividends']) for r in rr),ZERO)),money(sum((dividend_tax(r) for r in rr),ZERO)),money(sum((number(r['Net Cash Value']) for r in rr),ZERO))])
    table(['CCY','Dividend subtotal','Gross','Tax','Net'],totals,[.1,.36,.18,.18,.18],(2,3,4))
    table(['Credited date','Currency','Interest','Source row'],[[r['Date'],r['Currency'],money(r['Amount']),ref(r)] for r in select(data,'Interest')],[.35,.2,.25,.2],(2,))
    # The first accrual header is intentionally blank in Tiger exports.
    accr=[r for r in select(data,'Interest Accruals') if 'Ending Accrual Balance' in r.values()]
    if accr:
        add('Uncredited closing interest: '+ '; '.join(f"{r['Currency']} {money(r['Amount'])} (row {ref(r)})" for r in accr)+'. Accountant to confirm recognition basis.','SmallCustom')
    new();title('Holdings and securities activity','Original-currency holdings are broker valuations. Cost prices and unrealised P&L are broker figures, not an Australian tax cost-base calculation.')
    holdings=select(data,'Holdings')
    table(['Security','Qty','CCY','Market value','Unrealised P&L incl. fees','Source'],[[r['Symbol'],r['Quantity'],r['Currency'],money(r['Value']),money(r['Unrealized P&L (Including Fees)']),ref(r)] for r in holdings],[.30,.08,.08,.19,.23,.12],(1,3,4))
    trades=select(data,'Trades',subtype='Stock')
    stats=defaultdict(lambda: [ZERO,ZERO,0])
    for r in trades:
        key=(r['Symbol'],r['Activity Type'],r['Currency'])
        stats[key][0]+=number(r['Quantity']);stats[key][1]+=number(r['Amount']);stats[key][2]+=1
    table(['Security','Activity','CCY','Quantity','Gross amount','Trades'],[[s,a,c,str(v[0]),money(v[1]),str(v[2])] for (s,a,c),v in stats.items()],[.31,.13,.09,.13,.23,.11],(3,4,5))
    add(f"Detailed stock trades: {len(trades)}. Detailed stock disposals: {sum(r['Activity Type'].lower() in ('sell','close') for r in trades)}. See review items for any inconsistency with cash-reported sales.")
    add('Realised taxable gains: not calculated. Brokerage, settlement costs and related rebates require the accountant\'s cost-base or deduction treatment. Foreign-currency cash movements also require separate review.','SmallCustom')
    new();title('Cash movement reconciliation','Each currency is reconciled separately. AUD base values reproduce the broker summary and may reflect cutoff-date translation; they are not tax FX calculations.')
    groups=data['cash'];ccys=['Base Currency Summary']+[c for c in sorted(groups) if c!='Base Currency Summary']
    keys=list(dict.fromkeys(k for c in ccys for k in groups[c]))
    values=[]
    for k in keys:
        values.append([k]+[money(groups[c][k]['Amount']) if k in groups[c] else '-' for c in ccys])
    table(['Cash category']+['AUD base' if c=='Base Currency Summary' else c for c in ccys],values,[.46]+[.54/len(ccys)]*len(ccys),tuple(range(1,len(ccys)+1)))
    for c in ccys:
        g=groups[c]
        movement=sum((number(r['Amount']) for k,r in g.items() if k not in ('Ending Cash','Ending Settled Cash')),ZERO)
        diff=movement-cash_value(data,'Ending Cash',c)
        add(f'{c}: calculated closing {money(movement)}; reported {money(cash_value(data,"Ending Cash",c))}; difference {money(diff)}.','SmallCustom')
    add('The cash FX line is a movement classification, not a calculated taxable forex gain or loss. A balanced cash bridge does not resolve discrepancies between trade detail and cash classifications.','SmallCustom')
    new();title('Detailed stock transactions','Trade dates and times are retained as supplied by Tiger (including its stated timezone). Amount and fees are in the listed currency; fee outflows use the source sign.')
    def fee(r):
        # Fees occupy columns between P&L excluding fees and P&L including fees.
        keys=list(r);start=keys.index('Realized P&L (Excluding Fees)')+1;end=keys.index('Realized P&L (Including Fees)')
        return sum((number(r[k]) for k in keys[start:end]),ZERO)
    used=0
    for symbol in dict.fromkeys(r['Symbol'] for r in trades):
        group=[r for r in trades if r['Symbol']==symbol]
        if used and used+len(group)>27:
            new();title('Detailed stock transactions (continued)');used=0
        add(symbol,'BodyCustom')
        table(['Trade date','Activity','Qty','CCY','Amount','Fees','Source row'],[[r['Trade Time'][:10],r['Activity Type'],r['Quantity'],r['Currency'],money(r['Amount']),money(fee(r)),ref(r)] for r in group],[.20,.14,.10,.10,.20,.14,.12],(2,4,5))
        used+=len(group)

    new();title('Foreign exchange transactions','FX trades exchange currency; the amounts below are not a taxable forex profit schedule.')
    forex=select(data,'Trades',subtype='Forex')
    table(['Trade date','Pair','Action','Base quantity','Quote amount','CCY','Row'],[[r['Trade Time'][:10],r['Symbol(Base.Quote)'],r['Activity Type'],r['Quantity(Base)'],r['Amount(Quote)'],r['Currency'],ref(r)] for r in forex],[.16,.14,.09,.21,.19,.11,.10],(3,4))
    new();title('Deposits and withdrawals','Source-currency cash transfers. These are shown separately from investment income.')
    table(['Date','Description','CCY','Amount','Row'],[[r['Date'],r['Description'],r['Currency'],money(r['Amount']),ref(r)] for r in select(data,'Deposits & Withdrawals')],[.23,.30,.12,.23,.12],(3,))
    new();title('Awards and fee rebates','These amounts are shown separately for the accountant to classify. Fee rebates may affect associated cost bases or expenses; no automatic income treatment is assumed.')
    table(['Date','Description','CCY','Amount','Row'],[[r['Date'],r['Description'],r['Currency'],money(r['Amount']),ref(r)] for r in select(data,'Allowance')],[.22,.33,.12,.21,.12],(3,))
    add('The accountant pack also includes the complete audit CSV, including daily interest accruals, control totals and cutoff-date FX rates.','SmallCustom')
    def footer(canvas,doc):
        canvas.setStrokeColor(teal);canvas.setLineWidth(.8);canvas.line(44,42,A4[0]-44,42)
        canvas.setFont('Helvetica',7);canvas.setFillColor(muted)
        canvas.drawString(44,29,f"FY {m['fy']} | Account {m['account']} | Prepared for accountant review")
        canvas.drawRightString(A4[0]-44,29,f'Page {doc.page}')
    SimpleDocTemplate(str(destination),pagesize=A4,rightMargin=44,leftMargin=44,topMargin=40,bottomMargin=57,title=f"Tiger investment tax summary FY {m['fy']}",author=m.get('name','Account holder')).build(story,onFirstPage=footer,onLaterPages=footer)


def convert(source, output_dir):
    source=Path(source);output_dir=Path(output_dir);output_dir.mkdir(parents=True,exist_ok=True)
    data=parse_statement(source.read_bytes(),source.name)
    stem=f"Tiger_Tax_Summary_{data['meta']['fy']}_{data['meta']['account']}"
    pdf=output_dir/(stem+'.pdf');build_pdf(data,pdf)
    audit=output_dir/(stem+'_audit.csv');write_audit(data,audit)
    manifest=output_dir/(stem+'.json');manifest.write_text(json.dumps({**data,'review_items':checks(data)},indent=2),encoding='utf-8')
    return pdf,audit,manifest


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('csv',type=Path);parser.add_argument('--output-dir',type=Path,default=Path('output/pdf'))
    args=parser.parse_args()
    try:
        for file in convert(args.csv,args.output_dir):print(file.resolve())
    except (ValueError, OSError) as exc:
        parser.exit(1,f'Could not convert statement: {exc}\n')
