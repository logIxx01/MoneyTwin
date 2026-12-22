"""PDF-отчёт за месяц или год: итоги, графики, категории, лимиты, цели и операции.

report_data собирает цифры из хранилища (локального или облачного), write_report рисует PDF средствами Qt.
"""
from collections import defaultdict
from datetime import date
from decimal import Decimal
from html import escape

from PySide6.QtCore import QMarginsF, QRectF, QSizeF, Qt, QUrl
from PySide6.QtGui import QAbstractTextDocumentLayout, QColor, QFont, QImage, QPageLayout, QPageSize, QPainter, QPalette, QPdfWriter, QTextDocument
from PySide6.QtWidgets import QWidget

from .finance import (OP_KINDS, amount_text, WEEKS, budget_status, money, pivot_table, record_number, signed_minor, tenge,
                      week_totals)
from .theme import LIGHT
from .widgets import CategoryChart, FlowChart

MONTH_NAMES = ['январь', 'февраль', 'март', 'апрель', 'май', 'июнь', 'июль', 'август', 'сентябрь', 'октябрь',
               'ноябрь', 'декабрь']
MONTH_SHORT = ['янв', 'фев', 'мар', 'апр', 'май', 'июн', 'июл', 'авг', 'сен', 'окт', 'ноя', 'дек']


def period_title(kind, start):
    return f'{MONTH_NAMES[start.month - 1]} {start.year}' if kind == 'month' else f'{start.year} год'


def share(part, whole_value):
    return f'{Decimal(part) * 100 / whole_value:.1f} %'.replace('.', ',') if whole_value else '—'


def report_plan(kind, start, today):
    """Чтения report_data: в облаке они приходят одним пакетным запросом."""
    calls = [('profile', {}), ('goals', {})]
    if kind == 'month':
        return calls + [('summary', {'month': start}), ('operations', {'month': start}),
                        ('category_months', {'month': start, 'count': 6}), ('budgets', {'month': start})]
    return calls + [('category_months', {'month': date(start.year, 12, 1), 'count': 12}),
                    ('summary', {'month': today.replace(day=1)}), ('operations', {'kind': 'expense'})]


def report_data(store, kind, start, today, operations=True):
    """Цифры отчёта. kind — 'month' (start — первое число месяца) или 'year' (start — 1 января)."""
    user = store.profile()
    goals = store.goals()
    data = {'kind': kind, 'start': start, 'today': today, 'user': user['name'], 'goals': goals,
            'title': period_title(kind, start)}
    if kind == 'month':
        summary = store.summary(start)
        records = store.operations(start)
        rows = store.category_months(start, 6)
        incomes, expenses, _ = week_totals(records)
        data.update(
            income=summary['income'], expense=summary['expense'], free=summary['free'], in_goals=summary['in_goals'],
            balance=summary['balance'], transfers=sum(o['amount_minor'] for o in records if o['kind'] == 'transfer'),
            flow=(WEEKS, [incomes, expenses]), budgets=store.budgets(start),
            expense_table=pivot_table(rows, start, 'expense', today), income_table=pivot_table(rows, start, 'income', today),
            operations=records if operations else None, count=len(records))
        data['categories'] = [(line['name'], line['current']) for line in data['expense_table']['lines'] if line['current']]
        data['incomes'] = [(line['name'], line['current']) for line in data['income_table']['lines'] if line['current']]
        return data
    rows = store.category_months(date(start.year, 12, 1), 12)
    last = 12 if start.year < today.year else today.month
    months = {m: {'income': 0, 'expense': 0} for m in range(1, last + 1)}
    by_kind = {'income': defaultdict(int), 'expense': defaultdict(int)}
    for row in rows:
        months[row['month'].month][row['kind']] += row['total']
        by_kind[row['kind']][row['category']] += row['total']
    used = [m for m, v in months.items() if v['income'] or v['expense']]
    # Месяцы до первой записи в году не показываются: учёт в MoneyTwin мог начаться не с января.
    months = {m: v for m, v in months.items() if not used or m >= used[0]}
    active = len(used)
    now = store.summary(today.replace(day=1))
    largest = sorted((o for o in store.operations(kind='expense') if o['happened_on'].year == start.year),
                     key=lambda o: (-o['amount_minor'], o['happened_on']))[:10]
    data.update(
        income=sum(m['income'] for m in months.values()), expense=sum(m['expense'] for m in months.values()),
        free=now['free'], in_goals=now['in_goals'], balance=now['balance'], months=months, active=active,
        flow=([MONTH_SHORT[m - 1] for m in months], [[v['income'] for v in months.values()], [v['expense'] for v in months.values()]]),
        categories=sorted(by_kind['expense'].items(), key=lambda item: (-item[1], item[0])),
        incomes=sorted(by_kind['income'].items(), key=lambda item: (-item[1], item[0])), largest=largest)
    return data


