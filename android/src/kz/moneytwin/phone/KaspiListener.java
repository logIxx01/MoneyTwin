package kz.moneytwin.phone;

import android.app.Notification;
import android.app.NotificationManager;
import android.content.ComponentName;
import android.content.Context;
import android.os.Build;
import android.os.Bundle;
import android.provider.Settings;
import android.service.notification.NotificationListenerService;
import android.service.notification.StatusBarNotification;
import java.time.Instant;
import java.time.ZoneId;

/** Получает уведомления от Android. Всё, что не от Kaspi.kz, отбрасывается сразу и нигде не сохраняется. */
public final class KaspiListener extends NotificationListenerService {
    private static final String KASPI = "kz.kaspi.mobile";

    static boolean allowed(Context context) {
        if (Build.VERSION.SDK_INT >= 27) {
            return context.getSystemService(NotificationManager.class)
                    .isNotificationListenerAccessGranted(new ComponentName(context, KaspiListener.class));
        }
        String enabled = Settings.Secure.getString(context.getContentResolver(), "enabled_notification_listeners");
        if (enabled == null) return false;
        for (String name : enabled.split(":")) {
            ComponentName component = ComponentName.unflattenFromString(name);
            if (component != null && component.getPackageName().equals(context.getPackageName())) return true;
        }
        return false;
    }

    /** Уведомления, которые пришли, пока служба не работала, но ещё не убраны из шторки. */
    @Override
    public void onListenerConnected() {
        StatusBarNotification[] active = getActiveNotifications();
        if (active != null) for (StatusBarNotification item : active) handle(item);
        if (Journal.next(this) != null) SendJob.schedule(this);
    }

    @Override
    public void onNotificationPosted(StatusBarNotification item) {
        handle(item);
    }

    private void handle(StatusBarNotification item) {
        if (item == null || !KASPI.equals(item.getPackageName())) return;
        Notification notification = item.getNotification();
        if ((notification.flags & (Notification.FLAG_GROUP_SUMMARY | Notification.FLAG_ONGOING_EVENT)) != 0) return;
        Bundle extras = notification.extras;
        CharSequence title = extras.getCharSequence(Notification.EXTRA_TITLE);
        CharSequence text = extras.getCharSequence(Notification.EXTRA_BIG_TEXT);
        if (text == null || text.toString().trim().isEmpty()) text = extras.getCharSequence(Notification.EXTRA_TEXT);
        String day = Instant.ofEpochMilli(item.getPostTime()).atZone(ZoneId.systemDefault()).toLocalDate().toString();
        if (Journal.add(this, item.getPostTime(), day, title == null ? "" : title.toString(), text == null ? "" : text.toString())) {
            SendJob.schedule(this);
        }
    }
}
