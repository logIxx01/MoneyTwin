import json
import logging
import math
import os
import re
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import psycopg
from PySide6.QtCore import (QAbstractAnimation, QByteArray, QDate, QEasingCurve, QLocale, QPoint, QPointF, QPropertyAnimation, QRect, QRectF,
                            QSequentialAnimationGroup, QSize, Qt, QTimer, QVariantAnimation, Signal)
from PySide6.QtGui import QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QTextCharFormat
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QAbstractItemView, QCalendarWidget, QComboBox, QDateEdit, QDialog, QFormLayout,
                               QFrame, QGraphicsEffect, QGraphicsOpacityEffect, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit, QProgressBar, QPushButton, QScrollArea, QStackedLayout, QTableWidget, QTableWidgetItem,
                               QToolButton, QToolTip, QVBoxLayout, QWidget)

from .finance import UserError, money


ICONS = json.loads(Path(__file__).with_name('icons.json').read_text(encoding='utf-8'))
ALIGN_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


def system_animations():
    """Windows: «Параметры → Специальные возможности → Визуальные эффекты → Эффекты анимации»."""
    if sys.platform != 'win32':
        return True
    try:
        import ctypes
        enabled = ctypes.c_int(1)
        ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)  # SPI_GETCLIENTAREAANIMATION
        return bool(enabled.value)
    except (AttributeError, OSError):
        return True


# Анимации интерфейса. MONEYTWIN_ANIMATIONS=0 выключает их (снимки в проверках), =1 включает принудительно;
# без переменной программа следует настройке Windows: кто выключил анимации в системе, не увидит их и здесь.
_SETTING = os.environ.get('MONEYTWIN_ANIMATIONS', '')
ANIMATED = _SETTING != '0' if _SETTING in ('0', '1') else system_animations()
_calm_until = 0.0
_calm_pending = False


def calm():
    """Ближайшая перестройка окна пройдёт без анимаций появления: смена темы или акцента не заставляет экран «плясать»."""
    global _calm_pending
    _calm_pending = True


def settle(seconds=0.5):
    """Вызывается в начале перестройки: если она «тихая», анимации появления молчат ещё полсекунды (графики, полосы)."""
    global _calm_pending, _calm_until
    if _calm_pending:
        _calm_pending = False
        _calm_until = time.monotonic() + seconds


def lively():
    return ANIMATED and time.monotonic() >= _calm_until


def fade_in(widget, duration=220):
    """Плавное появление: прозрачность 0 → 1, затем эффект снимается, чтобы не замедлять отрисовку."""
    if not ANIMATED:
        return
    effect = QGraphicsOpacityEffect(widget)
    effect.setOpacity(0.0)
    widget.setGraphicsEffect(effect)
    animation = QPropertyAnimation(effect, b'opacity', widget)
    animation.setDuration(duration)
    animation.setStartValue(0.0)
    animation.setEndValue(1.0)
    animation.setEasingCurve(QEasingCurve.Type.OutCubic)
    animation.finished.connect(lambda: widget.setGraphicsEffect(None))
    animation.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)


class Growing:
    """Примесь для графиков: при первом показе progress растёт от 0 до 1, paintEvent масштабирует по нему рисунок.
    В PDF график рисуется без показа на экране, поэтому там progress сразу 1."""
    progress = 1.0
    grown = False

    def showEvent(self, event):
        super().showEvent(event)
        if not self.grown:
            self.grown = True
            if not lively():
                return
            self.progress = 0.0
            animation = QVariantAnimation(self)
            animation.setDuration(650)
            animation.setStartValue(0.0)
            animation.setEndValue(1.0)
            animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            animation.valueChanged.connect(self.grow)
            animation.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)

    def grow(self, value):
        self.progress = float(value)
        self.update()


class FlipCard(QFrame):
    """Карточка с двумя сторонами: щелчок, Enter или пробел плавно меняют сторону."""
    flipped = Signal(bool)

    def __init__(self, front, back, show_back=False, name=None):
        super().__init__()
        self.setProperty('panel', True)
        if name:
            self.setObjectName(name)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.stack = QStackedLayout(self)
        self.stack.setContentsMargins(0, 0, 0, 0)
        self.stack.addWidget(front)
        self.stack.addWidget(back)
        self.stack.setCurrentIndex(1 if show_back else 0)
        self.busy = False

    def showing_back(self):
        return self.stack.currentIndex() == 1

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.flip()
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.flip()
            return
        super().keyPressEvent(event)

    def flip(self):
        """Поворот вокруг вертикальной оси: снимки обеих сторон рисуются поверх карточки, сжимаясь и разжимаясь по ширине.
        Сама сторона меняется сразу, анимация только показывает поворот."""
        if self.busy:
            return
        target = 1 - self.stack.currentIndex()
        parent = self.parentWidget()
        if not ANIMATED or parent is None or not self.isVisible():
            self.stack.setCurrentIndex(target)
            self.flipped.emit(target == 1)
            return
        self.busy = True
        front = self.grab()
        self.stack.setCurrentIndex(target)
        back = self.grab()
        turn = FlipOverlay(parent, front, back, self.geometry())
        hidden = QGraphicsOpacityEffect(self)
        hidden.setOpacity(0.0)
        self.setGraphicsEffect(hidden)
        animation = QVariantAnimation(self)
        animation.setDuration(380)
        animation.setStartValue(0.0)
        animation.setEndValue(1.0)
        animation.setEasingCurve(QEasingCurve.Type.InOutSine)
        animation.valueChanged.connect(turn.turn)

        def done():
            self.setGraphicsEffect(None)
            turn.deleteLater()
            self.busy = False
            self.flipped.emit(target == 1)

        animation.finished.connect(done)
        animation.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)


class FlipOverlay(QWidget):
    """Снимок карточки во время поворота: до середины — прежняя сторона, после — новая."""

    def __init__(self, parent, front, back, geometry):
        super().__init__(parent)
        self.front, self.back, self.t = front, back, 0.0
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setGeometry(geometry.adjusted(0, -6, 0, 6))
        self.show()
        self.raise_()

    def turn(self, value):
        self.t = float(value)
        self.update()

    def paintEvent(self, event):
        angle = math.pi * self.t
        scale = abs(math.cos(angle))
        if scale < 0.01:
            return
        image = self.front if self.t < 0.5 else self.back
        width = (self.width()) * scale
        lift = 6 * math.sin(angle)  # ближний край чуть выше: намёк на перспективу
        target = QRectF((self.width() - width) / 2, 6 - lift / 2, width, self.height() - 12 + lift)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(target, image, QRectF(image.rect()))


class RiseEffect(QGraphicsEffect):
    """Появление снизу: блок проступает и поднимается на несколько пикселей."""

    def __init__(self, parent, distance=12):
        super().__init__(parent)
        self.distance, self.t = distance, 0.0

    def step(self, value):
        self.t = float(value)
        self.update()

    def boundingRectFor(self, rect):
        return rect.adjusted(0, 0, 0, self.distance)

    def draw(self, painter):
        painter.save()
        painter.setOpacity(painter.opacity() * self.t)
        painter.translate(0, self.distance * (1.0 - self.t))
        self.drawSource(painter)
        painter.restore()