# --- Рисование ------------------------------------------------------------------------------

def chart_image(widget, width, height):
    """Картинка графика в тройном разрешении: в PDF она остаётся чёткой при печати."""
    widget.resize(width, height)
    scale = 3
    image = QImage(width * scale, height * scale, QImage.Format.Format_ARGB32)
    image.setDevicePixelRatio(scale)
    image.fill(0xFFFFFFFF)
    widget.render(image, renderFlags=QWidget.RenderFlag.DrawChildren)  # без фона окна: он может быть тёмным
    return image


PAD = ' style="padding-left:14px"'


def html_table(title, headers, rows, right=(), bold_last=False, tones=None):
    """Заголовок раздела — первая строка шапки таблицы: он не останется один внизу страницы
    и повторяется вместе с шапкой, если таблица переходит на следующую страницу."""
    p = LIGHT

    def after_number(i):
        return i and i - 1 in right and i not in right  # текст сразу после числового столбца

    cells = ''.join(f'<th align="{"right" if i in right else "left"}"{PAD if after_number(i) else ""}>{escape(h)}</th>'
                    for i, h in enumerate(headers))
    body = []
    for r, row in enumerate(rows):
        weight = ' style="font-weight:600"' if bold_last and r == len(rows) - 1 else ''
        tds = []
        for c, value in enumerate(row):
            color = (tones or {}).get((r, c))
            css = [f'color:{p[color]}'] if color else []
            if after_number(c):
                css.append('padding-left:14px')
            style = f' style="{";".join(css)}"' if css else ''
            tds.append(f'<td align="{"right" if c in right else "left"}"{style}>{escape(str(value))}</td>')
        body.append(f'<tr{weight}>' + ''.join(tds) + '</tr>')
    heading = (f'<tr><td colspan="{len(headers)}" class="title" style="background-color:#FFFFFF;border-bottom:0px">'
               f'{escape(title)}</td></tr>')
    return (f'<table width="100%" cellspacing="0" cellpadding="4" class="grid"><thead>{heading}<tr>{cells}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table>')


def metrics(items):
    cells = []
    for title, value, tone in items:
        if not title:
            cells.append(f'<td width="{100 // len(items)}%" style="background-color:#FFFFFF"></td>')
            continue
        color = f' style="color:{LIGHT[tone]}"' if tone else ''
        cells.append(f'<td width="{100 // len(items)}%"><div class="muted">{escape(title)}</div>'
                     f'<div class="big"{color}>{escape(value)}</div></td>')
    cells = ''.join(cells)
    return f'<table width="100%" cellspacing="6" cellpadding="8" class="cards"><tr>{cells}</tr></table>'


