from PySide6.QtWidgets import QHBoxLayout, QLineEdit

from .finance import KINDS, ROLES, UserError
from .widgets import Form, button, card, combo, field, fill_table, label, selection, table


class AdminPages:
    def page_admin_home(self, layout):
        users = self.store.users()
        categories = self.store.categories(active_only=False)
        self.screen_title(layout, 'Обзор администрирования', 'Учётные записи, категории и последние действия')
        active = sum(user['active'] for user in users)
        self.metric_row(layout, [('Пользователей', len(users)), ('Активных', active),
                                 ('Заблокированных', len(users) - active),
                                 ('Активных категорий', sum(c['active'] for c in categories))])
        box, area = card('Последние действия')
        entries = self.store.admin_log()[:8]
        if entries:
            area.addWidget(self.log_table(entries))
        else:
            area.addWidget(label('Административных действий пока нет.', 'muted'))
        layout.addWidget(box)
        if self.in_cloud:
            self.telegram_bot_card(layout)

    def page_admin_users(self, layout):
        self.screen_title(layout, 'Пользователи', 'Учётные записи, роли и доступ к приложению',
                          button('+  Создать пользователя', lambda: self.safe(self.admin_user_form), 'primary', 'addUser'))
        box, body = card()
        filters = QHBoxLayout()
        search = field(placeholder='Поиск по имени, логину или почте')
        role = combo([('Все роли', None), *[(v, k) for k, v in ROLES.items()]])
        status = combo([('Все статусы', None), ('Активен', True), ('Заблокирован', False)])
        filters.addWidget(search, 2)
        filters.addWidget(role, 1)
        filters.addWidget(status, 1)
        body.addLayout(filters)
        view = table(['ID', 'Имя', 'Логин', 'Роль', 'Статус'], [], select=True, name='usersTable', stretch=1)
        view.setMinimumHeight(390)
        body.addWidget(view)
        actions = QHBoxLayout()
        actions.addStretch()
        users = {u['id']: u for u in self.store.users()}

        def current():
            return users[selection(view)]

        change = button('Изменить', lambda: self.safe(lambda: self.admin_user_form(current())))
        block = button('Заблокировать / разблокировать', lambda: self.safe(lambda: self.admin_user_block(current())), 'danger')
        block.setToolTip('Текущий администратор защищён от блокировки.')
        actions.addWidget(change)
        actions.addWidget(block)
        body.addLayout(actions)

        def selected():
            valid = bool(view.selectedItems())
            change.setEnabled(valid)
            target = current() if valid else None
            block.setEnabled(bool(target and target['id'] != self.user['id']))
            if target:
                block.setText('Заблокировать' if target['active'] else 'Разблокировать')

        view.itemSelectionChanged.connect(selected)
        view.cellDoubleClicked.connect(lambda *_: self.safe(lambda: self.admin_user_form(current())))

        def refresh(*_):
            query = search.text().strip().casefold()
            data = [u for u in users.values()
                    if (role.currentData() is None or u['role'] == role.currentData())
                    and (status.currentData() is None or u['active'] == status.currentData())
                    and query in f"{u['name']} {u['login']} {u['email']}".casefold()]
            fill_table(view, [(u['id'], [u['id'], u['name'], u['login'], ROLES[u['role']],
                                       'Активен' if u['active'] else 'Заблокирован']) for u in data])
            view.clearSelection()
            selected()

        search.textChanged.connect(refresh)
        role.currentIndexChanged.connect(refresh)
        status.currentIndexChanged.connect(refresh)
        refresh()
        layout.addWidget(box)

    def admin_user_form(self, target=None):
        invite = self.in_cloud and target is None
        title = 'Редактировать пользователя' if target else 'Пригласить пользователя' if invite else 'Создать пользователя'
        form = Form(self, title, 'Пользователь сам задаст пароль, когда активирует аккаунт по коду.' if invite else '')
        name = form.add('Имя', field(target['name'] if target else ''))
        login = form.add('Логин', field(target['login'] if target else ''))
        login.setReadOnly(target is not None)
        email = form.add('Электронная почта', field(target['email'] if target else ''))
        role = form.add('Роль', combo([(v, k) for k, v in ROLES.items()], target['role'] if target else 'user'))
        if target and target['id'] == self.user['id']:
            role.setEnabled(False)
        password = repeat = None
        code = None
        if not target and not invite:
            password = form.add('Пароль', field())
            repeat = form.add('Повтор пароля', field())
            for item in (password, repeat):
                item.setEchoMode(QLineEdit.EchoMode.Password)
                item.setMaxLength(128)

        def save():
            nonlocal code
            desired = role.currentData()
            if target:
                if desired != target['role'] and not self.confirm(
                        'Изменить роль?', f"{target['login']} получит роль «{ROLES[desired]}».", 'Изменить'):
                    raise UserError('Подтвердите смену роли или выберите прежнюю роль.')
                self.store.admin_edit_user(target['id'], name.text(), email.text(), desired, target['active'])
            elif invite:
                code = self.store.admin_invite(name.text(), login.text(), email.text(), desired)
            else:
                if password.text() != repeat.text():
                    raise UserError('Пароли не совпадают.')
                self.store.admin_create_user(name.text(), login.text(), password.text(), email.text(), desired)

        if form.run(save):
            self.build_shell()
            self.notify('Пользователь сохранён.')
            if code:
                self.show_one_time_code('Код активации', 'Передайте код владельцу аккаунта. Код действует 7 дней.', code)

    def admin_user_block(self, target):
        blocked = target['active']
        action = 'Заблокировать' if blocked else 'Разблокировать'
        if self.confirm(f'{action} аккаунт?', f"{target['name']} · {target['login']}", action):
            self.store.admin_edit_user(target['id'], target['name'], target['email'], target['role'], not blocked)
            self.build_shell()
            self.notify('Статус аккаунта обновлён.')

    def page_admin_categories(self, layout):
        self.screen_title(layout, 'Категории', 'Справочник доходов и расходов',
                          button('+  Добавить категорию', lambda: self.safe(self.admin_category_form), 'primary', 'addCategory'))
        box, body = card()
        row = QHBoxLayout()
        search = field(placeholder='Поиск по названию')
        kind = combo([('Все типы', None), *[(v, k) for k, v in KINDS.items()]])
        status = combo([('Все статусы', None), ('Активная', True), ('Архивная', False)])
        row.addWidget(search, 2)
        row.addWidget(kind, 1)
        row.addWidget(status, 1)
        body.addLayout(row)
        view = table(['Название', 'Тип', 'Статус'], [], select=True, name='categoriesTable', stretch=0)
        view.setMinimumHeight(390)
        body.addWidget(view)
        all_categories = {r['id']: r for r in self.store.categories(active_only=False)}

        def current():
            return all_categories[selection(view)]

        actions = QHBoxLayout()
        actions.addStretch()
        edit = button('Изменить', lambda: self.safe(lambda: self.admin_category_form(current())))
        archive = button('Архивировать / восстановить', lambda: self.safe(lambda: self.admin_category_toggle(current())))
        actions.addWidget(edit)
        actions.addWidget(archive)
        body.addLayout(actions)

        def selected():
            valid = bool(view.selectedItems())
            edit.setEnabled(valid)
            archive.setEnabled(valid)
            if valid:
                archive.setText('Архивировать' if current()['active'] else 'Восстановить')

        view.itemSelectionChanged.connect(selected)
        view.cellDoubleClicked.connect(lambda *_: self.safe(lambda: self.admin_category_form(current())))

        def refresh(*_):
            query = search.text().strip().casefold()
            visible = [item for item in all_categories.values()
                       if (kind.currentData() is None or item['kind'] == kind.currentData())
                       and (status.currentData() is None or item['active'] == status.currentData())
                       and query in item['name'].casefold()]
            fill_table(view, [(r['id'], [r['name'], KINDS[r['kind']], 'Активная' if r['active'] else 'Архивная']) for r in visible])
            view.clearSelection()
            selected()

        search.textChanged.connect(refresh)
        kind.currentIndexChanged.connect(refresh)
        status.currentIndexChanged.connect(refresh)
        refresh()
        layout.addWidget(box)

    def admin_category_form(self, item=None):
        form = Form(self, 'Изменить категорию' if item else 'Добавить категорию')
        name = form.add('Название', field(item['name'] if item else ''))
        kind = form.add('Тип', combo([(v, k) for k, v in KINDS.items()], item['kind'] if item else 'expense'))
        if form.run(lambda: self.store.admin_save_category(name.text(), kind.currentData(), item['id'] if item else None,
                                                            item['active'] if item else True)):
            self.build_shell()
            self.notify('Категория сохранена.')

    def admin_category_toggle(self, item):
        action = 'Архивировать' if item['active'] else 'Восстановить'
        if self.confirm(f'{action} категорию?', f"«{item['name']}». Проведённые операции останутся в истории.", action):
            self.store.admin_save_category(item['name'], item['kind'], item['id'], not item['active'])
            self.build_shell()
            self.notify('Статус категории обновлён.')

    def log_table(self, rows):
        return table(['Дата и время', 'Администратор', 'Действие', 'Объект', 'Результат'],
                     self.log_values(rows), name='adminLogTable', stretch=2)

    @staticmethod
    def log_values(rows):
        return [(r['id'], [r['created_at'].astimezone().strftime('%d.%m.%Y %H:%M'),
                          r['actor_name'], r['action'], r['subject'], 'Выполнено']) for r in rows]

    def page_admin_log(self, layout):
        self.screen_title(layout, 'Журнал действий', 'История изменений пользователей и категорий')
        box, body = card()
        filters = QHBoxLayout()
        search = field(placeholder='Поиск по действию, администратору или объекту')
        entries = self.store.admin_log()
        action = combo([('Все действия', None), *[(a, a) for a in sorted({r['action'] for r in entries})]])
        periods = sorted({r['created_at'].astimezone().strftime('%Y-%m') for r in entries}, reverse=True)
        period = combo([('За всё время', None), *[(p, p) for p in periods]])
        filters.addWidget(search, 2)
        filters.addWidget(action, 1)
        filters.addWidget(period, 1)
        body.addLayout(filters)
        view = self.log_table(entries)
        view.setMinimumHeight(390)
        body.addWidget(view)

        def refresh(*_):
            query = search.text().strip().casefold()
            rows = [r for r in entries if query in f"{r['actor_name']} {r['action']} {r['subject']}".casefold()
                    and (action.currentData() is None or r['action'] == action.currentData())
                    and (period.currentData() is None or r['created_at'].astimezone().strftime('%Y-%m') == period.currentData())]
            fill_table(view, self.log_values(rows))

        search.textChanged.connect(refresh)
        action.currentIndexChanged.connect(refresh)
        period.currentIndexChanged.connect(refresh)
        layout.addWidget(box)
