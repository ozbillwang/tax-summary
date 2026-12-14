#!/usr/bin/env python3
"""Small, loopback-only web app for uploading a Tiger CSV and downloading a PDF."""
import argparse
from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import io
import json
import secrets
import threading
import time
from urllib.parse import urlparse
import webbrowser
import zipfile
from tax_summary import parse_statement, build_pdf, checks, cash_value, money, write_audit
import tempfile

ROOT=Path(__file__).resolve().parent
TOKEN=secrets.token_urlsafe(32)
MAX_UPLOAD=20*1024*1024


class Handler(BaseHTTPRequestHandler):
    server_version='TigerSummary/1.0'
    def log_message(self,fmt,*args):
        pass  # Do not log account information or filenames.
    def reply(self,status,body,content_type='application/json',filename=None):
        self.send_response(status)
        self.send_header('Content-Type',content_type)
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'")
        if filename:self.send_header('Content-Disposition',f'attachment; filename="{filename}"')
        self.end_headers();self.wfile.write(body)
    def valid_host(self):
        return self.headers.get('Host') in (f'127.0.0.1:{self.server.server_port}',f'localhost:{self.server.server_port}')
    def do_GET(self):
        if not self.valid_host():return self.reply(403,b'{}')
        if self.path=='/':
            return self.reply(200,(ROOT/'index.html').read_text().replace('__TOKEN__',TOKEN).encode(),'text/html; charset=utf-8')
        self.reply(404,b'{}')
    def do_POST(self):
        if not self.valid_host() or self.headers.get('X-Local-Token')!=TOKEN:return self.reply(403,b'{"error":"Reload the local app and try again."}')
        if self.path not in ('/preview','/pdf','/bundle'):return self.reply(404,b'{}')
        try:
            size=int(self.headers.get('Content-Length','0'))
            if not 0<size<=MAX_UPLOAD:raise ValueError('Choose a CSV smaller than 20 MB.')
            content_type=self.headers.get('Content-Type','')
            if not content_type.startswith('multipart/form-data;'):raise ValueError('Expected a CSV file upload.')
            message=BytesParser(policy=default).parsebytes(('Content-Type: '+content_type+'\r\nMIME-Version: 1.0\r\n\r\n').encode()+self.rfile.read(size))
            parts=[p for p in message.iter_parts() if p.get_param('name',header='content-disposition')=='file']
            if len(parts)!=1:raise ValueError('Choose one Tiger CSV file.')
            data=parse_statement(parts[0].get_payload(decode=True),parts[0].get_filename() or 'statement.csv')
            if self.path=='/preview':
                result={'meta':data['meta'],'dividends':money(cash_value(data,'Dividends')),'interest':money(cash_value(data,'Interest')),'withholding':money(abs(cash_value(data,'Withholding Tax'))),'cash':money(cash_value(data,'Ending Cash')),'review_items':checks(data)}
                return self.reply(200,json.dumps(result).encode())
            stem=f"Tiger_Tax_Summary_{data['meta']['fy']}_{data['meta']['account']}"
            with tempfile.TemporaryDirectory() as folder:
                folder=Path(folder);pdf=folder/(stem+'.pdf');build_pdf(data,pdf)
                if self.path=='/pdf':return self.reply(200,pdf.read_bytes(),'application/pdf',pdf.name)
                audit=folder/(stem+'_audit.csv');write_audit(data,audit)
                bundle=io.BytesIO()
                with zipfile.ZipFile(bundle,'w',zipfile.ZIP_DEFLATED) as z:
                    z.write(pdf,pdf.name);z.write(audit,audit.name)
                    z.writestr(stem+'.json',json.dumps({**data,'review_items':checks(data)},indent=2))
                return self.reply(200,bundle.getvalue(),'application/zip',stem+'.zip')
        except (ValueError,KeyError,IndexError) as exc:
            return self.reply(400,json.dumps({'error':str(exc)}).encode())
        except Exception:
            return self.reply(500,b'{"error":"Could not generate the report. Check the original Tiger CSV and try again."}')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--port',type=int,default=8765);parser.add_argument('--no-browser',action='store_true');args=parser.parse_args()
    server=ThreadingHTTPServer(('127.0.0.1',args.port),Handler)
    server.daemon_threads=True
    url=f'http://127.0.0.1:{server.server_port}'
    print(f'Tiger Tax Summary is running at {url}\nPress Control-C to stop. Your CSV stays on this computer.',flush=True)
    if not args.no_browser:
        threading.Timer(.5,lambda:webbrowser.open(url)).start()
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:server.server_close()