def report_html(data):
    p = LIGHT
    month = data['kind'] == 'month'
    parts = [f'<h1>Отчёт MoneyTwin — {escape(data["title"])}</h1>',
             f'<p class="muted">{escape(data["user"])} · сформирован {data["today"]:%d.%m.%Y}</p>']
    difference = data['income'] - data['expense']
    parts.append('<h2>Итоги ' + ('месяца' if month else 'года') + '</h2>')
    parts.append(metrics([('Доходы', money(data['income']), 'good'), ('Расходы', money(data['expense']), 'danger'),
                          ('Разница', money(difference, signed=True), 'good' if difference >= 0 else 'danger'),
                          ('Переводы между счетами', money(data['transfers']), None) if month else
                          ('В среднем расходов в месяц',
                           money(tenge(Decimal(data['expense']) / data['active'])) if data['active'] else '—', None)]))
    parts.append(metrics([('Свободно', money(data['free']), None), ('В целях', money(data['in_goals']), None),
                          ('Общий баланс', money(data['balance']), None), ('', '', None)]))
    parts.append(f'<p class="small">Остатки — на {data["today"]:%d.%m.%Y}. Доходы и расходы — за '
                 f'{escape(data["title"])}; переводы между своими счетами и в цели в них не входят.</p>')
    parts.append('<table width="100%" cellspacing="0" cellpadding="0"><tr>'
                 f'<td width="58%"><h3>{"Доходы и расходы по неделям" if month else "Доходы и расходы по месяцам"}</h3>'
                 '<img src="chart://flow" width="390" height="200"/>'
                 f'<div class="small"><span style="color:{p["accent"]}">●</span> доходы &nbsp; '
                 f'<span style="color:{p["chart_other"]}">●</span> расходы</div></td>'
                 '<td width="42%"><h3>Расходы по категориям</h3><img src="chart://categories" width="280" height="200"/></td>'
                 '</tr></table>')

    if month:
        table = data['expense_table']
        lines = [line for line in table['lines'] if line['current'] or line['usual']]
        rows = [[line['name'], money(line['current']), share(line['current'], data['expense']),
                 '—' if line['usual'] is None else money(line['usual']),
                 '—' if line['delta'] is None else money(line['delta'], signed=True), line['status']] for line in lines]
        tones = {(i, 5): line['tone'] for i, line in enumerate(lines) if line['tone'] in ('good', 'danger', 'warning')}
        rows.append(['Итого', money(table['total']['current']), '100 %' if data['expense'] else '—',
                     '—' if table['total']['usual'] is None else money(table['total']['usual']),
                     '—' if table['total']['delta'] is None else money(table['total']['delta'], signed=True),
                     table['total']['status']])
        parts.append(html_table('Расходы по категориям', ['Категория', 'Сумма', 'Доля', 'Обычно', 'Отклонение', 'Оценка'],
                                rows, (1, 2, 3, 4),
                                True, tones))
        parts.append('<p class="small">Обычно — среднее за до трёх предыдущих месяцев с записями. Заметное отклонение — '
                     'больше 20 % и больше 1 000 ₸; в текущем месяце отмечается только превышение.</p>')
    else:
        rows = [[name, money(total), share(total, data['expense']),
                 money(tenge(Decimal(total) / data['active'])) if data['active'] else '—'] for name, total in data['categories']]
        rows.append(['Итого', money(data['expense']), '100 %' if data['expense'] else '—',
                     money(tenge(Decimal(data['expense']) / data['active'])) if data['active'] else '—'])
        parts.append(html_table('Расходы по категориям', ['Категория', 'Сумма', 'Доля', 'В среднем в месяц'], rows, (1, 2, 3), True))
        parts.append(f'<p class="small">В среднем — за {data["active"]} мес. с записями.</p>')
        rows = [[MONTH_NAMES[m - 1].capitalize(), money(v['income']), money(v['expense']),
                 money(v['income'] - v['expense'], signed=True)] for m, v in data['months'].items()]
        tones = {(i, 3): 'good' if v['income'] >= v['expense'] else 'danger' for i, v in enumerate(data['months'].values())}
        rows.append(['Итого', money(data['income']), money(data['expense']), money(difference, signed=True)])
        parts.append(html_table('По месяцам', ['Месяц', 'Доходы', 'Расходы', 'Разница'], rows, (1, 2, 3), True, tones))

    if data['incomes']:
        parts.append(html_table('Доходы по категориям', ['Категория', 'Сумма', 'Доля'],
                                [[name, money(total), share(total, data['income'])] for name, total in data['incomes']], (1, 2)))

    if month and data['budgets']:
        rows, tones = [], {}
        for i, budget in enumerate(data['budgets']):
            status, tone = budget_status(budget['spent'], budget['limit_minor'])
            rows.append([budget['category'], money(budget['limit_minor']), money(budget['spent']),
                         money(budget['limit_minor'] - budget['spent'], signed=True), status])
            if tone != 'muted':
                tones[(i, 4)] = tone
        parts.append(html_table('Лимиты', ['Категория', 'Лимит', 'Потрачено', 'Остаток', 'Статус'], rows, (1, 2, 3), tones=tones))

    if data['goals']:
        rows = [[goal['name'], money(goal['saved_minor']), money(goal['target_minor']),
                 share(min(goal['saved_minor'], goal['target_minor']), goal['target_minor']), f'{goal["due_on"]:%d.%m.%Y}']
                for goal in data['goals']]
        parts.append(html_table('Цели', ['Цель', 'Накоплено', 'Нужно', 'Готово', 'Срок'], rows, (1, 2, 3)))

    if not month and data['largest']:
        parts.append(html_table('Крупнейшие расходы года', ['Дата', 'Категория', 'Комментарий', 'Сумма'],
                                [[f'{o["happened_on"]:%d.%m.%Y}', o['category'], o['memo'], money(o['amount_minor'])]
                                 for o in data['largest']], (3,)))

    if month and data['operations'] is not None:
        rows, tones = [], {}
        for i, o in enumerate(data['operations']):
            value = signed_minor(o['kind'], o['amount_minor'])
            rows.append([record_number(o), f'{o["happened_on"]:%d.%m.%Y}', OP_KINDS[o['kind']], o['category'], o['account'],
                         o['memo'], amount_text(o)])
            if value:
                tones[(i, 6)] = 'good' if value > 0 else 'danger'
        parts.append(html_table(f'Операции за месяц ({data["count"]})', ['№', 'Дата', 'Тип', 'Категория или цель', 'Счёт', 'Комментарий', 'Сумма'], rows, (6,),
                                tones=tones))
    return ''.join(parts)


