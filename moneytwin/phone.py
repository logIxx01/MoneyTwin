"""Ввод с телефона по Wi-Fi: маленький HTTP-сервер в домашней сети, пока на компьютере открыто окно «Ввод с телефона».

Телефон открывает адрес из QR-кода. В адресе — случайный ключ, без него сервер отвечает 404. Сервер ничего не пишет
в базу сам: каждую запись он передаёт функции handle(action, payload), которую программа выполняет в главном потоке."""
import json
import logging
import secrets
import socket
import threading
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .finance import KINDS, UserError, minor, money

MAX_BODY = 4096
SESSION_LIMIT = 200


def local_address():
    """IP-адрес компьютера в локальной сети. Пакеты наружу не отправляются: connect у UDP только выбирает интерфейс."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(('10.255.255.255', 1))
            address = probe.getsockname()[0]
        if address and not address.startswith(('127.', '0.')):
            return address
    except OSError:
        pass
    try:
        for address in socket.gethostbyname_ex(socket.gethostname())[2]:
            if not address.startswith(('127.', '169.254.')):
                return address
    except OSError:
        pass
    return None


def parse_entry(payload, today):
    """Запись из формы телефона: тип, сумма текстом («1 500,50»), комментарий и дата ГГГГ-ММ-ДД."""
    if not isinstance(payload, dict):
        raise UserError('Проверьте запись.')
    kind = payload.get('kind')
    if kind not in KINDS:
        raise UserError('Выберите расход или доход.')
    amount = minor(str(payload.get('amount', '')).replace('₸', ''))
    memo = str(payload.get('memo', '')).strip()
    if len(memo) > 500 or '\x00' in memo:
        raise UserError('Комментарий может содержать до 500 символов.')
    try:
        day = date.fromisoformat(str(payload.get('day', '')))
    except ValueError:
        raise UserError('Проверьте дату.') from None
    if not date(2000, 1, 1) <= day <= today + timedelta(days=1):
        raise UserError('Дата не может быть в будущем.')
    return {'kind': kind, 'amount': amount, 'day': day, 'memo': memo}


def describe(entry, today):
    when = 'сегодня' if entry['day'] == today else 'вчера' if entry['day'] == today - timedelta(days=1) else f"{entry['day']:%d.%m.%Y}"
    parts = [f"{KINDS[entry['kind']]} {money(entry['amount'])}", entry['memo'], when]
    return ' · '.join(part for part in parts if part)


class PhoneServer:
    """HTTP-сервер формы. handle(action, payload) → dict: вызывается из потока сервера и должен быть потокобезопасным."""

    def __init__(self, handle, address=None):
        self.address = address or local_address()
        if not self.address:
            raise UserError('Компьютер не подключён к сети. Подключите его и телефон к одной сети Wi-Fi.')
        self.token = secrets.token_urlsafe(12)
        self.handle = handle
        server = self

        class Handler(BaseHTTPRequestHandler):
            server_version = 'MoneyTwin'
            sys_version = ''

            def log_message(self, *args):
                pass

            def route(self):
                parts = self.path.split('?', 1)[0].strip('/').split('/')
                if not parts or not secrets.compare_digest(parts[0].encode(), server.token.encode()):
                    return None
                return '/'.join(parts[1:])

            def send(self, status, body, content_type):
                self.send_response(status)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Cache-Control', 'no-store')
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.send_header('Referrer-Policy', 'no-referrer')
                self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'; "
                                 "script-src 'unsafe-inline'; connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'")
                self.end_headers()
                self.wfile.write(body)

            def answer(self, status, data):
                self.send(status, json.dumps(data, ensure_ascii=False).encode('utf-8'), 'application/json; charset=utf-8')

            def do_GET(self):
                if self.route() != '':
                    self.send(404, b'Not found', 'text/plain; charset=utf-8')
                    return
                page = PAGE.replace('{{TODAY}}', date.today().isoformat())
                self.send(200, page.encode('utf-8'), 'text/html; charset=utf-8')

            def do_POST(self):
                action = self.route()
                try:
                    length = int(self.headers.get('Content-Length') or 0)
                except ValueError:
                    length = -1
                if action not in ('add', 'undo'):
                    if 0 < length <= 64 * 1024:
                        self.rfile.read(length)  # непрочитанное тело на Windows обрывает соединение вместо ответа 404
                    self.close_connection = True
                    self.send(404, b'Not found', 'text/plain; charset=utf-8')
                    return
                if not 0 <= length <= MAX_BODY:
                    if 0 < length <= 64 * 1024:
                        self.rfile.read(length)  # иначе Windows обрывает соединение, и телефон не увидит ответ
                    self.close_connection = True
                    self.answer(413, {'error': 'Запрос слишком большой.'})
                    return
                try:
                    payload = json.loads(self.rfile.read(length).decode('utf-8') or '{}')
                except (UnicodeDecodeError, ValueError):
                    self.answer(400, {'error': 'Некорректный запрос.'})
                    return
                try:
                    result = server.handle(action, payload)
                except Exception:
                    logging.exception('Phone entry failed')
                    result = {'error': 'Не удалось сохранить запись на компьютере.'}
                self.answer(400 if 'error' in result else 200, result)

        self.http = ThreadingHTTPServer(('0.0.0.0', 0), Handler)
        self.http.daemon_threads = True
        self.http.block_on_close = False
        self.port = self.http.server_address[1]
        self.thread = threading.Thread(target=self.http.serve_forever, kwargs={'poll_interval': 0.3}, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return f'http://{self.address}:{self.port}/{self.token}'

    def stop(self):
        if self.http is not None:
            self.http.shutdown()
            self.http.server_close()
            self.http = None


PAGE = """<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#4f46e5">
<title>MoneyTwin · Входящие</title>
<style>
:root{--bg:#f5f6fa;--card:#fff;--text:#111827;--muted:#6b7280;--line:#e5e7eb;--accent:#4f46e5;--soft:#eef2ff;
--expense:#dc2626;--income:#16a34a;color-scheme:light dark}
@media (prefers-color-scheme:dark){:root{--bg:#0f1117;--card:#181b24;--text:#f3f4f6;--muted:#9ca3af;--line:#2a2f3b;
--accent:#818cf8;--soft:#232845;--expense:#f87171;--income:#4ade80}}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;background:var(--bg);color:var(--text);font:16px/1.4 -apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:460px;margin:0 auto;padding:20px 16px calc(28px + env(safe-area-inset-bottom))}
header{display:flex;align-items:center;gap:10px;margin-bottom:16px}
.logo{width:36px;height:36px;border-radius:10px;background:var(--accent);color:#fff;display:grid;place-items:center;font-weight:700}
h1{font-size:20px;margin:0}.sub{color:var(--muted);font-size:13px}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px;margin-bottom:14px}
.seg{display:grid;grid-template-columns:1fr 1fr;background:var(--soft);border-radius:12px;padding:4px;margin-bottom:14px}
.seg button{border:0;background:none;padding:10px;border-radius:9px;font:inherit;font-weight:600;color:var(--muted)}
.seg button[aria-pressed=true]{background:var(--card);color:var(--text);box-shadow:0 1px 3px rgba(0,0,0,.12)}
label{display:block;font-size:13px;color:var(--muted);margin:0 0 6px}
.amount{display:flex;align-items:center;border-bottom:2px solid var(--line);margin-bottom:16px}
.amount:focus-within{border-color:var(--accent)}
.amount input{flex:1;border:0;background:none;font-size:34px;font-weight:700;padding:4px 0;color:var(--text);min-width:0;outline:0}
.amount span{font-size:26px;color:var(--muted)}
input.text,input[type=date]{width:100%;border:1px solid var(--line);border-radius:10px;padding:12px;font:inherit;background:var(--card);
color:var(--text);outline:0}
input.text:focus,input[type=date]:focus{border-color:var(--accent)}
.days{display:flex;gap:8px;margin-top:14px}
.days button{border:1px solid var(--line);background:var(--card);color:var(--text);border-radius:10px;padding:10px 12px;font:inherit}
.days button[aria-pressed=true]{border-color:var(--accent);background:var(--soft);color:var(--accent);font-weight:600}
.days input{flex:1;min-width:0}
.send{width:100%;margin-top:16px;border:0;border-radius:12px;padding:15px;font:inherit;font-weight:700;color:#fff;background:var(--accent)}
.send:disabled{opacity:.55}
.note{min-height:22px;margin:10px 2px 0;font-size:14px}.note.error{color:var(--expense)}.note.ok{color:var(--income)}
ul{list-style:none;margin:0;padding:0}li{padding:10px 0;border-top:1px solid var(--line);font-size:15px}li:first-child{border-top:0}
li b{font-weight:600}.empty{color:var(--muted);font-size:14px}
.undo{float:right;border:0;background:none;color:var(--accent);font:inherit;font-size:14px;padding:0}
.foot{color:var(--muted);font-size:13px;text-align:center;margin-top:8px}
</style></head><body><main>
<header><div class="logo">M</div><div><h1>Входящие MoneyTwin</h1><div class="sub">Запись уйдёт на компьютер</div></div></header>
<div class="card">
<div class="seg" role="group" aria-label="Тип"><button type="button" data-kind="expense" aria-pressed="true">Расход</button>
<button type="button" data-kind="income" aria-pressed="false">Доход</button></div>
<label for="amount">Сумма</label>
<div class="amount"><input id="amount" inputmode="decimal" autocomplete="off" placeholder="0" enterkeyhint="next"><span>₸</span></div>
<label for="memo">На что</label>
<input id="memo" class="text" maxlength="500" autocomplete="off" placeholder="Кофе, такси, продукты…" enterkeyhint="send">
<div class="days"><button type="button" data-shift="0" aria-pressed="true">Сегодня</button>
<button type="button" data-shift="-1" aria-pressed="false">Вчера</button><input id="day" type="date" aria-label="Дата"></div>
<button id="send" class="send" type="button">Записать</button>
<div id="note" class="note" role="status"></div>
</div>
<div class="card"><label>Отправлено с этого телефона</label><ul id="list"><li class="empty">Пока ничего.</li></ul></div>
<div class="foot">Категорию и счёт вы выберете на компьютере во «Входящих».</div>
</main><script>
const TODAY = '{{TODAY}}';
const base = location.pathname.replace(/\\/$/, '');
const $ = id => document.getElementById(id);
let kind = 'expense', sending = false;
function shift(days){const d=new Date(TODAY+'T00:00:00Z');d.setUTCDate(d.getUTCDate()+days);return d.toISOString().slice(0,10);}
function pressDays(){document.querySelectorAll('[data-shift]').forEach(b=>b.setAttribute('aria-pressed',String(shift(+b.dataset.shift)===$('day').value)));}
$('day').value = TODAY; $('day').max = shift(1);
document.querySelectorAll('[data-kind]').forEach(b=>b.onclick=()=>{kind=b.dataset.kind;
  document.querySelectorAll('[data-kind]').forEach(x=>x.setAttribute('aria-pressed',String(x===b)));});
document.querySelectorAll('[data-shift]').forEach(b=>b.onclick=()=>{$('day').value=shift(+b.dataset.shift);pressDays();});
$('day').onchange = pressDays;
$('amount').onkeydown = e=>{if(e.key==='Enter'){e.preventDefault();$('memo').focus();}};
$('memo').onkeydown = e=>{if(e.key==='Enter'){e.preventDefault();send();}};
$('send').onclick = send;
function note(text, cls){$('note').textContent=text;$('note').className='note '+(cls||'');}
async function post(action, body){
  const r = await fetch(base+'/'+action,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body||{})});
  let data = {}; try{data = await r.json();}catch(e){}
  if(!r.ok) throw new Error(data.error || 'Компьютер не ответил. Окно «Ввод с телефона» должно быть открыто.');
  return data;
}
// «Отменить» есть только у последней записи: компьютер удаляет записи этого окна с конца.
function attachUndo(){
  document.querySelectorAll('.undo').forEach(x=>x.remove());
  const li=$('list').querySelector('li:not(.empty)'); if(!li) return;
  const undo=document.createElement('button'); undo.className='undo'; undo.type='button'; undo.textContent='Отменить';
  undo.onclick=async()=>{try{const d=await post('undo');li.remove();note(d.message,'ok');
    if(!$('list').children.length){const e=document.createElement('li');e.className='empty';e.textContent='Пока ничего.';$('list').appendChild(e);}
    attachUndo();}catch(err){note(err.message,'error');}};
  li.prepend(undo);
}
function addItem(text){
  const list=$('list'); const empty=list.querySelector('.empty'); if(empty) empty.remove();
  const li=document.createElement('li'); const b=document.createElement('b'); b.textContent=text; li.appendChild(b);
  list.prepend(li); attachUndo();
}
async function send(){
  if(sending) return;
  const amount=$('amount').value.trim();
  if(!amount){note('Введите сумму.','error');$('amount').focus();return;}
  sending=true;$('send').disabled=true;note('Отправляю…');
  try{
    const d=await post('add',{kind,amount,memo:$('memo').value.trim(),day:$('day').value});
    addItem(d.text); note('Записано. Во входящих: '+d.count+'.','ok');
    $('amount').value='';$('memo').value='';$('amount').focus();
  }catch(err){note(err.message,'error');}
  finally{sending=false;$('send').disabled=false;}
}
</script></body></html>
"""