def rise_in(widgets, step=30, duration=260, distance=10, limit=6):
    """Блоки экрана появляются по очереди сверху вниз; после появления эффект снимается."""
    if not lively():
        return
    for index, widget in enumerate(w for w in widgets if w is not None and w.graphicsEffect() is None):
        effect = RiseEffect(widget, distance)
        widget.setGraphicsEffect(effect)
        group = QSequentialAnimationGroup(widget)
        group.addPause(step * min(index, limit))
        animation = QVariantAnimation()
        animation.setDuration(duration)
        animation.setStartValue(0.0)
        animation.setEndValue(1.0)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        animation.valueChanged.connect(effect.step)
        group.addAnimation(animation)
        group.finished.connect(lambda w=widget: w.setGraphicsEffect(None))
        group.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)


def layout_blocks(layout):
    """Карточки страницы в порядке появления: виджеты верхнего уровня и карточки внутри рядов."""
    blocks = []
    for i in range(layout.count()):
        item = layout.itemAt(i)
        if item.widget() is not None:
            blocks.append(item.widget())
        elif item.layout() is not None:
            blocks.extend(layout_blocks(item.layout()))
    return blocks


_NUMBER = re.compile(r'\d{1,3}(?:[   ]\d{3})+(?:,\d+)?|\d+(?:,\d+)?')
_counted = {}


def forget_numbers():
    _counted.clear()


def count_up(widget, key, duration=500):
    """Сумма «досчитывает» от прежнего значения (или от нуля) до нового в том же виде: разделители, копейки, знак, ₸.
    Последний кадр — ровно исходный текст."""
    text = widget.text()
    match = _NUMBER.search(text)
    if not match:
        return
    whole, _, cents = match.group().partition(',')
    separator = next((c for c in whole if not c.isdigit()), ' ')
    scale = 10 ** len(cents)
    final = int(''.join(c for c in whole if c.isdigit())) + (int(cents) / scale if cents else 0)
    previous = _counted.get(key)
    _counted[key] = final
    if not lively() or previous == final:
        return
    head, tail = text[:match.start()], text[match.end():]

    def show(value):
        units = round(float(value) * scale)
        integer, rest = divmod(units, scale)
        body = f'{integer:,}'.replace(',', separator)
        if cents:
            body += ',' + str(rest).zfill(len(cents))
        widget.setText(head + body + tail)

    animation = QVariantAnimation(widget)
    animation.setDuration(duration)
    animation.setStartValue(float(previous or 0))
    animation.setEndValue(float(final))
    animation.setEasingCurve(QEasingCurve.Type.OutCubic)
    animation.valueChanged.connect(show)
    animation.finished.connect(lambda: widget.setText(text))
    show(previous or 0)
    animation.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)


class ProgressBar(QProgressBar):
    """Полоса цели или лимита при показе заполняется от нуля."""

    def __init__(self, value, maximum=1000):
        super().__init__()
        self.setRange(0, maximum)
        self.target = value
        self.setValue(value)
        self.setTextVisible(False)
        self.filled = False

    def showEvent(self, event):
        super().showEvent(event)
        if self.filled:
            return
        self.filled = True
        if not lively() or self.target <= 0:
            return
        animation = QPropertyAnimation(self, b'value', self)
        animation.setDuration(800)
        animation.setStartValue(0)
        animation.setEndValue(self.target)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        animation.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)


class ProgressRing(ProgressBar):
    """Прогресс цели кольцом с процентом внутри; заполняется так же, как полоса."""

    def __init__(self, value, palette, tone='accent', size=84):
        super().__init__(value)
        self.palette_colors, self.tone = palette, tone
        # Общий стиль задаёт полосам высоту 8 px, поэтому размер кольца тоже задаётся стилем.
        self.setStyleSheet(f'min-width:{size}px; max-width:{size}px; min-height:{size}px; max-height:{size}px;')

    def paintEvent(self, event):
        p = self.palette_colors
        share = self.value() / self.maximum()
        with QPainter(self) as paint:
            paint.setRenderHint(QPainter.RenderHint.Antialiasing)
            area = QRectF(self.rect()).adjusted(5, 5, -5, -5)
            pen = QPen(QColor(p['track']), 8)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            paint.setPen(pen)
            paint.drawEllipse(area)
            if share > 0:
                pen.setColor(QColor(p[self.tone]))
                paint.setPen(pen)
                paint.drawArc(area, 90 * 16, -round(share * 360 * 16))
            paint.setPen(QColor(p['text']))
            paint.setFont(chart_font(self, 16, QFont.Weight.Bold))
            paint.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, f'{round(share * 100) if share >= 1 else min(round(share * 100), 99)}%')


_highlights = {}


def slide_current(key, current, animate=True):
    """Подсветка текущего пункта (меню, вкладки) переезжает с прежнего места на новое.
    Окно перестраивается заново, поэтому прежнее место запоминается по ключу группы."""
    if current is None:
        _highlights.pop(key, None)
        return

    def run():
        try:
            parent = current.parentWidget()
            if parent is None or not current.window().isVisible():
                return
            chain, widget = [], parent
            while widget is not None:
                chain.append(widget)
                widget = widget.parentWidget()
            for widget in reversed(chain):  # раскладка сверху вниз, чтобы место пункта было окончательным
                if widget.layout() is not None:
                    widget.layout().activate()
            rect = current.geometry()
        except RuntimeError:  # окно уже перестроено
            return
        before = _highlights.get(key)
        _highlights[key] = rect
        if not (animate and lively()) or before is None or before == rect:
            return
        pill = QFrame(parent)
        pill.setObjectName('slidePill')
        pill.setProperty('variant', current.property('variant'))
        pill.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        pill.setGeometry(before)
        pill.show()
        pill.lower()
        current.setProperty('sliding', True)
        current.style().unpolish(current)
        current.style().polish(current)
        animation = QPropertyAnimation(pill, b'geometry', pill)
        animation.setDuration(280)
        animation.setStartValue(before)
        animation.setEndValue(rect)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)

        def arriving(_value):
            # Подсветка почти на месте: текст пункта уже в цвете выбранного, чтобы не потеряться на ней.
            if animation.currentTime() >= animation.duration() * 0.35 and current.property('sliding') is True:
                current.setProperty('sliding', 'near')
                current.style().unpolish(current)
                current.style().polish(current)

        def done():
            pill.deleteLater()
            try:
                current.setProperty('sliding', False)
                current.style().unpolish(current)
                current.style().polish(current)
            except RuntimeError:
                pass

        animation.valueChanged.connect(arriving)
        animation.finished.connect(done)
        animation.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)

    QTimer.singleShot(0, run)