STYLE = f"""
body {{ color:{LIGHT['text']}; font-size:9pt; }}
h1 {{ font-size:16pt; font-weight:700; color:{LIGHT['accent']}; margin:0; }}
h2 {{ font-size:11.5pt; font-weight:600; margin-top:14px; margin-bottom:6px; }}
td.title {{ font-size:11.5pt; font-weight:600; padding-top:14px; padding-left:0px; }}
h3 {{ font-size:9.5pt; font-weight:600; margin:0 0 4px 0; }}
.muted {{ color:{LIGHT['muted']}; }}
.small {{ color:{LIGHT['muted']}; font-size:7.5pt; }}
.big {{ font-size:13pt; font-weight:700; }}
table.cards td {{ background-color:{LIGHT['raised']}; }}
table.grid th {{ background-color:{LIGHT['raised']}; color:{LIGHT['muted']}; font-weight:600; font-size:8pt; }}
table.grid td {{ border-bottom:1px solid {LIGHT['border']}; }}
"""


def write_report(path, data, font_family='Segoe UI'):
    """Сохраняет отчёт в PDF формата A4. Нужен запущенный QApplication (графики рисуются виджетами Qt)."""
    document = QTextDocument()
    font = QFont(font_family)
    font.setPointSizeF(9)
    document.setDefaultFont(font)
    document.setDefaultStyleSheet(STYLE)
    holder = QWidget()
    holder.setFont(font)
    names, series = data['flow']
    flow = FlowChart(LIGHT, names, series, parent=holder)
    donut = CategoryChart(LIGHT, data['categories'])
    donut.setParent(holder)
    document.addResource(QTextDocument.ResourceType.ImageResource, QUrl('chart://flow'), chart_image(flow, 390, 200))
    document.addResource(QTextDocument.ResourceType.ImageResource, QUrl('chart://categories'), chart_image(donut, 280, 200))
    writer = QPdfWriter(str(path))
    writer.setTitle(f'MoneyTwin — {data["title"]}')
    writer.setCreator('MoneyTwin')
    writer.setResolution(96)
    writer.setPageLayout(QPageLayout(QPageSize(QPageSize.PageSizeId.A4), QPageLayout.Orientation.Portrait,
                                     QMarginsF(14, 14, 14, 14), QPageLayout.Unit.Millimeter))
    # Документ размечается в точках самого PDF (96 точек на дюйм), а не экрана: иначе при масштабе Windows 125 %
    # текст и картинки получают разный масштаб. Страницы рисуются вручную, внизу — номер страницы.
    document.documentLayout().setPaintDevice(writer)
    document.setDocumentMargin(0)
    document.setHtml(report_html(data))
    area = writer.pageLayout().paintRectPixels(writer.resolution())
    footer = 22
    document.setPageSize(QSizeF(area.width(), area.height() - footer))
    pages = document.pageCount()
    # Цвет текста задаётся явно: палитра приложения в тёмной теме Windows дала бы белый текст.
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Text, QColor(LIGHT['text']))
    context = QAbstractTextDocumentLayout.PaintContext()
    context.palette = palette
    with QPainter(writer) as painter:
        for page in range(pages):
            if page:
                writer.newPage()
            painter.save()
            painter.translate(0, -page * (area.height() - footer))
            context.clip = QRectF(0, page * (area.height() - footer), area.width(), area.height() - footer)
            painter.setClipRect(context.clip)
            document.documentLayout().draw(painter, context)
            painter.restore()
            painter.setFont(font)
            painter.setPen(QColor(LIGHT['muted']))
            painter.drawText(QRectF(0, area.height() - 14, area.width(), 14), Qt.AlignmentFlag.AlignLeft,
                             f'MoneyTwin · {data["title"]}')
            painter.drawText(QRectF(0, area.height() - 14, area.width(), 14), Qt.AlignmentFlag.AlignRight,
                             f'{page + 1} из {pages}')
    holder.deleteLater()
    return path
