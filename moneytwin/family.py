"""Раздел «Семья»: общий бюджет по счетам, которые участники открыли семье.

Каждый участник ведёт свои счета сам. В семье видны только счета с отметкой «Видно семье» и операции по ним;
изменить чужие записи нельзя. Общие лимиты на месяц задаёт любой участник, приглашает и исключает — создатель семьи.
"""
from functools import partial

from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QVBoxLayout, QWidget

from .finance import budget_status, minor, money, signed_minor, to_tenge
from .widgets import Form, ProgressBar, avatar, button, combo, empty_state, field, label, table


def family_totals(overview, rates):
    """Остаток общих счетов в тенге: валютные — по курсу НБ РК; счета без курса перечисляются в missing."""
    total, missing = 0, []
    for account in overview['accounts']:
        rate = 1 if account['currency'] == 'KZT' else (rates or {}).get(account['currency'])
        account['value'] = to_tenge(account['balance'], rate) if rate else None
        if rate:
            total += account['value']
        elif account['balance']:
            missing.append(account['currency'])
    income = sum(m['income'] for m in overview['members'])
    expense = sum(m['expense'] for m in overview['members'])
    return {'balance': total, 'income': income, 'expense': expense, 'missing': sorted(set(missing))}


def accounts_text(count):
    if not count:
        return 'счета семье не открыты'
    word = 'счетов' if count % 10 == 0 or count % 10 > 4 or 11 <= count % 100 <= 14 else 'счёт' if count % 10 == 1 else 'счёта'
    return f"{count} {'общий' if word == 'счёт' else 'общих'} {word}"


