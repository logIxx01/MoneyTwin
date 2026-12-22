package kz.moneytwin.phone;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Insets;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.provider.Settings;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.view.inputmethod.EditorInfo;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;
import java.io.IOException;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import org.json.JSONException;
import org.json.JSONObject;

/** Единственный экран: подключение по коду, доступ к уведомлениям и журнал последних уведомлений Kaspi. */
public final class MainActivity extends Activity implements SharedPreferences.OnSharedPreferenceChangeListener {
    private LinearLayout page;
    private String code = "", error = "";
    private boolean busy, shownLinked, shownAllowed, resumed;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        if (state != null) code = state.getString("code", "");
        page = new LinearLayout(this);
        page.setOrientation(LinearLayout.VERTICAL);
        page.setPadding(dp(20), dp(20), dp(20), dp(28));
        ScrollView scroll = new ScrollView(this);
        scroll.addView(page);
        scroll.setOnApplyWindowInsetsListener((view, insets) -> {
            if (Build.VERSION.SDK_INT >= 30) {
                Insets bars = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
                view.setPadding(bars.left, bars.top, bars.right, bars.bottom);
            } else {
                view.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                        insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            }
            return insets;
        });
        setContentView(scroll);
    }

    @Override
    protected void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        state.putString("code", code);
    }

    @Override
    protected void onResume() {
        super.onResume();
        resumed = true;
        Journal.prefs(this).registerOnSharedPreferenceChangeListener(this);
        if (Journal.linked(this) && Journal.next(this) != null) SendJob.schedule(this);
        show();
        page.postDelayed(this::checkAccess, 1000);
    }

    /** Android сообщает о смене доступа с задержкой, поэтому открытый экран проверяет его раз в секунду. */
    private void checkAccess() {
        if (!resumed) return;
        if (shownLinked && shownAllowed != KaspiListener.allowed(this)) show();
        page.postDelayed(this::checkAccess, 1000);
    }

    @Override
    protected void onPause() {
        resumed = false;
        Journal.prefs(this).unregisterOnSharedPreferenceChangeListener(this);
        super.onPause();
    }

    /** Экран без привязки не перестраивается: иначе пропадал бы вводимый код. */
    @Override
    public void onSharedPreferenceChanged(SharedPreferences prefs, String key) {
        runOnUiThread(() -> { if (!busy && (shownLinked || Journal.linked(this))) show(); });
    }

    private void show() {
        page.removeAllViews();
        add(page, text("MoneyTwin Kaspi", 26, R.color.text, true), 0);
        add(page, text("Покупки и пополнения из уведомлений Kaspi.kz сами попадают во «Входящие» MoneyTwin на компьютере.", 15, R.color.muted, false), 6);
        shownLinked = Journal.linked(this);
        if (!shownLinked) {
            linkCard();
            return;
        }
        shownAllowed = KaspiListener.allowed(this);
        if (shownAllowed) readyCard();
        else accessCard();
        journal();
        Button stop = button("Отключить телефон", false);
        stop.setOnClickListener(view -> new AlertDialog.Builder(this).setTitle("Отключить телефон?")
                .setMessage("Уведомления Kaspi больше не будут передаваться. Записи во «Входящих» останутся.")
                .setNegativeButton("Отмена", null).setPositiveButton("Отключить", (dialog, which) -> stop()).show());
        add(page, stop, 20);
    }

    private void linkCard() {
        LinearLayout card = card();
        add(card, text("Подключите к MoneyTwin", 18, R.color.text, true), 0);
        add(card, text("В программе на компьютере откройте «Профиль» → «Подключить Android» и введите код. Он действует 15 минут.", 15, R.color.muted, false), 6);
        EditText field = new EditText(this);
        field.setHint("Код из 10 знаков");
        field.setText(code);
        field.setTextSize(20);
        field.setSingleLine(true);
        field.setTextColor(getColor(R.color.text));
        field.setHintTextColor(getColor(R.color.muted));
        field.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_CAP_CHARACTERS | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        field.setImeOptions(EditorInfo.IME_ACTION_DONE);
        add(card, field, 12);
        Button connect = button(busy ? "Подключаю…" : "Подключить", true);
        connect.setEnabled(!busy);
        connect.setOnClickListener(view -> link(field.getText().toString()));
        field.setOnEditorActionListener((view, action, event) -> {
            if (!busy) link(field.getText().toString());
            return true;
        });
        add(card, connect, 12);
        String notice = error.isEmpty() ? Journal.prefs(this).getString("notice", "") : error;
        if (!notice.isEmpty()) add(card, text(notice, 15, R.color.danger, false), 10);
    }

    private void accessCard() {
        LinearLayout card = card();
        add(card, text("Остался один шаг", 18, R.color.text, true), 0);
        add(card, text("Разрешите доступ к уведомлениям для «MoneyTwin Kaspi». Приложение отбирает только уведомления Kaspi.kz, остальные не хранит и не передаёт.", 15, R.color.muted, false), 6);
        Button open = button("Открыть настройки", true);
        open.setOnClickListener(view -> startActivity(new Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS)));
        add(card, open, 12);
        if (Build.VERSION.SDK_INT >= 33) {
            add(card, text("Переключатель не включается? Откройте сведения о приложении, нажмите ⋮ вверху и выберите «Разрешить ограниченные настройки». Затем вернитесь сюда.", 14, R.color.muted, false), 14);
            Button info = button("Сведения о приложении", false);
            info.setOnClickListener(view -> startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:" + getPackageName()))));
            add(card, info, 8);
        }
    }

    private void readyCard() {
        LinearLayout card = card();
        add(card, text("✓ Работает", 18, R.color.income, true), 0);
        add(card, text("Аккаунт: " + Journal.prefs(this).getString("name", "") + ". Приложение можно закрыть: новые уведомления придут и без него. "
                + "Категорию и счёт вы проверите на компьютере.", 15, R.color.muted, false), 6);
    }

    private void journal() {
        List<JSONObject> items = Journal.items(this);
        LinearLayout card = card();
        add(card, text("Последние уведомления Kaspi", 18, R.color.text, true), 0);
        if (items.isEmpty()) {
            add(card, text("Пока ничего. Запись появится после первой покупки или пополнения.", 15, R.color.muted, false), 6);
            return;
        }
        SimpleDateFormat format = new SimpleDateFormat("dd.MM HH:mm", Locale.ROOT);
        for (int i = items.size() - 1; i >= 0; i--) {
            JSONObject item = items.get(i);
            String status = item.optString("status"), reason = item.optString("reason"), when = format.format(new Date(item.optLong("time")));
            if (Journal.SKIP.equals(status)) {
                add(card, text(when + " · пропущено: " + reason, 14, R.color.muted, false), 12);
            } else if (Journal.UNKNOWN.equals(status)) {
                String raw = item.optString("text");
                add(card, text("Не распознано: " + reason, 15, R.color.danger, true), 12);
                TextView line = text(when + " · " + raw.replace('\n', ' ') + "\nНажмите, чтобы скопировать текст", 14, R.color.muted, false);
                line.setOnClickListener(view -> {
                    getSystemService(ClipboardManager.class).setPrimaryClip(ClipData.newPlainText("Kaspi", raw));
                    Toast.makeText(this, "Текст скопирован", Toast.LENGTH_SHORT).show();
                });
                add(card, line, 2);
            } else {
                boolean in = "income".equals(item.optString("kind"));
                add(card, text((in ? "+" : "−") + money(item.optLong("amount")) + "  " + item.optString("memo"), 16, in ? R.color.income : R.color.text, true), 12);
                String state = Journal.SENT.equals(status) ? "во «Входящих»" : Journal.WAIT.equals(status) ? "ждёт отправки" : "не отправлено";
                add(card, text(when + " · " + state + (reason.isEmpty() ? "" : ": " + reason), 14, Journal.ERROR.equals(status) ? R.color.danger : R.color.muted, false), 2);
            }
        }
        Button clear = button("Очистить список", false);
        clear.setOnClickListener(view -> Journal.clear(this));
        add(card, clear, 14);
    }

    private void link(String value) {
        code = value.replaceAll("[\\s-]", "").toUpperCase(Locale.ROOT);
        if (!code.matches("[A-Z0-9]{10}")) {
            error = "Код состоит из 10 латинских букв и цифр.";
            show();
            return;
        }
        error = "";
        busy = true;
        show();
        String device = (Build.MANUFACTURER + " " + Build.MODEL).trim();
        String name = device.length() > 60 ? device.substring(0, 60) : device;
        new Thread(() -> {
            String problem = "";
            try {
                JSONObject answer = Api.call(this, "", "phone_link", new JSONObject().put("code", code).put("device", name));
                Journal.link(this, answer.getString("token"), answer.optString("name"));
            } catch (Api.Refused refused) {
                problem = refused.getMessage();
            } catch (IOException failure) {
                problem = "Нет связи с облаком MoneyTwin. Проверьте интернет и попробуйте ещё раз.";
            } catch (JSONException failure) {
                problem = "Облако ответило непонятно. Попробуйте ещё раз.";
            }
            String result = problem;
            runOnUiThread(() -> {
                busy = false;
                error = result;
                if (result.isEmpty()) code = "";
                show();
            });
        }, "link").start();
    }

    private void stop() {
        String token = Journal.token(this);
        Journal.unlink(this, "");
        show();
        new Thread(() -> {
            try {
                Api.call(this, token, "phone_stop", new JSONObject());
            } catch (IOException | Api.Refused | JSONException failure) {
                runOnUiThread(() -> Toast.makeText(this, "Телефон отключён. Облако не ответило: отключите его и в «Профиле» программы.", Toast.LENGTH_LONG).show());
            }
        }, "stop").start();
    }

    private static String money(long minor) {
        String whole = String.format(Locale.ROOT, "%,d", minor / 100).replace(',', '\u00A0');
        return whole + (minor % 100 == 0 ? "" : String.format(Locale.ROOT, ",%02d", minor % 100)) + "\u00A0₸";
    }

    private LinearLayout card() {
        LinearLayout card = new LinearLayout(this);
        card.setOrientation(LinearLayout.VERTICAL);
        card.setPadding(dp(18), dp(18), dp(18), dp(18));
        card.setBackground(shape(R.color.card, 16));
        add(page, card, 18);
        return card;
    }

    private TextView text(String value, int size, int color, boolean bold) {
        TextView view = new TextView(this);
        view.setText(value);
        view.setTextSize(size);
        view.setTextColor(getColor(color));
        view.setLineSpacing(0, 1.1f);
        if (bold) view.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        return view;
    }

    private Button button(String value, boolean primary) {
        Button view = new Button(this);
        view.setText(value);
        view.setAllCaps(false);
        view.setTextSize(16);
        view.setStateListAnimator(null);
        view.setMinHeight(dp(48));
        view.setGravity(Gravity.CENTER);
        view.setTextColor(getColor(primary ? R.color.on_action : R.color.text));
        GradientDrawable shape = shape(primary ? R.color.action : R.color.back, 24);
        if (!primary) shape.setStroke(dp(1), getColor(R.color.muted));
        view.setBackground(shape);
        return view;
    }

    private GradientDrawable shape(int color, int radius) {
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(getColor(color));
        shape.setCornerRadius(dp(radius));
        return shape;
    }

    private void add(LinearLayout parent, View view, int top) {
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        params.topMargin = dp(top);
        parent.addView(view, params);
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }
}
