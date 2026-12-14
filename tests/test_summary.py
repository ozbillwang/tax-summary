import csv
import io
import unittest
from decimal import Decimal
from pathlib import Path
from tax_summary import parse_statement,select,checks,cash_value,dividend_tax,number

SOURCE=next(Path(__file__).resolve().parents[1].glob('Statement_*.csv'))

class StatementTests(unittest.TestCase):
    def setUp(self):
        self.raw=SOURCE.read_bytes();self.data=parse_statement(self.raw,SOURCE.name)
    def mutate(self,condition,change):
        rows=list(csv.reader(io.StringIO(self.raw.decode('utf-8-sig'))))
        for r in rows:
            if condition(r):change(r)
        out=io.StringIO();csv.writer(out).writerows(rows)
        return out.getvalue().encode()
    def test_source_counts_no_double_counting(self):
        self.assertEqual(len(select(self.data,'Trades',subtype='Stock')),39)
        self.assertEqual(len(select(self.data,'Trades',subtype='Forex')),15)
        self.assertEqual(len(select(self.data,'Holdings')),3)
        self.assertEqual(cash_value(self.data,'Dividends'),Decimal('407.49'))
        self.assertEqual(cash_value(self.data,'Interest'),Decimal('183.31'))
    def test_paid_and_unpaid_dividends_separate(self):
        paid=[r for r in select(self.data,'Dividends') if r['Phase']=='Paid']
        unpaid=[r for r in select(self.data,'Dividends') if r['Phase']!='Paid']
        self.assertEqual(sum(number(r['Cash Dividends']) for r in paid),Decimal('281.98'))
        self.assertEqual(sum(dividend_tax(r) for r in paid),Decimal('42.29'))
        self.assertEqual(sum(number(r['Cash Dividends']) for r in unpaid),Decimal('64.27'))
        self.assertEqual(unpaid[0]['Payment Date'],'2026-07-10')
    def test_discrepancies_flagged_despite_balanced_cash(self):
        headings=[h for h,_ in checks(self.data)]
        self.assertIn('Coverage',headings)
        self.assertIn('Sales detail mismatch',headings)
        self.assertIn('Purchase detail mismatch',headings)
        self.assertNotIn('Cash reconciliation',headings)
    def test_cash_mismatch_detected(self):
        raw=self.mutate(lambda r:r[0]=='Cash Report' and r[2]=='Currency: USD' and r[4]=='Ending Cash',lambda r:r.__setitem__(5,'56,200.00'))
        self.assertIn('Cash reconciliation',[h for h,_ in checks(parse_statement(raw))])
    def test_duplicate_cash_control_rejected(self):
        rows=list(csv.reader(io.StringIO(self.raw.decode('utf-8-sig'))));row=next(r for r in rows if r[0]=='Cash Report' and r[4]=='Dividends');rows.append(row)
        out=io.StringIO();csv.writer(out).writerows(rows)
        with self.assertRaisesRegex(ValueError,'Duplicate cash'):parse_statement(out.getvalue().encode())
    def test_cross_year_and_invalid_input_rejected(self):
        raw=self.mutate(lambda r:r[0].endswith('Activity Statement'),lambda r:r.__setitem__(4,'2024-07-01 - 2026-06-30'))
        with self.assertRaisesRegex(ValueError,'multiple Australian'):parse_statement(raw)
        with self.assertRaises(ValueError):parse_statement(b'not,a,tiger,file')
    def test_column_mismatch_rejected(self):
        raw=self.mutate(lambda r:r[0]=='Holdings' and r[3]=='DATA',lambda r:r.append('extra'))
        with self.assertRaisesRegex(ValueError,'Column count mismatch'):parse_statement(raw)
    def test_source_references_and_repeated_accruals_preserved(self):
        rows=list(csv.reader(io.StringIO(self.raw.decode('utf-8-sig'))))
        for r in select(self.data,'Dividends'):
            self.assertEqual(rows[r['_row']-1][4],r['Date'])
        self.assertEqual(len(select(self.data,'Interest Accruals')),355)
    def test_decimal_precision(self):
        self.assertEqual(number('0.10')+number('0.20'),Decimal('0.30'))

if __name__=='__main__':unittest.main()