class FamilyPages:
    def page_family(self, layout):
        data = self.store.family()
        family = data['family']
        if not family:
            self.screen_title(layout, 'Семья', 'Общий бюджет с близкими: каждый открывает семье только выбранные счета')
            self.section_hint(layout, 'family')
            self.family_start(layout, data['invites'])
            return
        controls = [button('+  Пригласить', lambda: self.safe(self.invite_form), 'primary', 'inviteFamily')] if family['owner'] else []
        self.screen_title(layout, family['name'], 'Семья · общие счета, расходы и лимиты на месяц', self.month_picker(), *controls)
        self.section_hint(layout, 'family')
        overview = self.store.family_overview(self.month)
        totals = family_totals(overview, self.rates)
        note = 'На счетах «Видно семье»'
        if totals['missing']:
            note += ' · без курса: ' + ', '.join(totals['missing'])
        self.metric_row(layout, [
            ('Общий остаток', money(totals['balance']), note, None, 'familyBalance'),
            ('Доходы семьи', money(totals['income'], signed=True), 'За выбранный месяц', 'good', 'familyIncome'),
            ('Расходы семьи', money(-totals['expense']), 'За выбранный месяц', 'danger', 'familyExpense'),
        ])
        grid = QGridLayout()
        grid.setSpacing(16)
        grid.addWidget(self.family_members(family, data, overview), 0, 0)
        grid.addWidget(self.family_accounts(overview), 1, 0)
        grid.addWidget(self.family_budgets(overview), 0, 1, 2, 1)
        grid.setRowStretch(1, 1)
        for column in (0, 1):
            grid.setColumnStretch(column, 1)
        layout.addLayout(grid)
        self.family_operations(layout, overview)
        leave = QHBoxLayout()
        leave.addWidget(label('Если распустить семью, участники перестанут видеть счета друг друга, а общие лимиты удалятся.'
                              if family['owner'] else 'Приглашать и исключать участников может создатель семьи.', 'caption', True), 1)
        leave.addWidget(button('Распустить семью' if family['owner'] else 'Выйти из семьи',
                               lambda: self.safe(lambda: self.leave_family(family)), 'danger', 'leaveFamily'))
        layout.addLayout(leave)

    @staticmethod
    def person_row(name, detail, *right):
        """Строка человека или счёта: кружок с инициалами, имя с подписью и то, что справа."""
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 4, 0, 4)
        row.setSpacing(12)
        row.addWidget(avatar(name))
        about = QVBoxLayout()
        about.setSpacing(1)
        about.addWidget(label(name, 'strong', True))
        about.addWidget(label(detail, 'caption', True))
        row.addLayout(about, 1)
        for widget in right:
            row.addWidget(widget)
        return holder

    # --- Без семьи ---------------------------------------------------------------------------

    def family_start(self, layout, invites):
        if invites:
            incoming, box = self.settings_card('Вас пригласили в семью', 'users')
            for invite in invites:
                box.addWidget(self.person_row(
                    invite['owner'], f"Приглашает в семью «{invite['name']}»",
                    button('Отклонить', lambda _=False, i=invite: self.safe(lambda: self.answer_invite(i, False)), name='declineFamily'),
                    button('Принять', lambda _=False, i=invite: self.safe(lambda: self.answer_invite(i, True)), 'primary', 'acceptFamily')))
            box.addWidget(label('Приняв приглашение, вы увидите общие счета семьи. Ваши счета станут видны семье, '
                                'только если отметить их в профиле.', 'caption', True))
            layout.addWidget(incoming)
        start, box = self.settings_card('Создать семью', 'users')
        box.addWidget(label('Придумайте название: его увидят те, кого вы пригласите.', 'muted', True))
        row = QHBoxLayout()
        name = field('', 'familyName', 'Например, Семья Адилхан')
        name.setMaxLength(100)
        create = button('Создать семью', lambda: self.safe(lambda: self.create_family(name.text())), 'primary', 'createFamily')
        name.returnPressed.connect(create.click)
        row.addWidget(name, 1)
        row.addWidget(create)
        box.addLayout(row)
        layout.addWidget(start)
        steps = QGridLayout()
        steps.setSpacing(16)
        for i, (icon_name, title, text) in enumerate((
                ('users', 'Пригласите близких', 'По логину MoneyTwin. Человек сам решает, принять ли приглашение, и может выйти в любой момент.'),
                ('wallet', 'Откройте счета', 'Отметьте «Видно семье» у счёта в «Профиле». Остальные ваши счета никто не увидит.'),
                ('target', 'Задайте лимиты', 'Общие лимиты на месяц считают траты всех участников по открытым счетам.'))):
            step, panel = self.settings_card(title, icon_name)
            panel.addWidget(label(text, 'caption', True))
            panel.addStretch()
            steps.addWidget(step, 0, i)
            steps.setColumnStretch(i, 1)
        layout.addLayout(steps)

    def create_family(self, name):
        self.store.create_family(name)
        self.build_shell()
        self.notify('Семья создана. Пригласите участников и отметьте общие счета в профиле.')

    def answer_invite(self, invite, accept):
        self.store.answer_family_invite(invite['family_id'], accept)
        self.build_shell()
        self.notify(f"Вы в семье «{invite['name']}»." if accept else 'Приглашение отклонено.')

    # --- Участники ---------------------------------------------------------------------------

    def family_members(self, family, data, overview):
        box, panel = self.settings_card('Участники', 'users')
        box.setObjectName('familyMembers')
        totals = {m['id']: m for m in overview['members']}
        spent = sum(m['expense'] for m in overview['members'])
        for m in data['members']:
            expense = totals.get(m['id'], {}).get('expense', 0)
            income = totals.get(m['id'], {}).get('income', 0)
            detail = f"{'Создатель' if m['owner'] else m['login']} · {accounts_text(m['shared_accounts'])}"
            if income:
                detail += f' · доходы {money(income, signed=True)}'
            right = [label(money(-expense), 'strong')]
            if family['owner'] and not m['owner']:
                right.append(button('Исключить', partial(self.ask_remove, m), 'chip', f"removeMember{m['id']}"))
            panel.addWidget(self.person_row(m['name'], detail, *right))
            if spent:
                panel.addWidget(ProgressBar(round(expense * 1000 / spent)))
        for p in data['pending']:
            right = [label('Приглашён', 'pill')]
            if family['owner']:
                right.append(button('Отозвать', partial(self.ask_cancel, p), 'chip', f"cancelInvite{p['id']}"))
            panel.addWidget(self.person_row(p['name'], p['login'], *right))
        panel.addWidget(label('Полоса — доля в расходах семьи за выбранный месяц.' if spent
                              else 'Расходов по общим счетам за выбранный месяц нет.', 'caption', True))
        panel.addStretch()
        return box

    def ask_remove(self, person, _=False):
        self.safe(lambda: self.remove_member(person))

    def ask_cancel(self, person, _=False):
        self.safe(lambda: self.cancel_invite(person))

    def invite_form(self):
        form = Form(self, 'Пригласить в семью', 'Приглашённый увидит приглашение в разделе «Семья» и сам решит, принять ли его.',
                    'Пригласить')
        login = form.add('Логин', field('', 'inviteLogin', 'Логин в MoneyTwin'))
        if form.run(lambda: self.store.invite_family_member(login.text())):
            self.build_shell()
            self.notify('Приглашение отправлено.')

    def cancel_invite(self, person):
        if self.confirm('Отозвать приглашение', f"{person['name']} ({person['login']}) не сможет вступить в семью.", 'Отозвать'):
            self.store.cancel_family_invite(person['id'])
            self.build_shell()
            self.notify('Приглашение отозвано.')

    def remove_member(self, person):
        if self.confirm('Исключить из семьи', f"{person['name']} перестанет видеть общие счета семьи, а семья — счета этого участника.", 'Исключить'):
            self.store.remove_family_member(person['id'])
            self.build_shell()
            self.notify('Участник исключён.')

    def leave_family(self, family):
        text = ('Семья будет распущена: участники перестанут видеть счета друг друга, общие лимиты удалятся. '
                'Ваши счета и операции останутся у вас.' if family['owner'] else
                'Вы перестанете видеть общие счета семьи, а семья — ваши. Ваши счета и операции останутся у вас.')
        if self.confirm('Распустить семью' if family['owner'] else 'Выйти из семьи', text,
                        'Распустить' if family['owner'] else 'Выйти'):
            self.store.leave_family()
            self.build_shell()
            self.notify('Семья распущена.' if family['owner'] else 'Вы вышли из семьи.')

    # --- Лимиты, счета, операции ----------------------------------------------------------------

    def family_budgets(self, overview):
        box, panel = self.settings_card('Общие лимиты', 'target')
        box.setObjectName('familyBudgets')
        panel.itemAt(0).layout().addWidget(button('+  Задать лимит', lambda: self.safe(self.family_budget_form), 'primary', 'addFamilyBudget'))
        for b in overview['budgets']:
            panel.addWidget(self.budget_row(b))
        limited = {b['category_id'] for b in overview['budgets']}
        free = [c for c in overview['categories'] if c['category_id'] not in limited]
        if free:
            panel.addWidget(label('Без лимита', 'muted'))
        for c in free:
            row = QHBoxLayout()
            row.addWidget(label(c['category'], 'strong', True), 1)
            row.addWidget(label(money(c['total'])))
            row.addWidget(button('Задать', partial(self.ask_budget, c['category_id'], None), 'chip', f"setBudget{c['category_id']}"))
            panel.addLayout(row)
        if not overview['budgets'] and not free:
            panel.addWidget(label('Лимитов пока нет. Задайте, сколько семья готова потратить по категории за месяц.', 'muted', True))
        panel.addStretch()
        panel.addWidget(label('Считаются траты всех участников по общим счетам. Личные лимиты — в «Аналитике».', 'caption', True))
        return box

    def budget_row(self, b):
        """Лимит: сколько потрачено, полоса и остаток. Цвет полосы и подписи показывает, близко ли граница."""
        spent, limit = int(b['spent']), b['limit_minor']
        status, tone = budget_status(spent, limit)
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 4, 0, 4)
        column.setSpacing(6)
        head = QHBoxLayout()
        head.addWidget(label(b['category'], 'strong', True), 1)
        head.addWidget(label(f'{money(spent)} из {money(limit)}'))
        column.addLayout(head)
        bar = ProgressBar(max(0, min(spent * 1000 // limit, 1000)))
        if tone != 'muted':
            bar.setStyleSheet(f'QProgressBar::chunk {{ background:{self.colors[tone]}; }}')
        column.addWidget(bar)
        foot = QHBoxLayout()
        left = limit - spent
        note = label(f"{status} · {'осталось' if left >= 0 else 'сверх лимита'} {money(abs(left))}", 'caption', True)
        if tone != 'muted':
            note.setStyleSheet(f'color:{self.colors[tone]};')
        foot.addWidget(note, 1)
        foot.addWidget(button('Изменить', partial(self.ask_budget, b['category_id'], limit), 'chip', f"editBudget{b['category_id']}"))
        foot.addWidget(button('Удалить', partial(self.ask_delete_budget, b), 'chip', f"deleteBudget{b['category_id']}"))
        column.addLayout(foot)
        return holder

    def ask_budget(self, category_id, limit, _=False):
        self.safe(lambda: self.family_budget_form(category_id, limit))

    def ask_delete_budget(self, budget, _=False):
        self.safe(lambda: self.delete_family_budget(budget))

    def family_budget_form(self, category_id=None, limit=None):
        form = Form(self, 'Общий лимит семьи', f'На {self.month:%m.%Y}: сколько семья готова потратить по категории.')
        category = form.add('Категория', combo([(c['name'], c['id']) for c in self.store.categories('expense')], category_id))
        category.setObjectName('familyBudgetCategory')
        amount = form.add('Лимит, ₸', field(money(limit, currency=False) if limit else '', 'familyBudgetLimit', 'Например, 150 000'))
        if form.run(lambda: self.store.save_family_budget(category.currentData(), self.month, minor(amount.text()))):
            self.build_shell()
            self.notify('Лимит семьи сохранён.')

    def delete_family_budget(self, budget):
        self.store.delete_family_budget(budget['category_id'], self.month)
        self.build_shell()
        self.notify(f"Лимит «{budget['category']}» удалён.")

    def family_accounts(self, overview):
        box, panel = self.settings_card('Общие счета', 'wallet')
        box.setObjectName('familyAccounts')
        panel.itemAt(0).layout().addWidget(button('Мои счета', lambda: self.safe(lambda: self.go('profile')), 'link', 'familyOwnAccounts'))
        for a in overview['accounts']:
            own = money(a['balance'], code=a['currency'])
            value = own if a['currency'] == 'KZT' or a.get('value') is None else f"{own} ≈ {money(round(a['value'], -2))}"
            panel.addWidget(self.person_row(a['member'], a['name'], label(value, 'strong')))
        if not overview['accounts']:
            panel.addWidget(label('Пока никто не открыл счета семье. Отметьте «Видно семье» у счёта в профиле.', 'muted', True))
        panel.addStretch()
        return box

    def family_operations(self, layout, overview):
        operations, box = self.settings_card('Операции по общим счетам', 'scroll-text')
        rows = []
        for o in overview['operations']:
            text = money(signed_minor(o['kind'], o['amount_minor']), signed=True)
            if o.get('foreign_minor'):
                text = f"{money(signed_minor(o['kind'], o['foreign_minor']), signed=True, code=o['currency'])} ({text})"
            rows.append((o['id'], [(o['happened_on'].strftime('%d.%m.%Y'), o['happened_on']), o['member'], o['category'],
                                   o['account'], o['memo'], (text, signed_minor(o['kind'], o['amount_minor']))]))
        if rows:
            view = table(['Дата', 'Участник', 'Категория', 'Счёт', 'Комментарий', 'Сумма'], rows, name='familyOperations',
                         right=(5,), stretch=4)
            view.setFixedHeight(min(38 * len(rows) + 46, 426))
            self.tint_amounts(view, overview['operations'], 5)
            box.addWidget(view)
        else:
            box.addWidget(empty_state(self.colors, 'scroll-text', 'Операций нет', 'За этот месяц по общим счетам ничего не записано.'))
        layout.addWidget(operations)