def crossfade(window, snapshot, duration=340):
    """Смена темы или акцента: снимок прежнего вида лежит поверх нового окна и плавно растворяется."""
    if not ANIMATED or snapshot is None or snapshot.isNull():
        return
    cover = QLabel(window)
    cover.setObjectName('themeCrossfade')
    cover.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    cover.setPixmap(snapshot)
    cover.setGeometry(0, 0, window.width(), window.height())
    effect = QGraphicsOpacityEffect(cover)
    cover.setGraphicsEffect(effect)
    cover.show()
    cover.raise_()
    animation = QPropertyAnimation(effect, b'opacity', cover)
    animation.setDuration(duration)
    animation.setStartValue(1.0)
    animation.setEndValue(0.0)
    animation.setEasingCurve(QEasingCurve.Type.InOutQuad)
    animation.finished.connect(cover.deleteLater)
    animation.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)


def shake(widget):
    """Короткое покачивание: неверный пароль или код."""
    if not ANIMATED or widget.property('shaking'):
        return
    widget.setProperty('shaking', True)
    start = widget.pos()
    animation = QPropertyAnimation(widget, b'pos', widget)
    animation.setDuration(420)
    offsets = [0, -10, 9, -7, 5, -3, 0]
    for i, dx in enumerate(offsets):
        animation.setKeyValueAt(i / (len(offsets) - 1), start + QPoint(dx, 0))
    animation.finished.connect(lambda: widget.setProperty('shaking', False))
    animation.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)


def scroll_smoothly(bar, target=None):
    target = bar.maximum() if target is None else target
    if not ANIMATED or abs(bar.value() - target) < 4:
        bar.setValue(target)
        return
    animation = QPropertyAnimation(bar, b'value', bar)
    animation.setDuration(320)
    animation.setStartValue(bar.value())
    animation.setEndValue(target)
    animation.setEasingCurve(QEasingCurve.Type.OutCubic)
    animation.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)


class LoadingLine(QWidget):
    """Тонкая линия под шапкой: пока идёт запрос к облаку, по ней бежит отрезок цвета акцента."""

    def __init__(self, color, parent=None):
        super().__init__(parent)
        self.color = QColor(color)
        self.setFixedHeight(2)
        self.phase = 0.0
        self.running = False
        self.animation = QVariantAnimation(self)
        self.animation.setDuration(1200)
        self.animation.setStartValue(0.0)
        self.animation.setEndValue(1.0)
        self.animation.setLoopCount(-1)
        self.animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self.animation.valueChanged.connect(self.step)

    def step(self, value):
        self.phase = float(value)
        self.update()

    def start(self):
        self.running = True
        if ANIMATED:
            self.animation.start()
        self.update()

    def stop(self):
        self.running = False
        self.animation.stop()
        self.update()

    def paintEvent(self, event):
        if not self.running:
            return
        with QPainter(self) as painter:
            if not ANIMATED:
                faint = QColor(self.color)
                faint.setAlpha(140)
                painter.fillRect(self.rect(), faint)
                return
            span = self.width() * 0.32
            left = -span + (self.width() + span) * self.phase
            gradient = QLinearGradient(left, 0, left + span, 0)
            clear = QColor(self.color)
            clear.setAlpha(0)
            gradient.setColorAt(0, clear)
            gradient.setColorAt(0.5, self.color)
            gradient.setColorAt(1, clear)
            painter.fillRect(QRectF(left, 0, span, self.height()), gradient)


class TypingDots(QWidget):
    """Три точки «ИИ печатает»: волна прозрачности и подъёма."""

    def __init__(self, color, parent=None):
        super().__init__(parent)
        self.color = QColor(color)
        self.setFixedSize(30, 14)
        self.phase = 0.0
        if ANIMATED:
            self.animation = QVariantAnimation(self)
            self.animation.setDuration(1100)
            self.animation.setStartValue(0.0)
            self.animation.setEndValue(1.0)
            self.animation.setLoopCount(-1)
            self.animation.valueChanged.connect(self.step)
            self.animation.start()

    def step(self, value):
        self.phase = float(value)
        self.update()

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            for i in range(3):
                wave = max(0.0, math.sin((self.phase - i * 0.18) * 2 * math.pi)) if ANIMATED else 0.5
                dot = QColor(self.color)
                dot.setAlphaF(0.35 + 0.65 * wave)
                painter.setBrush(dot)
                painter.drawEllipse(QPointF(5 + i * 10, 9 - 3 * wave), 3, 3)


# Единая шкала шрифта: крупный (заголовки и суммы), основной и подписи.
FONT_LARGE, FONT_BODY, FONT_SMALL = 20, 14, 12
RU = QLocale(QLocale.Language.Russian, QLocale.Country.Kazakhstan)


def chart_font(widget, size=FONT_SMALL, weight=QFont.Weight.Normal):
    font = QFont(widget.font())
    font.setPixelSize(size)
    font.setWeight(weight)
    return font


def nice_scale(lo, hi, intervals=3):
    """Ровная шкала графика: деления 1, 2, 2,5 или 5 × 10ⁿ, границы кратны делению и охватывают lo..hi.
    Возвращает (низ, верх, шаг); значения в тех же единицах, что lo и hi."""
    lo, hi = min(0, lo), max(0, hi)
    if hi == lo:
        hi = lo + 1
    raw = (hi - lo) / intervals
    magnitude = 10 ** math.floor(math.log10(raw))
    step = next(m * magnitude for m in (1, 2, 2.5, 5, 10) if m * magnitude >= raw - 1e-9)
    return math.floor(lo / step + 1e-9) * step, math.ceil(hi / step - 1e-9) * step, step


def axis_text(minor):
    """Подпись деления шкалы по сумме в тиынах: «250 тыс.», «1,5 млн», «800»."""
    tenge = minor / 100
    for size, unit in ((1_000_000, ' млн'), (1_000, ' тыс.'), (1, '')):
        if abs(tenge) >= size or size == 1:
            text = f'{tenge / size:.1f}'.rstrip('0').rstrip('.').replace('.', ',')
            return (text + unit).replace('-', '−')
    return ''


def draw_empty(paint, widget, text, palette):
    """Пустой график: спокойная подпись по центру вместо осей с нулями."""
    paint.setPen(QColor(palette['muted']))
    paint.setFont(chart_font(widget, FONT_BODY))
    paint.drawText(QRectF(widget.rect()).adjusted(12, 0, -12, 0), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, text)


