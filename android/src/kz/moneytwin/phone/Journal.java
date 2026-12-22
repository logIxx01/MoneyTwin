package kz.moneytwin.phone;

import android.content.Context;
import android.content.SharedPreferences;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** Память приложения: ключ телефона, очередь отправки и последние уведомления. Лежит только на телефоне. */
final class Journal {
    static final String WAIT = "wait", SENT = "sent", SKIP = "skip", UNKNOWN = "unknown", ERROR = "error";
    private static final int KEEP = 60, SEEN = 200;
    private static final long SAME_TEXT_MS = 60_000;

    private Journal() { }

    static SharedPreferences prefs(Context context) {
        return context.getSharedPreferences("moneytwin", Context.MODE_PRIVATE);
    }

    static String token(Context context) {
        return prefs(context).getString("token", "");
    }

    static boolean linked(Context context) {
        return !token(context).isEmpty();
    }

    static synchronized void link(Context context, String token, String name) {
        prefs(context).edit().putString("token", token).putString("name", name).putLong("linked_at", System.currentTimeMillis())
                .remove("notice").commit();
    }

    /** Неотправленное не должно уйти в другой аккаунт, поэтому очередь закрывается вместе с ключом. */
    static synchronized void unlink(Context context, String notice) {
        List<JSONObject> items = items(context);
        for (JSONObject item : items) {
            if (WAIT.equals(item.optString("status"))) set(item, ERROR, "телефон отключён");
        }
        save(context, items);
        prefs(context).edit().remove("token").remove("name").putString("notice", notice).commit();
    }

    /** Одно уведомление: повторный показ того же текста не записывается второй раз. Возвращает true, если есть что отправить. */
    static synchronized boolean add(Context context, long time, String day, String title, String body) {
        if (!linked(context) || time < prefs(context).getLong("linked_at", 0)) return false;
        String text = (Parser.clean(title) + "\n" + Parser.clean(body)).trim();
        if (text.isEmpty()) return false;
        String print = Integer.toHexString(text.hashCode()) + ":" + text.length();
        JSONArray seen = array(prefs(context).getString("seen", "[]"));
        for (int i = 0; i < seen.length(); i++) {
            JSONObject old = seen.optJSONObject(i);
            if (old != null && print.equals(old.optString("print")) && Math.abs(time - old.optLong("time")) < SAME_TEXT_MS) return false;
        }
        Parser.Result parsed = Parser.parse(title, body);
        JSONObject item = new JSONObject();
        try {
            seen.put(new JSONObject().put("print", print).put("time", time));
            while (seen.length() > SEEN) seen.remove(0);
            item.put("ref", UUID.randomUUID().toString()).put("time", time).put("day", day);
            if (parsed.status == Parser.OPERATION) {
                item.put("status", WAIT).put("kind", parsed.kind).put("amount", parsed.minor).put("memo", parsed.memo);
            } else {
                item.put("status", parsed.status == Parser.SKIP ? SKIP : UNKNOWN).put("reason", parsed.reason);
                if (parsed.status == Parser.UNKNOWN) item.put("text", text);
            }
        } catch (JSONException error) {
            return false;
        }
        List<JSONObject> items = items(context);
        items.add(item);
        save(context, items);
        prefs(context).edit().putString("seen", seen.toString()).commit();
        return parsed.status == Parser.OPERATION;
    }

    static synchronized JSONObject next(Context context) {
        for (JSONObject item : items(context)) if (WAIT.equals(item.optString("status"))) return item;
        return null;
    }

    static synchronized void mark(Context context, String ref, String status, String reason) {
        List<JSONObject> items = items(context);
        for (JSONObject item : items) if (ref.equals(item.optString("ref"))) set(item, status, reason);
        save(context, items);
    }

    static synchronized List<JSONObject> items(Context context) {
        JSONArray data = array(prefs(context).getString("items", "[]"));
        List<JSONObject> items = new ArrayList<>();
        for (int i = 0; i < data.length(); i++) if (data.optJSONObject(i) != null) items.add(data.optJSONObject(i));
        return items;
    }

    static synchronized void clear(Context context) {
        List<JSONObject> items = items(context);
        items.removeIf(item -> !WAIT.equals(item.optString("status")));
        save(context, items);
    }

    /** Хранятся последние KEEP уведомлений; неотправленные не удаляются. */
    private static void save(Context context, List<JSONObject> items) {
        int extra = items.size() - KEEP;
        for (int i = 0; i < items.size() && extra > 0; ) {
            if (WAIT.equals(items.get(i).optString("status"))) i++;
            else { items.remove(i); extra--; }
        }
        prefs(context).edit().putString("items", new JSONArray(items).toString()).commit();
    }

    private static void set(JSONObject item, String status, String reason) {
        try {
            item.put("status", status).put("reason", reason);
        } catch (JSONException ignored) {
            // строковые значения JSON принимает всегда
        }
    }

    private static JSONArray array(String value) {
        try {
            return new JSONArray(value);
        } catch (JSONException error) {
            return new JSONArray();
        }
    }
}