class Toast(QLabel):
    """Короткое уведомление внизу окна: «Операция сохранена». Само исчезает через несколько секунд."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName('toast')
        self.setWordWrap(True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMaximumWidth(560)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAccessibleName('Уведомление')
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.hide)
        self.hide()

    def show_message(self, text, seconds=4):
        self.setText(str(text))
        self.setFixedWidth(min(560, max(220, self.fontMetrics().horizontalAdvance(str(text)) + 48)))
        self.adjustSize()
        self.place()
        was_visible = self.isVisible()
        self.show()
        self.raise_()
        if not was_visible:
            fade_in(self, 180)
        self.timer.start(int(seconds * 1000) + 40 * len(str(text)))

    def place(self):
        parent = self.parentWidget()
        if parent:
            self.move((parent.width() - self.width()) // 2, parent.height() - self.height() - 28)


class Spotlight(QWidget):
    """Знакомство поверх настоящего экрана: фон затемнён, нужный элемент остаётся светлым, рядом — подсказка.

    Шаг — словарь: targets (имена виджетов, подсвечиваются вместе), title, text, side ('below' | 'right'),
    action (подпись кнопки, обработчик) и click (что делает щелчок по подсвеченному месту; иначе — «Далее»).
    Виджеты ищутся по имени заново, поэтому перестройка экрана, прокрутка и размер окна подсветку не сбивают."""
    PAD, GAP, EDGE = 8, 16, 12

    def __init__(self, host, finished):
        super().__init__(host)
        self.setObjectName('spotlight')
        self.host, self.finished = host, finished
        self.steps, self.index, self.active = [], 0, False
        self.hole, self.bubble, self.side, self.missing, self.seen = None, None, None, 0, []
        self.moving = None
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.timer = QTimer(self)
        self.timer.setInterval(80)
        self.timer.timeout.connect(self.follow)
        self.hide()

    # --- Ход знакомства

    def start(self, steps):
        self.stop()
        self.steps, self.index, self.active = list(steps), 0, True
        self.timer.start()
        self.follow()

    def stop(self):
        self.active = False
        self.timer.stop()
        self.stop_moving()
        self.hide()
        if self.bubble is not None:
            self.bubble.hide()
            self.bubble.deleteLater()
        self.hole = self.bubble = None
        self.seen, self.missing = [], 0

    def finish(self, done):
        self.stop()
        self.finished(done)

    def forward(self):
        if self.index + 1 >= len(self.steps):
            self.finish(True)
        else:
            self.show_step(self.index + 1)

    def back(self):
        if self.index:
            self.show_step(self.index - 1)

    def run_action(self):
        """Действие шага открывает обычное окно программы; затемнение на это время убирается."""
        self.timer.stop()
        self.hide()
        self.steps[self.index]['action'][1]()
        if self.active and self.host.user is not None:
            self.show()
            self.raise_()
            self.timer.start()
            self.forward()

    # --- Поиск и положение

    def widgets(self, step):
        root = self.host.centralWidget()
        found = [root.findChild(QWidget, name) for name in step['targets']] if root is not None else []
        return [w for w in found if w is not None and w.isVisibleTo(root)]

    def reveal(self, widgets):
        """Прокручивает экран, если подсвечиваемое место не помещается."""
        for widget in reversed(widgets):
            area = widget.parentWidget()
            while area is not None and not isinstance(area, QScrollArea):
                area = area.parentWidget()
            if area is not None:
                area.ensureWidgetVisible(widget, 0, 24)

    def target_rect(self, widgets):
        rect = QRect()
        for widget in widgets:
            rect = rect.united(QRect(widget.mapTo(self.host, QPoint(0, 0)), widget.size()))
        pad = 2 if self.steps[self.index].get('side') == 'right' else self.PAD  # пункты меню стоят вплотную
        return QRectF(rect.adjusted(-pad, -pad, pad, pad).intersected(self.rect().adjusted(4, 4, -4, -4)))

    def follow(self):
        """Следит за местом шага: экран мог перестроиться (облако, размер окна) или прокрутиться."""
        if not self.active:
            return
        if self.host.user is None:  # вышли из аккаунта
            self.stop()
            return
        if self.bubble is None:
            if self.host.route != 'home':  # пока экран загружался, открыли другой раздел
                self.stop()
                return
            if not self.host.shell_ready or not self.widgets(self.steps[0]):
                return  # экран ещё загружается
            self.steps = [step for step in self.steps if self.widgets(step)]
            self.setGeometry(self.host.rect())
            self.show()
            self.raise_()
            self.show_step(0)
            return
        if self.geometry() != self.host.rect():
            self.setGeometry(self.host.rect())
        widgets = self.widgets(self.steps[self.index])
        if not widgets:
            self.missing += 1
            if self.missing == 20 and self.hole is not None:  # место пропало насовсем — подсказка по центру
                self.hole = None
                self.bubble.move(self.place(None))
                self.update()
            return
        self.missing = 0
        if widgets != self.seen:
            self.seen = widgets
            self.reveal(widgets)
        if self.moving is None:
            rect = self.target_rect(widgets)
            if rect != self.hole:
                self.hole = rect
                self.bubble.move(self.place(rect))
                self.update()

    def place(self, rect):
        """Где встанет подсказка: снизу, сверху, справа или слева от выделенного места — там, где она помещается."""
        size, room = self.bubble.size(), self.rect().adjusted(self.EDGE, self.EDGE, -self.EDGE, -self.EDGE)
        self.side = None
        if rect is None:
            return QPoint((self.width() - size.width()) // 2, (self.height() - size.height()) // 2)
        left = round(min(max(rect.center().x() - size.width() / 2, room.left()), room.right() - size.width()))
        top = round(min(max(rect.center().y() - size.height() / 2, room.top()), room.bottom() - size.height()))
        spots = {'below': QPoint(left, round(rect.bottom() + self.GAP)),
                 'above': QPoint(left, round(rect.top() - self.GAP - size.height())),
                 'right': QPoint(round(rect.right() + self.GAP), top),
                 'left': QPoint(round(rect.left() - self.GAP - size.width()), top)}
        first = self.steps[self.index].get('side', 'below')
        for side in [first] + [s for s in spots if s != first]:
            if room.contains(QRect(spots[side], size)):
                self.side = side
                return spots[side]
        return QPoint(left, room.bottom() - size.height())

    # --- Подсказка

    def build_bubble(self):
        step, last = self.steps[self.index], self.index + 1 == len(self.steps)
        bubble = QFrame(self)
        bubble.setObjectName('tourBubble')
        bubble.setProperty('panel', True)
        bubble.setFixedWidth(400)
        box = QVBoxLayout(bubble)
        box.setContentsMargins(20, 14, 20, 18)
        box.setSpacing(8)
        top = QHBoxLayout()
        count = label(f'{self.index + 1} из {len(self.steps)}', 'caption')
        count.setObjectName('tourCount')
        top.addWidget(count)
        top.addStretch()
        if not last:
            top.addWidget(button('Пропустить', lambda: self.finish(False), 'link', 'tourSkip'))
        box.addLayout(top)
        title = label(step['title'], 'heading')
        title.setObjectName('tourTitle')
        box.addWidget(title)
        text = label(step['text'], 'muted', True)
        text.setFixedWidth(358)
        text.ensurePolished()
        text.setMinimumHeight(text.heightForWidth(358))
        box.addWidget(text)
        box.addSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(8)
        if step.get('action'):
            row.addWidget(button(step['action'][0], self.run_action, name='tourAction'))
        row.addStretch()
        if self.index:
            row.addWidget(button('Назад', self.back, 'link', 'tourBack'))
        row.addWidget(button('Готово' if last else 'Далее', self.forward, 'primary', 'tourNext'))
        box.addLayout(row)
        self.setAccessibleName(f"{step['title']}. {step['text']}")
        return bubble

    def show_step(self, index):
        old, start = self.bubble, self.hole
        self.stop_moving()
        self.index, self.missing = index, 0
        self.bubble = self.build_bubble()
        self.bubble.show()
        self.bubble.adjustSize()
        if old is not None:
            old.hide()
            old.deleteLater()
        self.seen = self.widgets(self.steps[index])
        self.reveal(self.seen)
        end = self.target_rect(self.seen) if self.seen else None
        self.bubble.move(self.place(end))
        self.hole = end
        self.setFocus()
        if ANIMATED and start is not None and end is not None and start != end:
            self.slide(start, end)
        self.update()

    def slide(self, start, end):
        """Светлое окно переезжает к следующему месту, подсказка проступает вместе с ним."""
        self.hole = start
        self.moving = QVariantAnimation(self)
        self.moving.setDuration(260)
        self.moving.setStartValue(start)
        self.moving.setEndValue(end)
        self.moving.setEasingCurve(QEasingCurve.Type.InOutCubic)

        def moved(rect):
            self.hole = rect
            self.update()

        self.moving.valueChanged.connect(moved)
        self.moving.finished.connect(self.stop_moving)
        self.moving.start()

    def stop_moving(self):
        if self.moving is not None:
            moving, self.moving = self.moving, None
            moving.stop()
            moving.deleteLater()

    # --- Рисование и ввод

    def paintEvent(self, event):
        colors = self.host.colors
        with QPainter(self) as paint:
            paint.setRenderHint(QPainter.RenderHint.Antialiasing)
            shade = QPainterPath()
            shade.addRect(QRectF(self.rect()))
            if self.hole is not None:
                light = QPainterPath()
                light.addRoundedRect(self.hole, 18, 18)
                shade = shade.subtracted(light)
            paint.fillPath(shade, QColor(9, 9, 11, 150 if self.host.theme_name == 'light' else 185))
            if self.hole is None:
                return
            paint.setPen(QPen(QColor(colors['accent']), 2))
            paint.setBrush(Qt.BrushStyle.NoBrush)
            paint.drawRoundedRect(self.hole, 18, 18)
            if self.side and self.moving is None and self.bubble is not None:
                self.paint_pointer(paint, QColor(colors['panel']))

    def paint_pointer(self, paint, color):
        """Уголок подсказки, направленный на выделенное место."""
        box, hole = QRectF(self.bubble.geometry()), self.hole
        x = min(max(hole.center().x(), box.left() + 28), box.right() - 28)
        y = min(max(hole.center().y(), box.top() + 28), box.bottom() - 28)
        tip, base = {'below': ((x, box.top() - 9), ((x - 9, box.top() + 1), (x + 9, box.top() + 1))),
                     'above': ((x, box.bottom() + 9), ((x - 9, box.bottom() - 1), (x + 9, box.bottom() - 1))),
                     'right': ((box.left() - 9, y), ((box.left() + 1, y - 9), (box.left() + 1, y + 9))),
                     'left': ((box.right() + 9, y), ((box.right() - 1, y - 9), (box.right() - 1, y + 9)))}[self.side]
        path = QPainterPath(QPointF(*base[0]))
        path.lineTo(QPointF(*tip))
        path.lineTo(QPointF(*base[1]))
        path.closeSubpath()
        paint.fillPath(path, color)

    def mousePressEvent(self, event):
        """Затемнённая часть экрана не нажимается; щелчок по светлой выполняет действие шага."""
        if event.button() == Qt.MouseButton.LeftButton and self.hole is not None and self.hole.contains(event.position()):
            step = self.steps[self.index]
            if step.get('click'):
                step['click']()
            elif step.get('action'):
                self.run_action()
            else:
                self.forward()

    def wheelEvent(self, event):
        event.accept()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.finish(False)
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Right, Qt.Key.Key_Space):
            self.forward()
        elif event.key() == Qt.Key.Key_Left:
            self.back()

    def focusNextPrevChild(self, forward):
        """Tab ходит только по кнопкам подсказки, а не по экрану под затемнением."""
        buttons = self.bubble.findChildren(QPushButton) if self.bubble is not None else []
        if buttons:
            current = buttons.index(self.focusWidget()) if self.focusWidget() in buttons else (-1 if forward else 0)
            buttons[(current + (1 if forward else -1)) % len(buttons)].setFocus(Qt.FocusReason.TabFocusReason)
        return True


def empty_state(colors, icon_name, title, text, *actions):
    """Пустое состояние раздела или таблицы: значок, что здесь будет и что сделать первым."""
    box = QWidget()
    box.setObjectName('emptyState')
    column = QVBoxLayout(box)
    column.setContentsMargins(16, 28, 16, 28)
    column.setSpacing(8)
    mark = QLabel()
    mark.setObjectName('emptyIcon')
    mark.setFixedSize(48, 48)
    mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
    mark.setPixmap(icon(icon_name, colors['muted']).pixmap(24, 24))
    column.addWidget(mark, alignment=Qt.AlignmentFlag.AlignHCenter)
    heading = label(title, 'heading')
    heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
    column.addWidget(heading)
    if text:
        note = label(text, 'muted', True)
        note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # Фиксированная ширина: иначе перенос строк внутри выравнивания по центру считает высоту на одну строку.
        note.setFixedWidth(480)
        note.setMinimumHeight(note.heightForWidth(480) + 6)  # запас: до показа высота строки считается по другому шрифту
        column.addWidget(note, alignment=Qt.AlignmentFlag.AlignHCenter)
    if actions:
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch()
        for action in actions:
            row.addWidget(action)
        row.addStretch()
        column.addSpacing(6)
        column.addLayout(row)
    return box


def qdate(value):
    return QDate(value.year, value.month, value.day)


def today_text():
    text = RU.toString(QDate.currentDate(), 'dddd, d MMMM yyyy')
    return text[:1].upper() + text[1:]


def tune_calendar(calendar, colors):
    """Календарь: неделя с понедельника, без номеров недель, сегодняшний день выделен."""
    calendar.setLocale(RU)
    calendar.setFirstDayOfWeek(Qt.DayOfWeek.Monday)
    calendar.setVerticalHeaderFormat(QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader)
    calendar.setHorizontalHeaderFormat(QCalendarWidget.HorizontalHeaderFormat.ShortDayNames)
    calendar.setGridVisible(False)
    calendar.setMinimumSize(300, 250)
    header = QTextCharFormat()
    header.setForeground(QColor(colors['muted']))
    header.setBackground(QColor(colors['panel']))
    header.setFontWeight(QFont.Weight.DemiBold)
    calendar.setHeaderTextFormat(header)
    for day in (Qt.DayOfWeek.Saturday, Qt.DayOfWeek.Sunday):
        weekend = QTextCharFormat()
        weekend.setForeground(QColor(colors['danger']))
        calendar.setWeekdayTextFormat(day, weekend)
    marker = QTextCharFormat()
    marker.setFontWeight(QFont.Weight.Bold)
    marker.setForeground(QColor(colors['accent']))
    marker.setFontUnderline(True)
    calendar.setDateTextFormat(QDate.currentDate(), marker)
    for name, key in (('qt_calendar_prevmonth', 'chevron-left'), ('qt_calendar_nextmonth', 'chevron-right')):
        arrow = calendar.findChild(QToolButton, name)
        if arrow:
            arrow.setIcon(icon(key, colors['text']))
            arrow.setIconSize(QSize(18, 18))


class DateField(QWidget):
    """Поле даты с календарём и быстрыми кнопками «Сегодня» и «Вчера»."""

    def __init__(self, value=None, colors=None):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.edit = QDateEdit(qdate(value or date.today()))
        self.edit.setDisplayFormat('dd.MM.yyyy')
        self.edit.setCalendarPopup(True)
        self.edit.setMinimumDate(QDate(1900, 1, 1))
        self.edit.setMaximumDate(QDate(2199, 12, 31))
        self.edit.setObjectName('dateEdit')
        tune_calendar(self.edit.calendarWidget(), colors)
        row.addWidget(self.edit, 1)
        for caption, shift in (('Сегодня', 0), ('Вчера', 1)):
            chip = button(caption, lambda _=False, s=shift: self.set_value(date.today() - timedelta(days=s)), 'chip')
            chip.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            row.addWidget(chip)

    def set_value(self, value):
        self.edit.setDate(qdate(value))

    def date(self):
        return self.edit.date()

    def setAccessibleName(self, name):
        super().setAccessibleName(name)
        self.edit.setAccessibleName(name)


class Shell(QWidget):
    """Корневой виджет окна. На входе и в знакомстве шапки нет, поэтому кнопка темы стоит в правом верхнем углу."""

    def __init__(self):
        super().__init__()
        self.setObjectName('window')
        self.theme_button = None
        self.corner = False

    def set_theme_button(self, control, corner=False):
        """corner — кнопка лежит прямо на окне в углу, иначе она уже стоит в шапке."""
        self.theme_button, self.corner = control, corner
        if corner:
            control.setParent(self)
            control.adjustSize()
            self.place_corner()
            control.show()
            control.raise_()

    def place_corner(self):
        if self.theme_button and self.corner:
            self.theme_button.move(self.width() - self.theme_button.width() - 24, 14)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.place_corner()


def keep_scroll(area, position, wait=400):
    """Возвращает прокрутку на прежнее место. Высота нового содержимого известна только после раскладки, поэтому
    значение ставится при каждом изменении диапазона, пока экран строится. Если страница стала короче — до её конца."""
    if not position:
        return
    bar = area.verticalScrollBar()

    def put(_low=0, high=None):
        bar.setValue(min(position, bar.maximum() if high is None else high))

    bar.rangeChanged.connect(put)
    put()

    def stop():
        try:
            bar.rangeChanged.disconnect(put)
        except (RuntimeError, TypeError):  # экран уже перестроен ещё раз
            pass

    QTimer.singleShot(wait, area, stop)


def icon(name, color):
    source = ICONS.get(name)
    if not source:
        return QIcon()
    image = QPixmap(24, 24)
    image.fill(Qt.GlobalColor.transparent)
    renderer = QSvgRenderer(QByteArray(source.replace('currentColor', color).encode()))
    with QPainter(image) as painter:
        renderer.render(painter)
    return QIcon(image)


def label(text='', role=None, wrap=False):
    widget = QLabel(str(text))
    widget.setTextFormat(Qt.TextFormat.PlainText)
    if role:
        widget.setProperty('role', role)
    widget.setWordWrap(wrap)
    return widget


def button(text, handler=None, variant=None, name=None):
    widget = QPushButton(text)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    if variant:
        widget.setProperty('variant', variant)
    if name:
        widget.setObjectName(name)
    if handler:
        widget.clicked.connect(handler)
    return widget


def combo(choices, current=None):
    widget = QComboBox()
    # Список может сужаться вместе с окном: длинное название обрезается, а не выталкивает соседей за край.
    widget.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    widget.setMinimumContentsLength(8)
    for caption, data in choices:
        widget.addItem(caption, data)
    if current is not None and (index := widget.findData(current)) >= 0:
        widget.setCurrentIndex(index)
    return widget


def field(text='', name=None, placeholder=''):
    widget = QLineEdit(str(text))
    widget.setPlaceholderText(placeholder)
    widget.setClearButtonEnabled(True)
    if name:
        widget.setObjectName(name)
    return widget


def initials(name):
    return ''.join(word[0] for word in name.split()[:2]).upper()


def avatar(name, size=36):
    """Кружок с инициалами человека."""
    mark = label(initials(name), 'avatar' if size > 40 else 'avatarSmall')
    mark.setFixedSize(size, size)
    mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
    return mark


def card(title=None, padding=15):
    box = QFrame()
    box.setProperty('panel', True)
    layout = QVBoxLayout(box)
    layout.setContentsMargins(padding, padding, padding, padding)
    layout.setSpacing(8)
    if title:
        layout.addWidget(label(title, 'heading'))
    return box, layout


class Cell(QTableWidgetItem):
    def __init__(self, value, key=None):
        super().__init__(str(value))
        self.key = key

    def __lt__(self, other):
        if self.key is not None and getattr(other, 'key', None) is not None:
            return self.key < other.key
        return super().__lt__(other)


def table(headers, rows, *, select=False, name=None, right=(), stretch=None):
    view = QTableWidget(0, len(headers))
    if name:
        view.setObjectName(name)
    view.setHorizontalHeaderLabels(headers)
    view.verticalHeader().hide()
    view.verticalHeader().setDefaultSectionSize(38)
    view.setAlternatingRowColors(True)
    view.setShowGrid(False)
    view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection if select else QAbstractItemView.SelectionMode.NoSelection)
    view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    header = view.horizontalHeader()
    header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    for j in right:
        view.horizontalHeaderItem(j).setTextAlignment(ALIGN_RIGHT)
    header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    header.setSectionResizeMode(len(headers) - 1 if stretch is None else stretch, QHeaderView.ResizeMode.Stretch)
    fill_table(view, rows, right)
    return view


def fill_table(view, rows, right=()):
    view.setSortingEnabled(False)
    view.setRowCount(len(rows))
    for i, (identifier, values) in enumerate(rows):
        for j, value in enumerate(values):
            cell = Cell(*value) if isinstance(value, tuple) else Cell(value)
            if j == 0:
                cell.setData(Qt.ItemDataRole.UserRole, identifier)
            if j in right:
                cell.setTextAlignment(ALIGN_RIGHT)
            view.setItem(i, j, cell)


def selection(view):
    row = view.currentRow()
    if row < 0:
        raise UserError('Выберите строку в таблице.')
    return view.item(row, 0).data(Qt.ItemDataRole.UserRole)


class Form(QDialog):
    def __init__(self, parent, title, subtitle='', button_text='Сохранить'):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(460)
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(24, 22, 24, 22)
        self.layout.setSpacing(12)
        self.layout.addWidget(label(title, 'heading'))
        if subtitle:
            self.layout.addWidget(label(subtitle, 'muted', True))
        self.fields = QFormLayout()
        self.fields.setVerticalSpacing(11)
        self.fields.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.layout.addLayout(self.fields)
        self.error = label('', 'error', True)
        self.error.setObjectName('formError')
        self.layout.addWidget(self.error)
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(button('Отмена', self.reject))
        self.save = button(button_text, variant='primary', name='saveForm')
        self.save.setDefault(True)
        actions.addWidget(self.save)
        self.layout.addLayout(actions)

    def showEvent(self, event):
        super().showEvent(event)
        if ANIMATED and not getattr(self, 'appeared', False):
            self.appeared = True
            self.setWindowOpacity(0.0)
            animation = QPropertyAnimation(self, b'windowOpacity', self)
            animation.setDuration(160)
            animation.setStartValue(0.0)
            animation.setEndValue(1.0)
            animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            animation.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)

    def add(self, caption, control):
        self.fields.addRow(caption, control)
        control.setAccessibleName(caption)
        return control

    def run(self, callback):
        def save():
            try:
                callback()
            except UserError as error:
                self.error.setText(str(error))
                return
            except (psycopg.Error, OSError):
                logging.exception('MoneyTwin form could not be saved')
                self.error.setText('Сохранение не выполнено. Проверьте соединение с PostgreSQL или доступ к файлу.')
                return
            self.accept()

        self.save.clicked.connect(save)
        return self.exec() == QDialog.DialogCode.Accepted


class FlowChart(Growing, QWidget):
    def __init__(self, palette, names, series, colors=None, parent=None, captions=('Доходы', 'Расходы'),
                 empty='Записей за этот период пока нет', unit='Дни '):
        super().__init__(parent)
        self.unit = unit
        self.palette, self.names, self.series = palette, names, series
        self.series_colors = colors or [palette['accent'], palette['chart_other']]  # доходы — акцент, расходы — серые
        self.captions, self.empty = captions, empty
        self.setMinimumHeight(174)
        self.setMouseTracking(True)

    def frame(self):
        return 64, self.width() - 9, 12, self.height() - 24

    def paintEvent(self, event):
        p = self.palette
        with QPainter(self) as paint:
            paint.setRenderHint(QPainter.RenderHint.Antialiasing)
            numbers = [value for group in self.series for value in group] or [0]
            if not any(numbers):
                draw_empty(paint, self, self.empty, p)
                return
            paint.setFont(chart_font(self))
            left, right, top, bottom = self.frame()
            lo, hi, tick = nice_scale(min(numbers), max(numbers))
            span = hi - lo
            height = bottom - top
            count = max(1, round(span / tick))
            for index in range(count + 1):
                y = top + height * index / count
                paint.setPen(QPen(QColor(p['border'])))
                paint.drawLine(QPointF(left, y), QPointF(right, y))
                paint.setPen(QColor(p['muted']))
                paint.drawText(QRectF(0, y - 8, left - 8, 16), ALIGN_RIGHT, axis_text(hi - tick * index))
            if not self.names:
                return
            step = (right - left) / len(self.names)
            width = max(3, min(step / (len(self.series) + 2), 19))
            zero = bottom + height * lo / span
            for i, name in enumerate(self.names):
                for j, values in enumerate(self.series):
                    y = bottom - height * (values[i] * self.progress - lo) / span
                    x = left + i * step + (step - len(self.series) * width) / 2 + j * width
                    bar = QRectF(x, min(y, zero), width - 2, abs(zero - y))
                    if bar.height() < 1:
                        continue
                    # Скругление только у дальнего от нуля края столбца.
                    radius = min(5.0, bar.width() / 2, bar.height())
                    shape = QPainterPath()
                    shape.setFillRule(Qt.FillRule.WindingFill)
                    shape.addRoundedRect(bar, radius, radius)
                    shape.addRect(bar.adjusted(0, radius, 0, 0) if y < zero else bar.adjusted(0, 0, 0, -radius))
                    paint.fillPath(shape, QColor(self.series_colors[j]))
                paint.setPen(QColor(p['muted']))
                paint.drawText(QRectF(left + i * step, bottom + 4, step, 19), Qt.AlignmentFlag.AlignCenter, name)

    def mouseMoveEvent(self, event):
        """Подсказка над столбцами: точные суммы периода."""
        left, right, _, _ = self.frame()
        if not self.names or not any(v for group in self.series for v in group):
            return
        index = int((event.position().x() - left) // ((right - left) / len(self.names)))
        if not 0 <= index < len(self.names):
            QToolTip.hideText()
            return
        lines = [f'{caption}: {money(values[index])}' for caption, values in zip(self.captions, self.series)]
        QToolTip.showText(event.globalPosition().toPoint(), '\n'.join([f'{self.unit}{self.names[index]}', *lines]), self)


class CategoryChart(QWidget):
    def __init__(self, palette, categories):
        super().__init__()
        self.palette = palette
        self.categories = sorted(categories, key=lambda row: row[1], reverse=True)
        if len(self.categories) > 6:
            self.categories = self.categories[:5] + [('Остальные', sum(v for _, v in self.categories[5:]))]
        self.setMinimumHeight(174)

    def paintEvent(self, event):
        p = self.palette
        with QPainter(self) as paint:
            paint.setRenderHint(QPainter.RenderHint.Antialiasing)
            total = sum(v for _, v in self.categories)
            if not total:
                paint.setPen(QColor(p['muted']))
                paint.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, 'Нет расходов за период')
                return
            diameter = max(50, min(126, self.width() * .39, self.height() - 24))
            ring = QRectF(10, (self.height() - diameter) / 2, diameter, diameter)
            start = 90 * 16
            for i, (_, value) in enumerate(self.categories):
                angle = round(value / total * 360 * 16)
                paint.setPen(QPen(QColor(p['ring'][i]), 11))
                if angle > 18:
                    paint.drawArc(ring, start - 9, -angle + 18)
                start -= angle
            paint.setFont(chart_font(self, FONT_SMALL, QFont.Weight.DemiBold))
            paint.setPen(QColor(p['text']))
            paint.drawText(ring, Qt.AlignmentFlag.AlignCenter, money(total))
            paint.setFont(chart_font(self))
            x = ring.right() + 18
            y0 = (self.height() - 25 * len(self.categories)) / 2
            for i, (category, value) in enumerate(self.categories):
                y = y0 + 25 * i
                paint.setPen(Qt.PenStyle.NoPen)
                paint.setBrush(QColor(p['ring'][i]))
                paint.drawEllipse(QPointF(x + 3, y + 8), 3, 3)
                paint.setPen(QColor(p['muted']))
                text = f'{category}  {value / total:.0%}'
                width = max(self.width() - x - 11, 0)
                paint.drawText(QRectF(x + 10, y, width, 17), Qt.AlignmentFlag.AlignVCenter,
                               paint.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, int(width)))


class CategoryBars(Growing, QWidget):
    """Расходы по категориям полосами: название, сумма, доля и полоса цвета акцента (до 6 строк)."""

    def __init__(self, palette, categories):
        super().__init__()
        self.palette = palette
        self.categories = sorted(categories, key=lambda row: row[1], reverse=True)
        if len(self.categories) > 6:
            self.categories = self.categories[:5] + [('Остальные', sum(v for _, v in self.categories[5:]))]
        self.setMinimumHeight(max(120, 44 * len(self.categories)))

    def paintEvent(self, event):
        p = self.palette
        with QPainter(self) as paint:
            paint.setRenderHint(QPainter.RenderHint.Antialiasing)
            total = sum(v for _, v in self.categories)
            if not total:
                paint.setPen(QColor(p['muted']))
                paint.setFont(chart_font(self, FONT_BODY))
                paint.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, 'Расходов за месяц пока нет')
                return
            width = self.width()
            peak = max(v for _, v in self.categories)
            step = self.height() / len(self.categories)
            for i, (category, value) in enumerate(self.categories):
                y = i * step + (step - 36) / 2
                paint.setFont(chart_font(self, FONT_BODY))
                paint.setPen(QColor(p['text']))
                amount = money(value)
                amount_width = paint.fontMetrics().horizontalAdvance(amount) + 4
                paint.drawText(QRectF(0, y, width - amount_width - 52, 20), Qt.AlignmentFlag.AlignVCenter,
                               paint.fontMetrics().elidedText(category, Qt.TextElideMode.ElideRight, int(width - amount_width - 60)))
                paint.setFont(chart_font(self, FONT_BODY, QFont.Weight.DemiBold))
                paint.drawText(QRectF(0, y, width - 44, 20), ALIGN_RIGHT, amount)
                paint.setFont(chart_font(self))
                paint.setPen(QColor(p['muted']))
                paint.drawText(QRectF(width - 40, y, 40, 20), ALIGN_RIGHT, f'{value / total:.0%}')
                track = QRectF(0, y + 26, width - 44, 6)
                paint.setPen(Qt.PenStyle.NoPen)
                paint.setBrush(QColor(p['track']))
                paint.drawRoundedRect(track, 3, 3)
                paint.setBrush(QColor(p['accent']))  # первая полоса ярче, следующие — бледнее
                paint.setOpacity(1.0 if i == 0 else max(0.45, 1 - i * 0.12))
                paint.drawRoundedRect(QRectF(track.x(), track.y(), max(6, track.width() * value / peak * self.progress), 6), 3, 3)
                paint.setOpacity(1.0)


class BalanceChart(Growing, QWidget):
    """Прогноз свободных денег: линия по дням, ноль, зона минуса и точки регулярных платежей."""

    def __init__(self, palette, points, events):
        super().__init__()
        self.palette, self.points, self.events = palette, points, events
        self.setMinimumHeight(220)
        self.setMouseTracking(True)
        self.frame = None

    def geometry_for(self):
        left, right, top, bottom = 72, self.width() - 12, 12, self.height() - 26
        values = [value for _, value in self.points] or [0]
        lo, hi, self.tick = nice_scale(min(values), max(values))
        return left, right, top, bottom, lo, hi

    def is_empty(self):
        return not self.events and not any(value for _, value in self.points)

    def position(self, index, value):
        left, right, top, bottom, lo, hi = self.frame
        step = (right - left) / max(1, len(self.points) - 1)
        return QPointF(left + index * step, bottom - (bottom - top) * (value - lo) / (hi - lo))

    def paintEvent(self, event):
        p = self.palette
        if not self.points:
            return
        if self.is_empty():
            self.frame = None
            with QPainter(self) as paint:
                draw_empty(paint, self, 'Прогноз появится, когда на счетах будут деньги или вы добавите регулярные платежи', p)
            return
        self.frame = left, right, top, bottom, lo, hi = self.geometry_for()
        with QPainter(self) as paint:
            paint.setRenderHint(QPainter.RenderHint.Antialiasing)
            paint.setFont(chart_font(self))
            count = max(1, round((hi - lo) / self.tick))
            for index in range(count + 1):
                value = hi - self.tick * index
                y = top + (bottom - top) * index / count
                paint.setPen(QPen(QColor(p['border'])))
                paint.drawLine(QPointF(left, y), QPointF(right, y))
                paint.setPen(QColor(p['muted']))
                paint.drawText(QRectF(0, y - 8, left - 8, 16), ALIGN_RIGHT, axis_text(value))
            zero = self.position(0, 0).y()
            if lo < 0:
                # Зона кассового разрыва — спокойная заливка ниже нуля, сама линия нуля пунктиром.
                paint.fillRect(QRectF(left, zero, right - left, bottom - zero), QColor(p['deficit_fill']))
                paint.setPen(QPen(QColor(p['control']), 1, Qt.PenStyle.DashLine))
                paint.drawLine(QPointF(left, zero), QPointF(right, zero))
            line = [self.position(i, value) for i, (_, value) in enumerate(self.points)]
            # Плавная линия: кубические кривые с опорами посередине между соседними днями.
            curve = QPainterPath(line[0])
            for previous, point in zip(line, line[1:]):
                middle = (previous.x() + point.x()) / 2
                curve.cubicTo(QPointF(middle, previous.y()), QPointF(middle, point.y()), point)
            paint.save()
            paint.setClipRect(QRectF(0, 0, left + (right - left) * self.progress + 6, self.height()))  # линия «прорисовывается» слева направо
            area = QPainterPath(curve)
            area.lineTo(line[-1].x(), bottom)
            area.lineTo(line[0].x(), bottom)
            area.closeSubpath()
            shade = QLinearGradient(0, top, 0, bottom)
            start, end = QColor(p['accent']), QColor(p['accent'])
            start.setAlpha(95)
            end.setAlpha(0)
            shade.setColorAt(0, start)
            shade.setColorAt(1, end)
            paint.fillPath(area, shade)
            paint.setPen(QPen(QColor(p['accent']), 2.2))
            paint.setBrush(Qt.BrushStyle.NoBrush)
            paint.drawPath(curve)
            start = self.points[0][0]
            for item in self.events:
                index = (item['day'] - start).days
                if 0 <= index < len(self.points):
                    dot = self.position(index, self.points[index][1])
                    # Поступление — зелёная точка, платёж — красная, как доходы и расходы во всём приложении.
                    paint.setPen(QPen(QColor(p['panel']), 1.5))
                    paint.setBrush(QColor(p['good'] if item['change'] > 0 else p['danger']))
                    paint.drawEllipse(dot, 4.5, 4.5)
            paint.restore()
            paint.setPen(QColor(p['muted']))
            count = len(self.points)
            for k in range(5):
                index = round((count - 1) * k / 4)
                x = self.position(index, 0).x()
                align = Qt.AlignmentFlag.AlignLeft if k == 0 else Qt.AlignmentFlag.AlignRight if k == 4 else Qt.AlignmentFlag.AlignHCenter
                box = QRectF(x - (0 if k == 0 else 60 if k == 4 else 30), bottom + 6, 60, 18)
                paint.drawText(box, align | Qt.AlignmentFlag.AlignVCenter, f'{self.points[index][0]:%d.%m}')

    def mouseMoveEvent(self, event):
        if not self.frame or not self.points:
            return
        left, right = self.frame[0], self.frame[1]
        step = (right - left) / max(1, len(self.points) - 1)
        index = max(0, min(len(self.points) - 1, round((event.position().x() - left) / step)))
        day, value = self.points[index]
        names = [f"{e['item']['name']} {money(e['change'], signed=True)}" for e in self.events if e['day'] == day]
        text = f'{day:%d.%m.%Y}: свободно {money(round(value / 100) * 100)}' + ''.join('\n' + n for n in names)
        QToolTip.showText(event.globalPosition().toPoint(), text, self)
